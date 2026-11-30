"""Attendee list and QR check-in: owner-only access, single use, buyer details from Cognito."""
import json
import os
import unittest
from decimal import Decimal
from unittest.mock import patch

import boto3
from moto import mock_aws

from test_purchases import load_lambda

ENV = {
    "AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
    "AWS_DEFAULT_REGION": "us-east-1", "AWS_EC2_METADATA_DISABLED": "true",
    "EVENTS_TABLE": "events", "ORDERS_TABLE": "orders", "TICKETS_TABLE": "tickets",
}


def payload(ticket_id, event_id="ev1", issued=1796037721):
    return f"TICKET|{ticket_id}|{event_id}|{issued}"


class AttendeesTests(unittest.TestCase):
    def setUp(self):
        aws = mock_aws()
        aws.start()
        self.addCleanup(aws.stop)
        idp = boto3.client("cognito-idp", region_name="us-east-1")
        pool = idp.create_user_pool(PoolName="users", UsernameAttributes=["email"])["UserPool"]["Id"]
        self.subs = {}
        for email, name in (("ana@esade.edu", "Ana Puig"), ("ben@esade.edu", None)):
            attrs = [{"Name": "email", "Value": email}] + ([{"Name": "name", "Value": name}] if name else [])
            user = idp.admin_create_user(UserPoolId=pool, Username=email, UserAttributes=attrs)["User"]
            self.subs[email] = next(a["Value"] for a in user["Attributes"] if a["Name"] == "sub")
        env = patch.dict(os.environ, {**ENV, "USER_POOL_ID": pool}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.module = load_lambda("attendees")

        ddb = boto3.resource("dynamodb", region_name="us-east-1")

        def table(name, keys, gsi=None):
            spec = dict(TableName=name, BillingMode="PAY_PER_REQUEST",
                        KeySchema=[{"AttributeName": k, "KeyType": t} for k, t in zip(keys, ("HASH", "RANGE"))],
                        AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in keys])
            if gsi:
                spec["GlobalSecondaryIndexes"] = [{"IndexName": "by-ticket", "Projection": {"ProjectionType": "KEYS_ONLY"},
                                                   "KeySchema": [{"AttributeName": gsi, "KeyType": "HASH"}]}]
            return ddb.create_table(**spec)

        self.events = table("events", ["eventId"])
        self.orders = table("orders", ["orderId"])
        self.tickets = table("tickets", ["orderId", "ticketId"], gsi="ticketId")
        self.events.put_item(Item={"eventId": "ev1", "name": "Charity Market", "date": "2026-12-10", "artistId": "assoc"})
        self.events.put_item(Item={"eventId": "ev2", "name": "Other", "date": "2026-12-11", "artistId": "other-assoc"})
        orders = [("o-ana", "ana@esade.edu", "ev1", "CONFIRMED", 2), ("o-ben", "ben@esade.edu", "ev1", "CONFIRMED", 1),
                  ("o-rej", "ben@esade.edu", "ev1", "REJECTED", 1), ("o-ev2", "ana@esade.edu", "ev2", "CONFIRMED", 1)]
        for order_id, email, event_id, status, quantity in orders:
            self.orders.put_item(Item={"orderId": order_id, "userId": self.subs[email], "eventId": event_id,
                                       "orderStatus": status, "quantity": quantity, "paidAt": 1796037721,
                                       "totalPrice": Decimal("10")})
            if status == "CONFIRMED":
                for n in range(1, quantity + 1):
                    tid = f"ticket-{order_id}-{n}"
                    self.tickets.put_item(Item={"orderId": order_id, "ticketId": tid, "eventId": event_id,
                                                "ticketNumber": n, "qrPayload": payload(tid, event_id)})

    def call(self, route, sub="assoc", groups="[artist]", event_id=None, body=None):
        claims = {"sub": sub, "cognito:groups": groups}
        request = {"routeKey": route, "requestContext": {"authorizer": {"jwt": {"claims": claims}}}}
        if event_id:
            request["pathParameters"] = {"eventId": event_id}
        if body is not None:
            request["body"] = json.dumps(body)
        result = self.module.handler(request, None)
        return result["statusCode"], json.loads(result["body"])

    def attendees(self, **kwargs):
        return self.call("GET /my-events/{eventId}/attendees", event_id="ev1", **kwargs)

    def scan(self, code, event_id="ev1", **kwargs):
        return self.call("POST /check-ins", body={"eventId": event_id, "code": code}, **kwargs)

    def test_owner_sees_confirmed_buyers_with_email_and_name(self):
        status, body = self.attendees()
        self.assertEqual(status, 200)
        self.assertEqual([(a["name"], a["email"], a["quantity"]) for a in body["attendees"]],
                         [("Ana Puig", "ana@esade.edu", 2), (None, "ben@esade.edu", 1)])
        self.assertEqual((body["ticketCount"], body["checkedIn"]), (3, 0))
        self.assertEqual([t["ticketNumber"] for t in body["attendees"][0]["tickets"]], [1, 2])

    def test_only_the_owner_or_an_admin_can_see_attendees(self):
        self.assertEqual(self.attendees(sub="other-assoc")[0], 403)
        self.assertEqual(self.attendees(groups="[fan]")[0], 403)
        self.assertEqual(self.attendees(sub="someone", groups="[admin]")[0], 200)
        self.assertEqual(self.call("GET /my-events/{eventId}/attendees", event_id="nope")[0], 404)
        self.assertEqual(self.module.handler({"routeKey": "POST /check-ins", "requestContext": {}}, None)["statusCode"], 401)

    def test_ticket_checks_in_once(self):
        code = payload("ticket-o-ana-1")
        status, body = self.scan(code)
        self.assertEqual((status, body["result"], body["name"], body["ticketNumber"]), (200, "checked_in", "Ana Puig", 1))
        status, again = self.scan(code)
        self.assertEqual((status, again["result"], again["checkedInAt"]), (409, "already_checked_in", body["checkedInAt"]))
        self.assertEqual(self.attendees()[1]["checkedIn"], 1)
        # The other ticket of the same order is still valid.
        self.assertEqual(self.scan(payload("ticket-o-ana-2"))[1]["result"], "checked_in")

    def test_invalid_forged_and_wrong_event_codes_are_refused(self):
        self.assertEqual(self.scan("hello")[1]["result"], "invalid")
        self.assertEqual(self.scan(payload("ticket-made-up"))[0], 404)
        self.assertEqual(self.scan(payload("ticket-o-ana-1", issued=1))[0], 404)  # altered payload
        self.assertEqual(self.scan(payload("ticket-o-ev2-1", "ev2"))[1]["result"], "wrong_event")

    def test_association_cannot_scan_other_events(self):
        status, _ = self.scan(payload("ticket-o-ev2-1", "ev2"), event_id="ev2")
        self.assertEqual(status, 403)
        status, _ = self.scan(payload("ticket-o-ana-1"), groups="[fan]")
        self.assertEqual(status, 403)
        self.assertNotIn("checkedInAt", self.tickets.get_item(Key={"orderId": "o-ana", "ticketId": "ticket-o-ana-1"})["Item"])

    def test_code_parser(self):
        self.assertEqual(self.module.parse_code(" " + payload("ticket-x") + "\n"), ("ticket-x", "ev1"))
        for bad in (None, "", "TICKET|x|ev1|1", "TICKET|ticket-x|ev1", "x" * 600):
            self.assertIsNone(self.module.parse_code(bad), bad)


if __name__ == "__main__":
    unittest.main()
