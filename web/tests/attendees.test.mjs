import assert from "node:assert/strict";
import test from "node:test";
import {
  attendeesCsv, buyerLabel, checkedInCount, matchesAttendee, scanMessage,
} from "../src/utils/attendees.ts";

const ana = {
  orderId: "o-ana", email: "ana@esade.edu", name: "Ana Puig", quantity: 2, purchasedAt: 1796037721,
  tickets: [{ ticketId: "t1", ticketNumber: 1, checkedInAt: 1796040000 }, { ticketId: "t2", ticketNumber: 2, checkedInAt: null }],
};
const ben = { orderId: "o-ben", email: "ben@esade.edu", name: null, quantity: 1, tickets: [{ ticketId: "t3", ticketNumber: 1 }] };

test("buyer label uses name and email when available", () => {
  assert.equal(buyerLabel(ana), "Ana Puig (ana@esade.edu)");
  assert.equal(buyerLabel(ben), "ben@esade.edu");
  assert.equal(buyerLabel({}), "Unknown buyer");
});

test("scan results tell door staff what to do", () => {
  const ok = scanMessage({ result: "checked_in", name: "Ana Puig", email: "ana@esade.edu", ticketNumber: 1, quantity: 2 });
  assert.deepEqual(ok, { tone: "ok", title: "Valid ticket: let them in", detail: "Ana Puig (ana@esade.edu) · Ticket 1 of 2" });
  const again = scanMessage({ result: "already_checked_in", email: "ben@esade.edu", checkedInAt: 1796040000 });
  assert.equal(again.tone, "warn");
  assert.match(again.title, /^Already checked in at \d\d:\d\d$/);
  assert.equal(scanMessage({ result: "wrong_event" }).tone, "error");
  assert.deepEqual(scanMessage({ result: "invalid", error: "Ticket not found" }),
    { tone: "error", title: "Not a valid ticket", detail: "Ticket not found" });
});

test("search matches name, email or order and counts check-ins", () => {
  assert.ok(matchesAttendee(ana, " PUIG "));
  assert.ok(matchesAttendee(ben, "ben@"));
  assert.ok(!matchesAttendee(ben, "ana"));
  assert.equal(checkedInCount(ana), 1);
});

test("CSV has one row per ticket and is safe to open in a spreadsheet", () => {
  const csv = attendeesCsv([ana, { ...ben, name: '=HYPERLINK("x")' }]);
  const lines = csv.trim().split("\r\n");
  assert.equal(lines[0], "Name,Email,Order,Ticket,Tickets in order,Purchased,Checked in");
  assert.equal(lines.length, 4);
  assert.ok(lines[1].startsWith("Ana Puig,ana@esade.edu,o-ana,1,2,"));
  assert.ok(lines[2].endsWith(","), "second ticket not checked in");
  assert.ok(lines[3].startsWith(`"'=HYPERLINK(""x"")"`), lines[3]);
});
