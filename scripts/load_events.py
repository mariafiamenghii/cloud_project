"""Load the ESADE association events in data/sample_events.json into the events table.

Read-only unless --apply is given:
    python3 scripts/load_events.py            (report what would change)
    python3 scripts/load_events.py --apply    (write)

Safe to run any number of times:
- The eventId is uuid5(artist|date|venue), so the same event always gets the same
  id and is never duplicated. scripts/cleanup_legacy_events.py uses the same
  formula to recognise the current samples, so do not change it.
- New events are created with a conditional put (attribute_not_exists) and the
  inventory fields the purchase workflow needs: inventoryVersion 2, sold 0,
  reserved 0, available = capacity.
- Existing sample events only get their descriptive fields updated (name,
  genre, city, description). sold, reserved and available are never reset.
  A price or capacity change is applied only while the event has no sold or
  reserved tickets; otherwise it is reported and skipped.
- An id that already belongs to an event with another source (for example one
  an association published) is a collision: it is reported and never written.
"""
import argparse
import json
import time
import uuid
from decimal import Decimal
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "data" / "sample_events.json"
SOURCE = "sample"
ARTIST_ID = "sample-import"
# Fields that only describe the event. artist, date and venue are part of the id.
DESCRIPTIVE = ("name", "genre", "city", "description")
# Fields that affect sales; only changed while nothing is sold or reserved.
PRICING = ("price", "capacity")
REQUIRED = ("name", "artist", "genre", "city", "venue", "date", "price", "capacity", "description")


def event_id(event):
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{event['artist']}|{event['date']}|{event['venue']}"))


def load_dataset(path=DATASET):
    events = json.loads(Path(path).read_text(encoding="utf-8"), parse_float=Decimal)
    seen = {}
    for event in events:
        missing = [field for field in REQUIRED if event.get(field) in (None, "")]
        if missing:
            raise ValueError(f"{event.get('name')!r} is missing {missing}")
        capacity = event["capacity"]
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError(f"{event['name']!r} needs a positive whole capacity")
        if event["price"] < 0:
            raise ValueError(f"{event['name']!r} has a negative price")
        eid = event_id(event)
        if eid in seen:
            raise ValueError(f"{event['name']!r} and {seen[eid]!r} share artist, date and venue")
        seen[eid] = event["name"]
        event["source"] = SOURCE
    return events


def new_item(event, now):
    return {**event, "eventId": event_id(event), "artistId": ARTIST_ID, "createdAt": now,
            "inventoryVersion": 2, "sold": 0, "reserved": 0, "available": event["capacity"]}


def plan(dataset, existing):
    """Compare the dataset with the table. existing maps eventId -> current item."""
    result = {"create": [], "update": [], "unchanged": [], "collisions": [], "skipped_pricing": [],
              "needs_inventory": []}
    for event in dataset:
        eid = event_id(event)
        current = existing.get(eid)
        if current is None:
            result["create"].append(event)
            continue
        if current.get("source") != SOURCE:
            result["collisions"].append((event, current))
            continue
        if current.get("inventoryVersion") != 2:
            result["needs_inventory"].append(event)
        changes = {f: event[f] for f in DESCRIPTIVE if current.get(f) != event[f]}
        pricing = {f: event[f] for f in PRICING if current.get(f) != event[f]}
        if pricing:
            if current.get("sold", 0) or current.get("reserved", 0) or current.get("inventoryVersion") != 2:
                result["skipped_pricing"].append((event, pricing))
            else:
                changes.update(pricing)
        if changes:
            result["update"].append((event, current, changes))
        else:
            result["unchanged"].append(event)
    return result


def create(table, event, now):
    try:
        table.put_item(Item=new_item(event, now), ConditionExpression="attribute_not_exists(eventId)")
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def update(table, event, current, changes):
    names, values, sets = {"#source": "source"}, {":source": SOURCE}, []
    for i, (field, value) in enumerate(sorted(changes.items())):
        names[f"#f{i}"] = field
        values[f":v{i}"] = value
        sets.append(f"#f{i} = :v{i}")
    condition = "attribute_exists(eventId) AND #source = :source"
    if any(f in changes for f in PRICING):
        # Same guard as the plan, checked again at write time.
        names.update({"#sold": "sold", "#reserved": "reserved", "#capacity": "capacity"})
        values.update({":zero": 0, ":inv": 2, ":oldcap": current["capacity"]})
        condition += " AND inventoryVersion = :inv AND #sold = :zero AND #reserved = :zero AND #capacity = :oldcap"
        if "capacity" in changes:
            sets.append("available = :available")
            values[":available"] = changes["capacity"]
    try:
        table.update_item(Key={"eventId": event_id(event)}, UpdateExpression="SET " + ", ".join(sets),
                          ConditionExpression=condition, ExpressionAttributeNames=names,
                          ExpressionAttributeValues=values)
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def fetch_existing(table, ids):
    """Current items for the given ids (BatchGetItem, consistent reads)."""
    found, ids = {}, list(ids)
    client = table.meta.client
    for start in range(0, len(ids), 100):
        request = {table.name: {"Keys": [{"eventId": i} for i in ids[start:start + 100]], "ConsistentRead": True}}
        while request:
            page = client.batch_get_item(RequestItems=request)
            for item in page["Responses"].get(table.name, []):
                found[item["eventId"]] = item
            request = page.get("UnprocessedKeys") or None
            if request:
                time.sleep(0.2)
    return found


def print_report(table_name, dataset, result):
    print(f"Dataset: {len(dataset)} events -> table {table_name}")
    print(f"  New events to create:      {len(result['create'])}")
    print(f"  Existing events to update: {len(result['update'])}")
    print(f"  Unchanged events:          {len(result['unchanged'])}")
    print(f"  Id collisions (skipped):   {len(result['collisions'])}")
    for event, current in result["collisions"]:
        print(f"    {event_id(event)} {event['name']!r} already used by source={current.get('source')!r}")
    for event, current, changes in result["update"]:
        print(f"    update {event_id(event)} {event['name']!r}: {sorted(changes)}")
    for event, pricing in result["skipped_pricing"]:
        print(f"    kept price/capacity of {event['name']!r} (has sales or no v2 inventory): {sorted(pricing)}")
    for event in result["needs_inventory"]:
        print(f"    {event['name']!r} has no v2 inventory; run scripts/migrate_quantity_inventory.py")
    print("  Inventory: new events start with inventoryVersion=2, sold=0, reserved=0, available=capacity;"
          " sold/reserved/available of existing events are never written.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write to DynamoDB (default: report only)")
    parser.add_argument("--prefix", default="ticketing")
    parser.add_argument("--region", default="us-east-1")
    args = parser.parse_args(argv)

    table = boto3.Session(region_name=args.region).resource("dynamodb").Table(f"{args.prefix}-events")
    dataset = load_dataset()
    result = plan(dataset, fetch_existing(table, [event_id(e) for e in dataset]))
    print_report(table.name, dataset, result)
    if not args.apply:
        print("Report only. Nothing was written. Run again with --apply to write.")
        return result

    now = int(time.time())
    created = sum(create(table, event, now) for event in result["create"])
    updated = sum(update(table, *entry) for entry in result["update"])
    print(f"Created {created}, updated {updated}. "
          f"Skipped {len(result['create']) - created + len(result['update']) - updated} that changed since the report.")
    return result


if __name__ == "__main__":
    main()
