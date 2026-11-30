"""A few diners chat through the public /api/chat like the page does, with source "traffic" to tell them apart.
Users come from a small pool, so some return and use their memory.
"""

import hashlib
import json
import logging
import os
import random
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

import boto3

from conversations import CONVERSATIONS

logger = logging.getLogger()
logger.setLevel(logging.INFO)

CHAT_URL_PARAM = os.environ["CHAT_URL_PARAM"]
CONVERSATIONS_PER_RUN = int(os.environ.get("CONVERSATIONS_PER_RUN", "3"))
USER_POOL_SIZE = 25
TURN_TIMEOUT_S = 65  # CloudFront gives the chat endpoint 60 s
_ssm = boto3.client("ssm")


def _chat_url():
    base = _ssm.get_parameter(Name=CHAT_URL_PARAM)["Parameter"]["Value"].rstrip("/")
    if not base.startswith("https://"):
        raise ValueError(f"{CHAT_URL_PARAM} must be an https:// URL")
    return base + "/api/chat"


def _turn(url, prompt, user_id, session_id):
    body = json.dumps({"prompt": prompt, "userId": user_id, "sessionId": session_id, "source": "traffic"}).encode()
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "content-type": "application/json",
        # CloudFront Origin Access Control signs the request to the Lambda URL and needs the body hash.
        "x-amz-content-sha256": hashlib.sha256(body).hexdigest(),
        "user-agent": "vegaseats-traffic-gen/1.0",
    })
    started = time.monotonic()
    error = None
    try:
        with urllib.request.urlopen(request, timeout=TURN_TIMEOUT_S) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as err:
        status, raw = err.code, b""  # chat-api error bodies are not needed here
    except Exception as err:  # timeouts and connection errors are results too
        status, raw, error = 0, b"", type(err).__name__
    # Parsed on its own, so a 200 with a body that isn't JSON stays a 200 (and the chat goes on).
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        data, error = {}, error or "response is not JSON"
    if not isinstance(data, dict):
        data = {}
    final = next((e for e in data.get("events", []) if isinstance(e, dict) and e.get("type") == "final"), {})
    return {"status": status, "seconds": round(time.monotonic() - started, 1), "picks": len(final.get("picks") or []),
            "traceId": data.get("traceId"), "error": error or data.get("error")}


def _conversation(url, turns):
    user_id = f"traffic-diner-{random.randint(1, USER_POOL_SIZE):02d}"
    session_id = f"traffic-{uuid.uuid4()}"
    results = []
    for prompt in turns:
        result = _turn(url, prompt, user_id, session_id)
        logger.info(json.dumps({"prompt": prompt, "userId": user_id, "sessionId": session_id, **result}))
        results.append(result)
        if result["status"] != 200:
            break  # a real diner would give up on this chat too
        time.sleep(random.uniform(2, 8))  # reading the answer before typing the next message
    return results


def handler(event, _context):
    url = _chat_url()
    chosen = random.sample(CONVERSATIONS, k=min(CONVERSATIONS_PER_RUN, len(CONVERSATIONS)))
    with ThreadPoolExecutor(max_workers=len(chosen)) as pool:
        runs = list(pool.map(lambda turns: _conversation(url, turns), chosen))
    turns = [r for run in runs for r in run]
    summary = {"conversations": len(runs), "turns": len(turns), "ok": sum(r["status"] == 200 for r in turns)}
    logger.info(json.dumps({"summary": summary}))
    return summary
