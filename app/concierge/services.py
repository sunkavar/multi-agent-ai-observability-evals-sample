"""recommendation-svc, which invokes the Recommender agent and saves its picks."""

import os

import httpx
import subagents
from context import service_headers

SERVICES_URL = os.environ.get("SERVICES_URL", "http://localhost:18086").rstrip("/")
# The ALB closes connections idle for 60 s and calls are never retried, so pooled ones expire sooner.
_client = httpx.Client(limits=httpx.Limits(keepalive_expiry=30))


def recommend(payload):
    """POST /recommendations: {picks, pitch, error}. A 502 returns its body for the caller's fallback; other HTTP
    errors raise."""
    timeout_s = subagents.call_timeout("recommendation-svc")
    response = _client.post(f"{SERVICES_URL}/recommendations", json=payload, headers=service_headers(),
                            timeout=timeout_s)
    if response.status_code == 502:
        try:
            body = response.json()
        except ValueError:  # e.g. the ALB's own HTML 502 when no recommendation-svc task is healthy
            body = None
        return body if isinstance(body, dict) else {"error": "recommendation-svc unavailable"}
    response.raise_for_status()
    return response.json()
