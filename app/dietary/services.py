"""Thin client for pricing-svc behind the services base URL (the ALB in AWS, a proxy locally)."""

import os

import httpx

from context import service_headers

SERVICES_URL = os.environ.get("SERVICES_URL", "http://localhost:18086").rstrip("/")
_client = httpx.Client(timeout=5.0)  # well inside the Concierge's per-call budget


def prices(place_ids):
    response = _client.post(f"{SERVICES_URL}/prices/batch", json={"place_ids": place_ids}, headers=service_headers())
    response.raise_for_status()
    return response.json()["results"]
