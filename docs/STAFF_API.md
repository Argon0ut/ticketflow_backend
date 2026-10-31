# Staff API (Event Admin app)

The contract the BiletFlow Event Admin mobile app (React Native) uses to verify tickets and check
attendees in (SRS 4.8). Implemented in `app/modules/staff/`, tested in `tests/test_staff.py`.

- Base path: `/api/v1`. JSON only, snake_case fields, timestamps in RFC 3339 UTC.
- Auth: `Authorization: Bearer <access_token>`.
- Errors: HTTP status plus `{"error": {"code": "<code>", "message": "<text>"}}`. The app reads `code`.

| Code | Status | Meaning |
| --- | --- | --- |
| `invalid_credentials` | 401 | Wrong email or password (login only) |
| `account_suspended` | 403 | Account suspended by a platform admin (login only) |
| `too_many_requests` | 429 | Too many login attempts for this email from this device; wait a few minutes |
| `forbidden_role` | 403 | Account is neither an organizer nor assigned to any event (`/staff/*`) |
| `unauthorized` | 401 | Missing, invalid or expired token, or the session was logged out. The app signs out |
| `forbidden` | 403 | Not assigned to the event, or missing a permission (e.g. undo) |
| `not_found` | 404 | Event or ticket does not exist in this event |
| `not_checked_in` | 409 | Undo requested for a ticket that is not checked in |
| `validation_error` | 422 | Malformed body; `error.details` lists the fields |

## Auth

| Method | Path | Body | Response |
| --- | --- | --- | --- |
| POST | `/auth/login` | `{email, password}` | `Session` |
| POST | `/auth/refresh` | `{refresh_token}` | `Session` (the old refresh token stops working) |
| GET | `/auth/me` | | `User` |
| POST | `/auth/logout` | | 204 (ends the session; its access token stops working) |

`/auth/login` is shared with the web app, so it accepts any account. The role check happens on
`/staff/*`, which returns `403 forbidden_role` for accounts with no organizer role and no staff
assignment.

## Staff endpoints

Every `/staff/events/:event_id/...` route checks that the caller has a staff assignment for that
event; otherwise `403 forbidden`. Organizers are assigned to their own events automatically
(with undo permission). Organizers add more staff with `POST /organizer/events/:id/staff`.

| Method | Path | Response |
| --- | --- | --- |
| GET | `/staff/events` | `StaffEvent[]`: assigned events only, sorted by `starts_at` |
| GET | `/staff/events/:event_id` | `StaffEvent` |
| GET | `/staff/events/:event_id/stats` | `EventStats` |
| POST | `/staff/events/:event_id/scan` | `ScanResult`. Body `{qr_payload, gate?}` |
| GET | `/staff/events/:event_id/attendees?q=` | `Ticket[]`: matches name, email, ticket ID prefix; max 50 |
| GET | `/staff/events/:event_id/tickets/:ticket_id` | `Ticket` |
| POST | `/staff/events/:event_id/tickets/:ticket_id/check-in` | `ScanResult` (manual check-in). Optional body `{gate}` |
| POST | `/staff/events/:event_id/tickets/:ticket_id/undo-check-in` | `Ticket`. Needs `can_undo_check_in` |

`stats.registered` counts tickets that are not cancelled or refunded.

## Scan rules (server-side, in this order)

1. Payload is an `http(s)` link with a campaign token (`?c=`): `campaign_qr`. Never admit (SRS 4.14).
2. Payload is not `BFT1.<ticket_id>.<sig>`, the ticket is unknown, or the HMAC-SHA256 signature
   does not match: `invalid`.
3. Ticket belongs to a different event: `wrong_event` (no ticket data is returned).
4. Status `cancelled` → `cancelled`. Status `refunded` → `refunded`.
5. Atomic check-in: `UPDATE tickets SET status='checked_in' ... WHERE id=? AND event_id=? AND
   status='valid' RETURNING id`. One row: insert a `check_in_records` row (staff user, gate) and an
   audit-log entry in the same transaction, return `admitted`. Zero rows: `already_used` with the
   latest check-in record as `previous_check_in`.

Undo sets the ticket back to `valid`, clears `checked_in_at`, appends an `undo` record and writes
to the event's audit log.

## Ticket QR payload

`BFT1.<ticket_id>.<base32(hmac_sha256(TICKET_QR_SECRET, ticket_id))[:16]>`

`ticket_id` is the lowercase UUID. The digital ticket (`qr_payload` in `GET /me/tickets`), the
emailed PDF and the printed PDF all encode the same payload. The app never sees the secret.

## Shapes

```ts
type Session = {
  access_token: string; refresh_token: string; token_type: "bearer";
  expires_at: string; user: User;
};
type User = {
  id: string; email: string; full_name: string; phone: string | null;
  locale: "kk" | "ru" | "en";
  roles: ("attendee" | "organizer" | "platform_admin" | "event_admin")[];
  email_verified: boolean; created_at: string;
};
type StaffEvent = {
  id: string; title: string; starts_at: string; ends_at: string; timezone: string;
  venue_name: string; venue_address: string; venue_city: string; cover_image_url: string | null;
  status: "draft" | "published" | "cancelled";
  phase: "draft" | "upcoming" | "active" | "completed" | "cancelled";
  can_undo_check_in: boolean;
};
type EventStats = {
  registered: number; checked_in: number; remaining: number; check_in_percentage: number;
};
type Ticket = {
  id: string; event_id: string; order_id: string; ticket_type_id: string; ticket_type_name: string;
  attendee_name: string; attendee_email: string;
  status: "valid" | "checked_in" | "cancelled" | "refunded";
  issued_at: string; checked_in_at: string | null; seat: null;
};
type CheckInRecord = {
  id: string; action: "check_in" | "undo"; staff_user_id: string; staff_name: string;
  gate: string | null; created_at: string;
};
type ScanResult = {
  result: "admitted" | "already_used" | "invalid" | "wrong_event" | "cancelled" | "refunded"
        | "campaign_qr";
  message: string; ticket: Ticket | null; previous_check_in: CheckInRecord | null;
  stats: EventStats; meta: { duration_ms: number };
};
```

The app has no CORS needs (native). Use HTTPS in every non-local environment.
