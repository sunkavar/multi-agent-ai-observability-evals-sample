"""In-memory stand-in for the four VegasEats services, so the agents run locally without Docker.

Serves restaurant-svc, hours-svc, pricing-svc and recommendation-svc on one port (the services port, where the agents'
SERVICES_URL points: 5 above the Concierge's VEGASEATS_PORT, so 18086 by default; see scripts/local/ports.sh), from data/restaurants.json, data/menus.json (GET /restaurants/{place_id}/menu) and
data/landmarks.json. Search and "open now" use the services'
own code (services/restaurant-svc/app/geo.py, services/hours-svc/app/hours.py), so the answers match. There is no
DynamoDB, Postgres or Java here and no spans of its own: traces show the agents and their calls to these endpoints,
not the services' spans. For those, deploy to your account (scripts/deploy.sh). It also serves the dish photos at
/images/... from scripts/local/dish-images/ (data/dish-images.zip, unzipped by run.sh), only .jpg files inside it.

Usage: python3 scripts/local/services.py [--port <services port>]   (scripts/run-local.sh starts it when no
services answer). Environment: RECOMMENDER_URL, the local Recommender that /recommendations invokes (default its local
port, 3 above VEGASEATS_PORT: 18084). Picks are kept in memory until it stops.
"""

import argparse
import importlib.util
import json
import logging
import os
import re
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]  # scripts/local/services.py -> the repository
log = logging.getLogger("local-services")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


os.environ.setdefault("LANDMARKS_PATH", str(ROOT / "data" / "landmarks.json"))
geo = _load("vegaseats_geo", ROOT / "services" / "restaurant-svc" / "app" / "geo.py")
hours = _load("vegaseats_hours", ROOT / "services" / "hours-svc" / "app" / "hours.py")

RESTAURANTS = {r["place_id"]: r for r in json.loads((ROOT / "data" / "restaurants.json").read_text())}
MENUS = json.loads((ROOT / "data" / "menus.json").read_text())
# The dish photos, laid out as CloudFront serves them under <chat-url>images/ in AWS (data/dish-images.zip's layout).
PHOTOS = (Path(__file__).resolve().parent / "dish-images").resolve()
SUMMARY_FIELDS = ["place_id", "name", "cuisine", "neighborhood", "price_level", "avg_check_usd",
                  "spice_level", "rating", "diet_tags", "allergens_handled"]

_picks_lock = threading.Lock()
_picks = []  # newest last: {"userId", "sessionId", "picks", "created_at"}


class BadRequest(Exception):
    def __init__(self, status, body):
        super().__init__(body)
        self.status, self.body = status, body


def _int_param(query, name, default, low, high):
    """An integer query parameter within [low, high], else FastAPI's 422 (restaurant-svc's radius_m and limit)."""
    raw = query.get(name, [None])[0]
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise _unparsable("query", name, raw, "integer, unable to parse string as an integer", "int_parsing") from None
    for ok, kind, msg, bound in ((value >= low, "greater_than_equal", "greater than or equal to", {"ge": low}),
                                 (value <= high, "less_than_equal", "less than or equal to", {"le": high})):
        if not ok:
            limit = next(iter(bound.values()))
            detail = {"type": kind, "loc": ["query", name], "msg": f"Input should be {msg} {limit}", "input": raw,
                      "ctx": bound}
            raise BadRequest(422, {"detail": [detail]})
    return value


PICKS_LIMIT = re.compile(r"^(?:[1-9]|[1-4][0-9]|50)$")  # recommendation-svc's listSchema pattern for limit


def _unparsable(where, name, value, kind, error_type=None):
    """FastAPI's 422 for a value it can't parse (restaurant-svc's lat/lng and integers, hours-svc's at)."""
    detail = {**({"type": error_type} if error_type else {}), "loc": [where, name],
              "msg": f"Input should be a valid {kind}", "input": value}
    return BadRequest(422, {"detail": [detail]})


def _invalid(name, msg):
    """FastAPI's 422 for a body field that fails validation (hours-svc's place_ids)."""
    return BadRequest(422, {"detail": [{"loc": ["body", name], "msg": msg}]})


def _is_float(value):
    try:
        float(value)
        return True
    except ValueError:
        return False


def search(query):
    """GET /restaurants/search, as restaurant-svc answers it."""
    cuisine, near = query.get("cuisine", [None])[0], query.get("near", [None])[0]
    lat, lng = query.get("lat", [None])[0], query.get("lng", [None])[0]
    radius_m = _int_param(query, "radius_m", 2000, 100, 50000)
    limit = _int_param(query, "limit", 20, 1, 100)
    for name, value in (("lat", lat), ("lng", lng)):  # FastAPI parses both before the handler runs
        if value is not None and not _is_float(value):
            raise _unparsable("query", name, value, "number, unable to parse string as a number", "float_parsing")
    origin = None
    if near:
        origin = geo.resolve_landmark(near)
        if origin is None:
            raise BadRequest(400, {"detail": f"unknown location: {near}"})
    elif (lat is None) != (lng is None):
        raise BadRequest(400, {"detail": "both lat and lng are required"})
    elif lat is not None:
        origin = {"name": None, "lat": float(lat), "lng": float(lng)}
    results = []
    for r in RESTAURANTS.values():
        if cuisine and cuisine.lower() not in r["cuisine"]:
            continue
        distance = None
        if origin:
            distance = round(geo.distance_m(origin["lat"], origin["lng"], r["lat"], r["lng"]))
            if distance > radius_m:
                continue
        results.append({**{k: r[k] for k in SUMMARY_FIELDS}, "distance_m": distance})
    results.sort(key=lambda x: (x["distance_m"] is None, x["distance_m"] or 0, -x["rating"]))
    return {"near": origin, "results": results[:limit]}


def hours_batch(body):
    """POST /hours/batch, as hours-svc answers it: open now, at the real Las Vegas time (or the request's `at`)."""
    place_ids = body.get("place_ids")
    if place_ids is None:
        raise _invalid("place_ids", "Field required")
    if not isinstance(place_ids, list):
        raise _invalid("place_ids", "Input should be a valid list")
    if len(place_ids) > 100:
        raise _invalid("place_ids", f"List should have at most 100 items after validation, not {len(place_ids)}")
    bad = next((i for i, v in enumerate(place_ids) if not isinstance(v, str)), None)
    if bad is not None:
        detail = {"loc": ["body", "place_ids", bad], "msg": "Input should be a valid string"}
        raise BadRequest(422, {"detail": [detail]})
    at = body.get("at")
    try:
        if isinstance(at, (int, float)) and not isinstance(at, bool):
            # Pydantic takes a number as a Unix time: seconds, or milliseconds above 2e10.
            at = datetime.fromtimestamp(at / 1000 if abs(at) > 2e10 else at, tz=timezone.utc)
        elif at is not None:
            at = datetime.fromisoformat(at)  # "" is a 422 in hours-svc, not "now"
    except (TypeError, ValueError, OverflowError, OSError):
        raise _unparsable("body", "at", at, "datetime") from None
    when = hours.local_time(at)
    results = {}
    for place_id in place_ids:
        r = RESTAURANTS.get(place_id)
        if r is None:
            results[place_id] = {"found": False, "open_now": False, "closes_at": None, "open_24h": False}
            continue
        open_now, closes_at = hours.open_status(r["hours"], when)
        results[place_id] = {"found": True, "open_now": open_now, "closes_at": closes_at,
                             "open_24h": hours.is_24h(r["hours"])}
    return {"at": when.isoformat(timespec="minutes"), "results": results}


def prices_batch(body):
    """POST /prices/batch, as pricing-svc answers it."""
    place_ids = body.get("place_ids")
    if place_ids is None:
        raise BadRequest(400, "place_ids is required")
    if not isinstance(place_ids, list):  # pricing-svc answers 500 here; 400 is what it means
        raise BadRequest(400, "place_ids must be a list")
    if len(place_ids) > 100:
        raise BadRequest(400, "place_ids has at most 100 entries")
    if any(not isinstance(i, str) or not i.strip() for i in place_ids):
        raise BadRequest(400, "place_ids entries must be non-blank strings")
    now = datetime.now(timezone.utc)
    results = {}
    for place_id in place_ids:
        r = RESTAURANTS.get(place_id)
        if r is None:
            results[place_id] = {"found": False, "price_level": None, "avg_check_usd": None, "as_of": now.isoformat()}
        else:
            results[place_id] = {"found": True, "price_level": r["price_level"], "avg_check_usd": r["avg_check_usd"],
                                 "as_of": now.isoformat()}
    return {"results": results}


PICK_FIELDS = {  # recommendation-svc's pickSchema: (type, min, max); a length for strings, a value for integers
    "place_id": ("string", 1, 200), "name": ("string", 1, 200), "rank": ("integer", 1, 1000),
    "score": ("number", None, None), "pitch": ("string", None, 4000),
}


def _field_error(path, value, kind, low, high):
    if kind == "string":
        if not isinstance(value, str):
            return f"{path} must be string"
        if low is not None and len(value) < low:
            return f"{path} must NOT have fewer than {low} characters"
        if high is not None and len(value) > high:
            return f"{path} must NOT have more than {high} characters"
    elif kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            return f"{path} must be integer"
        if value < low:
            return f"{path} must be >= {low}"
        if value > high:
            return f"{path} must be <= {high}"
    elif isinstance(value, bool) or not isinstance(value, (int, float)):
        return f"{path} must be number"
    return None


def _picks_error(body):
    """The first error recommendation-svc (Fastify) reports for a POST /picks body, or None."""
    for name in ("userId", "sessionId", "picks"):
        if name not in body:
            return f"body must have required property '{name}'"
    for name in ("userId", "sessionId"):
        error = _field_error(f"body/{name}", body[name], "string", 1, 200)
        if error:
            return error
    picks = body["picks"]
    if not isinstance(picks, list):
        return "body/picks must be array"
    if len(picks) < 1:
        return "body/picks must NOT have fewer than 1 items"
    if len(picks) > 20:
        return "body/picks must NOT have more than 20 items"
    for i, pick in enumerate(picks):
        if not isinstance(pick, dict):
            return f"body/picks/{i} must be object"
        for name in PICK_FIELDS:
            if name not in pick:
                return f"body/picks/{i} must have required property '{name}'"
        for name, (kind, low, high) in PICK_FIELDS.items():
            error = _field_error(f"body/picks/{i}/{name}", pick[name], kind, low, high)
            if error:
                return error
    return None


def save_picks(body):
    """POST /picks, as recommendation-svc answers it, kept in memory."""
    error = _picks_error(body)
    if error:
        raise BadRequest(400, {"error": error})
    user_id, session_id, picks = body["userId"], body["sessionId"], body["picks"]
    with _picks_lock:
        _picks.append({"userId": user_id, "sessionId": session_id, "picks": picks,
                       "created_at": datetime.now(timezone.utc).isoformat()})
    return {"saved": len(picks)}


def list_picks(query):
    """GET /picks?userId=...&limit=..., newest first."""
    user_id, limit = query.get("userId", [None])[0], query.get("limit", ["10"])[0]
    if user_id is None:
        raise BadRequest(400, {"error": "querystring must have required property 'userId'"})
    if not user_id:
        raise BadRequest(400, {"error": "querystring/userId must NOT have fewer than 1 characters"})
    if not PICKS_LIMIT.match(limit):
        raise BadRequest(400, {"error": f'querystring/limit must match pattern "{PICKS_LIMIT.pattern}"'})
    limit = int(limit)
    with _picks_lock:
        rows = [dict(p, session_id=s["sessionId"], created_at=s["created_at"])
                for s in reversed(_picks) if s["userId"] == user_id
                for p in sorted(s["picks"], key=lambda pick: pick["rank"])]  # ORDER BY created_at DESC, rank ASC
    return {"picks": rows[:limit]}


# The local ports, as in scripts/local/ports.sh: the Concierge's VEGASEATS_PORT (default 18081) and the next five.
BASE_PORT = int(os.environ.get("VEGASEATS_PORT") or 18081)
RECOMMENDER_URL = os.environ.get("RECOMMENDER_URL", f"http://localhost:{BASE_PORT + 3}/invocations")
if urlparse(RECOMMENDER_URL).scheme not in ("http", "https"):
    raise SystemExit(f"RECOMMENDER_URL must be an http:// or https:// URL, got {RECOMMENDER_URL}")
# W3C trace context and baggage of the request being handled, passed on to the Recommender so its spans join the
# caller's trace (the real recommendation-svc does this through ADOT). The stand-in has no spans of its own.
TRACE_HEADERS = ("traceparent", "tracestate", "baggage")
_request = threading.local()
MAX_PICKS = 3


def recommendations(body):
    """POST /recommendations, as recommendation-svc answers it: invoke the Recommender agent (the local one on
    RECOMMENDER_URL), keep valid picks, save them in memory and return them. A failed or empty answer is a 502."""
    for name in ("userId", "sessionId", "craving", "kept"):
        if name not in body:
            raise BadRequest(400, {"error": f"body must have required property '{name}'"})
    kept = body["kept"]
    if not isinstance(kept, list) or not kept:
        raise BadRequest(400, {"error": "body/kept must NOT have fewer than 1 items"})
    names = {k.get("place_id"): k.get("name") for k in kept if isinstance(k, dict)}
    try:
        headers = {"content-type": "application/json", "accept": "application/json",
                   **{h: v for h in TRACE_HEADERS if (v := getattr(_request, "headers", {}).get(h))}}
        request = Request(RECOMMENDER_URL, data=json.dumps(body).encode(), method="POST", headers=headers)
        with urlopen(request, timeout=20) as response:
            result = json.loads(response.read() or b"{}")
    except (OSError, ValueError) as err:
        log.warning("recommender call failed: %s", err)
        raise BadRequest(502, {"picks": [], "pitch": "", "error": "recommender unavailable"}) from None
    seen, picks = set(), []
    for p in result.get("picks") or [] if isinstance(result, dict) else []:
        pid = isinstance(p, dict) and p.get("place_id")
        if pid in names and pid not in seen and len(picks) < MAX_PICKS:
            seen.add(pid)
            picks.append({"place_id": pid, "name": names[pid], "rank": len(picks) + 1,
                          "score": p["score"] if isinstance(p.get("score"), (int, float)) else 0})
    pitch = str(result.get("pitch") or "").strip() if isinstance(result, dict) else ""
    if not picks or not pitch or result.get("error"):
        error = (result.get("error") if isinstance(result, dict) else None) or "recommender gave no picks"
        raise BadRequest(502, {"picks": [], "pitch": "", "error": error})
    saved = save_picks({"userId": body["userId"], "sessionId": body["sessionId"],
                        "picks": [{**p, "pitch": pitch} for p in picks]})["saved"]
    return {"picks": picks, "pitch": pitch, "saved": saved, "error": None}


GET_ROUTES = {"/restaurants/search": search, "/picks": list_picks}
POST_ROUTES = {"/hours/batch": hours_batch, "/prices/batch": prices_batch, "/picks": save_picks,
               "/recommendations": recommendations}
HEALTH = {"/restaurants/health", "/hours/health", "/prices/health", "/picks/health"}


class Handler(BaseHTTPRequestHandler):
    server_version = "vegaseats-local-services"

    def _send(self, status, body):
        text = isinstance(body, str)  # pricing-svc answers its 400s in plain text
        data = body.encode() if text else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "text/plain" if text else "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle(self, routes, read_body):
        _request.headers = {h: self.headers.get(h) for h in TRACE_HEADERS}
        url = urlparse(self.path)
        try:
            if url.path in HEALTH and self.command == "GET":
                return self._send(200, {"status": "ok"})
            route = routes.get(url.path)
            if route is None and self.command == "GET" and url.path.startswith("/restaurants/"):
                place_id, _, sub = url.path[len("/restaurants/"):].partition("/")
                if sub not in ("", "menu"):
                    raise BadRequest(404, {"detail": "Not Found"})
                if place_id not in RESTAURANTS:
                    raise BadRequest(404, {"detail": f"no restaurant {place_id}"})
                if sub == "menu":  # GET /restaurants/{place_id}/menu, as restaurant-svc answers it
                    return self._send(200, {"place_id": place_id, "name": RESTAURANTS[place_id]["name"],
                                            "dishes": MENUS.get(place_id, [])})
                return self._send(200, RESTAURANTS[place_id])
            if route is None:
                raise BadRequest(404, {"detail": "not found"})
            if read_body:
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                except ValueError:
                    raise BadRequest(400, {"error": "body is not JSON"}) from None
                return self._send(200, route(body if isinstance(body, dict) else {}))
            return self._send(200, route(parse_qs(url.query, keep_blank_values=True)))
        except BadRequest as err:
            return self._send(err.status, err.body)
        except Exception:  # an answer, not a dropped connection
            log.exception("%s %s", self.command, self.path)
            return self._send(500, {"detail": "internal error"})

    def _photo(self, path):
        """GET /images/dishes/... and /images/thumbs/dishes/... from scripts/local/dish-images/, nothing outside it."""
        file = (PHOTOS / path[len("/images/"):]).resolve()
        if file.suffix != ".jpg" or not file.is_relative_to(PHOTOS) or not file.is_file():
            return self._send(404, {"detail": "Not Found"})
        data = file.read_bytes()
        self.send_response(200)
        self.send_header("content-type", "image/jpeg")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802 (http.server's naming)
        path = urlparse(self.path).path
        if path.startswith("/images/"):
            return self._photo(path)
        self._handle(GET_ROUTES, read_body=False)

    def do_POST(self):  # noqa: N802
        self._handle(POST_ROUTES, read_body=True)

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=BASE_PORT + 5)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    log.info("in-memory VegasEats services on http://%s:%d (%d restaurants; no Docker, no service spans)",
             args.host, args.port, len(RESTAURANTS))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
