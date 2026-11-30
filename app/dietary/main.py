"""Dietary agent (CrewAI): keeps the candidates that fit the diner's budget, diet and allergens."""

import json

from bedrock_agentcore.runtime import BedrockAgentCoreApp
from crewai import Agent, Crew, Task

try:
    from opentelemetry import trace
except ImportError:  # running without ADOT
    trace = None

from context import detach_request_ids, set_request_ids
from model.load import load_model
from prompt_loader import get_message, get_prompt
from tools import RequestState

app = BedrockAgentCoreApp()
log = app.logger

# CrewAI builds the system prompt from role, goal and backstory. The backstory (system message) and the task (user
# message) are managed in prompts.json (Omni prompt management), as the dietary_agent prompt.


def run_crew(state):
    backstory, task_text = get_prompt("dietary_agent"), get_message("dietary_agent", "user")
    if not (backstory and task_text):
        raise RuntimeError("prompts.json has no dietary_agent prompt with a system and a user message")
    checker = Agent(
        role="Dietary",  # the agent span: "invoke_agent Dietary"
        goal="Check restaurant candidates against the diner's budget, diet and allergens.",
        backstory=backstory,
        tools=state.tools(), llm=load_model(), allow_delegation=False, max_iter=3, verbose=False)
    description = task_text.replace("{{constraints}}", json.dumps(state.rules))
    task = Task(description=description, expected_output="One line of plain text.", agent=checker)
    return Crew(name="Dietary", agents=[checker], tasks=[task], verbose=False).kickoff()


# --- VegasEats business attributes ---
# Set on the entrypoint (request) span once the verdicts are known.
def set_business_attributes(result):
    try:
        if trace is None:
            return
        span = trace.get_current_span()
        span.set_attribute("vegaseats.kept.count", len(result["kept"]))
        span.set_attribute("vegaseats.rejected.count", len(result["rejected"]))
    except Exception:  # telemetry must never fail the turn
        log.exception("could not set business span attributes")
# --- end VegasEats business attributes ---


@app.entrypoint
def invoke(payload, context):
    payload = payload or {}
    token = set_request_ids(payload.get("userId"), payload.get("sessionId") or getattr(context, "session_id", None))
    try:
        candidates = payload.get("candidates") or []
        if not candidates:
            result = {"kept": [], "rejected": [], "unchecked": [], "error": None}
            set_business_attributes(result)
            return result
        state = RequestState(payload.get("craving") or {}, candidates)
        try:
            summary = run_crew(state)
        except Exception:  # e.g. a Bedrock throttle on the model call
            log.exception("crew run failed")
            summary = None
        if not state.ran:
            state.evaluate()  # deterministic fallback: the answer must not depend on the model calling the tool
        result = state.result()
        set_business_attributes(result)
        log.info("dietary kept=%d rejected=%d error=%s rules=%s summary=%s", len(result["kept"]),
                 len(result["rejected"]), result["error"], state.rules, str(summary)[:200])
        return result
    finally:
        detach_request_ids(token)


if __name__ == "__main__":
    app.run()
