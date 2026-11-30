"""Finder agent (Strands): turns a craving into open-now candidate restaurants."""

import json

from bedrock_agentcore.runtime import BedrockAgentCoreApp
from strands import Agent

try:
    from opentelemetry import trace
except ImportError:  # running without ADOT
    trace = None

from context import detach_request_ids, set_request_ids
from model.load import load_model
from prompt_loader import get_prompt
from tools import MAX_RADIUS_M, RequestState

app = BedrockAgentCoreApp()
log = app.logger

# --- VegasEats business attributes ---
# Set on the entrypoint (request) span once the candidates are known.
def set_business_attributes(candidates):
    try:
        if trace is not None and candidates is not None:
            trace.get_current_span().set_attribute("vegaseats.candidates.count", len(candidates))
    except Exception:  # telemetry must never fail the turn
        log.exception("could not set business span attributes")
# --- end VegasEats business attributes ---


@app.entrypoint
def invoke(payload, context):
    payload = payload or {}
    token = set_request_ids(payload.get("userId"), payload.get("sessionId") or getattr(context, "session_id", None))
    try:
        system_prompt = get_prompt("finder_system")  # managed in prompts.json (Omni prompt management)
        if not system_prompt:
            log.error("prompts.json has no finder_system prompt")
            return {"candidates": [], "searched": {}, "error": "finder prompt missing", "more": False}
        craving = payload.get("craving")
        task = f"Craving: {json.dumps(craving)}" if craving else payload.get("prompt", "something good near the Strip")
        fields = craving if isinstance(craving, dict) else {}
        radius, cuisine = fields.get("radius_m"), fields.get("cuisine")
        max_radius = min(int(radius), MAX_RADIUS_M) if isinstance(radius, (int, float)) and radius > 0 else None
        exclude = payload.get("exclude_place_ids")
        state = RequestState(max_radius_m=max_radius,
                             cuisine=cuisine if isinstance(cuisine, str) else None,
                             exclude=[str(p) for p in exclude] if isinstance(exclude, list) else (),
                             open_only=fields.get("open_now") is not False)
        agent = Agent(name="Finder", model=load_model(), system_prompt=system_prompt, tools=state.tools())
        agent(task)
        near = fields.get("near")
        state.finish(cuisine if isinstance(cuisine, str) else None, near if isinstance(near, str) else None,
                     max_radius)
        result = {"candidates": state.candidates(), "searched": state.searched, "error": state.error}
        result["more"] = state.more
        set_business_attributes(result["candidates"])
        log.info("finder candidates=%d searched=%s open_only=%s", len(result["candidates"]), result["searched"],
                 state.open_only)
        return result
    finally:
        detach_request_ids(token)


if __name__ == "__main__":
    app.run()
