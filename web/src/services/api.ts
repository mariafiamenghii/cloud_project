
import { fetchAuthSession } from "aws-amplify/auth";
import { isMissingOrder, readApiResponse } from "./http";

const API_URL = import.meta.env.VITE_API_URL;

export async function apiRequest(
  path: string,
  options: RequestInit = {},
  authenticated = false
): Promise<unknown> {
  if (!API_URL) {
    throw new Error("AWS API URL is not configured");
  }

  const headers = new Headers(options.headers);

  if (options.body) {
    headers.set("Content-Type", "application/json");
  }

  if (authenticated) {
    const session = await fetchAuthSession();
    const token = session.tokens?.accessToken?.toString();

    if (!token) {
      throw new Error("You must log in first");
    }

    headers.set("Authorization", `Bearer ${token}`);
  }

  const response = await fetch(
    `${API_URL.replace(/\/$/, "")}${path}`,
    { ...options, headers }
  );

  return readApiResponse(response);
}

// EVENTS

export async function getEvents(): Promise<unknown[]> {
  const data = await apiRequest("/events");

  if (!Array.isArray(data)) {
    throw new Error("Invalid events API response");
  }

  return data;
}

export type CreateEventInput = {
  imageKey?: string;
  name: string;
  artist?: string;
  city: string;
  venue?: string;
  description?: string;
  date: string;
  genre?: string;
  price: number;
  capacity: number;
};

export async function uploadEventImage(file: File): Promise<string> {
  const { imageError } = await import("../utils/eventMedia");
  const error = imageError(file);
  if (error) throw new Error(error);
  const authorization = await apiRequest("/event-images/uploads", {
    method: "POST", body: JSON.stringify({ contentType: file.type, size: file.size }),
  }, true) as { url: string; fields: Record<string, string>; key: string };
  const form = new FormData();
  for (const [key, value] of Object.entries(authorization.fields)) form.append(key, value);
  form.append("file", file);
  const result = await fetch(authorization.url, { method: "POST", body: form });
  if (!result.ok) throw new Error("Image upload failed. Please try again.");
  return authorization.key;
}

export async function createEvent(
  eventData: CreateEventInput
): Promise<{ eventId: string }> {
  const result = await apiRequest(
    "/events",
    {
      method: "POST",
      body: JSON.stringify(eventData),
    },
    true
  );

  if (
    !result ||
    typeof result !== "object" ||
    !("eventId" in result) ||
    typeof result.eventId !== "string"
  ) {
    throw new Error("Invalid event creation response");
  }

  return { eventId: result.eventId };
}

// RECOMMENDATIONS

export function getRecommendations() {
  return apiRequest("/recommendations", {}, true);
}

// USER PREFERENCES

export function getPreferences() {
  return apiRequest("/preferences", {}, true);
}

export function savePreferences(
  preferences: Record<string, unknown>
) {
  return apiRequest(
    "/preferences",
    {
      method: "POST",
      body: JSON.stringify(preferences),
    },
    true
  );
}

// PURCHASES

export function createPurchase(
  eventId: string,
  quantity: number,
  idempotencyKey: string
) {
  return apiRequest(
    "/purchases",
    {
      method: "POST",
      body: JSON.stringify({
        eventId,
        quantity,
        idempotencyKey,
      }),
    },
    true
  );
}

// ORDER STATUS AND QR TICKETS

export type Order = {
  orderId: string;
  eventId?: string;
  seatId?: string;
  orderStatus?: string;
  ticketStatus?: string;
  paymentStatus?: string;
  emailStatus?: string;
  qrPayload?: string;
  qrUrl?: string;
  issuedAt?: number;
  failureStage?: string;
  schemaVersion?: number;
  quantity?: number;
  unitPrice?: number;
  totalPrice?: number;
  tickets?: Ticket[];
  event?: {
    name?: string;
    artist?: string;
    city?: string;
    date?: string;
    venue?: string;
  };
};

export type Ticket = {
  ticketId: string;
  qrPayload: string;
  qrUrl?: string;
  issuedAt?: number;
  ticketNumber?: number;
};

export type Inventory = {
  eventId: string;
  capacity: number;
  available: number;
  sold: number;
  reserved: number;
  inventoryVersion: number;
  maxPurchaseQuantity: number;
  price: number;
};

export async function getInventory(eventId: string): Promise<Inventory> {
  const result = await apiRequest(`/events/${encodeURIComponent(eventId)}/inventory`) as Inventory;
  if (result.eventId !== eventId || result.inventoryVersion !== 2 || !Number.isSafeInteger(result.available) || result.available < 0) {
    throw new Error("Inventory is not available yet");
  }
  return result;
}

// Retrieve the authenticated user's order.
//
// Only the order Lambda's explicit missing-order response is retryable.
// API Gateway's missing-route 404 must remain an actionable read error.
//
// Purchase.tsx polls this endpoint until the order is
// CONFIRMED, FAILED, REJECTED or REVIEW_REQUIRED.

export async function getOrder(
  orderId: string
): Promise<Order | null> {
  try {
    const data = await apiRequest(
      `/orders/${encodeURIComponent(orderId)}`,
      {},
      true
    );

    if (!data || typeof data !== "object" || !("orderId" in data) || data.orderId !== orderId) {
      throw new Error("Invalid order response");
    }

    return data as Order;
  } catch (err) {
    if (isMissingOrder(err)) {
      return null;
    }

    throw err;
  }
}

// MY TICKETS: the logged-in user's own orders, newest first.
export async function getMyOrders(): Promise<Order[]> {
  const data = await apiRequest("/orders", {}, true);

  if (
    !data ||
    typeof data !== "object" ||
    !("orders" in data) ||
    !Array.isArray(data.orders)
  ) {
    throw new Error("Invalid orders response");
  }

  return data.orders as Order[];
}

// SALES: sales summary of the events created by the logged-in association
// (Cognito group "artist"). An admin sees every event published on FRONT ROW.
export type EventSales = {
  eventId: string;
  name?: string;
  artist?: string;
  city?: string;
  venue?: string;
  date?: string;
  price?: number;
  capacity: number;
  sold: number;
  reserved: number;
  available: number;
  revenue: number;
  soldOut: boolean;
};

export async function getMyEvents(): Promise<EventSales[]> {
  const data = await apiRequest("/my-events", {}, true);

  if (
    !data ||
    typeof data !== "object" ||
    !("events" in data) ||
    !Array.isArray(data.events)
  ) {
    throw new Error("Invalid sales response");
  }

  return data.events as EventSales[];
}

// DELETE EVENTS: an association deletes its own event, an admin any event.
// The API refuses events that already have sales.
export async function deleteEvent(eventId: string): Promise<void> {
  await apiRequest(
    `/events/${encodeURIComponent(eventId)}`,
    { method: "DELETE" },
    true
  );
}

// ATTENDEES AND CHECK-IN: an association sees and scans its own events, an admin any event.

export type AttendeeTicket = {
  ticketId: string;
  ticketNumber?: number;
  checkedInAt?: number | null;
};

export type Attendee = {
  orderId: string;
  email: string | null;
  name: string | null;
  quantity: number;
  totalPrice?: number | null;
  purchasedAt?: number | null;
  tickets: AttendeeTicket[];
};

export type AttendeeList = {
  event: { eventId: string; name?: string; date?: string };
  attendees: Attendee[];
  ticketCount: number;
  checkedIn: number;
};

export async function getAttendees(eventId: string): Promise<AttendeeList> {
  const data = await apiRequest(`/my-events/${encodeURIComponent(eventId)}/attendees`, {}, true);
  if (!data || typeof data !== "object" || !("attendees" in data) || !Array.isArray(data.attendees)) {
    throw new Error("Invalid attendees response");
  }
  return data as AttendeeList;
}

export type CheckInResult = {
  result: "checked_in" | "already_checked_in" | "wrong_event" | "invalid";
  error?: string;
  ticketId?: string;
  ticketNumber?: number;
  quantity?: number;
  email?: string | null;
  name?: string | null;
  checkedInAt?: number | null;
};

/**
 * Sends a scanned code. Refusals (already used, wrong event, unknown ticket)
 * come back as a result instead of an exception, so the scanner can show them.
 */
export async function checkInTicket(eventId: string, code: string): Promise<CheckInResult> {
  if (!API_URL) throw new Error("AWS API URL is not configured");
  const session = await fetchAuthSession();
  const token = session.tokens?.accessToken?.toString();
  if (!token) throw new Error("You must log in first");
  const response = await fetch(`${API_URL.replace(/\/$/, "")}/check-ins`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
    body: JSON.stringify({ eventId, code }),
  });
  const body = await response.json().catch(() => ({}));
  if (body && typeof body.result === "string") return body as CheckInResult;
  throw new Error(body?.error || `Check-in failed (${response.status})`);
}
