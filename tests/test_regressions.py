"""Regression tests for defects found in code review."""

import threading
import time
import uuid

from sqlalchemy import text, update

from app.core import email
from app.core.db import SessionLocal, utcnow
from app.core.errors import AppError
from app.core.security import ticket_qr_payload
from app.models import Event, Order, Ticket, TicketStatus, User
from app.modules.events.service import get_event
from app.modules.orders.service import cancel_order
from app.modules.staff.service import scan


def test_cancel_waits_for_concurrent_check_in(factory):
    """A check-in in flight while the order is cancelled must win: cancel then fails."""
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    attendee_user, attendee = factory.user()
    order_json = factory.register(attendee, event).json()
    ticket_id = uuid.UUID(order_json["tickets"][0]["id"])
    errors: list[str] = []

    with SessionLocal() as scanner:
        # The scanner has updated the ticket but not committed yet.
        scanner.execute(
            update(Ticket)
            .where(Ticket.id == ticket_id, Ticket.status == TicketStatus.VALID)
            .values(status=TicketStatus.CHECKED_IN, checked_in_at=utcnow())
        )

        def cancel() -> None:
            with SessionLocal() as session:
                order = session.get(Order, uuid.UUID(order_json["id"]))
                try:
                    cancel_order(
                        session, order, session.get(User, attendee_user.id), None, by_organizer=True
                    )
                except AppError as exc:
                    errors.append(exc.code)

        thread = threading.Thread(target=cancel)
        thread.start()
        time.sleep(0.5)  # let the cancel reach the ticket lock
        scanner.commit()
        thread.join()

    assert errors == ["ticket_checked_in"]
    with SessionLocal() as session:
        assert session.get(Ticket, ticket_id).status == TicketStatus.CHECKED_IN


def test_event_lock_does_not_block_scans(factory):
    """Registrations lock the event; scans at the same event must not wait for that lock."""
    _, organizer = factory.organizer()
    event_json = factory.event(organizer)
    _, attendee = factory.user()
    ticket_id = factory.register(attendee, event_json).json()["tickets"][0]["id"]
    event_id = uuid.UUID(event_json["id"])

    with SessionLocal() as holder, SessionLocal() as scanner:
        get_event(holder, event_id, lock=True)  # held until the end of the block
        scanner.execute(text("SET lock_timeout = '1s'"))
        organizer_user = scanner.get(User, scanner.get(Event, event_id).organizer_id)
        outcome, _, _ = scan(
            scanner,
            scanner.get(Event, event_id),
            organizer_user,
            ticket_qr_payload(uuid.UUID(ticket_id)),
            None,
        )
        assert outcome.value == "admitted"
        holder.rollback()


def test_broker_outage_after_commit_is_not_a_500(client, factory, monkeypatch):
    from app.workers import tasks

    def broker_down(*args, **kwargs):
        raise ConnectionError("redis unreachable")

    monkeypatch.setattr(tasks.send_order_tickets, "delay", broker_down)
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    _, attendee = factory.user()
    response = factory.register(attendee, event)
    assert response.status_code == 201
    assert len(response.json()["tickets"]) == 1


def test_repeated_ticket_type_items_issue_every_ticket(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    _, attendee = factory.user()
    tt = event["ticket_types"][0]["id"]
    body = {
        "items": [
            {
                "ticket_type_id": tt,
                "quantity": 2,
                "attendees": [
                    {"name": "A", "email": "a@example.com"},
                    {"name": "B", "email": "b@example.com"},
                ],
            },
            {"ticket_type_id": tt, "quantity": 3},
        ]
    }
    order = client.post(f"/api/v1/events/{event['id']}/orders", json=body, headers=attendee).json()
    assert order["items"][0]["quantity"] == 5
    assert len(order["tickets"]) == 5


def test_no_support_case_on_hidden_event(client, factory):
    _, organizer = factory.organizer()
    draft = factory.event(organizer, publish=False, title="Secret draft")
    _, stranger = factory.user()
    response = client.post(
        "/api/v1/support/cases",
        json={"category": "other", "subject": "Hello", "message": "x", "event_id": draft["id"]},
        headers=stranger,
    )
    assert response.status_code == 404


def test_analytics_rejects_out_of_range_dates(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    response = client.get(
        f"/api/v1/organizer/events/{event['id']}/analytics",
        params={"date_to": "9999-12-31"},
        headers=organizer,
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_date_range"


def test_organizer_keeps_own_staff_assignment(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    url = f"/api/v1/organizer/events/{event['id']}/staff"
    [own] = client.get(url, headers=organizer).json()
    response = client.delete(f"{url}/{own['id']}", headers=organizer)
    assert response.json()["error"]["code"] == "cannot_remove_organizer"


def test_password_reset_spends_all_pending_links(client, factory):
    user, _ = factory.user()
    for _ in range(2):
        client.post("/api/v1/auth/password-reset/request", json={"email": user.email})
    first, second = (m.body.split("token=")[1].split()[0] for m in email.outbox)
    body = {"token": second, "new_password": "brand-new-pw"}
    assert client.post("/api/v1/auth/password-reset/confirm", json=body).status_code == 204
    stale = client.post(
        "/api/v1/auth/password-reset/confirm", json={"token": first, "new_password": "other-pw-1"}
    )
    assert stale.json()["error"]["code"] == "invalid_token"
