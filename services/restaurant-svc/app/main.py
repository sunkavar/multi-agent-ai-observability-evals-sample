"""restaurant-svc: search the VegasEats restaurant snapshot."""

import logging

from fastapi import FastAPI, HTTPException, Query

from . import geo, store
from .context import add_request_context

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("restaurant-svc")

app = FastAPI(title="restaurant-svc")
app.middleware("http")(add_request_context)

SUMMARY_FIELDS = ["place_id", "name", "cuisine", "neighborhood", "price_level", "avg_check_usd",
                  "spice_level", "rating", "diet_tags", "allergens_handled"]


@app.get("/restaurants/health")
def health():
    return {"status": "ok"}


@app.get("/restaurants/search")
def search(
    cuisine: str | None = None,
    near: str | None = None,
    lat: float | None = None,
    lng: float | None = None,
    radius_m: int = Query(2000, ge=100, le=50000),
    limit: int = Query(20, ge=1, le=100),
):
    origin = None
    if near:
        origin = geo.resolve_landmark(near)
        if origin is None:
            raise HTTPException(status_code=400, detail=f"unknown location: {near}")
    elif (lat is None) != (lng is None):
        raise HTTPException(status_code=400, detail="both lat and lng are required")
    elif lat is not None:
        origin = {"name": None, "lat": lat, "lng": lng}

    results = []
    for r in store.all_restaurants():
        if cuisine and cuisine.lower() not in r["cuisine"]:
            continue
        distance = None
        if origin:
            distance = round(geo.distance_m(origin["lat"], origin["lng"], r["lat"], r["lng"]))
            if distance > radius_m:
                continue
        results.append({**{k: r[k] for k in SUMMARY_FIELDS}, "distance_m": distance})

    results.sort(key=lambda x: (x["distance_m"] is None, x["distance_m"] or 0, -x["rating"]))
    log.info("search cuisine=%s near=%s radius_m=%s matches=%d", cuisine, near, radius_m, len(results))
    return {"near": origin, "results": results[:limit]}


@app.get("/restaurants/{place_id}")
def get_one(place_id: str):
    item = store.get_restaurant(place_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"no restaurant {place_id}")
    return {k: v for k, v in item.items() if k != "menu"}


@app.get("/restaurants/{place_id}/menu")
def menu(place_id: str):
    """The restaurant's dishes; each names its photo (`image`, a path under <chat-url>images/)."""
    item = store.get_restaurant(place_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"no restaurant {place_id}")
    dishes = item.get("menu", [])
    log.info("menu place_id=%s dishes=%d", place_id, len(dishes))
    return {"place_id": place_id, "name": item["name"], "dishes": dishes}
