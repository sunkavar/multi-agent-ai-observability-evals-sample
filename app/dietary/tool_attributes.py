"""Helper to add gen_ai.tool.call.* attributes to the current ADOT tool span."""

import json

try:
    from opentelemetry import trace
except ImportError:
    trace = None


def set_tool_call_attributes(arguments: dict | None = None, result: str | None = None):
    """Set gen_ai.tool.call.arguments and gen_ai.tool.call.result on the current span.
    
    Call this inside a tool function after ADOT has created the execute_tool span.
    ADOT already sets gen_ai.tool.name, gen_ai.tool.description, etc.; this adds
    the runtime input/output that ADOT doesn't capture.
    
    Args:
        arguments: The tool's input arguments as a dict (will be JSON-serialized).
        result: The tool's return value (already a JSON string from most tools).
    """
    if trace is None:
        return
    try:
        span = trace.get_current_span()
        if arguments is not None:
            span.set_attribute("gen_ai.tool.call.arguments", json.dumps(arguments))
        if result is not None:
            span.set_attribute("gen_ai.tool.call.result", result)
    except Exception:
        pass  # telemetry must never fail the tool
