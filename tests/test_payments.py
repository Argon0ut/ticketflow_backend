"""Simulated payments: paid sales activation, checkout holds, refunds (SRS 3.2, 4.5, 4.6, 4.9)."""

import threading
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import update

from app.core import email
from app.core.db import SessionLocal, utcnow
from app.core.errors import AppError
from app.core.security import ticket_qr_payload
from app.models import Order, OrderStatus, Role, Ticket, User
from app.modules.orders.schemas import OrderIn, OrderItemIn
from app.modules.orders.service import create_order

PAYOUT = {
    "legal_name": "Aigerim Organizer IE",
    "tax_id": "900101300123",
    "bank_name": "Demo Bank",
    "iban": "kz86 125k zt50 0410 0100",
}


class PaidEvent:
    """A published event with a free "General" type and a paid "VIP" type."""

    def __init__(self, client, factory, *, quantity: int = 10, price: int = 5000) -> None:
        self.client = client
        _, self.organizer = factory.organizer()
        event = factory.event(self.organizer)
        self.id = event["id"]
        self.free_type_id = event["ticket_types"][0]["id"]
        response = client.post(
            f"/api/v1/organizer/events/{self.id}/ticket-types",
            json={"name": "VIP", "quantity": quantity, "price": price},
            headers=self.organizer,
        )
        assert response.status_code == 201, response.text
        self.vip_id = response.json()["id"]

    def activate(self, **body):
        self.client.put("/api/v1/me/payout-account", json=PAYOUT, headers=self.organizer)
        return self.client.post(
            f"/api/v1/organizer/events/{self.id}/paid-sales/activate",
            json={"accept_terms": True, **body},
            headers=self.organizer,
        )

    def buy(self, headers, quantity: int = 1, type_id: str | None = None, **extra):
        body = {"items": [{"ticket_type_id": type_id or self.vip_id, "quantity": quantity}]}
        return self.client.post(
            f"/api/v1/events/{self.id}/orders", json={**body, **extra}, headers=headers
        )

    def pay(self, headers, order_id: str, outcome: str = "approve"):
        return self.client.post(
            f"/api/v1/me/orders/{order_id}/pay", json={"outcome": outcome}, headers=headers
        )

    def vip_counts(self) -> dict:
        event = self.client.get(f"/api/v1/organizer/events/{self.id}", headers=self.organizer)
        return next(t for t in event.json()["ticket_types"] if t["id"] == self.vip_id)

    def analytics(self) -> dict:
        response = self.client.get(
            f"/api/v1/organizer/events/{self.id}/analytics", headers=self.organizer
        )
        return response.json()["revenue"]


@pytest.fixture
def paid(client, factory) -> PaidEvent:
    return PaidEvent(client, factory)


@pytest.fixture
def active(paid) -> PaidEvent:
    assert paid.activate().status_code == 200
    return paid


def _code(response) -> str:
    return response.json()["error"]["code"]


def _notifications(client, headers) -> list[str]:
    return [n["type"] for n in client.get("/api/v1/notifications", headers=headers).json()["items"]]


# ---------------------------------------------------------------- activation


def test_paid_tickets_need_activation(client, factory, paid):
    _, attendee = factory.user()
    assert _code(paid.buy(attendee)) == "paid_sales_inactive"

    status = client.get(f"/api/v1/organizer/events/{paid.id}/paid-sales", headers=paid.organizer)
    assert status.json()["status"] == "not_activated"
    assert status.json()["fee_amount"] == 5000
    assert status.json()["checklist"] == {
        "paid_ticket_type": True,
        "identity_verified": False,
        "payout_account": False,
        "terms_accepted": False,
        "fee_paid": False,
    }
    activate = f"/api/v1/organizer/events/{paid.id}/paid-sales/activate"
    response = client.post(activate, json={"accept_terms": True}, headers=paid.organizer)
    assert _code(response) == "payout_account_required"


def test_activation_flow(client, factory, paid):
    assert _code(paid.activate(accept_terms=False)) == "terms_not_accepted"

    declined = paid.activate(outcome="decline")
    assert declined.status_code == 402
    assert _code(declined) == "payment_declined"
    assert paid.vip_counts()["available"] == 10

    response = paid.activate()
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "active"
    assert all(data["checklist"].values())
    assert data["fee_payment"]["status"] == "succeeded"
    assert data["fee_payment"]["amount"] == 5000
    assert data["fee_payment"]["simulated"] is True
    assert data["fee_payment"]["provider"] == "biletflow_simulation"
    assert _code(paid.activate()) == "already_activated"

    public = client.get(f"/api/v1/events/{paid.id}").json()
    assert public["paid_sales_open"] is True
    assert all(t["on_sale"] for t in public["ticket_types"])

    # Activation applies only to the selected event.
    other = factory.event(paid.organizer, title="Second event")
    response = client.post(
        f"/api/v1/organizer/events/{other['id']}/ticket-types",
        json={"name": "Paid", "quantity": 5, "price": 1000},
        headers=paid.organizer,
    )
    _, attendee = factory.user()
    body = {"items": [{"ticket_type_id": response.json()["id"], "quantity": 1}]}
    blocked = client.post(f"/api/v1/events/{other['id']}/orders", json=body, headers=attendee)
    assert _code(blocked) == "paid_sales_inactive"


def test_activation_needs_a_paid_ticket_type(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    client.put("/api/v1/me/payout-account", json=PAYOUT, headers=organizer)
    response = client.post(
        f"/api/v1/organizer/events/{event['id']}/paid-sales/activate",
        json={"accept_terms": True},
        headers=organizer,
    )
    assert _code(response) == "no_paid_ticket_type"


def test_payout_account_is_validated_and_masked(client, factory):
    _, organizer = factory.organizer()
    url = "/api/v1/me/payout-account"
    assert client.get(url, headers=organizer).status_code == 404
    bad_iban = client.put(url, json={**PAYOUT, "iban": "DE89370400440532013000"}, headers=organizer)
    assert bad_iban.status_code == 422
    bad_tax_id = client.put(url, json={**PAYOUT, "tax_id": "12345"}, headers=organizer)
    assert bad_tax_id.status_code == 422

    data = client.put(url, json=PAYOUT, headers=organizer).json()
    assert data["iban_masked"] == "KZ86" + "•" * 12 + "0100"
    assert data["tax_id_masked"] == "•" * 8 + "0123"
    assert data["verified_at"] is not None
    assert "900101300123" not in str(data)

    _, attendee = factory.user()
    assert client.put(url, json=PAYOUT, headers=attendee).status_code == 403


# ---------------------------------------------------------------- checkout


def test_paid_checkout_issues_tickets_only_after_payment(client, factory, active):
    _, attendee = factory.user()
    response = active.buy(attendee, quantity=2)
    assert response.status_code == 201, response.text
    order = response.json()
    assert order["status"] == "pending_payment"
    assert order["total"] == 10_000
    assert order["tickets"] == []
    assert order["expires_at"] is not None
    assert order["payment"] is None
    counts = active.vip_counts()
    assert (counts["reserved"], counts["available"], counts["sold"]) == (2, 8, 0)
    pdf = client.get(f"/api/v1/me/orders/{order['id']}/pdf", headers=attendee)
    assert _code(pdf) == "no_tickets"

    email.outbox.clear()
    declined = active.pay(attendee, order["id"], "decline")
    assert declined.status_code == 402
    assert _code(declined) == "payment_declined"
    order = client.get(f"/api/v1/me/orders/{order['id']}", headers=attendee).json()
    assert order["status"] == "pending_payment"
    assert order["payment"]["status"] == "failed"
    assert order["tickets"] == []
    assert "payment_failed" in _notifications(client, attendee)
    assert len(email.outbox) == 1

    paid = active.pay(attendee, order["id"])
    assert paid.status_code == 200, paid.text
    order = paid.json()
    assert order["status"] == "confirmed"
    assert order["paid_at"] is not None
    assert order["payment"]["status"] == "succeeded"
    assert order["payment"]["amount"] == 10_000
    assert order["payment"]["simulated"] is True
    assert [t["status"] for t in order["tickets"]] == ["valid", "valid"]
    assert any(m.attachments for m in email.outbox)
    assert _code(active.pay(attendee, order["id"])) == "order_not_payable"

    counts = active.vip_counts()
    assert (counts["reserved"], counts["sold"]) == (0, 2)
    revenue = active.analytics()
    assert revenue["gross_sales"] == 10_000
    assert revenue["processing_fees"] == 250
    assert revenue["estimated_payout"] == 9_750


def test_expired_hold_releases_inventory(client, factory):
    event = PaidEvent(client, factory, quantity=2)
    assert event.activate().status_code == 200
    _, first = factory.user()
    _, second = factory.user()
    held = event.buy(first, quantity=2).json()
    assert _code(event.buy(second)) == "sold_out"

    with SessionLocal() as session:
        session.execute(
            update(Order)
            .where(Order.id == uuid.UUID(held["id"]))
            .values(expires_at=utcnow() - timedelta(seconds=1))
        )
        session.commit()

    assert event.buy(second).status_code == 201
    order = client.get(f"/api/v1/me/orders/{held['id']}", headers=first).json()
    assert order["status"] == "expired"

    # Status filters agree with the status the order reads as, before it is persisted.
    def filtered(status: str) -> list[str]:
        response = client.get(
            f"/api/v1/organizer/events/{event.id}/orders",
            params={"order_status": status},
            headers=event.organizer,
        )
        return [o["id"] for o in response.json()["items"]]

    assert held["id"] in filtered("expired")
    assert held["id"] not in filtered("pending_payment")

    # The platform admin order list applies the same rule.
    _, admin = factory.user("admin", Role.PLATFORM_ADMIN)

    def admin_filtered(status: str) -> list[str]:
        response = client.get(
            "/api/v1/admin/orders", params={"order_status": status}, headers=admin
        )
        assert response.status_code == 200, response.text
        return [o["id"] for o in response.json()["items"]]

    assert held["id"] in admin_filtered("expired")
    assert held["id"] not in admin_filtered("pending_payment")

    assert _code(event.pay(first, held["id"])) == "checkout_expired"
    with SessionLocal() as session:
        assert session.get(Order, uuid.UUID(held["id"])).status == OrderStatus.EXPIRED


def test_abandoned_checkout_releases_hold(client, factory, active):
    _, attendee = factory.user()
    order = active.buy(attendee).json()
    response = client.post(f"/api/v1/me/orders/{order['id']}/cancel", json={}, headers=attendee)
    assert response.json()["status"] == "cancelled"
    assert active.vip_counts()["reserved"] == 0
    assert _code(active.pay(attendee, order["id"])) == "order_not_payable"


def test_full_discount_skips_payment(client, factory, active):
    response = client.post(
        f"/api/v1/organizer/events/{active.id}/campaigns",
        json={"name": "Press", "code": "PRESS", "discount_type": "percent", "discount_value": 100},
        headers=active.organizer,
    )
    assert response.status_code == 201, response.text
    _, attendee = factory.user()
    order = active.buy(attendee, promo_code="PRESS").json()
    assert order["total"] == 0
    assert order["status"] == "confirmed"
    assert len(order["tickets"]) == 1


def test_concurrent_paid_checkouts_never_oversell(factory, client):
    """Ten buyers race for five paid tickets; exactly five checkouts hold one each."""
    event = PaidEvent(client, factory, quantity=5)
    assert event.activate().status_code == 200
    buyers = [factory.user()[0].id for _ in range(10)]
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
                    uuid.UUID(event.id),
                    OrderIn(items=[OrderItemIn(ticket_type_id=event.vip_id, quantity=1)]),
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
    assert event.vip_counts()["reserved"] == 5


# ---------------------------------------------------------------- refunds


def test_organizer_refund_invalidates_tickets(client, factory, active):
    _, attendee = factory.user()
    order = active.buy(attendee).json()
    order = active.pay(attendee, order["id"]).json()
    ticket_id = order["tickets"][0]["id"]

    cancel = client.post(f"/api/v1/me/orders/{order['id']}/cancel", json={}, headers=attendee)
    assert _code(cancel) == "refund_required"

    email.outbox.clear()
    refund_url = f"/api/v1/organizer/events/{active.id}/orders/{order['id']}/refund"
    response = client.post(
        refund_url, json={"reason": "Duplicate purchase"}, headers=active.organizer
    )
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == "refunded"
    assert data["refund"]["amount"] == 5000
    assert data["refund"]["simulated"] is True
    assert [t["status"] for t in data["tickets"]] == ["refunded"]
    assert _notifications(client, attendee)[0] == "refund_completed"
    assert len(email.outbox) == 1
    assert _code(client.post(refund_url, json={}, headers=active.organizer)) == "order_refunded"

    scan = client.post(
        f"/api/v1/staff/events/{active.id}/scan",
        json={"qr_payload": ticket_qr_payload(uuid.UUID(ticket_id)), "gate": "Main"},
        headers=active.organizer,
    )
    assert scan.json()["result"] == "refunded"

    revenue = active.analytics()
    assert (revenue["gross_sales"], revenue["refunds"], revenue["net_revenue"]) == (5000, 5000, 0)
    assert active.vip_counts()["refunded"] == 1

    free = active.buy(attendee, type_id=active.free_type_id).json()
    free_refund = f"/api/v1/organizer/events/{active.id}/orders/{free['id']}/refund"
    assert _code(client.post(free_refund, json={}, headers=active.organizer)) == (
        "nothing_to_refund"
    )


def test_attendee_cannot_refund(client, factory, active):
    _, attendee = factory.user()
    order = active.buy(attendee).json()
    active.pay(attendee, order["id"])
    response = client.post(
        f"/api/v1/organizer/events/{active.id}/orders/{order['id']}/refund",
        json={},
        headers=attendee,
    )
    assert response.status_code == 403


def test_cancelling_event_refunds_paid_orders(client, factory, active):
    _, buyer = factory.user()
    paid_order = active.buy(buyer).json()
    active.pay(buyer, paid_order["id"])
    free_order = active.buy(buyer, type_id=active.free_type_id).json()
    pending_order = active.buy(buyer).json()

    response = client.post(
        f"/api/v1/organizer/events/{active.id}/cancel",
        json={"reason": "Venue closed"},
        headers=active.organizer,
    )
    assert response.status_code == 200, response.text

    def status(order):
        return client.get(f"/api/v1/me/orders/{order['id']}", headers=buyer).json()["status"]

    assert status(paid_order) == "refunded"
    assert status(free_order) == "cancelled"
    assert status(pending_order) == "cancelled"
    with SessionLocal() as session:
        assert {t.status for t in session.query(Ticket)} == {"refunded", "cancelled"}


# ---------------------------------------------------------------- platform admin


def test_admin_settings_and_paid_sales_suspension(client, factory, paid):
    _, admin = factory.user("admin", Role.PLATFORM_ADMIN)
    assert client.get("/api/v1/admin/settings", headers=paid.organizer).status_code == 403
    response = client.put(
        "/api/v1/admin/settings",
        json={"activation_fee": 0, "processing_fee_bps": 100},
        headers=admin,
    )
    assert response.status_code == 200, response.text
    assert client.get("/api/v1/admin/settings", headers=admin).json()["processing_fee_bps"] == 100

    activation = paid.activate().json()
    assert activation["status"] == "active"
    assert activation["fee_payment"] is None  # a zero fee charges nothing

    _, attendee = factory.user()
    pending = paid.buy(attendee).json()
    suspend = client.post(
        f"/api/v1/admin/events/{paid.id}/paid-sales/suspend",
        json={"reason": "Suspected fraud"},
        headers=admin,
    )
    assert suspend.json()["status"] == "suspended"
    assert _code(paid.buy(attendee)) == "paid_sales_suspended"
    assert _code(paid.pay(attendee, pending["id"])) == "paid_sales_suspended"
    assert paid.buy(attendee, type_id=paid.free_type_id).status_code == 201
    public = client.get(f"/api/v1/events/{paid.id}").json()
    assert public["paid_sales_open"] is False

    activations = client.get("/api/v1/admin/activations?status=suspended", headers=admin).json()
    assert [a["event_id"] for a in activations["items"]] == [paid.id]

    resume = client.post(f"/api/v1/admin/events/{paid.id}/paid-sales/resume", headers=admin)
    assert resume.json()["status"] == "active"
    order = paid.pay(attendee, pending["id"]).json()
    assert order["status"] == "confirmed"
    assert client.get("/api/v1/admin/overview", headers=admin).json()["paid_sales_active"] == 1
    # 1 % of 5000.
    assert paid.analytics()["processing_fees"] == 50


def test_admin_monitors_payments_and_refunds(client, factory, active):
    _, admin = factory.user("admin", Role.PLATFORM_ADMIN)
    _, attendee = factory.user()
    order = active.buy(attendee).json()
    active.pay(attendee, order["id"], "decline")
    active.pay(attendee, order["id"])
    client.post(
        f"/api/v1/organizer/events/{active.id}/orders/{order['id']}/refund",
        json={},
        headers=active.organizer,
    )

    failed = client.get("/api/v1/admin/payments?status=failed", headers=admin).json()
    assert failed["total"] == 1
    assert failed["items"][0]["kind"] == "order"
    kinds = client.get("/api/v1/admin/payments?kind=activation_fee", headers=admin).json()
    assert kinds["total"] == 1
    refunds = client.get("/api/v1/admin/refunds", headers=admin).json()
    assert refunds["items"][0]["amount"] == 5000
    overview = client.get("/api/v1/admin/overview", headers=admin).json()
    assert (overview["payments_failed"], overview["refunds"]) == (1, 1)
    csv = client.get("/api/v1/admin/exports/payments.csv", headers=admin)
    assert csv.text.count("biletflow_simulation") == 3


def test_ticket_type_with_unpaid_checkout_cannot_be_deleted(client, factory, active):
    """A held checkout has order lines but no tickets yet; deleting its type is refused."""
    _, attendee = factory.user()
    assert active.buy(attendee).status_code == 201
    url = f"/api/v1/organizer/events/{active.id}/ticket-types/{active.vip_id}"
    response = client.delete(url, headers=active.organizer)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ticket_type_in_use"
