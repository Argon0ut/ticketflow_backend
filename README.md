# BiletFlow Backend

REST API for **BiletFlow**, a self-service event ticketing platform for Kazakhstan (SRS v0.3).
One FastAPI service serves the attendee/organizer web app, the platform admin portal and the
Event Admin mobile app used for check-in.

**Stack:** Python 3.12 · FastAPI · SQLAlchemy 2 + Alembic · PostgreSQL 17 · Celery + Redis ·
ReportLab (PDF tickets) · segno (QR codes) · Docker Compose · pytest · ruff

PostgreSQL was chosen for its transactions and row locks, which keep inventory, promo-code limits
and check-ins correct when many people act at the same moment.

## Contents

- [Features](#features)
- [Quick start (Docker)](#quick-start-docker)
- [Try the core flow](#try-the-core-flow)
- [Local development](#local-development)
- [Testing](#testing)
- [Configuration](#configuration)
- [Project layout](#project-layout)
- [API overview](#api-overview)
- [How it works](#how-it-works)
- [MVP scope](#mvp-scope)
- [Running on macOS without Docker](#running-on-macos-without-docker)
- [Troubleshooting](#troubleshooting)

## Features

**Attendees**
- Sign up with email, verify the address, sign in, reset a forgotten password.
- Browse and search public events (by text, category, city, date).
- Register for free tickets or buy paid ones, naming a different attendee per ticket if needed.
  A paid checkout holds the tickets for 15 minutes; they are issued only after the (simulated)
  payment succeeds, and a declined payment can be retried.
- Apply a promo code, or open a Campaign QR link that applies one automatically.
- Receive a confirmation email with print-ready PDF tickets (Kazakh, Russian or English).
- View orders and tickets, download PDFs, show the ticket QR code, cancel free registrations
  before the event, abandon an unpaid checkout, and read the event's refund policy.
- Open support cases from an event, order or ticket and chat with the organizer.

**Organizers**
- Create an organizer profile, then create, edit, preview, publish, unpublish, cancel and
  duplicate events (public, unlisted or private-by-link).
- Upload a cover image; set capacity and registration windows.
- Manage ticket types: quantity, sale window, per-order limit, hide without deleting.
- See attendees and orders, export attendees to CSV, cancel free registrations, refund paid
  orders in full. Cancelling an event refunds every paid order.
- Paid events (SRS 3.2): register payout details, then activate paid sales per event through a
  checklist (paid ticket type, identity and payout verification, terms, activation fee).
- Assign Event Admins (check-in staff) and decide who may undo check-ins.
- Run promo campaigns with codes and Campaign QR codes, and see per-campaign results.
- Analytics: capacity, sold/remaining, sales over time, by ticket type, by campaign, attendance,
  and revenue: gross sales, discounts, refunds, processing fees and estimated payout.
- Dashboard of upcoming / active / completed / cancelled events and a read-only activity timeline.

**Event Admins (mobile app)**
- See only assigned events, scan ticket QR codes, search attendees, check in manually,
  undo a check-in when permitted, and watch live attendance counts.
  Contract: [docs/STAFF_API.md](docs/STAFF_API.md).

**Platform admins**
- Overview counters; search users, events, orders and promo activity.
- Suspend or reinstate users and events (suspending an event stops registrations).
- Review reported events, handle escalated and organizer support cases, set user roles.
- Configure the activation fee and processing fee; inspect paid-sales activation records;
  suspend or resume paid sales; monitor payments, payment failures and refunds.
- Export events, orders and payments to CSV.

**Everyone:** in-app notifications plus email for registrations, payment failures, refunds,
paid-sales and payout status, event changes and cancellations, support replies and status changes.

## Quick start (Docker)

Requires Docker with Compose v2.

```bash
cp .env.example .env
docker compose up -d --build
docker compose exec api python -m app.cli seed
```

The API container runs database migrations on start. After `seed` you have demo data:

| Account | Role |
| --- | --- |
| `admin@biletflow.kz` | Platform admin |
| `organizer@biletflow.kz` | Organizer of "Almaty Developer Meetup" |
| `staff@biletflow.kz` | Event Admin for that event (cannot undo check-ins) |
| `attendee@biletflow.kz` | Attendee |

All passwords are `password123`. The seed also adds 12 showcase events (every category, five
cities, free and paid), so the event list looks full. Seeding again changes nothing.

Emulators have no camera. To check a ticket in by hand, print the newest paid ticket's QR payload
and type it into the check-in app: `docker compose exec api python -m app.cli last-qr`.

| Service | Address |
| --- | --- |
| API + Swagger UI | http://localhost:8010/docs |
| Health check | http://localhost:8010/health |
| Mailpit (every email sent) | http://localhost:8025 |
| PostgreSQL | `localhost:5440`, user/password/db `biletflow` |
| Redis | `localhost:6390` |

Useful commands:

```bash
docker compose ps                     # all services should be "healthy"
docker compose logs -f api worker     # follow logs
docker compose down                   # stop (data is kept in volumes)
docker compose down -v                # stop and delete all data
docker compose exec api python -m app.cli create-admin EMAIL PASSWORD "Full Name"
```

## Try the core flow

Open http://localhost:8010/docs, press **Authorize** and paste an `access_token` from
`POST /api/v1/auth/login`. Or from a shell:

```bash
API=http://localhost:8010/api/v1
token() { curl -s -X POST $API/auth/login -H 'Content-Type: application/json' \
  -d "{\"email\":\"$1\",\"password\":\"password123\"}" | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])'; }
ATTENDEE=$(token attendee@biletflow.kz); STAFF=$(token staff@biletflow.kz)

# 1. Find the event and its ticket type
EVENT=$(curl -s $API/events | python3 -c 'import sys,json;print(json.load(sys.stdin)["items"][0]["id"])')
TYPE=$(curl -s $API/events/$EVENT | python3 -c 'import sys,json;print(json.load(sys.stdin)["ticket_types"][0]["id"])')

# 2. Register (the confirmation email with the PDF appears in Mailpit)
curl -s -X POST $API/events/$EVENT/orders -H "Authorization: Bearer $ATTENDEE" \
  -H 'Content-Type: application/json' -d "{\"items\":[{\"ticket_type_id\":\"$TYPE\",\"quantity\":1}]}"

# 3. Scan the ticket as the Event Admin: "admitted", then "already_used"
QR=$(curl -s $API/me/tickets -H "Authorization: Bearer $ATTENDEE" | python3 -c 'import sys,json;print(json.load(sys.stdin)["items"][-1]["qr_payload"])')
curl -s -X POST $API/staff/events/$EVENT/scan -H "Authorization: Bearer $STAFF" \
  -H 'Content-Type: application/json' -d "{\"qr_payload\":\"$QR\"}"
```

The seed also creates **Almaty Jazz Night**, a paid event whose sales are already activated.
Ordering a paid ticket returns `pending_payment`; then
`POST /me/orders/{id}/pay` with `{"outcome": "approve"}` (or `"decline"`) completes the
simulated payment and issues the tickets.

## Local development

Run the API on your machine and only the infrastructure in Docker. Requires
[uv](https://docs.astral.sh/uv/).

```bash
uv sync                                        # creates .venv with all dependencies
cp .env.example .env
docker compose up -d postgres redis mailpit
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8010
uv run celery -A app.workers.celery_app worker --loglevel=info   # second terminal; sends emails (macOS: add --pool=solo)
uv run python -m app.cli seed
```

Stop the Docker `api` and `worker` containers first if they are running, since they use the same
port and queue.

After changing a model, create and review a migration:

```bash
uv run alembic revision --autogenerate -m "describe the change"
uv run alembic upgrade head
```

## Testing

```bash
docker compose up -d postgres          # tests need a real PostgreSQL
uv run pytest                          # 99 tests
uv run ruff check . && uv run ruff format --check .
uv run alembic check                   # models and migrations are in sync
```

Tests create and reset their own `biletflow_test` database, send email to an in-memory outbox and
run Celery tasks inline. They include concurrency tests: ten buyers racing for five free or five
paid tickets, several devices scanning the same ticket, and a cancellation racing a check-in.

GitHub Actions (`.github/workflows/ci.yml`) runs lint, the migration check and the tests on every
push and pull request.

## Configuration

Settings come from environment variables or `.env` (see `.env.example`). Docker Compose overrides
the connection settings inside containers.

| Variable | Default | Purpose |
| --- | --- | --- |
| `ENVIRONMENT` | `local` | Anything other than `local`/`test` requires real secrets |
| `DATABASE_URL` | `postgresql+psycopg://…@localhost:5440/biletflow` | Main database |
| `TEST_DATABASE_URL` | `…/biletflow_test` | Database used by pytest |
| `REDIS_URL` | `redis://localhost:6390/0` | Celery broker and rate limiter |
| `JWT_SECRET`, `TICKET_QR_SECRET` | dev values | Token and ticket-QR signing; 32+ chars in production |
| `ACCESS_TOKEN_TTL_MINUTES` / `REFRESH_TOKEN_TTL_DAYS` | `30` / `30` | Session lifetime |
| `WEB_BASE_URL` | `http://localhost:3000` | Frontend links in emails and campaign QR codes |
| `API_BASE_URL` | `http://localhost:8010` | Absolute URLs for PDFs, QR images, uploads |
| `CORS_ORIGINS` | `["http://localhost:3000"]` | Allowed browser origins (JSON list) |
| `EMAIL_BACKEND` | `smtp` | `smtp`, `console` (log only) or `memory` (tests) |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_STARTTLS` | Mailpit | Outgoing mail |
| `STORAGE_BACKEND` | `local` | `local` (served at `/media`) or `s3` with the `S3_*` variables |
| `CHECKOUT_HOLD_MINUTES` | `15` | How long an unpaid checkout holds its tickets |
| `RATE_LIMIT_ENABLED`, `RATE_LIMIT_ATTEMPTS`, `RATE_LIMIT_WINDOW_SECONDS` | `true`, `10`, `300` | Login/registration/reset throttling |
| `PDF_FONT_PATH`, `PDF_FONT_BOLD_PATH` | DejaVu Sans under `/usr/share/fonts/truetype/dejavu/` | Cyrillic-capable font for PDF tickets; see [macOS](#running-on-macos-without-docker) |

Host ports for Docker: `API_PORT` (8010), `POSTGRES_PORT` (5440), `REDIS_PORT` (6390),
`MAILPIT_UI_PORT` (8025), `MAILPIT_SMTP_PORT` (1025).

## Project layout

```
app/
  main.py        FastAPI app, routers, /health
  cli.py         create-admin, seed
  core/          config, database session, error format, security (JWT, argon2, QR signing),
                 auth dependencies, audit log, email, file storage, rate limit, CSV export
  models/        SQLAlchemy models (users, events, orders/tickets, campaigns, support, audit…)
  modules/       one package per feature: schemas.py, service.py (logic), router.py (HTTP)
    auth/  organizers/  events/  orders/  payments/  tickets/  campaigns/  staff/
    support/  notifications/  analytics/  admin/
  workers/       Celery app and tasks (emails, PDF tickets)
migrations/      Alembic migrations
tests/           pytest suite (runs against PostgreSQL)
docs/STAFF_API.md  contract for the Event Admin mobile app
```

## API overview

All routes are under `/api/v1`; the full interactive reference is at `/docs`. Authenticated
requests send `Authorization: Bearer <access_token>`. Errors always look like
`{"error": {"code": "sold_out", "message": "…"}}`, so clients should branch on `code`.

| Area | Routes | SRS |
| --- | --- | --- |
| Auth | `/auth/register`, `verify-email`, `login`, `refresh`, `logout`, `me`, `change-password`, `password-reset/*` | 4.1 |
| Organizer profile | `PUT /me/organizer-profile` (grants the organizer role), `GET/PUT /me/payout-account` | 4.1 |
| Public events | `GET /events`, `GET /events/{id}`, `POST /events/{id}/reports` | 4.2 |
| Organizer events | `/organizer/events` CRUD, `publish`, `unpublish`, `cancel`, `duplicate`, `cover` | 4.2, 4.16 |
| Ticket types | `/organizer/events/{id}/ticket-types` | 4.3 |
| Registration and checkout | `POST /events/{id}/orders/preview`, `POST /events/{id}/orders`, `POST /me/orders/{id}/pay` | 4.4, 4.6 |
| Paid sales activation | `GET /organizer/events/{id}/paid-sales`, `POST …/paid-sales/activate` | 3.2, 4.5 |
| My orders and tickets | `/me/orders`, `/me/tickets`, `…/pdf`, `…/qr.svg`, `…/cancel` | 4.7, 4.9 |
| Attendees and orders | `/organizer/events/{id}/attendees`, `attendees.csv`, `orders`, `orders/{id}/cancel`, `orders/{id}/refund` | 4.9 |
| Event Admins | `/organizer/events/{id}/staff` | 4.8 |
| Check-in app | `/staff/…` (see [docs/STAFF_API.md](docs/STAFF_API.md)) | 4.8 |
| Promo campaigns | `/organizer/events/{id}/campaigns` (+ `qr.svg`, `qr.png`), `GET /events/{id}/promo` | 4.14 |
| Analytics | `/organizer/events/{id}/analytics`, `/organizer/dashboard` | 4.15 |
| History | `/organizer/events/{id}/history` | 4.16 |
| Support | `/support/cases`, `/support/cases/{id}`, `/support/cases/{id}/messages` | 4.13 |
| Notifications | `/notifications`, `/notifications/{id}/read`, `/notifications/read-all` | 4.10 |
| Platform admin | `/admin/overview`, `users`, `events`, `reports`, `orders`, `campaigns`, `settings`, `activations`, `payments`, `refunds`, `events/{id}/paid-sales/suspend`, `resume`, `exports/*.csv` | 4.12 |

## How it works

- **No overselling.** Registering locks the event and ticket-type rows while it checks stock,
  capacity and promo limits, so simultaneous buyers are handled one at a time. The locks are
  `FOR NO KEY UPDATE`, which never blocks check-ins at the same event.
- **Checkout holds.** A paid order is created as `pending_payment` with `expires_at`; its units
  count as reserved until then, so stock is never sold twice. Holds lapse on their own (no cleanup
  job): an overdue checkout reads as `expired` and cannot be paid. Paying locks the event and the
  order, and tickets are created only after a successful payment.
- **Simulated payments.** No card data is collected. The client picks `approve` or `decline`, like
  a sandbox test card, and every attempt, decline and refund is stored with provider
  `biletflow_simulation` and returned with `simulated: true`, so it is never shown as a real
  transaction. Replacing `app/modules/payments/provider.py` is all a provider sandbox would need.
- **Tamper-resistant tickets.** The QR payload is `BFT1.<ticket_id>.<HMAC signature>`. The digital,
  emailed and printed copies share one ticket ID. Check-in is a conditional `UPDATE … WHERE
  status='valid'`, so a ticket admits exactly once. Cancelling an order locks its tickets, so a
  ticket used at the door cannot be cancelled afterwards.
- **Campaign QR codes** are blue and encode an event link with an opaque `?c=` token, never a
  price. The server computes every discount, and the scanner rejects campaign links.
- **Audit log.** Important actions (publishing, cancellations, ticket changes, promo changes,
  payments, payment failures, refunds, paid-sales activation and suspension, fee changes,
  check-ins and undos, support status changes) are written in the same transaction as the action.
  There is no API to edit or delete them.
- **Emails** are queued to the Celery worker only after the database commit, and written in the
  recipient's language. PDF tickets use DejaVu Sans so Kazakh and Russian text renders, and the
  QR stays scannable when printed in grayscale. If Redis is down, the request still succeeds and
  the failure is logged, but that email is not retried.
- **Security.** Passwords are hashed with argon2. Sessions can be revoked (logout, password change
  or reset, suspension). Login, registration and password reset are rate limited per email and IP.
  Uploads are checked by file signature, and CSV exports are protected against formula injection.
  The app refuses to start outside `local`/`test` with the default secrets.

## MVP scope

- **Payments are simulated**, as SRS 3.2 allows: activation fees, ticket payments, refunds and
  identity/payout verification move no real money. Payouts are shown as an estimate only.
  Refunds are full refunds; the processing fee is kept, as with real providers.
- **Per-ticket service fee:** not charged (SRS 3.3 leaves it for a later release).
- **Attendees need an account** to register (no guest checkout).
- **Not included (SRS bonus features):** assigned seating, calendar (.ics) export, GA4 analytics,
  offline scanning, support attachments.
- **File storage** defaults to a local Docker volume. MinIO images are no longer publicly
  pullable, so for S3 set `STORAGE_BACKEND=s3` and the `S3_*` variables for any S3-compatible
  provider.

## Running on macOS without Docker

Local development also works with Homebrew services instead of containers. Two things differ from
the Docker setup:

- **PDF fonts.** PDF tickets need a font with Cyrillic and Kazakh letters. The defaults point at
  the Linux DejaVu path that the Dockerfile installs. On macOS that file does not exist, the
  renderer falls back to Helvetica, and every Cyrillic character prints as a black box. Install
  DejaVu and point the settings at it:

  ```bash
  brew install --cask font-dejavu
  echo "PDF_FONT_PATH=$HOME/Library/Fonts/DejaVuSans.ttf" >> .env
  echo "PDF_FONT_BOLD_PATH=$HOME/Library/Fonts/DejaVuSans-Bold.ttf" >> .env
  ```

  Restart both the API (ticket and order PDF downloads) and the worker (emailed PDFs).
- **Celery worker.** The default `prefork` pool crashes on macOS with
  `ValueError: not enough values to unpack (expected 3, got 0)`, so no emails are sent. Use the
  solo pool:

  ```bash
  uv run celery -A app.workers.celery_app worker --loglevel=info --pool=solo
  ```

Infrastructure from Homebrew (`brew install postgresql redis mailpit`), matching `.env`:

```bash
createdb biletflow && createdb biletflow_test
redis-server --port 6390
mailpit --listen 127.0.0.1:8025 --smtp 127.0.0.1:1025
# .env: DATABASE_URL=postgresql+psycopg://localhost:5432/biletflow, SMTP_HOST=127.0.0.1
TEST_DATABASE_URL=postgresql+psycopg://localhost:5432/biletflow_test uv run pytest
```

`test_campaign_link_and_qr` expects the default `WEB_BASE_URL=http://localhost:3000`. If `.env`
sets another value (for example a LAN address for phone testing), run the tests with
`WEB_BASE_URL=http://localhost:3000`.

## Troubleshooting

- **Cyrillic shows as black boxes in PDF tickets:** the PDF font was not found; see
  [Running on macOS without Docker](#running-on-macos-without-docker).
- **Port already in use:** change `API_PORT`, `POSTGRES_PORT` etc. in `.env` and run
  `docker compose up -d` again.
- **No emails in Mailpit:** check `docker compose logs worker`; the worker must be healthy.
- **`uv run` exits with code 120 and no output** (seen with the snap package of uv): call the tools
  in the virtual environment directly, e.g. `.venv/bin/pytest`.
- **Tests fail to connect:** start PostgreSQL with `docker compose up -d postgres`, or set
  `TEST_DATABASE_URL`.
- **Start from a clean database:** `docker compose down -v && docker compose up -d --build`, then seed
  again.
