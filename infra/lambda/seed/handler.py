"""Load restaurants.json, with each menu from menus.json, into the restaurants table. Upserts by place_id."""

import json
import os
from decimal import Decimal
from pathlib import Path

import boto3

HERE = Path(__file__).resolve().parent


def handler(_event, _context):
    items = json.loads((HERE / "restaurants.json").read_text(), parse_float=Decimal)
    menus = json.loads((HERE / "menus.json").read_text(), parse_float=Decimal)
    for item in items:
        item["menu"] = menus.get(item["place_id"], [])
    table = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
    with table.batch_writer(overwrite_by_pkeys=["place_id"]) as batch:
        for item in items:
            batch.put_item(Item=item)
    dishes = sum(len(i["menu"]) for i in items)
    print(f"Loaded {len(items)} restaurants ({dishes} dishes) into {table.name}")
    return {"restaurants": len(items), "dishes": dishes}
