"""The turn's progress events for the chat page: which agent started a step, and what it did in how long.

Only `delta` events have a top-level `text`, because generic SSE readers append every `text` they see.
"""

import contextvars
import time

# The turn's event stream: steps push their events here as they happen (see main.invoke).
stream = contextvars.ContextVar("vegaseats_event_stream", default=None)
# The stream ends by then, apologizing if the turn isn't done, before chat-api gives up at 50 s.
TURN_DEADLINE_S = 45


def emit(event: dict) -> None:
    events = stream.get()
    if events is not None:
        events.put(event)


def start(agent: str, text: str) -> float:
    """Tell the page an agent started a step (it shows it as running); returns the start time for step."""
    emit({"type": "step", "agent": agent, "label": text})
    return time.monotonic()


def step(agent: str, text: str, started: float) -> dict:
    """A progress event for the page: which agent did what, and how long it took. Sent at once, and kept in state."""
    event = {"type": "progress", "agent": agent, "label": text, "ms": round((time.monotonic() - started) * 1000)}
    emit(event)
    return event


def places(n: int) -> str:
    return f"{n} place" if n == 1 else f"{n} places"
