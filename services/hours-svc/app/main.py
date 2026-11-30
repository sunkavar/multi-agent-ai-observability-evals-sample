"""hours-svc: is a restaurant open now, and when does it close?"""

import logging
from datetime import datetime

from fastapi import FastAPI
from pydantic import BaseModel, Field

from . import hours, store
from .context import add_request_context

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("hours-svc")

app = FastAPI(title="hours-svc")
app.middleware("http")(add_request_context)


class BatchRequest(BaseModel):
    place_ids: list[str] = Field(..., max_length=100)
    at: datetime | None = None


@app.get("/hours/health")
def health():
    return {"status": "ok"}


@app.post("/hours/batch")
def batch(request: BatchRequest):
    when = hours.local_time(request.at)
    known = store.hours_for(request.place_ids)
    results = {}
    for place_id in request.place_ids:
        if place_id not in known:
            results[place_id] = {"found": False, "open_now": False, "closes_at": None, "open_24h": False}
            continue
        open_now, closes_at = hours.open_status(known[place_id], when)
        results[place_id] = {
            "found": True, "open_now": open_now, "closes_at": closes_at, "open_24h": hours.is_24h(known[place_id]),
        }
    log.info("batch ids=%d open=%d at=%s", len(request.place_ids), sum(r["open_now"] for r in results.values()),
             when.isoformat(timespec="minutes"))
    return {"at": when.isoformat(timespec="minutes"), "results": results}
