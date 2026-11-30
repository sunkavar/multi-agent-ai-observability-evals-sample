"""The Concierge graph's state, and where it's kept between turns (AgentCore Memory, else in memory)."""

import os
from typing import TypedDict

from langgraph.checkpoint.memory import InMemorySaver

MEMORY_ID = os.environ.get("MEMORY_CONCIERGEMEMORY_ID")


def checkpointer():
    if MEMORY_ID:
        from langgraph_checkpoint_aws import AgentCoreMemorySaver
        return AgentCoreMemorySaver(MEMORY_ID, region_name=os.environ.get("AWS_REGION", "us-east-1"))
    return InMemorySaver()  # local runs without AgentCore Memory


class State(TypedDict, total=False):
    prompt: str
    user_id: str
    session_id: str
    # What the chat model sees (chat.py): messages and search calls, at most chat.HISTORY_MAX.
    history: list
    craving: dict  # the last search's craving, as searched (with the budget or radius "cheaper" and "closer" set)
    diner_craving: dict  # the same craving as the diner gave it: what the chat model merges a follow-up with
    search_call: dict | None  # this turn only: the chat model's search call ({id, args}), or None
    searches: dict  # the chat's recent searches, by fingerprint (search.remembered), for telling a repeat
    repeat: dict | None  # this turn only: the earlier search this one repeats (search.repeat_of), or None
    question: str | None
    candidates: list
    unchecked: list
    picks: list  # this turn only: the picks with their details and dishes, handed from search to answer
    # This turn only: {a dish photo's URL: its thumbnail as a data: URI}, inlined onto the cards (see answer.pick_card).
    dish_thumbs: dict
    pitch: str  # this turn only: the answer's text, handed from search to answer
    events: list
    suggest: str | None  # which follow-up chips the final event offers (see answer.follow_ups)
    guardrail_action: str | None
    last_picks: list  # the previous answer's picks with their details, for "cheaper" and "closer" (see search._refine)
    # Places the diner turned down; outside the craving so the parse can't drop them when it merges a follow-up.
    excluded: list  # [{"place_id", "name"}]
    declined: list  # this turn only: names the diner just turned down, so the pitch can acknowledge it
    broadened_from: str | None  # this turn only: the cuisine dropped on "recommend some" ('broaden'), for the pitch
    refine: str  # this turn only: cheaper / closer / different / broaden / none, as parsed
    list_mode: bool  # this turn only: the diner asked for a list of places, not a recommendation
    more: bool  # this turn only, in list mode: there are more places than the list shows
    finder_more: bool  # this turn only: the Finder found more places than it handed on
    # This turn only: the cheapest last pick's check when "cheaper" set max_price_usd under it, else None.
    cheaper_than: int | None
    # For the trace only: ADOT's invoke_agent span shows the first message as input and the last as output.
    messages: list
