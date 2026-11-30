"""The Concierge's chat model calls: reading the diner's message, and the reply after a search. Each streams its
text to the page as it's written (`delta` events), and must end in time for the turn's final event."""

import contextvars
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout  # the builtin only from 3.11

import chat
import progress
import subagents
from model.load import guarded_message, guardrail_intervened, load_model

log = logging.getLogger("bedrock_agentcore.app")  # the AgentCore app's logger, as in main.py

# Chat model calls must finish in time for the final event and the Memory checkpoint (TURN_DEADLINE_S).
CALL_MARGIN_S = 2
FIRST_CALL_MAX_S = 15  # the call that reads the message (two attempts, so a throttle is retried)
REPLY_MAX_S = 12  # the reply after a search (one attempt: the search's own text is the fallback)
# Below this much time for it, the reply after a search is the search's own text instead of another model call.
REPLY_MIN_S = 4
# Characters of a reply held back until the message shows whether it is a search, so a search's preamble (the model
# narrating its choice beside the call) never reaches the page. Longer replies stream from here on as they arrive.
PREAMBLE_HOLD = 400


def time_left() -> float:
    """Seconds left for a model call before the stream's deadline, less CALL_MARGIN_S."""
    return subagents.remaining() + (progress.TURN_DEADLINE_S - subagents.TURN_BUDGET_S) - CALL_MARGIN_S


def ask(messages: list, max_s: float, attempts: int, part: str):
    """One chat model call with the search tool, streamed as `delta` events of `part` ("first" or "reply").
    Raises TimeoutError after max_s (or the time left); the call then finishes on its own and is dropped."""
    limit = min(max_s, time_left())
    if limit < 1:
        raise TimeoutError("no time left for a model call")
    model = load_model(read_timeout=limit, attempts=attempts).bind_tools([chat.TOOL])
    abandoned = threading.Event()

    def send(text):
        if text and not abandoned.is_set():
            progress.emit({"type": "delta", "part": part, "text": text})

    def stream():
        response, held, preamble, searching = None, "", "", False
        for chunk in model.stream(messages):
            response = chunk if response is None else response + chunk
            if not searching and chat.tried_search(response):
                # Text in the same message as the search call: dropped, never sent (it reads as thinking out loud).
                searching, preamble, held = True, "", ""
            if searching:
                continue
            # Clean the text as chat.plain does, holding back a trailing character that may start a dash (LIVE_HELD).
            text = held + (chunk.text or "")
            held = text[len(text.rstrip(chat.LIVE_HELD)):]
            ready = chat.live_plain(text[:len(text) - len(held)])
            # Hold the opening until the message shows whether it is a search; stream the rest as it arrives.
            if preamble is not None and len(preamble) + len(ready) < PREAMBLE_HOLD:
                preamble += ready
                continue
            send((preamble or "") + ready)
            preamble = None
        if not searching:
            send((preamble or "") + chat.live_plain(held))
        return response

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        # A copy of this context keeps the model span in the turn's trace.
        return pool.submit(contextvars.copy_context().run, stream).result(timeout=limit)
    except FutureTimeout:
        abandoned.set()
        raise
    finally:
        pool.shutdown(wait=False)


def diner_message(prompt: str, remind: bool = True):
    """The diner's newest message, after chat.REMINDER unless remind=False (the reply after a search). Only the
    diner's text goes in guard_content, so the guardrail checks nothing of ours."""
    return guarded_message(chat.REMINDER if remind else "", prompt)


def _messages(state: dict, remind: bool) -> list:
    """The instructions with the diner's craving so far, the conversation, and the diner's newest message."""
    history = chat.trimmed(state.get("history") or [])
    return [chat.system_message(state.get("diner_craving")), *chat.to_messages(history),
            diner_message(state["prompt"], remind=remind)]


def read_message(state: dict):
    """The chat model reads the diner's message: its response answers it, or calls the search tool."""
    return ask(_messages(state, remind=True), FIRST_CALL_MAX_S, attempts=2, part="first")


def write_reply(state: dict, turn: list) -> tuple[str, list, bool, bool]:
    """The chat model's reply to the search's result: (text, events, blocked, called). The text is empty when there
    is no time left for the call (then `called` is False), or the call fails, is blocked or asks to search again."""
    events = state["events"]
    if time_left() < REPLY_MIN_S:
        log.info("no time left for the chat reply; using the search's own text")
        return "", events, False, False
    started = progress.start("concierge", "Writing the reply...")
    text, blocked = "", False
    try:
        response = ask(_messages(state, remind=False) + chat.to_messages(turn[1:]), REPLY_MAX_S, attempts=1,
                       part="reply")
        blocked = guardrail_intervened(response)
        if blocked:
            log.info("guardrail intervened on the chat reply")
        elif chat.tried_search(response):  # a second search instead of a reply: the search's own text stands
            log.warning("the chat reply asked to search again; replying with the search's own text")
        else:
            text = chat.plain(str(getattr(response, "text", "") or ""))
    except Exception:
        log.exception("chat model reply failed")
    return text, events + [progress.step("concierge", "Replied." if text else "Kept the search's answer.", started)], \
        blocked, True
