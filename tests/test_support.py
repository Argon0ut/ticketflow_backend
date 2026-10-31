import pytest

from app.models import Role


@pytest.fixture
def ctx(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    _, attendee = factory.user()
    order = factory.register(attendee, event).json()
    return {"organizer": organizer, "attendee": attendee, "event": event, "order": order}


def _open(client, headers, **body):
    payload = {"category": "ticket_delivery", "subject": "No email", "message": "Help", **body}
    return client.post("/api/v1/support/cases", json=payload, headers=headers)


def test_case_context_from_ticket(client, ctx):
    ticket = ctx["order"]["tickets"][0]
    case = _open(client, ctx["attendee"], ticket_id=ticket["id"]).json()
    assert case["ticket_id"] == ticket["id"]
    assert case["order_id"] == ctx["order"]["id"]
    assert case["event_id"] == ctx["event"]["id"]
    assert case["status"] == "open"
    assert case["messages"][0]["body"] == "Help"


def test_attendee_case_needs_context(client, ctx):
    assert _open(client, ctx["attendee"]).json()["error"]["code"] == "event_required"


def test_cannot_reference_someone_elses_order(client, factory, ctx):
    _, stranger = factory.user()
    response = _open(client, stranger, order_id=ctx["order"]["id"])
    assert response.status_code == 404


def test_conversation_and_status(client, factory, ctx):
    case = _open(client, ctx["attendee"], event_id=ctx["event"]["id"]).json()
    url = f"/api/v1/support/cases/{case['id']}"

    handling = client.get(
        "/api/v1/support/cases", params={"scope": "handling"}, headers=ctx["organizer"]
    )
    assert [c["id"] for c in handling.json()["items"]] == [case["id"]]

    reply = client.post(
        f"{url}/messages", json={"body": "Resent it"}, headers=ctx["organizer"]
    ).json()
    assert reply["from_staff"] is True

    updated = client.patch(
        url, json={"status": "waiting_for_customer"}, headers=ctx["organizer"]
    ).json()
    assert updated["status"] == "waiting_for_customer"
    types = [
        n["type"]
        for n in client.get("/api/v1/notifications", headers=ctx["attendee"]).json()["items"]
    ]
    assert "support_reply" in types and "support_status" in types

    # The customer's reply moves the case back into the queue.
    client.post(f"{url}/messages", json={"body": "Still nothing"}, headers=ctx["attendee"])
    assert client.get(url, headers=ctx["attendee"]).json()["status"] == "open"

    # Requesters cannot change status; strangers cannot see the case.
    denied = client.patch(url, json={"status": "resolved"}, headers=ctx["attendee"])
    assert denied.status_code == 403
    _, stranger = factory.user()
    assert client.get(url, headers=stranger).status_code == 404

    history = client.get(
        f"/api/v1/organizer/events/{ctx['event']['id']}/history",
        params={"action": "support_case_status_changed"},
        headers=ctx["organizer"],
    ).json()
    assert history["total"] == 1


def test_assignment_rules(client, factory, ctx):
    case = _open(client, ctx["attendee"], event_id=ctx["event"]["id"]).json()
    url = f"/api/v1/support/cases/{case['id']}"
    outsider, _ = factory.user()
    bad = client.patch(url, json={"assigned_to_id": str(outsider.id)}, headers=ctx["organizer"])
    assert bad.json()["error"]["code"] == "invalid_assignee"

    staff, staff_headers = factory.user("staff")
    client.post(
        f"/api/v1/organizer/events/{ctx['event']['id']}/staff",
        json={"email": staff.email},
        headers=ctx["organizer"],
    )
    assigned = client.patch(
        url, json={"assigned_to_id": str(staff.id)}, headers=ctx["organizer"]
    ).json()
    assert assigned["assigned_to"]["id"] == str(staff.id)
    assert assigned["status"] == "in_progress"
    # The assignee can now see and answer the case.
    assert client.get(url, headers=staff_headers).json()["can_manage"] is True


def test_organizer_case_goes_to_platform_admins(client, factory, ctx):
    _, admin = factory.user("admin", Role.PLATFORM_ADMIN)
    case = _open(
        client, ctx["organizer"], kind="organizer", category="account", event_id=ctx["event"]["id"]
    ).json()
    assert case["kind"] == "organizer"
    cases = client.get("/api/v1/support/cases", params={"kind": "organizer"}, headers=admin).json()
    assert [c["id"] for c in cases["items"]] == [case["id"]]
    assert (
        _open(client, ctx["attendee"], kind="organizer").json()["error"]["code"] == "forbidden_role"
    )


def test_escalation(client, factory, ctx):
    _, admin = factory.user("admin", Role.PLATFORM_ADMIN)
    case = _open(client, ctx["attendee"], event_id=ctx["event"]["id"]).json()
    url = f"/api/v1/support/cases/{case['id']}"
    assert client.patch(url, json={"escalated": True}, headers=ctx["attendee"]).json()["escalated"]
    escalated = client.get(
        "/api/v1/support/cases", params={"escalated": True}, headers=admin
    ).json()
    assert escalated["total"] == 1
    denied = client.patch(url, json={"escalated": False}, headers=ctx["organizer"])
    assert denied.status_code == 403
