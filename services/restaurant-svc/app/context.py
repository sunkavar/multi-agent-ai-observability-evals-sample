"""Request context: tag the current span with the caller's user and session IDs."""

try:
    from opentelemetry import trace
except ImportError:  # running without ADOT (e.g. plain local run)
    trace = None

HEADERS = {"x-vegaseats-user-id": "user.id", "x-vegaseats-session-id": "session.id"}


async def add_request_context(request, call_next):
    if trace is not None:
        span = trace.get_current_span()
        for header, attribute in HEADERS.items():
            value = request.headers.get(header)
            if value:
                span.set_attribute(attribute, value)
    return await call_next(request)
