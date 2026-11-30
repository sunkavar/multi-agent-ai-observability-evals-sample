"""Call a sub-agent runtime: InvokeAgentRuntime in AWS, plain HTTP to a local agent (scripts/local/agent.sh)."""

import contextvars
import hashlib
import json
import math
import os
import time
from functools import lru_cache

import boto3
import httpx
from botocore.config import Config

try:
    from opentelemetry import trace
    from opentelemetry.trace import SpanKind
    _tracer = trace.get_tracer("vegaseats.subagents")
except ImportError:  # running without ADOT
    _tracer = None

ENV_NAME = os.environ.get("VEGASEATS_ENV", "dev")
# Sub-agent calls share one per-turn budget that leaves time for the answer before chat-api gives up at 50 s.
TURN_BUDGET_S = 40
MAX_CALL_S = 25
# A smaller cap for the optional Menu call, so it can't use up the turn once the picks are in hand.
MAX_CALL_S_BY_AGENT = {"menu": 12}
MIN_CALL_S = 3
# The NAT gateway drops connections idle for 350 s and calls are never retried, so idle clients are replaced.
CLIENT_MAX_IDLE_S = 300
_clients = {}  # read timeout (s) -> (client, monotonic time of its last call)
_deadline = contextvars.ContextVar("vegaseats_turn_deadline", default=None)
# Every sub-agent answers JSON.
DEFAULT_ACCEPT = "application/json, text/event-stream"
ACCEPT = {"recommender": "application/json"}


class DeadlineExceeded(Exception):
    """Not enough of the turn budget is left to call another sub-agent."""


def start_turn():
    """Start the per-turn budget. Call once at the start of each Concierge turn."""
    _deadline.set(time.monotonic() + TURN_BUDGET_S)


def remaining():
    """Seconds left in the turn budget (TURN_BUDGET_S if no turn started, e.g. a direct call in a test)."""
    deadline = _deadline.get()
    return TURN_BUDGET_S if deadline is None else deadline - time.monotonic()


def call_timeout(name):
    """Seconds this call may take: min(its cap, time left in the turn). Raises DeadlineExceeded when too little is left."""
    cap = MAX_CALL_S_BY_AGENT.get(name, MAX_CALL_S)
    deadline = _deadline.get()
    remaining = cap if deadline is None else deadline - time.monotonic()
    if remaining < MIN_CALL_S:
        raise DeadlineExceeded(f"{remaining:.1f} s left in the turn, skipping {name}")
    return min(cap, remaining)


@lru_cache
def _arn(name):
    # Short timeouts and one attempt: this first-call lookup must not eat the turn budget.
    ssm = boto3.client("ssm", config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1}))
    return ssm.get_parameter(Name=f"/vegaseats/{ENV_NAME}/agents/{name}-arn")["Parameter"]["Value"]


def _agentcore(read_timeout_s):
    """One client per whole-second read timeout (botocore sets timeouts per client), replaced after CLIENT_MAX_IDLE_S."""
    now = time.monotonic()
    client, last_used = _clients.get(read_timeout_s, (None, now))
    if client is None or now - last_used > CLIENT_MAX_IDLE_S:
        config = Config(read_timeout=read_timeout_s, connect_timeout=min(5, read_timeout_s),
                        retries={"total_max_attempts": 1})
        client = boto3.client("bedrock-agentcore", config=config)
    _clients[read_timeout_s] = (client, now)
    return client


def _runtime_session_id(session_id):
    """The diner's session ID, so AgentCore's spans carry the same session.id as ours. Sessions are per runtime,
    so each sub-agent still gets its own microVM. InvokeAgentRuntime needs 33 to 256 characters."""
    if 33 <= len(session_id) <= 256:
        return session_id
    return hashlib.sha256(session_id.encode()).hexdigest()  # deterministic, 64 characters


def _json_or_text(text):
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _parse(body, content_type):
    """Accept a JSON body, or (by content type) an SSE stream whose `data:` lines are JSON-encoded or plain chunks."""
    text = body.strip()
    if "text/event-stream" in (content_type or ""):
        chunks = [_json_or_text(line[5:].strip()) for line in text.splitlines() if line.startswith("data:")]
        text = "".join(c if isinstance(c, str) else json.dumps(c) for c in chunks)
    result = _json_or_text(text)
    return result if isinstance(result, dict) else {"text": text}  # streaming agents that answer in plain text


def _invoke(name, payload, session_id, timeout_s):
    accept = ACCEPT.get(name, DEFAULT_ACCEPT)
    local_url = os.environ.get(f"{name.upper()}_URL")  # e.g. FINDER_URL=http://localhost:18082/invocations
    if local_url:
        response = httpx.post(local_url, json=payload, headers={"accept": accept}, timeout=timeout_s)
        response.raise_for_status()
        return _parse(response.text, response.headers.get("content-type"))
    response = _agentcore(max(1, math.floor(timeout_s))).invoke_agent_runtime(
        agentRuntimeArn=_arn(name),
        runtimeSessionId=_runtime_session_id(session_id),
        contentType="application/json",
        accept=accept,
        payload=json.dumps(payload),
    )
    return _parse(response["response"].read().decode(), response.get("contentType"))


def call(name, payload, session_id):
    """Invoke sub-agent `name` and return its JSON response; DeadlineExceeded when the turn budget is nearly spent.

    The `invoke <name>` span is INTERNAL: the SDK's CLIENT span under it already draws the service-map edge."""
    timeout_s = call_timeout(name)
    if _tracer is None:
        return _invoke(name, payload, session_id, timeout_s)
    with _tracer.start_as_current_span(f"invoke {name}", kind=SpanKind.INTERNAL):
        return _invoke(name, payload, session_id, timeout_s)
