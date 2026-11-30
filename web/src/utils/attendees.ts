// Helpers for the attendee list and ticket scanner. Pure functions so they can be unit tested.
import type { Attendee, CheckInResult } from "../services/api";

export type ScanTone = "ok" | "warn" | "error";

const time = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/Madrid", hour: "2-digit", minute: "2-digit" });
const dateTime = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Europe/Madrid", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
});

export function formatTime(seconds: number | null | undefined): string {
  return typeof seconds === "number" && seconds > 0 ? time.format(seconds * 1000) : "";
}

export function formatDateTime(seconds: number | null | undefined): string {
  return typeof seconds === "number" && seconds > 0 ? dateTime.format(seconds * 1000) : "";
}

/** The buyer as shown in the list: name and email, or whichever exists. */
export function buyerLabel(person: { name?: string | null; email?: string | null }): string {
  if (person.name && person.email) return `${person.name} (${person.email})`;
  return person.name || person.email || "Unknown buyer";
}

/** What the door staff sees after a scan. */
export function scanMessage(result: CheckInResult): { tone: ScanTone; title: string; detail: string } {
  const who = result.name || result.email ? buyerLabel(result) : "";
  const ticket = result.ticketNumber && result.quantity
    ? `Ticket ${result.ticketNumber} of ${result.quantity}` : "";
  const detail = [who, ticket].filter(Boolean).join(" · ");
  switch (result.result) {
    case "checked_in":
      return { tone: "ok", title: "Valid ticket: let them in", detail };
    case "already_checked_in":
      return {
        tone: "warn",
        title: `Already checked in${result.checkedInAt ? ` at ${formatTime(result.checkedInAt)}` : ""}`,
        detail,
      };
    case "wrong_event":
      return { tone: "error", title: "Ticket for a different event", detail: "" };
    default:
      return { tone: "error", title: "Not a valid ticket", detail: result.error ?? "" };
  }
}

export function matchesAttendee(attendee: Attendee, search: string): boolean {
  const query = search.trim().toLowerCase();
  if (!query) return true;
  return [attendee.name ?? "", attendee.email ?? "", attendee.orderId].join(" ").toLowerCase().includes(query);
}

export function checkedInCount(attendee: Attendee): number {
  return attendee.tickets.filter((ticket) => ticket.checkedInAt).length;
}

function csvCell(value: unknown): string {
  let text = value === null || value === undefined ? "" : String(value);
  // Stop spreadsheets from running a cell as a formula.
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/** One row per ticket, ready to open in a spreadsheet. */
export function attendeesCsv(attendees: readonly Attendee[]): string {
  const rows = [["Name", "Email", "Order", "Ticket", "Tickets in order", "Purchased", "Checked in"]];
  for (const attendee of attendees) {
    const tickets = attendee.tickets.length ? attendee.tickets : [{ ticketId: "", ticketNumber: undefined, checkedInAt: null }];
    for (const ticket of tickets) {
      rows.push([
        attendee.name ?? "", attendee.email ?? "", attendee.orderId, String(ticket.ticketNumber ?? ""),
        String(attendee.quantity), formatDateTime(attendee.purchasedAt), formatDateTime(ticket.checkedInAt),
      ]);
    }
  }
  return rows.map((row) => row.map(csvCell).join(",")).join("\r\n") + "\r\n";
}
