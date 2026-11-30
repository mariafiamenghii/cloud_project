import { useCallback, useEffect, useRef, useState } from "react";

import TicketScanner from "../components/TicketScanner";
import { checkInTicket, getAttendees } from "../services/api";
import type { AttendeeList } from "../services/api";
import {
  attendeesCsv, buyerLabel, checkedInCount, formatDateTime, formatTime, matchesAttendee, scanMessage,
} from "../utils/attendees";
import type { ScanTone } from "../utils/attendees";

type Props = {
  eventId: string;
  eventName?: string;
  onBack: () => void;
};

type ScanState = { tone: ScanTone; title: string; detail: string; at: number };

export default function EventAttendees({ eventId, eventName, onBack }: Props) {
  const [data, setData] = useState<AttendeeList | null>(null);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [manualCode, setManualCode] = useState("");
  const [checking, setChecking] = useState(false);
  const [scan, setScan] = useState<ScanState | null>(null);
  const busy = useRef(false);

  const [reloadKey, setReloadKey] = useState(0);
  const load = useCallback(() => setReloadKey((key) => key + 1), []);

  useEffect(() => {
    let active = true;
    getAttendees(eventId)
      .then((result) => {
        if (!active) return;
        setData(result);
        setError("");
      })
      .catch((err) => {
        if (active) setError(err instanceof Error ? err.message : "Could not load the attendees.");
      });
    return () => {
      active = false;
    };
  }, [eventId, reloadKey]);

  const handleCode = useCallback(async (code: string) => {
    if (busy.current) return;
    busy.current = true;
    setChecking(true);
    try {
      const result = await checkInTicket(eventId, code);
      setScan({ ...scanMessage(result), at: Date.now() });
      if (result.result === "checked_in") {
        navigator.vibrate?.(120);
        load();
      } else {
        navigator.vibrate?.([80, 60, 80]);
      }
    } catch (err) {
      setScan({ tone: "error", title: "Could not check the ticket",
        detail: err instanceof Error ? err.message : "", at: Date.now() });
    } finally {
      busy.current = false;
      setChecking(false);
    }
  }, [eventId, load]);

  function downloadCsv() {
    if (!data) return;
    const blob = new Blob([attendeesCsv(data.attendees)], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `attendees-${(data.event.name || "event").replace(/[^\w-]+/g, "-").toLowerCase()}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  }

  const title = data?.event.name || eventName || "Event";
  const shown = data ? data.attendees.filter((a) => matchesAttendee(a, search)) : [];

  return (
    <main className="container">
      <button type="button" className="purchase-back" onClick={onBack}>← Back to sales</button>
      <h1 className="page-title">{title}</h1>

      {error && <p className="notice notice-error" role="alert">{error}</p>}
      {!error && data === null && <p>Loading attendees...</p>}

      {data && (
        <>
          <p className="sales-summary">
            <strong>{data.attendees.length}</strong> buyers · <strong>{data.ticketCount}</strong> tickets ·{" "}
            <strong>{data.checkedIn}</strong> checked in
          </p>

          <section className="checkin-panel" aria-labelledby="checkin-title">
            <h2 id="checkin-title">Check in tickets</h2>
            <p className="checkin-help">Scan the QR code on the attendee's ticket (My Tickets). Each ticket works once.</p>
            <TicketScanner onCode={(code) => void handleCode(code)} paused={checking} />
            <form
              className="checkin-manual"
              onSubmit={(event) => {
                event.preventDefault();
                if (manualCode.trim()) void handleCode(manualCode.trim());
              }}
            >
              <label htmlFor="ticket-code">Or type the ticket code</label>
              <input
                id="ticket-code"
                value={manualCode}
                onChange={(event) => setManualCode(event.target.value)}
                placeholder="TICKET|ticket-…"
                autoComplete="off"
              />
              <button type="submit" disabled={checking || !manualCode.trim()}>
                {checking ? "Checking..." : "Check in"}
              </button>
            </form>
            {scan && (
              <div key={scan.at} className={`scan-result scan-${scan.tone}`} role="status" aria-live="assertive">
                <strong>{scan.title}</strong>
                {scan.detail && <span>{scan.detail}</span>}
              </div>
            )}
          </section>

          <div className="attendees-toolbar">
            <h2>Buyers</h2>
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="Search name or email"
              aria-label="Search buyers"
            />
            <button type="button" onClick={downloadCsv} disabled={data.attendees.length === 0}>Export CSV</button>
            <button type="button" onClick={load}>Refresh</button>
          </div>

          {data.attendees.length === 0 ? (
            <p>No tickets sold yet.</p>
          ) : (
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th align="left">Buyer</th>
                    <th align="left">Tickets</th>
                    <th align="left">Purchased</th>
                    <th align="left">Checked in</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((attendee) => {
                    const done = checkedInCount(attendee);
                    const lastIn = Math.max(0, ...attendee.tickets.map((t) => t.checkedInAt ?? 0));
                    return (
                      <tr key={attendee.orderId}>
                        <td>{buyerLabel(attendee)}</td>
                        <td>{attendee.quantity}</td>
                        <td>{formatDateTime(attendee.purchasedAt)}</td>
                        <td>
                          {done === 0 ? "No" : `${done} / ${attendee.tickets.length}`}
                          {lastIn > 0 ? ` · ${formatTime(lastIn)}` : ""}
                        </td>
                      </tr>
                    );
                  })}
                  {shown.length === 0 && (
                    <tr><td colSpan={4}>No buyer matches “{search.trim()}”.</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          )}
          <p><small>Buyer details are only shown to the association that runs the event.</small></p>
        </>
      )}
    </main>
  );
}
