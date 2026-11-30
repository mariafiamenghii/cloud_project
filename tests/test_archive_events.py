"""Archived events: hidden from the catalogue and recommendations, never deleted or changed otherwise."""
import contextlib
import io
import json
import os
import sys
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import boto3
from moto import mock_aws

from test_purchases import load_lambda, producer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import archive_events  # noqa: E402
import cleanup_legacy_events as cleanup  # noqa: E402

CURRENT_SAMPLE = sorted(cleanup.CURRENT_SAMPLE_IDS)[0]

with patch.dict(os.environ, {"AWS_DEFAULT_REGION": "us-east-1", "EVENTS_TABLE": "ticketing-events"}):
    list_events = load_lambda("list_events")
    recommend = load_lambda("recommend")

INVENTORY = {"capacity": 10, "inventoryVersion": 2, "sold": 3, "reserved": 0, "available": 7, "price": Decimal("5")}
EVENTS = [
    {"eventId": "tm", "source": "ticketmaster", "genre": "rock"},
    {"eventId": "old-bcn", "source": "barcelona_open_data", "genre": "jazz"},
    {"eventId": "new-bcn", "source": "barcelona_open_data", "genre": "art"},
    {"eventId": "old-concert", "name": "Old concert", "date": "2027-01-01", **INVENTORY},
    {"eventId": "association", "name": "Real association event", "date": "2027-01-01", **INVENTORY},
    {"eventId": CURRENT_SAMPLE, "source": "sample", "genre": "finance", "date": "2027-01-01", **INVENTORY},
]


class ArchiveEventsTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
            "AWS_DEFAULT_REGION": "us-east-1", "AWS_EC2_METADATA_DISABLED": "true",
            "EVENTS_TABLE": "ticketing-events", "ORDERS_TABLE": "ticketing-orders",
            "PURCHASE_QUEUE_URL": "https://sqs.us-east-1.amazonaws.com/123456789012/queue",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        aws = mock_aws()
        aws.start()
        self.addCleanup(aws.stop)
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        tables = {}
        for name, key in (("ticketing-events", "eventId"), ("ticketing-orders", "orderId")):
            tables[name] = ddb.create_table(
                TableName=name, BillingMode="PAY_PER_REQUEST",
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"}])
        self.events, self.orders = tables["ticketing-events"], tables["ticketing-orders"]
        for event in EVENTS:
            self.events.put_item(Item=event)
        self.orders.put_item(Item={"orderId": "o1", "eventId": "old-concert"})
        boto3.client("sqs").create_queue(QueueName="queue")
        listing = patch.object(list_events, "table", self.events)
        listing.start()
        self.addCleanup(listing.stop)
        self.ids = Path(os.environ.get("TMPDIR", "/tmp")) / f"archive-ids-{os.getpid()}.txt"
        self.ids.write_text("old-concert  # fictional concert\n\nmissing\n" + CURRENT_SAMPLE + "\n")
        self.addCleanup(self.ids.unlink)

    def run_script(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            archive_events.main(list(args))
        return out.getvalue()

    def item(self, event_id):
        return self.events.get_item(Key={"eventId": event_id}, ConsistentRead=True)["Item"]

    def listed(self):
        return {e["eventId"] for e in json.loads(list_events.handler({}, None)["body"])}

    def test_report_only_writes_nothing(self):
        output = self.run_script("--legacy-imports", "--ids-file", str(self.ids))
        self.assertIn("Events to archive: 3", output)
        self.assertIn("skipped missing: not found", output)
        self.assertIn(f"skipped {CURRENT_SAMPLE}: current sample event, never archived", output)
        self.assertEqual(self.listed(), {e["eventId"] for e in EVENTS})

    def test_apply_hides_selected_events_and_keeps_everything_else(self):
        before = self.item("old-concert")
        self.run_script("--legacy-imports", "--ids-file", str(self.ids), "--apply")
        self.assertEqual(self.listed(), {"new-bcn", "association", CURRENT_SAMPLE})
        after = self.item("old-concert")
        self.assertTrue(after.pop("archived"))
        after.pop("archivedAt")
        self.assertEqual(after, before)  # inventory and every other field unchanged
        self.assertEqual(self.orders.get_item(Key={"orderId": "o1"})["Item"]["eventId"], "old-concert")
        # Idempotent, and reversible.
        self.assertIn("Events to archive: 0 (already done: 3)",
                      self.run_script("--legacy-imports", "--ids-file", str(self.ids), "--apply"))
        self.run_script("--ids-file", str(self.ids), "--restore", "--apply")
        self.assertEqual(self.item("old-concert"), before)

    def test_legacy_imports_can_be_limited_to_one_source(self):
        self.run_script("--legacy-imports", "ticketmaster", "--apply")
        self.assertEqual(self.listed(), {e["eventId"] for e in EVENTS} - {"tm"})
        self.assertNotIn("archived", self.item("old-bcn"))

    def test_archived_event_is_404_and_cannot_be_bought(self):
        self.run_script("--ids-file", str(self.ids), "--apply")
        detail = list_events.handler({"pathParameters": {"eventId": "old-concert"}}, None)
        self.assertEqual(detail["statusCode"], 404)
        request = {"body": json.dumps({"eventId": "old-concert", "quantity": 1, "idempotencyKey": "k"}),
                   "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "buyer"}}}}}
        result = producer.handler(request, None)
        self.assertEqual((result["statusCode"], json.loads(result["body"])["error"]),
                         (400, "This event is no longer on sale"))
        self.assertEqual(self.orders.scan()["Count"], 1)

    def test_recommendations_skip_archived_events(self):
        events = [{"eventId": "a", "genre": "finance", "date": "2027-01-01", "archived": True},
                  {"eventId": "b", "genre": "finance", "date": "2027-01-02"}]
        self.assertEqual([e["eventId"] for e in recommend.recommend(events, {"genres": ["finance"]}, "2026-12-01")], ["b"])
        self.assertEqual([e["eventId"] for e in recommend.recommend(events, {}, "2026-12-01")], ["b"])


if __name__ == "__main__":
    unittest.main()
