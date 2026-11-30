"""How a turn ends: the reply, the final event for the chat page, the picks as markdown cards for readers that only
see text, and the follow-up chips."""

import chat
import progress
import search

DEFAULT_QUESTION = "Sorry, I didn't quite catch that! What are you in the mood for, and roughly where in Vegas?"
# Follow-up chips on the chat page; each is an ordinary message, so it works typed too.
EXAMPLES = ["spicy Thai near the Bellagio under $40", "vegan dinner near the Strip", "sushi near Caesars, nut allergy"]
AREAS = ["near the Strip", "near Downtown", "near the Bellagio"]
OTHER_CUISINES = ["sushi", "mexican", "italian", "thai"]

LIST_NOTE = "This isn't the full list. Tell me a cuisine or an area and I'll narrow it down."
LIST_NOTE_NARROWED = "This isn't the full list. A budget, a diet or a closer spot narrows it down."
APOLOGY = {"events": [{"type": "final", "answer": "Sorry, something went wrong on my side. Please try again.",
                        "picks": [], "suggestions": []}]}


def say(state: dict, started: float, text: str, step: str, suggest: str | None,
         guardrail_action: str | None = None) -> dict:
    """End a turn without a search: the reply, kept in the history unless the guardrail blocked the message."""
    events = [progress.step("concierge", step, started)] if started is not None else []
    history = list(state.get("history") or [])
    if not guardrail_action:
        history = chat.trimmed(history + [{"role": "user", "content": state["prompt"]},
                                          {"role": "assistant", "content": text}])
    return {**final(state, events, text, [], follow_ups(suggest, state.get("craving"))), "history": history,
            "search_call": None, "guardrail_action": guardrail_action}


def follow_ups(kind: str | None, craving: dict | None) -> list:
    """Up to 3 follow-up messages for the page's chips. Rules only, so they cost no model call."""
    craving = craving or {}
    other = next(c for c in OTHER_CUISINES if c != craving.get("cuisine"))
    if kind == "picks":
        return ["Something cheaper", "Somewhere closer", f"What about {other} instead?"]
    if kind == "elsewhere":  # nothing open or nothing fit: change the cuisine or the area
        # `near` is free text from the model ("Bellagio", "the strip"), so skip an area whose name appears in it.
        near = str(craving.get("near") or "").lower()
        return [f"What about {other}?"] + [a for a in AREAS if a.removeprefix("near ").removeprefix("the ").lower()
                                           not in near][:2]
    if kind == "broaden":  # the cuisine is what failed: offer any cuisine first (refine 'broaden')
        return ["Any cuisine nearby", f"What about {other}?"] + follow_ups("elsewhere", craving)[1:2]
    if kind == "areas":  # unknown location
        return AREAS
    if kind == "examples":  # nothing to search on yet, or the guardrail blocked the message
        return EXAMPLES
    return []  # failures: the diner can simply ask again


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _distance(metres) -> str:
    """Same as `distance` in web/app.js: feet under a tenth of a mile, else miles; rounds half up like Math.round."""
    if metres < chat.METRES_PER_MILE / 10:
        return f"{int(metres / chat.METRES_PER_FOOT / 10 + 0.5) * 10} ft"
    return f"{metres / chat.METRES_PER_MILE:.1f} mi"


def pick_card(pick: dict, thumbs: dict | None = None) -> str:
    """One pick as markdown: the same details as the chat page's card (`card` in web/app.js), then the dish's photo
    under the dish it shows. A photo with a thumbnail in `thumbs` is shown as that inline copy, linking to the photo
    itself: the Omni console's CSP blocks an image from any other site, whatever its URL, and allows a data: one."""
    dish = pick.get("dish") if isinstance(pick.get("dish"), dict) else {}
    lines = []
    rank = "#1 Top pick" if pick.get("rank") == 1 and not pick.get("listed") else f"#{pick.get('rank')}"
    lines.append(f"**{rank} · {pick.get('name')}**\n")
    where = " · ".join(filter(None, [", ".join(str(c).capitalize() for c in pick.get("cuisine") or []),
                                     pick.get("neighborhood") or ""]))
    facts = " · ".join(filter(None, [f"★ {pick['rating']:.1f}" if _number(pick.get("rating")) else "",
                                     f"~${pick['avg_check_usd']}" if _number(pick.get("avg_check_usd")) else "",
                                     _distance(pick["distance_m"]) if _number(pick.get("distance_m")) else ""]))
    lines += [f"- {line}" for line in (where, facts) if line]
    if pick.get("open_now"):
        lines.append("- Open now")
    elif pick.get("open_now") is False:
        lines.append("- Closed now")
    if dish.get("name"):
        price = f" · ${dish['price_usd']}" if _number(dish.get("price_usd")) else ""
        why = f". {dish['why']}" if dish.get("why") else ""
        lines.append(f"- **Try:** {dish['name']}{price}{why}")
        if dish.get("image_url"):  # a blank line first, so the list above doesn't take the image into its last item
            thumb = (thumbs or {}).get(dish["image_url"])
            image = f"![{dish['name']}]({thumb or dish['image_url']})"
            lines.append(f"\n[{image}]({dish['image_url']})" if thumb else f"\n{image}")
    return "\n".join(lines)


def picks_markdown(picks: list, suggestions: list, unchecked: list, thumbs: dict | None = None) -> str:
    """The picks as markdown, for readers that only see text (an IDE test panel, the trace)."""
    cards = [pick_card(p, thumbs) for p in picks if p.get("name")]
    if not cards:
        return ""
    blocks = ["\n\n".join(cards)]
    blocks += [f"⚠ couldn't check {item}" for item in unchecked or []]
    if suggestions:
        blocks.append("_Try next:_ " + " · ".join(suggestions))
    return "\n\n" + "\n\n".join(blocks)


def final(state: dict, events: list, text: str, picks: list, suggestions: list, unchecked: list = ()) -> dict:
    """End the turn: the final event for the page, and the turn's answer with the picks as markdown in `messages`."""
    cards = picks_markdown(picks, suggestions, unchecked, state.get("dish_thumbs"))
    # Generic SSE readers only take text from `delta`; the chat page skips this part and draws its own cards.
    if cards:
        progress.emit({"type": "delta", "part": "cards", "text": cards})
    final = {"type": "final", "answer": text, "picks": picks, "suggestions": suggestions}
    if unchecked:
        final["unchecked"] = list(unchecked)  # constraints the Dietary agent couldn't check (also said in `text`)
    # `messages` is the trace's output only, so it keeps the inlined thumbnails (the Menu agent caps them well under
    # the 200 KB span limit); the history the model reads gets just the answer text (after_search, say).
    # A turn without picks (a question, nothing open) keeps the last picks, so "cheaper" after it still has a baseline.
    return {"events": events + [final], **({"last_picks": picks} if picks else {}), "dish_thumbs": {},
            "messages": [{"role": "user", "content": state.get("prompt") or ""},
                         {"role": "assistant", "content": text + cards}]}


def after_search(state: dict, turn: list, *, text: str, events: list, blocked: bool, called: bool,
                 listed: bool) -> dict:
    """End a turn that searched: the reply (else the search's own text), the history with the search in it, and the
    picks, remembered for telling a repeat. `called`: a chat model call was made, so the reply has streamed."""
    found = not state.get("question")
    text = text or (state["pitch"] if found else state["question"])
    if listed and state.get("more"):  # said by the app, so it's always there
        craving = state.get("craving") or {}
        text += "\n\n" + (LIST_NOTE_NARROWED if craving.get("cuisine") and craving.get("near") else LIST_NOTE)
    if not called and text:
        # Generic SSE readers (an IDE test panel) only take text from `delta`; the chat page uses `final` instead.
        progress.emit({"type": "delta", "part": "reply", "text": text})
    history = chat.trimmed(list(state.get("history") or []) + turn + [{"role": "assistant", "content": text}])
    picks = state["picks"] if found else []
    result = final(state, events, text, picks, follow_ups(("elsewhere" if listed else "picks") if found
                                                            else state.get("suggest"), state["craving"]),
                   (state.get("unchecked") or []) if found else [])
    if listed:
        # A list isn't picks: refinements and repeat detection keep working from the last recommendations.
        result.pop("last_picks", None)
        searches = state.get("searches")
    else:
        searches = search.remembered(state.get("searches"), state["craving"], picks) if found else state.get("searches")
    return {**result, "history": history, "guardrail_action": "INTERVENED" if blocked else None,
            "searches": searches or {}, "repeat": state.get("repeat") if found else None}
