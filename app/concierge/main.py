"""Concierge agent (LangGraph): chats with the diner, and searches through the sub-agents when they want places.
One turn of the chat is one run of this graph:

    converse --(a search call)--> search --> respond --> END
        +------(a reply)-------------------------------> END

    converse  The chat model reads the message: it answers, or calls its search tool.  chat_model.py, search.prepare
    search    Finder -> Dietary -> Recommender -> Menu: places that fit, with a dish.  search.run
    respond   The chat model replies to what the search found.                       chat_model.py, answer.py
"""

import contextvars
import copy
import os
import queue
import threading
import time

from bedrock_agentcore.runtime import BedrockAgentCoreApp
from langgraph.graph import END, StateGraph

try:
    from opentelemetry import trace
except ImportError:  # running without ADOT
    trace = None

import answer
import chat
import chat_model
import progress
import search
import subagents
from context import detach_request_ids, set_request_ids
from model.load import GUARDRAIL_BLOCKED, guardrail_intervened
from state import State, checkpointer

app = BedrockAgentCoreApp()
log = app.logger


# --- The graph ------------------------------------------------------------------------------------------------

def build_graph():
    graph = StateGraph(State)
    graph.add_node("converse", converse)  # read the message: answer it, or call the search tool
    graph.add_node("search", run_search)  # Finder -> Dietary -> Recommender -> Menu
    graph.add_node("respond", respond)  # reply to what the search found
    graph.set_entry_point("converse")
    graph.add_conditional_edges("converse", searching, ["search", END])
    graph.add_edge("search", "respond")
    graph.add_edge("respond", END)
    return graph.compile(checkpointer=checkpointer(), name="Concierge")  # the agent span: "invoke_agent Concierge"


def searching(state: State) -> str:
    """After converse: run the search the chat model called, or end the turn with its reply."""
    return "search" if state.get("search_call") else END


# --- The nodes ------------------------------------------------------------------------------------------------

def converse(state: State) -> State:
    """The chat model reads the message with the conversation so far: it answers, or asks for a search."""
    state = {**state, "prompt": (state.get("prompt") or "").strip()}
    if not state["prompt"]:
        return answer.say(state, None, answer.DEFAULT_QUESTION, "", "examples")
    started = progress.start("concierge", "Reading your message...")
    try:
        response = chat_model.read_message(state)
    except Exception:
        log.exception("chat model call failed")
        return answer.say(state, started, answer.DEFAULT_QUESTION, "Couldn't read that message.", "examples")
    if guardrail_intervened(response):
        log.info("guardrail intervened on the chat")
        # The streamed response may still hold the flagged text; the blocked message replaces it.
        return answer.say(state, started, GUARDRAIL_BLOCKED, "Kept to food: the message wasn't about eating.",
                          "examples", "INTERVENED")
    call = chat.tool_call(response)
    if call is None and chat.tried_search(response):  # arguments the search can't use even after coercion
        log.warning("unusable search call: %s", str(getattr(response, "tool_calls", ""))[:300])
        return answer.say(state, started, answer.DEFAULT_QUESTION, "Couldn't read that message.", "examples")
    if call is None:  # a reply; example chips only before the first search
        text = chat.plain(str(getattr(response, "text", "") or "")) or answer.DEFAULT_QUESTION
        return answer.say(state, started, text, "Replied.", None if state.get("craving") else "examples")
    return search.prepare(state, call, started)


def run_search(state: State) -> State:
    """The chat model's search call: Finder, Dietary, Recommender and Menu (search.py)."""
    return search.run(state)


def respond(state: State) -> State:
    """The chat model replies to what the search found. A list, or a reply that fails or runs out of time, gets the
    search's own text."""
    turn = chat.search_turn(state)  # the diner's message, the search call and its result, for the history
    listed = not state.get("question") and bool(state.get("list_mode"))
    if listed:  # the page already shows every place: the app's own sentence
        log.info("list answer: the app's own reply")
        text, events, blocked, called = "", state["events"], False, False
    else:
        text, events, blocked, called = chat_model.write_reply(state, turn)
    # `called`: a chat model call was made, so the reply has streamed to the page already.
    return answer.after_search(state, turn, text=text, events=events, blocked=blocked, called=called, listed=listed)


concierge = build_graph()


# --- VegasEats business attributes ---
# Set on the entrypoint (request) span once the turn is done. None and empty values are skipped.
def set_business_attributes(craving, guardrail_action=None, repeat=None, search_call_id=None, picks_count=None):
    try:
        if trace is None:
            return
        # A blocked turn keeps the earlier craving in state; tag only the guardrail action, not that stale craving.
        craving = {} if guardrail_action else (craving or {})
        span = trace.get_current_span()
        values = {
            "vegaseats.craving.cuisine": craving.get("cuisine"),
            "vegaseats.craving.max_price_usd": craving.get("max_price_usd"),
            "vegaseats.craving.diet": ",".join(craving.get("diet") or []) or None,
            "vegaseats.guardrail.action": guardrail_action,  # "INTERVENED" when the Bedrock Guardrail blocked the turn
            # On a turn that searched: the tool call ID and how many picks were returned.
            "vegaseats.search.call_id": search_call_id,
            "vegaseats.search.picks": picks_count,
            # On a turn that searched: whether it repeated an earlier search of the session and got other picks (an
            # inconsistent answer), and how many earlier searches of the session had the same criteria.
            "vegaseats.search.inconsistent": None if repeat is None else bool(repeat),
            "vegaseats.search.repeat_count": repeat["count"] if repeat else None,
        }
        for key, value in values.items():
            if value is not None:
                span.set_attribute(key, value)
    except Exception:  # telemetry must never fail the turn
        log.exception("could not set business span attributes")
# --- end VegasEats business attributes ---


# --- The AgentCore entrypoint: one turn, streamed as server-sent events ---------------------------------------

_DONE = object()


def _turn(payload, context, events):
    """Run one turn and push its events: step starts and progress as they happen (see progress.py), then the final."""
    progress.stream.set(events)
    session_id = payload.get("sessionId") or getattr(context, "session_id", None) or "local-session"
    # Requests without a userId (e.g. an IDE test panel) get VEGASEATS_USER_ID or "anonymous".
    user_id = payload.get("userId") or os.environ.get("VEGASEATS_USER_ID") or "anonymous"
    token = set_request_ids(user_id, session_id)
    subagents.start_turn()
    try:
        # durability="exit" writes one Memory checkpoint per turn instead of one per step.
        result = concierge.invoke(
            {"prompt": payload.get("prompt", ""), "user_id": user_id, "session_id": session_id,
             "messages": [{"role": "user", "content": payload.get("prompt", "")}]},
            config={"configurable": {"thread_id": session_id, "actor_id": user_id}}, durability="exit")
        # The craving is tagged on a turn that searched with it, not on a reply that only talked about it.
        searched = bool(result.get("search_call"))
        search_call = result.get("search_call") or {}
        picks = result.get("picks") or []
        set_business_attributes(result.get("craving") if searched else None, result.get("guardrail_action"),
                                (result.get("repeat") or False) if searched else None,
                                search_call.get("id") if searched else None,
                                len(picks) if searched else None)
        events.put(result["events"][-1])  # the final event (progress events were sent as they happened)
    except Exception:  # never let the runtime fail the stream
        log.exception("concierge turn failed")
        events.put(copy.deepcopy(answer.APOLOGY["events"][-1]))
    finally:
        detach_request_ids(token)
        events.put(_DONE)


@app.entrypoint
def invoke(payload, context):
    """Stream the turn's events as server-sent events. The turn runs in its own thread with a copy of the request's
    context, because the runtime may pull each event on a different thread."""
    events = queue.Queue()
    ctx = contextvars.copy_context()
    threading.Thread(target=ctx.run, args=(_turn, payload or {}, context, events), daemon=True).start()

    deadline = time.monotonic() + progress.TURN_DEADLINE_S

    def stream():
        while True:
            try:
                event = events.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                log.error("concierge turn not done after %d s", progress.TURN_DEADLINE_S)
                yield copy.deepcopy(answer.APOLOGY["events"][-1])
                return
            if event is _DONE:
                return
            yield event

    return stream()


if __name__ == "__main__":
    app.run()
