"""Hide events from the catalogue without deleting them. Read-only unless --apply is given.

An archived event has archived = true. GET /events and the recommendations skip
it and new purchases are refused, but the item stays in the table, so existing
orders, tickets, QR codes and inventory (sold, reserved, available) are untouched.

Which events:
    --legacy-imports [SOURCE ...]
                        events scripts/cleanup_legacy_events.py classes as legacy
                        imports (Ticketmaster, Barcelona with an old genre); give
                        sources to limit it, e.g. --legacy-imports ticketmaster
    --ids-file FILE     explicit event ids, one per line (# comments allowed), for
                        example old events published in the app before the new scope

    python3 scripts/archive_events.py --legacy-imports ticketmaster --ids-file ids.txt          (report)
    python3 scripts/archive_events.py --legacy-imports ticketmaster --ids-file ids.txt --apply  (archive)
    python3 scripts/archive_events.py --ids-file ids.txt --restore --apply           (show again)

Current sample events (data/sample_events.json) are never archived.
"""
import argparse
import time
from collections import Counter
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

import cleanup_legacy_events as cleanup

IMPORT_SOURCES = cleanup.ALWAYS_LEGACY | cleanup.LEGACY_IF_OLD_GENRE


def read_ids(path):
    ids = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        value = line.split("#", 1)[0].strip()
        if value:
            ids.append(value)
    return ids


def select(events, legacy_imports, ids, restore):
    """Events to change, and explicit ids that were refused or not found.

    legacy_imports: None (none), an empty list (every import source) or a list of sources.
    """
    by_id = {e["eventId"]: e for e in events}
    chosen, problems = {}, []
    if legacy_imports is not None:
        sources = set(legacy_imports) or IMPORT_SOURCES
        for event in events:
            if (event.get("source") or "") in sources and cleanup.is_legacy(event):
                chosen[event["eventId"]] = event
    for event_id in ids:
        event = by_id.get(event_id)
        if event is None:
            problems.append((event_id, "not found"))
        elif event_id in cleanup.CURRENT_SAMPLE_IDS:
            problems.append((event_id, "current sample event, never archived"))
        else:
            chosen[event_id] = event
    wanted = not restore
    changes = [e for e in chosen.values() if (e.get("archived") is True) != wanted]
    return changes, len(chosen) - len(changes), problems


def set_archived(table, event, archive, now):
    try:
        if archive:
            table.update_item(
                Key={"eventId": event["eventId"]},
                UpdateExpression="SET archived = :true, archivedAt = :now",
                ConditionExpression="attribute_exists(eventId)",
                ExpressionAttributeValues={":true": True, ":now": now})
        else:
            table.update_item(
                Key={"eventId": event["eventId"]},
                UpdateExpression="REMOVE archived, archivedAt",
                ConditionExpression="attribute_exists(eventId)")
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--legacy-imports", nargs="*", choices=sorted(IMPORT_SOURCES), metavar="SOURCE")
    parser.add_argument("--ids-file")
    parser.add_argument("--restore", action="store_true", help="un-archive instead")
    parser.add_argument("--apply", action="store_true", help="write (default: report only)")
    parser.add_argument("--prefix", default="ticketing")
    parser.add_argument("--region", default="us-east-1")
    args = parser.parse_args(argv)
    if args.legacy_imports is None and not args.ids_file:
        parser.error("choose --legacy-imports and/or --ids-file")

    ddb = boto3.Session(region_name=args.region).resource("dynamodb")
    table = ddb.Table(f"{args.prefix}-events")
    events = cleanup.scan(table)
    ordered = {o.get("eventId") for o in cleanup.scan(ddb.Table(f"{args.prefix}-orders"))}
    ids = read_ids(args.ids_file) if args.ids_file else []
    changes, already, problems = select(events, args.legacy_imports, ids, args.restore)

    verb = "restore" if args.restore else "archive"
    print(f"Events in table: {len(events)}")
    print(f"Events to {verb}: {len(changes)} (already done: {already})")
    for value, count in sorted(Counter(e.get("source") or "(none)" for e in changes).items()):
        print(f"  source {value}: {count}")
    print(f"  of which have orders (kept intact): {sum(e['eventId'] in ordered for e in changes)}")
    for event in changes:
        if not event.get("source") or event.get("source") in ("internal", "sample"):
            print(f"    {event['eventId']} {event.get('date')} {event.get('name')!r}")
    for event_id, reason in problems:
        print(f"  skipped {event_id}: {reason}")
    if not args.apply:
        print("Report only. Nothing was written. Run again with --apply to write.")
        return changes
    now = int(time.time())
    done = sum(set_archived(table, event, not args.restore, now) for event in changes)
    print(f"{verb.capitalize()}d {done} events. Skipped {len(changes) - done} that no longer exist.")
    return changes


if __name__ == "__main__":
    main()
