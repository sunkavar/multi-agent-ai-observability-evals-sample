"""The Finder's tools (search_restaurants, check_hours) and the per-request state they write into."""

import json
import logging

from strands import tool

import services

log = logging.getLogger("bedrock_agentcore.app")  # the AgentCore app's logger, as in main.py

CUISINES = "thai, sichuan, mexican, indian, korean, sushi, ramen, vietnamese, steakhouse, italian, french, seafood, mediterranean, burgers, vegan"

MIN_RADIUS_M, MAX_RADIUS_M = 100, 4000  # restaurant-svc rejects radii outside 100-50000 m


def _cuisines(place):
    """A place's cuisines, lowercased: restaurant-svc gives a list (a place can serve several)."""
    value = place.get("cuisine")
    return [str(c).lower() for c in (value if isinstance(value, list) else [value]) if c]


SEARCH_LIMIT = 30  # places asked for per search; all of them back means there may be more


class RequestState:
    """Gathers what the tools returned during one invocation."""

    def __init__(self, max_radius_m=None, cuisine=None, exclude=(), open_only=True):
        self.max_radius_m = max_radius_m
        self.exclude = set(exclude)  # places the diner turned down
        self.cuisine = (cuisine or "").lower() or None  # other cuisines only if none of this one is open
        self.open_only = open_only  # False: closed places are kept, marked
        self.results, self.hours, self.searched = {}, {}, {}
        self.capped = False  # a search returned as many places as asked for: there may be more
        self.more = False
        self.search_error = self.hours_error = self.location_error = None

    @property
    def error(self):
        return self.hours_error or self.location_error or self.search_error

    def search(self, cuisine: str = "", near: str = "", radius_m: int = 2000) -> str:
        """search_restaurants, also run directly when the model ends without searching."""
        radius_m = max(MIN_RADIUS_M, min(int(radius_m or 2000), self.max_radius_m or MAX_RADIUS_M))
        data = services.search(cuisine or None, near or None, radius_m, limit=SEARCH_LIMIT)
        self.search_error = data.get("error")  # a later search that works clears an earlier error
        # An unknown location sticks until a search near a known place works, so it isn't answered with anywhere.
        if near and str(data.get("error") or "").startswith("unknown location"):
            self.location_error = data["error"]
        elif near and not data.get("error"):
            self.location_error = None
        if not self.cuisine or (cuisine or "").lower() == self.cuisine:  # a retry without the cuisine isn't kept
            self.capped = self.capped or len(data.get("results", [])) >= SEARCH_LIMIT
        results = [r for r in data.get("results", []) if r["place_id"] not in self.exclude]
        for r in results:
            self.results[r["place_id"]] = r
        self.searched = {"cuisine": cuisine or None, "near": near or None, "radius_m": radius_m}
        return json.dumps({"error": data.get("error"), "count": len(results),
                           "place_ids": [r["place_id"] for r in results]})

    def check(self, place_ids: list[str]) -> str:
        """check_hours, also run directly when the model ends without checking the places it found."""
        try:
            self.hours.update(services.hours(place_ids))
        except Exception:
            log.exception("hours lookup failed")
            self.hours_error = "hours lookup failed"
            return json.dumps({"error": "hours lookup failed"})
        self.hours_error = None
        return json.dumps({pid: h["open_now"] for pid, h in self.hours.items()})

    def finish(self, cuisine=None, near=None, radius_m=None):
        """Run what the model skipped (it sometimes asks questions instead of searching): the search, then the hours."""
        if not self.searched:
            log.info("the model didn't search; searching with the craving")
            known = (cuisine or "").lower().strip()
            # The craving's cuisine as the model would pick it: one of CUISINES, else any (e.g. "tacos" or "pho").
            self.search(known if known in {c.strip() for c in CUISINES.split(",")} else "", near or "", radius_m or 2000)
        unchecked = [pid for pid in self.results if pid not in self.hours]
        if unchecked and not self.hours_error:
            self.check(unchecked)

    def tools(self):
        state = self

        @tool
        def search_restaurants(cuisine: str = "", near: str = "", radius_m: int = 2000) -> str:
            """Search restaurants by cuisine and a Las Vegas landmark or area (e.g. "Caesars", "the Strip").

            Args:
                cuisine: One cuisine from the supported list, or empty for any.
                near: Landmark or area name, or empty for anywhere.
                radius_m: Search radius in meters (walkable is about 1200).
            """
            return state.search(cuisine, near, radius_m)

        @tool
        def check_hours(place_ids: list[str]) -> str:
            """Check which of the given restaurants are open now.

            Args:
                place_ids: place_id values returned by search_restaurants.
            """
            return state.check(place_ids)

        return [search_restaurants, check_hours]

    def candidates(self, limit=15):  # enough for the Dietary filter to find a fitting place further down
        merged = []
        # With a radius set, places without a distance (no `near`) are dropped, unless none has one.
        located = any(r.get("distance_m") is not None for r in self.results.values())
        for pid, r in self.results.items():
            h = self.hours.get(pid)
            if h is None or not h.get("found", True) or (self.open_only and not h["open_now"]):
                continue
            distance = r.get("distance_m")
            if self.max_radius_m and (distance > self.max_radius_m if distance is not None else located):
                continue
            merged.append({**r, "open_now": bool(h["open_now"]), "closes_at": h.get("closes_at"),
                           "open_24h": h.get("open_24h", False)})
        # A retry without the cuisine adds other cuisines; use them only when no place kept has the one asked for.
        matching = [c for c in merged if self.cuisine and self.cuisine in _cuisines(c)]
        merged = matching or merged
        # Closest first (best rated without a location); open first unless the diner asked for open or not.
        merged.sort(key=lambda x: ((not x["open_now"]) if self.open_only else False, x["distance_m"] is None,
                                   x["distance_m"] or 0, -(x.get("rating") or 0)))
        self.more = len(merged) > limit or self.capped
        return merged[:limit]
