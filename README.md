# BiletFlow Backend

REST API for BiletFlow, a self-service event ticketing platform for Kazakhstan (SRS v0.3).
One FastAPI service serves the web app, the admin portal and the Event Admin mobile app.

**Stack:** Python 3.12, FastAPI, SQLAlchemy 2 + Alembic, PostgreSQL, Celery + Redis, ReportLab
(PDF tickets), segno (QR codes), Docker Compose. Rationale: the team chose Python; PostgreSQL gives
row locks and transactions for atomic inventory, promo limits and check-ins.

## Quick start (Docker)

```bash
cp .env.example .env
docker compose up -d --build
docker compose exec api python -m app.cli seed     # demo accounts, password: password123
```

| Service | URL |
| --- | --- |
| API + Swagger UI | http://localhost:8010/docs |
| Mailpit (outgoing email) | http://localhost:8025 |
| PostgreSQL | localhost:5440 (`biletflow` / `biletflow`) |

Seeded accounts: `admin@`, `organizer@`, `staff@`, `attendee@biletflow.kz`. Host ports can be
changed with `API_PORT`, `POSTGRES_PORT`, `REDIS_PORT`, `MAILPIT_UI_PORT`, `MAILPIT_SMTP_PORT`.

Create a platform admin: `docker compose exec api python -m app.cli create-admin EMAIL PASSWORD "Name"`.

## Local development

```bash
uv sync
cp .env.example .env
docker compose up -d postgres redis mailpit
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8010
uv run celery -A app.workers.celery_app worker --loglevel=info   # emails
```

Tests need the Postgres container; they create and reset a `biletflow_test` database.

```bash
uv run pytest
uv run ruff check . && uv run ruff format .
uv run alembic revision --autogenerate -m "describe change"      # after changing models
```

## Layout

```
app/
  core/        config, db session, errors, security (JWT, argon2, ticket QR signing), deps,
               audit log, email, file storage
  models/      SQLAlchemy models
  modules/     one package per feature: schemas.py, service.py (logic), router.py (HTTP)
    auth/ organizers/ events/ orders/ tickets/ campaigns/ staff/ support/
    notifications/ analytics/ admin/
  workers/     Celery app and tasks (emails with PDF tickets)
  cli.py       create-admin, seed
migrations/    Alembic
tests/         pytest against a real Postgres
docs/          STAFF_API.md (mobile app contract)
```

## API overview

All routes are under `/api/v1`. Full reference: `/docs`. Errors are always
`{"error": {"code": "...", "message": "..."}}`, and clients should branch on `code`.

| Area | Routes | SRS |
| --- | --- | --- |
| Auth | `/auth/register`, `verify-email`, `login`, `refresh`, `logout`, `me`, `password-reset/*` | 4.1 |
| Organizer profile | `PUT /me/organizer-profile` (grants the organizer role) | 4.1 |
| Public events | `GET /events`, `GET /events/{id}`, `POST /events/{id}/reports` | 4.2 |
| Organizer events | `/organizer/events` CRUD, `publish`, `unpublish`, `cancel`, `duplicate`, `cover` | 4.2, 4.16 |
| Ticket types | `/organizer/events/{id}/ticket-types` | 4.3 |
| Registration | `POST /events/{id}/orders/preview`, `POST /events/{id}/orders` | 4.4 |
| My orders/tickets | `/me/orders`, `/me/tickets`, `.../pdf`, `.../qr.svg`, cancel | 4.7, 4.9 |
| Attendees & orders | `/organizer/events/{id}/attendees(.csv)`, `/orders`, cancel | 4.9 |
| Event admins | `/organizer/events/{id}/staff` | 4.8 |
| Check-in app | `/staff/...`, see [docs/STAFF_API.md](docs/STAFF_API.md) | 4.8 |
| Promo campaigns | `/organizer/events/{id}/campaigns` (+ `qr.svg`/`qr.png`), `GET /events/{id}/promo` | 4.14 |
| Analytics | `/organizer/events/{id}/analytics`, `/organizer/dashboard` | 4.15 |
| History | `/organizer/events/{id}/history` (read-only audit timeline) | 4.16 |
| Support | `/support/cases`, `/support/cases/{id}/messages` | 4.13 |
| Notifications | `/notifications`, `/notifications/{id}/read`, `/notifications/read-all` | 4.10 |
| Platform admin | `/admin/overview`, `users`, `events` (suspend), `reports`, `orders`, `campaigns`, `exports/*.csv` | 4.12 |

## Key behaviour

- **No overselling.** Registration locks the event and ticket-type rows (`SELECT … FOR UPDATE`)
  while it checks inventory, capacity and promo limits, so concurrent buyers are serialized.
- **Tamper-resistant tickets.** QR payload `BFT1.<ticket_id>.<HMAC>`; one ticket ID for the
  digital, emailed and printed copy. Check-in is a conditional `UPDATE`, so a ticket admits once.
- **Campaign QR codes** are links with an opaque `?c=` token (blue QR). The server computes every
  discount; the scanner rejects campaign links.
- **Audit log** entries are written in the same transaction as the action and cannot be edited
  through the API.
- **Emails** are sent by the Celery worker after the transaction commits, in the user's language
  (Kazakh, Russian, English). PDF tickets embed a Cyrillic font (DejaVu Sans). If Redis is down the
  request still succeeds and the failure is logged (the email is not retried).
- **Row locks** use `FOR NO KEY UPDATE`, so registrations and event edits never stall check-ins.
  Cancelling an order locks its tickets, so a ticket used at the door cannot be cancelled.
- **Hardening:** login, registration and password reset are rate limited per email and IP via
  Redis (fails open). Uploads are checked by file signature. CSV exports are protected against
  formula injection. Outside `ENVIRONMENT=local|test` the app refuses to start with the default
  `JWT_SECRET` / `TICKET_QR_SECRET`. `GET /health` also checks the database.

## MVP scope decisions

- **Payments are out of scope for this MVP** (team decision). Only free tickets can be created
  (`price` must be 0, else `paid_tickets_unavailable`). Paid-sales activation, checkout, refunds and
  payouts are not implemented. Prices, totals, discounts and the `refunded` ticket status are kept
  in the data model so payments can be added later. Note: SRS section 8 lists simulated payments as
  required, so confirm this with the course staff.
- **Attendees must have an account** to register.
- **Bonus features not included:** assigned seating, calendar (.ics) export, GA4 analytics,
  offline scanning, support attachments.
- **File storage:** `STORAGE_BACKEND=local` (Docker volume served at `/media`) by default;
  set `STORAGE_BACKEND=s3` with the `S3_*` variables for any S3-compatible provider.
