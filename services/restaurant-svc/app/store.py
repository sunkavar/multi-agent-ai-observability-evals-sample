"""Read-through cache of the restaurant snapshot (about 150 items, so a full scan is cheap)."""

import os
import time
from decimal import Decimal

import boto3

TABLE_NAME = os.environ["TABLE_NAME"]
CACHE_TTL_SECONDS = int(os.environ.get("CACHE_TTL_SECONDS", "300"))

_table = boto3.resource("dynamodb", endpoint_url=os.environ.get("DYNAMODB_ENDPOINT")).Table(TABLE_NAME)
_cache = {"loaded_at": 0.0, "items": []}


def _plain(value):
    """Convert DynamoDB Decimals back to int or float, recursively."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def all_restaurants():
    if time.time() - _cache["loaded_at"] > CACHE_TTL_SECONDS:
        items, kwargs = [], {}
        while True:
            page = _table.scan(**kwargs)
            items.extend(_plain(i) for i in page["Items"])
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        _cache.update(loaded_at=time.time(), items=items)
    return _cache["items"]


def get_restaurant(place_id):
    response = _table.get_item(Key={"place_id": place_id})
    item = response.get("Item")
    return _plain(item) if item else None
