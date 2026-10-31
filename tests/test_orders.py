import threading
import uuid
from datetime import timedelta

from app.core import email
from app.core.db import SessionLocal, utcnow
from app.core.errors import AppError
from app.models import Ticket, User
from app.modules.orders.schemas import OrderIn, OrderItemIn
from app.modules.orders.service import create_order


def test_free_registration_issues_tickets(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    user, attendee = factory.user()
    email.outbox.clear()

    response = factory.register(attendee, event, quantity=2)
    assert response.status_code == 201
    order = response.json()
    assert order["status"] == "confirmed"
    assert order["total"] == 0
    assert len(order["tickets"]) == 2
    assert order["tickets"][0]["attendee_email"] == user.email

    [confirmation] = email.outbox
    assert confirmation.to == user.email
    [pdf] = confirmation.attachments
    assert pdf.content.startswith(b"%PDF")

    attendees = client.get(f"/api/v1/organizer/events/{event['id']}/attendees", headers=organizer)
    assert attendees.json()["total"] == 2
    page = client.get(f"/api/v1/events/{event['id']}").json()
    assert page["ticket_types"][0]["available"] == 98


def test_named_attendees(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    _, attendee = factory.user()
    body = {
        "items": [
            {
                "ticket_type_id": event["ticket_types"][0]["id"],
                "quantity": 2,
                "attendees": [
                    {"name": "Asel", "email": "asel@example.com"},
                    {"name": "Bek", "email": "bek@example.com"},
                ],
            }
        ]
    }
    order = client.post(f"/api/v1/events/{event['id']}/orders", json=body, headers=attendee).json()
    assert sorted(t["attendee_name"] for t in order["tickets"]) == ["Asel", "Bek"]

    body["items"][0]["quantity"] = 3
    response = client.post(f"/api/v1/events/{event['id']}/orders", json=body, headers=attendee)
    assert response.json()["error"]["code"] == "attendees_mismatch"


def test_my_tickets_pdf_and_qr(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    _, attendee = factory.user()
    factory.register(attendee, event)

    tickets = client.get("/api/v1/me/tickets", headers=attendee).json()["items"]
    ticket = tickets[0]
    assert ticket["qr_payload"].startswith(f"BFT1.{ticket['id']}.")
    pdf = client.get(f"/api/v1/me/tickets/{ticket['id']}/pdf", headers=attendee)
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF")
    svg = client.get(f"/api/v1/me/tickets/{ticket['id']}/qr.svg", headers=attendee)
    assert svg.headers["content-type"].startswith("image/svg+xml")

    _, stranger = factory.user()
    assert client.get(f"/api/v1/me/tickets/{ticket['id']}", headers=stranger).status_code == 404


def test_order_limits(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer, quantity=3)
    _, attendee = factory.user()
    assert factory.register(attendee, event, quantity=11).json()["error"]["code"] == (
        "order_limit_exceeded"
    )
    assert factory.register(attendee, event, quantity=4).json()["error"]["code"] == "sold_out"
    assert factory.register(attendee, event, quantity=3).status_code == 201
    assert factory.register(attendee, event).json()["error"]["code"] == "sold_out"


def test_event_capacity_applies_across_ticket_types(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer, capacity=2)
    _, attendee = factory.user()
    assert factory.register(attendee, event, quantity=2).status_code == 201
    response = factory.register(attendee, event)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "sold_out"


def test_registration_window(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(
        organizer, registration_opens_at=(utcnow() + timedelta(days=1)).isoformat()
    )
    _, attendee = factory.user()
    assert factory.register(attendee, event).json()["error"]["code"] == "registration_closed"


def test_unpublished_event_rejects_registration(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    client.post(f"/api/v1/organizer/events/{event['id']}/unpublish", headers=organizer)
    _, attendee = factory.user()
    assert factory.register(attendee, event).status_code == 404


def test_attendee_cancels_own_order(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer, quantity=1)
    _, attendee = factory.user()
    order = factory.register(attendee, event).json()
    response = client.post(f"/api/v1/me/orders/{order['id']}/cancel", json={}, headers=attendee)
    assert response.json()["status"] == "cancelled"
    # The seat is free again.
    _, other = factory.user()
    assert factory.register(other, event).status_code == 201
    again = client.post(f"/api/v1/me/orders/{order['id']}/cancel", json={}, headers=attendee)
    assert again.json()["error"]["code"] == "order_cancelled"


def test_organizer_cancels_order_and_attendee_is_notified(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    _, attendee = factory.user()
    order = factory.register(attendee, event).json()
    email.outbox.clear()
    response = client.post(
        f"/api/v1/organizer/events/{event['id']}/orders/{order['id']}/cancel",
        json={"reason": "Duplicate registration"},
        headers=organizer,
    )
    assert response.json()["status"] == "cancelled"
    assert len(email.outbox) == 1
    history = client.get(
        f"/api/v1/organizer/events/{event['id']}/history",
        params={"action": "order_cancelled"},
        headers=organizer,
    ).json()
    assert history["total"] == 1


def test_concurrent_registrations_never_oversell(factory):
    """Ten buyers race for five tickets; exactly five orders succeed."""
    _, organizer = factory.organizer()
    event = factory.event(organizer, quantity=5)
    buyers = [factory.user()[0].id for _ in range(10)]
    ticket_type_id = uuid.UUID(event["ticket_types"][0]["id"])
    results: list[str] = []
    barrier = threading.Barrier(len(buyers))

    def buy(user_id: uuid.UUID) -> None:
        with SessionLocal() as session:
            user = session.get(User, user_id)
            barrier.wait()
            try:
                create_order(
                    session,
                    user,
                    uuid.UUID(event["id"]),
                    OrderIn(items=[OrderItemIn(ticket_type_id=ticket_type_id, quantity=1)]),
                )
                results.append("ok")
            except AppError as exc:
                results.append(exc.code)

    threads = [threading.Thread(target=buy, args=(b,)) for b in buyers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results.count("ok") == 5
    assert results.count("sold_out") == 5
    with SessionLocal() as session:
        assert session.query(Ticket).count() == 5
