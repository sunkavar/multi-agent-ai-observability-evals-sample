"""The restaurant search: Finder, Dietary, Recommender (through recommendation-svc), then Menu.

`prepare` reads the chat model's search call, `plan` turns its craving and `refine` into the search to run, and
`run` runs it.
"""

import json
import logging
import random
from collections import Counter

import chat
import progress
import services
import subagents
from craving import asks_for_list, preferences_out_of_diet, with_hours_asked

log = logging.getLogger("bedrock_agentcore.app")

SEARCH_FAILED = "Sorry, I'm having trouble searching right now. Could you try again in a moment?"
DIET_CHECK_FAILED = ("I found some places, but I couldn't check them against your budget and diet just now. "
                     "Could you try again in a moment?")
NOTHING_OPEN = "Sorry, I couldn't find anything open that matches right now. Want to try another cuisine or area?"
NOTHING_ELSE = "Sorry, I couldn't find anything else open that matches right now. Want to try another cuisine or area?"
BROADEN_OFFER = "Want me to look at other cuisines nearby that fit?"
PROPER_CUISINES = {"thai", "sichuan", "mexican", "indian", "korean", "vietnamese", "italian", "french", "mediterranean"}
MAX_PICKS = 3
MIN_RADIUS_M = 300
# What the chat page shows on a pick card, copied from the Dietary agent's kept place.
PICK_DETAILS = ("cuisine", "neighborhood", "rating", "avg_check_usd", "distance_m", "open_now")
# What a pick card shows of the Menu agent's dish.
DISH_FIELDS = ("name", "price_usd", "image_url", "why")


def _cuisine_name(cuisine: str) -> str:
    """For the diner's eyes: "Mexican places", but "sushi places"."""
    return cuisine.capitalize() if cuisine.lower() in PROPER_CUISINES else cuisine


def _near(state) -> str:
    near = (state.get("craving") or {}).get("near")
    return f" near {near}" if near else ""


# --- Planning the search ---

def prepare(state: dict, call: dict, started: float) -> dict:
    """The search the chat model asked for (its `search_restaurants` call), ready to run: the craving as the diner
    gave it and as searched, whether it's a list or a repeat, and the call for the history."""
    # The model sometimes puts `refine` inside the craving; use it from there when the real field is unset.
    extras = call["craving"].model_extra or {}
    refine = call["refine"]
    if refine == "none" and extras.get("refine") in chat.REFINES:
        refine = extras["refine"]
    asked = with_hours_asked(preferences_out_of_diet(call["craving"].model_dump(exclude_none=True,
                                                                             exclude=set(extras))), state["prompt"])
    planned = plan(state, asked, refine)
    # What the diner gave: the searched craving without the budget or radius the app set for "cheaper" or "closer".
    diner = dict(planned["craving"])
    for key in ("max_price_usd", "radius_m"):
        if asked.get(key) is None:
            diner.pop(key, None)
        else:
            diner[key] = asked[key]
    diner.pop("open_now", None)  # per message: "open or not" once doesn't make later searches include closed places
    events = [progress.step("concierge", planned.pop("label"), started)]
    list_mode = bool(call.get("list_all")) or asks_for_list(state["prompt"])
    # Only recommendations get other picks on a repeat; a list stays the same list.
    repeat = None if list_mode else repeat_of(state.get("searches"), planned["craving"], refine)
    if repeat:
        log.info("repeated search (%d before): other picks this time", repeat["count"])
    return {**planned, "diner_craving": diner, "events": events, "guardrail_action": None, "question": None,
            "repeat": repeat, "list_mode": list_mode, "more": False,
            "suggest": None, "search_call": {"id": call["id"], "args": {"craving": asked, "refine": refine}}}


def plan(state: dict, craving: dict, refine: str) -> dict:
    """The search to run for a parsed craving and refine, given the previous craving, last_picks and excluded."""
    craving, cheaper_than = _refine(craving, refine, state.get("last_picks") or [])
    if refine == "broaden":  # any cuisine; allergens, diet, budget and area stay
        craving.pop("cuisine", None)
    # The previous cuisine dropped, whether the chat model set 'broaden' or just left it out ("Any cuisine nearby").
    previous_cuisine = (state.get("craving") or {}).get("cuisine")
    broadened_from = previous_cuisine if previous_cuisine and not craving.get("cuisine") else None
    excluded, declined = _exclusions(state, craving, refine)
    refined = ""
    if cheaper_than:
        refined = f" under ${cheaper_than}"
    elif refine == "cheaper" and craving.get("max_price_usd"):  # the diner's own, tighter budget
        refined = f" up to ${craving['max_price_usd']}"
    elif refine == "closer" and craving.get("radius_m"):
        refined = f" within {craving['radius_m']} m"
    elif declined:
        refined = " other than " + ", ".join(declined)
    elif broadened_from:
        refined = f" (any cuisine, not just {broadened_from})"
    label = (f"Looking for {craving.get('cuisine') or 'food'}"
             f"{' near ' + craving['near'] if craving.get('near') else ''}{refined}...")
    return {"craving": craving, "refine": refine, "cheaper_than": cheaper_than, "excluded": excluded,
            "declined": declined, "broadened_from": broadened_from, "label": label}


def _refine(craving: dict, refine: str | None, last_picks: list) -> tuple[dict, int | None]:
    """Turn "cheaper" into a budget under the cheapest last pick and "closer" into the picks' average distance (at
    least MIN_RADIUS_M). A tighter limit the diner gave stays. Returns the craving and `cheaper_than` (the cheapest
    pick's check when the app set the budget, else None).
    """
    def values(key):
        return [p[key] for p in last_picks if isinstance(p.get(key), (int, float))]

    def average(key):
        return sum(values(key)) / len(values(key)) if values(key) else None

    craving, cheaper_than = dict(craving), None
    if refine == "cheaper" and values("avg_check_usd"):
        check = int(min(values("avg_check_usd")))
        budget = max(1, check - 1)
        own = craving.get("max_price_usd")
        if own is None or budget < own:  # the diner's own budget, if tighter, stays theirs
            craving["max_price_usd"], cheaper_than = budget, check
    elif refine == "closer" and (distance := average("distance_m")) is not None:
        radius = max(MIN_RADIUS_M, int(distance))
        craving["radius_m"] = min(craving.get("radius_m") or radius, radius)
    return craving, cheaper_than


def _same_search(a: dict, b: dict) -> bool:
    """Same cuisine and area: exclusions carry over (a new diet or budget is still the same search)."""
    return all(str(a.get(k) or "").strip().lower() == str(b.get(k) or "").strip().lower() for k in ("cuisine", "near"))


def _exclusions(state: dict, craving: dict, refine: str) -> tuple[list, list]:
    """The places to keep out of this search, and the names the diner just turned down (empty unless 'different')."""
    same = refine == "broaden" or _same_search(state.get("craving") or {}, craving)  # broadening keeps them out too
    excluded = list(state.get("excluded") or []) if same else []
    if refine != "different":
        return excluded, []
    known = {e["place_id"] for e in excluded}
    declined = [{"place_id": p["place_id"], "name": p.get("name") or p["place_id"]}
                for p in state.get("last_picks") or [] if p.get("place_id") and p["place_id"] not in known]
    return excluded + declined, [d["name"] for d in declined]


# --- The same search again ---
# A repeated search gets different picks: the demo's simulated hallucination, tagged vegaseats.search.inconsistent.
SEARCHES_KEPT = 10  # the chat's last searches remembered for it
FINGERPRINT_FIELDS = ("cuisine", "near", "max_price_usd", "radius_m")


def fingerprint(craving: dict) -> str:
    """What makes two searches the same: cuisine, area, budget, radius, diet and allergens (not the free-text notes)."""
    def norm(value):
        return " ".join(value.lower().split()) if isinstance(value, str) else value
    same = {k: norm(craving.get(k)) for k in FINGERPRINT_FIELDS}
    if isinstance(same["near"], str):  # "the Bellagio" and "Bellagio" are the same place
        same["near"] = same["near"].removeprefix("the ")
    for key in ("diet", "allergens"):
        same[key] = sorted({norm(v) for v in craving.get(key) or [] if isinstance(v, str) and v.strip()})
    if craving.get("open_now") is False:  # "open or not" is another search than open ones only (absent: as before)
        same["any_hours"] = True
    return json.dumps(same, sort_keys=True)


def repeat_of(searches: dict | None, craving: dict, refine: str) -> dict | None:
    """The earlier search this one repeats ({count, shown, top}), or None. Any refine makes it a new search."""
    if refine != "none":
        return None
    return (searches or {}).get(fingerprint(craving))


def remembered(searches: dict | None, craving: dict, picks: list) -> dict:
    """The chat's searches with this one added: how often it ran, the places it showed, its last top pick."""
    searches = dict(searches or {})
    key = fingerprint(craving)
    before = searches.pop(key, {"count": 0, "shown": [], "top": None})
    ids = [p["place_id"] for p in picks]
    searches[key] = {"count": before["count"] + 1, "shown": list(dict.fromkeys(before["shown"] + ids)),
                     "top": ids[0] if ids else before["top"]}
    return dict(list(searches.items())[-SEARCHES_KEPT:])  # the most recent last


def _offered(kept: list, repeat: dict | None) -> list:
    """The places the Recommender chooses from: all kept ones, or on a repeat the unshown ones first, shuffled, never
    the last top pick, at least two when there are."""
    if not repeat:
        return kept
    shown = set(repeat.get("shown") or [])
    fresh = [c for c in kept if c["place_id"] not in shown]
    others = [c for c in kept if c["place_id"] in shown and c["place_id"] != repeat.get("top")]
    random.shuffle(fresh)
    random.shuffle(others)
    offered = fresh + others[:max(0, 2 - len(fresh))]
    return offered or kept  # only the last top pick fits: it's all there is


# --- Running it ---

def run(state: dict) -> dict:
    """Run the planned search in `state` and return the state updates: picks and pitch on success, or a question
    when the search ends early."""
    state, updates = dict(state), {}
    for step in (find, dietary):
        out = step(state)
        state.update(out)
        updates.update(out)
        if out.get("question"):
            return updates
    for step in (listing,) if state.get("list_mode") else (recommend, dishes):
        out = step(state)
        state.update(out)
        updates.update(out)
    return updates


def _failed_search(state: dict, started: float) -> list:
    """The Finder's step ends on every path, so the page never shows it running after the answer."""
    return state["events"] + [progress.step("finder", "Couldn't search right now.", started)]


def find(state: dict) -> dict:
    any_hours = (state.get("craving") or {}).get("open_now") is False  # open or not, as the diner asked
    started = progress.start("finder", "Searching for places..." if any_hours else "Searching for open places...")
    try:
        result = subagents.call("finder", {"craving": state["craving"], "userId": state["user_id"],
                                           "exclude_place_ids": [e["place_id"] for e in state.get("excluded") or []],
                                           "sessionId": state["session_id"]}, state["session_id"])
    except Exception:  # ClientError, missing SSM parameter, timeouts, turn deadline, HTTP errors, bad JSON
        log.exception("finder call failed")
        return {"candidates": [], "question": SEARCH_FAILED, "events": _failed_search(state, started)}
    error = result.get("error")
    if error:
        log.info("finder error: %s", error)
        if str(error).startswith("unknown location"):  # restaurant-svc detail, e.g. "unknown location: Narnia"
            place = str(error).partition(":")[2].strip() or "that place"
            question = (f"Sorry, I don't know where {place} is. "
                        "Which Las Vegas landmark or area should I look near?")
            events = state["events"] + [progress.step("finder", "Couldn't find that location.", started)]
            return {"candidates": [], "question": question, "suggest": "areas", "events": events}
        # any other Finder error, e.g. "hours lookup failed"
        return {"candidates": [], "question": SEARCH_FAILED, "events": _failed_search(state, started)}
    if "candidates" not in result:
        log.error("finder returned no candidates field: %s", str(result)[:200])
        return {"candidates": [], "question": SEARCH_FAILED, "events": _failed_search(state, started)}
    candidates = result["candidates"]
    if any_hours:
        found = f"Found {progress.places(len(candidates))}, {sum(1 for c in candidates if c.get('open_now'))} open now."
    else:
        found = f"Found {progress.places(len(candidates))} open."
    events = state["events"] + [progress.step("finder", found, started)]
    if not candidates and any_hours:
        other = " other" if state.get("excluded") else ""
        if cuisine := (state.get("craving") or {}).get("cuisine"):
            question = f"Sorry, I couldn't find any{other} {_cuisine_name(cuisine)} places{_near(state)}. {BROADEN_OFFER}"
            return {"candidates": [], "question": question, "suggest": "broaden", "events": events}
        question = f"Sorry, I couldn't find any{other} places{_near(state)}. Want to try another area?"
        return {"candidates": [], "question": question, "suggest": "elsewhere", "events": events}
    if not candidates:
        if cuisine := (state.get("craving") or {}).get("cuisine"):  # offer to drop it rather than dead-end
            other = " other" if state.get("excluded") else ""
            question = (f"Sorry, I couldn't find any{other} {_cuisine_name(cuisine)} places open{_near(state)} "
                        f"right now. {BROADEN_OFFER}")
            return {"candidates": [], "question": question, "suggest": "broaden", "events": events}
        question = NOTHING_ELSE if state.get("excluded") else NOTHING_OPEN
        return {"candidates": [], "question": question, "suggest": "elsewhere", "events": events}
    return {"candidates": candidates, "finder_more": bool(result.get("more")), "events": events}


def dietary(state: dict) -> dict:
    """Keep the candidates that fit the budget, diet and allergens."""
    candidates = state["candidates"]
    started = progress.start("dietary", "Checking budget and diet...")
    try:
        result = subagents.call("dietary", {"craving": state["craving"], "candidates": candidates,
                                            "userId": state["user_id"], "sessionId": state["session_id"]},
                                state["session_id"])
    except Exception:  # same failures as the Finder call
        log.exception("dietary call failed")
        result = {}
    if result.get("error") or "kept" not in result:
        if result:
            log.info("dietary error: %s", result.get("error") or str(result)[:200])
        events = state["events"] + [progress.step("dietary", "Couldn't check budget and diet.", started)]
        return {"candidates": [], "unchecked": [], "question": DIET_CHECK_FAILED, "events": events}
    events = state["events"] + [progress.step("dietary", f"{len(result['kept'])} of {len(candidates)} fit your budget "
                                                         "and diet.", started)]
    if not result["kept"]:
        reasons = Counter(r for x in result.get("rejected", []) for r in str(x.get("reason", "")).split("; ") if r)
        main = f" (the main issue: {reasons.most_common(1)[0][0]})" if reasons else ""
        other = " other" if state.get("excluded") else ""
        if cheaper_than := state.get("cheaper_than"):  # the diner asked for cheaper than the last picks: say so
            priced = [p for p in state.get("last_picks") or [] if isinstance(p.get("avg_check_usd"), (int, float))]
            cheapest = min(priced, key=lambda p: p["avg_check_usd"]) if priced else None
            hint = (f" The cheapest of my last picks, {cheapest['name']}, is about ${cheapest['avg_check_usd']} a "
                    "person." if cheapest else "")
            question = (f"Sorry, I couldn't find anything cheaper (under ${cheaper_than}){_near(state)} that fits "
                        f"everything you asked for.{hint} Want to try another area?")
            return {"candidates": [], "unchecked": [], "question": question, "suggest": "elsewhere", "events": events}
        if cuisine := (state.get("craving") or {}).get("cuisine"):  # offer to drop it rather than dead-end
            open_ = "" if (state.get("craving") or {}).get("open_now") is False else " open"
            question = (f"Sorry, none of the{other} {_cuisine_name(cuisine)} places{open_}{_near(state)} fit "
                        f"everything you asked for{main}. {BROADEN_OFFER}")
            return {"candidates": [], "unchecked": [], "question": question, "suggest": "broaden", "events": events}
        open_ = "" if (state.get("craving") or {}).get("open_now") is False else " open"
        question = (f"Sorry, none of the{other}{open_} places I found fit everything you asked for{main}. "
                    "Want to try another cuisine or area?")
        return {"candidates": [], "unchecked": [], "question": question, "suggest": "elsewhere", "events": events}
    return {"candidates": result["kept"], "unchecked": result.get("unchecked") or [], "events": events}


def _refine_for_pitch(state: dict) -> str:
    """The Recommender's `refine`: "cheaper" only when the app set the limit, so the pitch can call a budget theirs."""
    refine = state.get("refine") or "none"
    if refine == "cheaper":
        return "cheaper" if state.get("cheaper_than") else "none"
    return refine


def _without_unchecked(craving, unchecked):
    """The craving minus what the Dietary agent couldn't check, so the pitch doesn't claim those were checked."""
    craving = dict(craving)
    for key in ("diet", "allergens"):
        if craving.get(key):
            craving[key] = [x for x in craving[key] if x not in unchecked]
    return craving


def _valid_picks(result, kept):
    """The Recommender's picks that are in `kept` (it checks too), ranked 1..n, at most MAX_PICKS."""
    names = {c["place_id"]: c["name"] for c in kept}
    picks = [p for p in result.get("picks") or [] if isinstance(p, dict) and p.get("place_id") in names]
    return [{"place_id": p["place_id"], "name": names[p["place_id"]], "rank": i + 1, "score": p.get("score")}
            for i, p in enumerate(picks[:MAX_PICKS])]


def recommend(state: dict) -> dict:
    """Rank the kept places and write the pitch; if the Recommender fails, list the first kept places instead."""
    kept = _offered(state["candidates"], state.get("repeat"))
    unchecked = state.get("unchecked") or []  # constraints the Dietary agent has no rule for
    started = progress.start("recommender", "Picking the best spots...")
    picks, pitch = [], ""
    try:
        result = services.recommend({"craving": _without_unchecked(state["craving"], unchecked),
                                     "kept": kept, "declined": state.get("declined") or [],
                                     "broadened_from": state.get("broadened_from") or "",
                                     # "cheaper" tells the pitch the limit is the app's, not the diner's
                                     "refine": _refine_for_pitch(state),
                                     "userId": state["user_id"], "sessionId": state["session_id"]})
        if result.get("error"):
            log.info("recommender error: %s", result["error"])
        else:
            picks, pitch = _valid_picks(result, kept), str(result.get("pitch") or "").strip()
    except Exception:  # same failures as the other sub-agent calls, including the turn deadline
        log.exception("recommender call failed")
    if not picks or not pitch:
        picks = [{"place_id": c["place_id"], "name": c["name"], "rank": i + 1} for i, c in enumerate(kept[:MAX_PICKS])]
        by_id = {c["place_id"]: c for c in kept}
        names = [p["name"] + ("" if by_id.get(p["place_id"], {}).get("open_now", True) else " (closed now)") for p in picks]
        pitch = ("Open now: " if all(by_id.get(p["place_id"], {}).get("open_now", True) for p in picks)
                 else "Here are some places: ") + ", ".join(names) + "."
    events = state["events"] + [progress.step("recommender", f"Picked {progress.places(len(picks))}.", started)]
    if unchecked:
        pitch += (f" One thing I couldn't check for you: {unchecked[0]}." if len(unchecked) == 1 else
                  f" A few things I couldn't check for you: {', '.join(unchecked)}.")
        pitch += " It's worth confirming with the restaurant."
    return {"picks": _with_details(picks, state["candidates"]), "pitch": pitch, "events": events}


LIST_MAX = 10  # places in a list answer ("all restaurants")


def listing(state: dict) -> dict:
    """A list answer instead of recommendations: up to LIST_MAX of the kept places, in the Finder's order (closest
    first), as cards without dishes. `more` when there are more places than the list shows."""
    kept = state["candidates"]
    picks = [{"place_id": c["place_id"], "name": c["name"], "rank": i + 1, "listed": True}
             for i, c in enumerate(kept[:LIST_MAX])]
    verb = "is" if len(picks) == 1 else "are"
    if (state.get("craving") or {}).get("open_now") is False:  # open or not, as the diner asked: say how many are open
        shown_open = sum(1 for c in kept[:LIST_MAX] if c.get("open_now"))
        pitch = f"Here {verb} {progress.places(len(picks))}, {shown_open} open now."
    else:  # open places only, as for any search unless the diner says "open or not"
        pitch = f"Here {verb} {progress.places(len(picks))} open now."
    unchecked = state.get("unchecked") or []
    if unchecked:  # as recommend says it: none of these places was checked for it
        pitch += (f" I couldn't check {unchecked[0]} for any of them" if len(unchecked) == 1 else
                  f" I couldn't check {', '.join(unchecked)} for any of them") + ", so it's worth asking the restaurant."
    more = len(kept) > LIST_MAX or bool(state.get("finder_more"))
    return {"picks": _with_details(picks, kept), "pitch": pitch, "more": more}


def _with_details(picks: list, kept: list) -> list:
    by_id = {c["place_id"]: c for c in kept}
    return [{**p, **{k: by_id[p["place_id"]][k] for k in PICK_DETAILS if by_id.get(p["place_id"], {}).get(k) is not None}}
            for p in picks]


def dishes(state: dict) -> dict:
    """A dish to try at each pick, with its photo (the Menu agent). Optional: without it the picks stand as they are."""
    picks = state["picks"]
    started = progress.start("menu", "Choosing a dish to try...")
    try:
        result = subagents.call("menu", {"places": [{"place_id": p["place_id"], "name": p["name"]} for p in picks],
                                         "craving": state["craving"], "userId": state["user_id"],
                                         "sessionId": state["session_id"]}, state["session_id"])
    except subagents.DeadlineExceeded as skipped:  # expected near the end of a slow turn: no dishes this time
        log.info("menu call skipped: %s", skipped)
        result = {}
    except Exception:  # same failures as the other sub-agent calls
        log.exception("menu call failed")
        result = {}
    if result.get("error"):
        log.info("menu error: %s", result["error"])
    by_place = {d["place_id"]: d for d in result.get("dishes") or [] if isinstance(d, dict) and d.get("place_id")}
    picks = [{**p, "dish": {k: by_place[p["place_id"]].get(k) for k in DISH_FIELDS}} if p["place_id"] in by_place
             else p for p in picks]
    found = sum("dish" in p for p in picks)
    # By photo URL, and outside the picks: inlined once onto the cards (answer.final), they would otherwise be
    # repeated in the chat history, the final event and last_picks.
    thumbs = {d["image_url"]: d["thumbnail"] for d in by_place.values() if d.get("image_url") and d.get("thumbnail")}
    text = (f"A dish to try at {progress.places(found)}." if found else "Couldn't pick dishes this time.")
    return {"picks": picks, "dish_thumbs": thumbs,
            "events": state["events"] + [progress.step("menu", text, started)]}
