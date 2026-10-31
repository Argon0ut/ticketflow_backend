"""The Event Admin app contract: /api/v1/staff/..."""

import threading
import uuid

import pytest

from app.core.db import SessionLocal
from app.core.security import ticket_qr_payload
from app.models import Event, User
from app.modules.staff.service import scan


@pytest.fixture
def setup(client, factory):
    organizer_user, organizer = factory.organizer()
    event = factory.event(organizer)
    staff_user, staff = factory.user("staff")
    client.post(
        f"/api/v1/organizer/events/{event['id']}/staff",
        json={"email": staff_user.email},
        headers=organizer,
    )
    _, attendee = factory.user("attendee")
    order = factory.register(attendee, event, quantity=2).json()
    tickets = order["tickets"]
    base = f"/api/v1/staff/events/{event['id']}"
    return {
        "event": event,
        "organizer": organizer,
        "staff": staff,
        "staff_user": staff_user,
        "attendee": attendee,
        "order": order,
        "tickets": tickets,
        "base": base,
    }


def _scan(client, s, payload, headers=None):
    return client.post(
        f"{s['base']}/scan",
        json={"qr_payload": payload, "gate": "North"},
        headers=headers or s["staff"],
    )


def test_attendee_without_role_is_rejected(client, setup):
    response = client.get("/api/v1/staff/events", headers=setup["attendee"])
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_role"


def test_unassigned_event_is_forbidden(client, factory, setup):
    _, other_org = factory.organizer()
    other = factory.event(other_org)
    response = client.get(f"/api/v1/staff/events/{other['id']}", headers=setup["staff"])
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"
    missing = client.get(f"/api/v1/staff/events/{uuid.uuid4()}", headers=setup["staff"])
    assert missing.json()["error"]["code"] == "not_found"


def test_assigned_events_only(client, setup):
    events = client.get("/api/v1/staff/events", headers=setup["staff"]).json()
    assert [e["id"] for e in events] == [setup["event"]["id"]]
    assert events[0]["can_undo_check_in"] is False
    assert "event_admin" in client.get("/api/v1/auth/me", headers=setup["staff"]).json()["roles"]


def test_scan_admits_once(client, setup):
    ticket = setup["tickets"][0]
    payload = ticket_qr_payload(uuid.UUID(ticket["id"]))

    first = _scan(client, setup, payload).json()
    assert first["result"] == "admitted"
    assert first["ticket"]["status"] == "checked_in"
    assert first["stats"] == {
        "registered": 2,
        "checked_in": 1,
        "remaining": 1,
        "check_in_percentage": 50.0,
    }
    assert first["meta"]["duration_ms"] >= 0

    second = _scan(client, setup, payload).json()
    assert second["result"] == "already_used"
    assert second["previous_check_in"]["gate"] == "North"
    assert second["previous_check_in"]["staff_name"] == setup["staff_user"].full_name


def test_scan_rejections(client, factory, setup):
    ticket_id = setup["tickets"][0]["id"]
    assert _scan(client, setup, "hello").json()["result"] == "invalid"
    assert _scan(client, setup, f"BFT1.{ticket_id}.AAAAAAAAAAAAAAAA").json()["result"] == "invalid"
    assert _scan(client, setup, ticket_qr_payload(uuid.uuid4())).json()["result"] == "invalid"

    campaign = client.post(
        f"/api/v1/organizer/events/{setup['event']['id']}/campaigns",
        json={"name": "Flyer", "discount_type": "fixed", "discount_value": 500},
        headers=setup["organizer"],
    ).json()
    result = _scan(client, setup, campaign["link"]).json()
    assert result["result"] == "campaign_qr"
    assert result["ticket"] is None

    other = factory.event(setup["organizer"])
    _, attendee = factory.user()
    foreign = factory.register(attendee, other).json()["tickets"][0]
    wrong = _scan(client, setup, ticket_qr_payload(uuid.UUID(foreign["id"]))).json()
    assert wrong["result"] == "wrong_event"
    assert wrong["ticket"] is None


def test_cancelled_ticket(client, setup):
    client.post(
        f"/api/v1/me/orders/{setup['order']['id']}/cancel", json={}, headers=setup["attendee"]
    )
    payload = ticket_qr_payload(uuid.UUID(setup["tickets"][0]["id"]))
    result = _scan(client, setup, payload).json()
    assert result["result"] == "cancelled"
    assert result["stats"]["registered"] == 0


def test_manual_check_in_and_undo(client, setup):
    ticket_id = setup["tickets"][0]["id"]
    url = f"{setup['base']}/tickets/{ticket_id}"
    assert client.post(f"{url}/check-in", headers=setup["staff"]).json()["result"] == "admitted"

    denied = client.post(f"{url}/undo-check-in", headers=setup["staff"])
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "forbidden"

    undone = client.post(f"{url}/undo-check-in", headers=setup["organizer"]).json()
    assert undone["status"] == "valid"
    assert undone["checked_in_at"] is None
    again = client.post(f"{url}/undo-check-in", headers=setup["organizer"])
    assert again.json()["error"]["code"] == "not_checked_in"

    history = client.get(
        f"/api/v1/organizer/events/{setup['event']['id']}/history",
        params={"action": ["check_in", "check_in_undone"]},
        headers=setup["organizer"],
    ).json()
    assert [e["action"] for e in history["items"]] == ["check_in_undone", "check_in"]


def test_ticket_lookup_and_search(client, factory, setup):
    ticket = setup["tickets"][0]
    response = client.get(f"{setup['base']}/tickets/{ticket['id']}", headers=setup["staff"])
    assert response.json()["attendee_name"] == ticket["attendee_name"]
    assert (
        client.get(f"{setup['base']}/tickets/{uuid.uuid4()}", headers=setup["staff"]).status_code
        == 404
    )

    by_name = client.get(
        f"{setup['base']}/attendees",
        params={"q": ticket["attendee_name"][:5]},
        headers=setup["staff"],
    ).json()
    assert len(by_name) == 2
    by_id = client.get(
        f"{setup['base']}/attendees", params={"q": ticket["id"][:8]}, headers=setup["staff"]
    ).json()
    assert [t["id"] for t in by_id] == [ticket["id"]]
    assert client.get(f"{setup['base']}/stats", headers=setup["staff"]).json()["registered"] == 2


def test_concurrent_scans_admit_once(setup):
    ticket_id = uuid.UUID(setup["tickets"][0]["id"])
    event_id = uuid.UUID(setup["event"]["id"])
    staff_id = setup["staff_user"].id
    payload = ticket_qr_payload(ticket_id)
    results: list[str] = []
    barrier = threading.Barrier(6)

    def run() -> None:
        with SessionLocal() as session:
            event = session.get(Event, event_id)
            user = session.get(User, staff_id)
            barrier.wait()
            outcome, _, _ = scan(session, event, user, payload, None)
            results.append(outcome.value)

    threads = [threading.Thread(target=run) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count("admitted") == 1
    assert results.count("already_used") == 5


def test_logout_signs_staff_out(client, setup):
    assert client.post("/api/v1/auth/logout", headers=setup["staff"]).status_code == 204
    response = client.get("/api/v1/staff/events", headers=setup["staff"])
    assert response.json()["error"]["code"] == "unauthorized"
