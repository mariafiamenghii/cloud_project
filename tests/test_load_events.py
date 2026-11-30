"""scripts/load_events.py: report by default, idempotent, never resets inventory."""
import contextlib
import io
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import boto3
from moto import mock_aws

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cleanup_legacy_events as cleanup  # noqa: E402
import load_events as loader  # noqa: E402


class LoadEventsTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
            "AWS_DEFAULT_REGION": "us-east-1", "AWS_EC2_METADATA_DISABLED": "true",
        }, clear=True)
        env.start()
        self.addCleanup(env.stop)
        aws = mock_aws()
        aws.start()
        self.addCleanup(aws.stop)
        self.table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="ticketing-events", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "eventId", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "eventId", "AttributeType": "S"}])
        self.dataset = loader.load_dataset()

    def run_loader(self, *args):
        with contextlib.redirect_stdout(io.StringIO()):
            return loader.main(list(args))

    def items(self):
        return {i["eventId"]: i for i in self.table.scan(ConsistentRead=True)["Items"]}

    def test_dataset_is_valid_and_ids_match_the_cleanup_script(self):
        self.assertEqual(len(self.dataset), 25)
        self.assertEqual({loader.event_id(e) for e in self.dataset}, cleanup.CURRENT_SAMPLE_IDS)

    def test_report_only_writes_nothing(self):
        result = self.run_loader()
        self.assertEqual(len(result["create"]), 25)
        self.assertEqual(self.items(), {})

    def test_apply_creates_events_with_inventory_and_is_idempotent(self):
        self.run_loader("--apply")
        items = self.items()
        self.assertEqual(len(items), 25)
        for event in self.dataset:
            item = items[loader.event_id(event)]
            self.assertEqual(item["source"], "sample")
            self.assertEqual(item["description"], event["description"])
            self.assertEqual((item["inventoryVersion"], item["sold"], item["reserved"], item["available"]),
                             (2, 0, 0, event["capacity"]))
        second = self.run_loader("--apply")
        self.assertEqual((len(second["create"]), len(second["update"]), len(second["unchanged"])), (0, 0, 25))
        self.assertEqual(len(self.items()), 25)

    def test_existing_inventory_is_never_reset(self):
        self.run_loader("--apply")
        event = self.dataset[0]
        eid = loader.event_id(event)
        self.table.update_item(
            Key={"eventId": eid},
            UpdateExpression="SET sold = :s, available = available - :s, #n = :old, price = :p",
            ExpressionAttributeNames={"#n": "name"},
            ExpressionAttributeValues={":s": 3, ":old": "Old name", ":p": 999})
        result = self.run_loader("--apply")
        item = self.items()[eid]
        self.assertEqual(item["name"], event["name"])           # description fields refreshed
        self.assertEqual(item["price"], 999)                     # price kept: tickets are sold
        self.assertEqual((item["sold"], item["available"]), (3, event["capacity"] - 3))
        self.assertEqual(len(result["skipped_pricing"]), 1)

    def test_price_change_applies_while_nothing_is_sold(self):
        self.run_loader("--apply")
        eid = loader.event_id(self.dataset[1])
        self.table.update_item(Key={"eventId": eid}, UpdateExpression="SET price = :p, #cap = :c, available = :c",
                               ExpressionAttributeNames={"#cap": "capacity"},
                               ExpressionAttributeValues={":p": 999, ":c": 7})
        self.run_loader("--apply")
        item = self.items()[eid]
        self.assertEqual((item["price"], item["capacity"], item["available"]),
                         (self.dataset[1]["price"], self.dataset[1]["capacity"], self.dataset[1]["capacity"]))

    def test_id_collision_with_another_source_is_never_written(self):
        eid = loader.event_id(self.dataset[0])
        self.table.put_item(Item={"eventId": eid, "name": "Published by an association", "sold": 4})
        result = self.run_loader("--apply")
        self.assertEqual(len(result["collisions"]), 1)
        self.assertEqual(self.items()[eid], {"eventId": eid, "name": "Published by an association", "sold": 4})
        self.assertEqual(len(self.items()), 25)


if __name__ == "__main__":
    unittest.main()
