"""Batch reads of restaurant hours from the snapshot table."""

import os
import random
import time

import boto3

TABLE_NAME = os.environ["TABLE_NAME"]
_dynamodb = boto3.resource("dynamodb", endpoint_url=os.environ.get("DYNAMODB_ENDPOINT"))

MAX_RETRIES = 5


def hours_for(place_ids):
    """Return {place_id: hours dict} for the IDs that exist (at most 100 per call)."""
    if not place_ids:
        return {}
    keys = [{"place_id": pid} for pid in dict.fromkeys(place_ids)][:100]
    request = {TABLE_NAME: {"Keys": keys, "ProjectionExpression": "place_id, #h",
                             "ExpressionAttributeNames": {"#h": "hours"}}}
    found = {}
    # UnprocessedKeys comes back with the same ProjectionExpression/ExpressionAttributeNames.
    attempt = 0
    while request:
        response = _dynamodb.batch_get_item(RequestItems=request)
        for item in response["Responses"].get(TABLE_NAME, []):
            found[item["place_id"]] = item.get("hours", {})
        request = response.get("UnprocessedKeys") or None
        if request:
            attempt += 1
            if attempt > MAX_RETRIES:
                raise RuntimeError("BatchGetItem still has unprocessed keys after retries")
            # Exponential backoff with jitter before retrying throttled keys.
            time.sleep(min(2 ** attempt * 0.05, 1.0) * (0.5 + random.random()))
    return found
