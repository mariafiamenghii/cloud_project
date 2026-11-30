"""Attendee list and ticket check-in for the association that owns an event.

GET  /my-events/{eventId}/attendees   buyers of the event (confirmed orders)
POST /check-ins  {"eventId", "code"}  validate a scanned ticket QR and mark it used

Both need a Cognito login token in the artist (association) or admin group.
An association only sees and scans its own events; an admin any event.

Orders only keep the buyer's Cognito id ("sub"). The email, and the name when
the account has one, are read from Cognito and only returned to the event's
owner. A ticket can be checked in once: the write is conditional on
checkedInAt not existing, so two scanners at the same door cannot both admit it.
"""

import json
import os
import time
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

_ddb = boto3.resource("dynamodb")
_events = _ddb.Table(os.environ["EVENTS_TABLE"])
_orders = _ddb.Table(os.environ["ORDERS_TABLE"])
_tickets = _ddb.Table(os.environ["TICKETS_TABLE"])
_cognito = boto3.client("cognito-idp")

TICKET_INDEX = "by-ticket"
MAX_CODE = 512


def _response(status, body):
    return {"statusCode": status, "headers": {"Content-Type": "application/json"},
            "body": json.dumps(body, default=_plain)}


def _plain(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    raise TypeError


def _caller(event):
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    user_id = claims.get("sub")
    # HTTP API turns the group list into a string such as "[artist admin]".
    groups = str(claims.get("cognito:groups", "")).translate(str.maketrans({c: " " for c in "[],\"'"})).split()
    return (user_id if isinstance(user_id, str) and user_id.strip() else None), groups


def _owned_event(event_id, user_id, groups):
    """(event, None) when the caller may manage the event, else (None, error response)."""
    if "artist" not in groups and "admin" not in groups:
        return None, _response(403, {"error": "Only associations and admins can manage attendees"})
    if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 256:
        return None, _response(400, {"error": "Missing or invalid eventId"})
    item = _events.get_item(Key={"eventId": event_id}, ConsistentRead=True).get("Item")
    if not item:
        return None, _response(404, {"error": "Event not found"})
    if "admin" not in groups and item.get("artistId") != user_id:
        return None, _response(403, {"error": "You can only manage your own events"})
    return item, None


def _buyer(user_id, cache):
    """{"email", "name"} of a Cognito user; the username is the sub in this pool."""
    if user_id in cache:
        return cache[user_id]
    info = {"email": None, "name": None}
    if not isinstance(user_id, str) or not user_id or any(c in user_id for c in '"\\'):
        return info
    try:
        page = _cognito.list_users(UserPoolId=os.environ["USER_POOL_ID"], Filter=f'sub = "{user_id}"', Limit=1)
        users = page.get("Users", [])
        if users:
            attrs = {a["Name"]: a["Value"] for a in users[0].get("Attributes", [])}
            info = {"email": attrs.get("email"), "name": attrs.get("name")}
    except ClientError as error:
        print("Could not read buyer", user_id, error.response["Error"]["Code"])
    cache[user_id] = info
    return info


def _confirmed_orders(event_id):
    scan = {"FilterExpression": Attr("eventId").eq(event_id) & Attr("orderStatus").eq("CONFIRMED"),
            "ConsistentRead": True}
    items = []
    while True:
        page = _orders.scan(**scan)
        items.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            return items
        scan["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _order_tickets(order_id):
    page = _tickets.query(KeyConditionExpression=Key("orderId").eq(order_id), ConsistentRead=True)
    return sorted(page.get("Items", []), key=lambda t: t.get("ticketNumber", 0))


def list_attendees(event, user_id, groups):
    event_id = (event.get("pathParameters") or {}).get("eventId")
    item, error = _owned_event(event_id, user_id, groups)
    if error:
        return error
    cache, attendees = {}, []
    for order in _confirmed_orders(event_id):
        buyer = _buyer(order["userId"], cache)
        tickets = [{"ticketId": t["ticketId"], "ticketNumber": t.get("ticketNumber"),
                    "checkedInAt": t.get("checkedInAt")} for t in _order_tickets(order["orderId"])]
        attendees.append({
            "orderId": order["orderId"], "email": buyer["email"], "name": buyer["name"],
            "quantity": order.get("quantity", len(tickets) or 1), "totalPrice": order.get("totalPrice"),
            "purchasedAt": order.get("paidAt") or order.get("createdAt"), "tickets": tickets,
        })
    attendees.sort(key=lambda a: (str(a["name"] or a["email"] or "").lower(), a["orderId"]))
    tickets = [t for a in attendees for t in a["tickets"]]
    return _response(200, {
        "event": {"eventId": event_id, "name": item.get("name"), "date": item.get("date")},
        "attendees": attendees,
        "ticketCount": len(tickets),
        "checkedIn": sum(1 for t in tickets if t["checkedInAt"]),
    })


def parse_code(code):
    """ticketId and eventId from a QR payload "TICKET|<ticketId>|<eventId>|<issuedAt>"."""
    if not isinstance(code, str) or len(code) > MAX_CODE:
        return None
    parts = code.strip().split("|")
    if len(parts) != 4 or parts[0] != "TICKET" or not parts[1].startswith("ticket-") or not parts[2]:
        return None
    return parts[1], parts[2]


def check_in(event, user_id, groups):
    try:
        data = json.loads(event.get("body") or "{}")
    except (TypeError, ValueError):
        return _response(400, {"error": "Invalid JSON body"})
    if not isinstance(data, dict):
        return _response(400, {"error": "Invalid JSON body"})
    item, error = _owned_event(data.get("eventId"), user_id, groups)
    if error:
        return error
    parsed = parse_code(data.get("code"))
    if not parsed:
        return _response(400, {"result": "invalid", "error": "This is not a FRONT ROW ticket code"})
    ticket_id, code_event = parsed
    if code_event != item["eventId"]:
        return _response(409, {"result": "wrong_event", "error": "This ticket is for a different event"})

    keys = _tickets.query(IndexName=TICKET_INDEX, KeyConditionExpression=Key("ticketId").eq(ticket_id),
                          Limit=1).get("Items", [])
    ticket = keys and _tickets.get_item(Key={"orderId": keys[0]["orderId"], "ticketId": ticket_id},
                                        ConsistentRead=True).get("Item")
    if not ticket or ticket.get("eventId") != item["eventId"] or ticket.get("qrPayload") != data["code"].strip():
        return _response(404, {"result": "invalid", "error": "Ticket not found"})
    order = _orders.get_item(Key={"orderId": ticket["orderId"]}, ConsistentRead=True).get("Item") or {}
    if order.get("orderStatus") != "CONFIRMED":
        return _response(409, {"result": "invalid", "error": "This ticket's order is not confirmed"})

    buyer = _buyer(order.get("userId"), {})
    body = {"ticketId": ticket_id, "ticketNumber": ticket.get("ticketNumber"),
            "quantity": order.get("quantity"), "email": buyer["email"], "name": buyer["name"]}
    now = int(time.time())
    try:
        _tickets.update_item(
            Key={"orderId": ticket["orderId"], "ticketId": ticket_id},
            UpdateExpression="SET checkedInAt = :now, checkedInBy = :by",
            ConditionExpression="attribute_exists(ticketId) AND attribute_not_exists(checkedInAt)",
            ExpressionAttributeValues={":now": now, ":by": user_id})
    except ClientError as error:
        if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        latest = _tickets.get_item(Key={"orderId": ticket["orderId"], "ticketId": ticket_id},
                                   ConsistentRead=True).get("Item") or {}
        return _response(409, {**body, "result": "already_checked_in", "checkedInAt": latest.get("checkedInAt"),
                               "error": "This ticket was already checked in"})
    return _response(200, {**body, "result": "checked_in", "checkedInAt": now})


def handler(event, context):
    user_id, groups = _caller(event)
    if not user_id:
        return _response(401, {"error": "Authentication required"})
    route = event.get("routeKey", "")
    if route == "POST /check-ins":
        return check_in(event, user_id, groups)
    if route == "GET /my-events/{eventId}/attendees":
        return list_attendees(event, user_id, groups)
    return _response(404, {"error": "Not found"})
