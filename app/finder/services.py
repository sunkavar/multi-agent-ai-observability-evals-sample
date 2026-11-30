"""Thin clients for restaurant-svc and hours-svc behind one base URL (the ALB in AWS, a proxy locally)."""

import os

import httpx

from context import service_headers

SERVICES_URL = os.environ.get("SERVICES_URL", "http://localhost:18086").rstrip("/")
_client = httpx.Client(timeout=10.0)


def search(cuisine=None, near=None, radius_m=2000, limit=30):
    params = {k: v for k, v in {"cuisine": cuisine, "near": near, "radius_m": radius_m, "limit": limit}.items() if v}
    response = _client.get(f"{SERVICES_URL}/restaurants/search", params=params, headers=service_headers())
    if response.status_code == 400:
        try:
            detail = response.json().get("detail", "bad request")
        except ValueError:
            detail = response.text[:200] or "bad request"
        return {"error": detail, "results": []}
    response.raise_for_status()
    return response.json()


def hours(place_ids):
    response = _client.post(f"{SERVICES_URL}/hours/batch", json={"place_ids": place_ids}, headers=service_headers())
    response.raise_for_status()
    return response.json()["results"]
