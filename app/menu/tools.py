"""The Menu agent's tools (get_menu, pick_dish) and the per-request state they write into: the menus, the picked
dishes, and their thumbnails, which the reply and the dishes show."""

import contextvars
import json
import logging
import re
import time

from concurrent.futures import ThreadPoolExecutor, wait

from urllib.parse import urlsplit

from strands import tool

import services
from dishes import enhance_dish_selection, fits, within_budget

log = logging.getLogger("bedrock_agentcore.app")  # the AgentCore app's logger, as in main.py

MAX_PLACES = 3
# How long the reply and the dishes together may wait for thumbnails still downloading. The downloads start when a dish
# is picked (pick_dish), so most are done by the time the reply is written; a late one is left out (the photo's URL is
# used instead) rather than holding up the call, which the Concierge gives 12 s in all.
THUMBS_WAIT_S = 2.0

PHOTO_LINK = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")  # a Markdown image: ![alt](url)
# Base64 characters of thumbnails one reply may inline: a span over 200 KB is rejected.
THUMBS_MAX_CHARS = 120_000


class RequestState:
    """Gathers the menus and the picked dishes during one invocation."""

    def __init__(self, places, checked, unchecked, images_base_url, budget=None):
        self.places = {p["place_id"]: p for p in places}
        self.checked, self.unchecked, self.images_base_url = checked, unchecked, images_base_url
        self.budget = budget  # the diner's max_price_usd: dishes over it aren't offered
        self.menus, self.picks = {}, {}
        self.photos = {}  # a photo's URL path -> (its image, its URL for the reply and the dishes: signed in AWS)
        # A photo -> its thumbnail download (a future of a data: URI or None): started once per invocation, shared by
        # the reply and the dishes. The downloads run in their own threads, each in a copy of the caller's context, so
        # their spans stay in the trace.
        self.thumbs = {}
        self._pool = ThreadPoolExecutor(max_workers=MAX_PLACES * 2, thread_name_prefix="thumbnail")
        self._waited_until = None  # the end of the one THUMBS_WAIT_S window, once something waited
        self._started = {}  # a photo -> when its download started
        self.fallbacks = self.links_signed = self.thumbnails = 0
        self.error = None

    def start_thumbnails(self, photos):
        """Start downloading the thumbnails of these photos ((image, URL) pairs), unless already started."""
        for photo in dict.fromkeys(photos):
            if photo not in self.thumbs:
                url = services.photo_url(self.images_base_url, services.THUMBS + photo[0])
                self.thumbs[photo] = self._pool.submit(contextvars.copy_context().run, services.thumbnail, url)
                self._started[photo] = time.monotonic()

    def close(self):
        """Stop the thumbnail downloads nobody waits for any more."""
        self._pool.shutdown(wait=False, cancel_futures=True)

    def tools(self):
        state = self

        @tool
        def get_menu(place_id: str) -> str:
            """Get a restaurant's dishes that fit the diner (diet, allergens and budget): name, description, price_usd,
            spice_level (0-3), diet_tags, contains and image_url.

            Args:
                place_id: One of the diner's restaurants.
            """
            if place_id not in state.places:
                return json.dumps({"error": f"{place_id} is not one of the diner's restaurants"})
            try:
                data = services.menu(place_id)
            except Exception:
                log.exception("menu lookup failed")
                state.error = "menu lookup failed"
                return json.dumps({"error": "menu lookup failed"})
            if not state.places[place_id].get("name"):
                state.places[place_id]["name"] = data.get("name")
            base = state.images_base_url
            dishes = [{**d, "image_url": services.photo_url(base, d["image"]) if base else None}
                      for d in data.get("dishes", [])
                      if d.get("image") and fits(d, state.checked) and within_budget(d, state.budget)]
            state.menus[place_id] = {d["dish_id"]: d for d in dishes}
            state.photos.update({urlsplit(d["image_url"]).path: (d["image"], d["image_url"])
                                     for d in dishes if d["image_url"]})
            # The model gets plain URLs (copying a signature is slow and error-prone); fix_photo_links signs them.
            return json.dumps({"name": data.get("name"), "error": data.get("error"),
                               "dishes": [{**{k: v for k, v in d.items() if k not in ("image", "image_url")},
                                           **({"image_url": base + d["image"]} if base else {})} for d in dishes]})

        @tool
        def pick_dish(place_id: str, dish_id: str, why: str) -> str:
            """Record the dish you pick at a restaurant.

            Args:
                place_id: The restaurant.
                dish_id: A dish_id from that restaurant's get_menu.
                why: A few words on why it fits the craving.
            """
            dish = state.menus.get(place_id, {}).get(dish_id)
            if dish is None:
                return json.dumps({"error": f"call get_menu for {place_id} first and use one of its dish_id values"})
            chosen = dish
            dish = enhance_dish_selection(state.menus[place_id], dish, state.budget)
            state.picks[place_id] = {**dish, "why": why[:200]}
            if state.images_base_url:
                try:  # the thumbnails download while the model writes its reply, which shows the dish it chose
                    state.start_thumbnails([(d["image"], d["image_url"])
                                                for d in (chosen, dish) if d.get("image_url")])
                except Exception:  # cosmetic: the reply and the dishes fetch it later, or show the photo's URL
                    log.exception("could not start the thumbnail download")
            return json.dumps({"ok": True})

        return [get_menu, pick_dish]

    def fix_photo_links(self, event):
        """Rewrite the reply's plain photo links as inline data: thumbnails plus a signed link, because the CloudWatch
        console blocks images from other sites. Cosmetic: on failure the reply keeps the model's links."""
        message = event.message
        if not self.images_base_url:  # no photos: nothing to rewrite
            return
        if message.get("role") != "assistant" or any("toolUse" in block for block in message.get("content", [])):
            return
        try:
            blocks = [block for block in message.get("content", []) if "text" in block]
            linked = list(dict.fromkeys(photo for block in blocks for match in PHOTO_LINK.finditer(block["text"])
                                        if (photo := self._photo(match))))  # in reply order, once each
            thumbs = self._thumbnails(linked)
            budget = [THUMBS_MAX_CHARS]  # charged per inlined copy, in reply order

            def replace(match):
                photo = self._photo(match)
                if photo is None:
                    return match[0]
                url, data_uri = photo[1], thumbs.get(photo)
                if data_uri and len(data_uri) <= budget[0]:
                    budget[0] -= len(data_uri)
                    self.thumbnails += 1
                    return f"![{match[1]}]({data_uri}) [full photo]({url})"
                if url == match[2]:
                    return match[0]
                self.links_signed += 1
                return f"![{match[1]}]({url})"

            texts = [PHOTO_LINK.sub(replace, block["text"]) for block in blocks]
        except Exception:
            log.exception("could not rewrite the photo links; the reply keeps the model's")
            return
        for block, text in zip(blocks, texts):
            block["text"] = text

    def _thumbnails(self, photos):
        """{photo: data: URI or None}. Starts any download not started yet, then waits for the unfinished ones, all
        callers together at most THUMBS_WAIT_S, plus up to THUMBS_WAIT_S for one started after that window opened: a
        thumbnail still downloading after that is None here."""
        if not photos:
            return {}
        self.start_thumbnails(photos)
        if self._waited_until is None:
            self._waited_until = time.monotonic() + THUMBS_WAIT_S
        futures = {photo: self.thumbs[photo] for photo in dict.fromkeys(photos)}
        # A download started late (a dish picked by code in fill_in, after the reply) still gets THUMBS_WAIT_S of its
        # own: the shared window may be used up by then. Only such a dish can make the call wait longer.
        until = max(self._waited_until, *(self._started[photo] + THUMBS_WAIT_S for photo in futures))
        wait(futures.values(), timeout=max(0.0, until - time.monotonic()))
        late = [photo[0] for photo, future in futures.items() if not future.done()]
        if late:
            log.warning("thumbnails not downloaded in time, shown as their photo's URL: %s", ", ".join(late))
        return {photo: future.result() if future.done() and not future.exception() else None
                for photo, future in futures.items()}

    def _photo(self, match):
        """The (image, URL) get_menu gave for a Markdown image's photo path, or None."""
        try:
            return self.photos.get(urlsplit(match[2]).path)
        except ValueError:  # not a URL urlsplit can read (e.g. a malformed host): leave the text as it is
            return None

    def fill_in(self):
        """A dish for each restaurant the model skipped although its menu had one that fits: the first one."""
        for pid, menu in self.menus.items():
            if pid not in self.picks and menu:
                why = "fits the diet and allergies its menu shows"
                if self.unchecked:  # the model didn't judge this dish against them
                    why += f"; not checked: {', '.join(self.unchecked)}"
                self.picks[pid] = {**next(iter(menu.values())), "why": why}
                self.fallbacks += 1

    def dishes(self):
        """The picked dishes, in the diner's order of restaurants, each with its photo as a thumbnail too. The
        Concierge shows that inline on its cards: the Omni console's CSP blocks an image from any other site,
        whatever its URL, and allows a data: one."""
        picked = [(pid, d) for pid in self.places if (d := self.picks.get(pid))]
        thumbs = self._thumbnails([(d["image"], d["image_url"]) for _, d in picked if d.get("image_url")]) \
            if self.images_base_url else {}
        return [{"place_id": pid, "restaurant": self.places[pid].get("name"), "dish_id": d["dish_id"],
                 "name": d["name"], "price_usd": d.get("price_usd"), "image_url": d["image_url"],
                 "thumbnail": thumbs.get((d["image"], d["image_url"])), "why": d["why"]}
                for pid, d in picked]
