"""Per-request user and session IDs: on the current span, in baggage (ADOT copies the keys in
OTEL_BAGGAGE_SPAN_ATTRIBUTE_KEYS onto child spans), and on every service call.

Identical in app/finder, app/concierge, app/dietary and app/menu; keep the copies in sync.
"""

import contextvars
import os
import re
from urllib.parse import urlsplit

try:
    from opentelemetry import baggage, context, trace
    from opentelemetry.sdk.trace import SpanProcessor
    from opentelemetry.trace import SpanKind
except ImportError:  # running without ADOT
    baggage = context = trace = SpanProcessor = SpanKind = None

_ids = contextvars.ContextVar("vegaseats_ids", default={"user_id": "", "session_id": ""})


def set_request_ids(user_id, session_id):
    """Record the IDs for this request. Returns a token for detach_request_ids (None without OpenTelemetry)."""
    _ids.set({"user_id": user_id or "", "session_id": session_id or ""})
    if trace is None:
        return None
    span = trace.get_current_span()
    ctx = context.get_current()
    if user_id:
        span.set_attribute("user.id", user_id)
        ctx = baggage.set_baggage("user.id", user_id, ctx)
    if session_id:
        span.set_attribute("session.id", session_id)
        ctx = baggage.set_baggage("session.id", session_id, ctx)
    return context.attach(ctx)


def detach_request_ids(token):
    if token is not None:
        context.detach(token)


def service_headers():
    ids = _ids.get()
    headers = {}
    if ids["user_id"]:
        headers["x-vegaseats-user-id"] = ids["user_id"]
    if ids["session_id"]:
        headers["x-vegaseats-session-id"] = ids["session_id"]
    return headers


_HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
# Host names are case-insensitive and httpx lowercases them in the span URL; the ALB name in SERVICES_URL is mixed-case.
_SERVICES = urlsplit(os.environ.get("SERVICES_URL", "http://localhost:18086")).netloc.lower()
# The one service path with an ID in it: /restaurants/<place_id> (and its /menu), not /restaurants/search or /health.
_PLACE_ID = re.compile(r"^/restaurants/(?!(?:search|health)(?:/|$))[^/]+")


def route(path: str) -> str:
    """A service path as its route, with IDs as placeholders: "/restaurants/{place_id}/menu"."""
    return _PLACE_ID.sub("/restaurants/{place_id}", path)


if SpanProcessor is not None:
    class _ServiceSpanNames(SpanProcessor):
        """Name service-call client spans after their route ("GET /restaurants/{place_id}/menu"), also set as
        url.template; the routes are a fixed few, so names stay low-cardinality."""

        def on_start(self, span, parent_context=None):
            if span.kind is not SpanKind.CLIENT or span.name not in _HTTP_METHODS:
                return
            parts = urlsplit(str((span.attributes or {}).get("url.full") or (span.attributes or {}).get("http.url") or ""))
            if parts.netloc.lower() == _SERVICES and parts.path:
                template = route(parts.path)
                span.update_name(f"{span.name} {template}")
                span.set_attribute("url.template", template)

    # ADOT sets the SDK's tracer provider before the app imports this; without it there is nothing to add to.
    if hasattr(trace.get_tracer_provider(), "add_span_processor"):
        trace.get_tracer_provider().add_span_processor(_ServiceSpanNames())
