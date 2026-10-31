import pytest

from app.models import Role


@pytest.fixture
def admin(factory):
    return factory.user("admin", Role.PLATFORM_ADMIN)[1]


def test_non_admin_rejected(client, factory):
    _, user = factory.user()
    response = client.get("/api/v1/admin/overview", headers=user)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden_role"


def test_suspend_event_stops_sales(client, factory, admin):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    _, attendee = factory.user()
    response = client.post(
        f"/api/v1/admin/events/{event['id']}/suspend",
        json={"reason": "Fraud reports"},
        headers=admin,
    )
    assert response.json()["is_suspended"] is True
    assert client.get("/api/v1/events").json()["total"] == 0
    assert factory.register(attendee, event).status_code == 404
    types = [
        n["type"] for n in client.get("/api/v1/notifications", headers=organizer).json()["items"]
    ]
    assert types == ["event_suspended"]
    # Organizers cannot republish around a suspension.
    client.post(f"/api/v1/organizer/events/{event['id']}/unpublish", headers=organizer)
    republish = client.post(f"/api/v1/organizer/events/{event['id']}/publish", headers=organizer)
    assert republish.json()["error"]["code"] == "event_suspended"

    client.post(f"/api/v1/admin/events/{event['id']}/unsuspend", headers=admin)
    client.post(f"/api/v1/organizer/events/{event['id']}/publish", headers=organizer)
    assert factory.register(attendee, event).status_code == 201


def test_suspend_user_signs_them_out(client, factory, admin):
    user, headers = factory.user()
    response = client.post(
        f"/api/v1/admin/users/{user.id}/suspend", json={"reason": "Spam"}, headers=admin
    )
    assert response.json()["is_suspended"] is True
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
    login = client.post("/api/v1/auth/login", json={"email": user.email, "password": "password123"})
    assert login.json()["error"]["code"] == "account_suspended"


def test_search_and_reports(client, factory, admin):
    _, organizer = factory.organizer()
    event = factory.event(organizer, title="Kazakh Jazz Night")
    _, attendee = factory.user()
    factory.register(attendee, event)
    client.post(f"/api/v1/events/{event['id']}/reports", json={"reason": "Fake"}, headers=attendee)

    assert (
        client.get("/api/v1/admin/events", params={"q": "jazz"}, headers=admin).json()["total"] == 1
    )
    reported = client.get("/api/v1/admin/events", params={"reported": True}, headers=admin).json()
    assert reported["items"][0]["open_reports"] == 1
    assert (
        client.get("/api/v1/admin/orders", params={"q": "jazz"}, headers=admin).json()["total"] == 1
    )

    report = client.get("/api/v1/admin/reports", headers=admin).json()["items"][0]
    reviewed = client.patch(
        f"/api/v1/admin/reports/{report['id']}", json={"status": "dismissed"}, headers=admin
    )
    assert reviewed.json()["status"] == "dismissed"

    overview = client.get("/api/v1/admin/overview", headers=admin).json()
    assert overview["tickets_issued"] == 1
    assert overview["open_reports"] == 0


def test_roles_and_exports(client, factory, admin):
    user, _ = factory.user()
    response = client.put(
        f"/api/v1/admin/users/{user.id}/roles", json={"roles": ["organizer"]}, headers=admin
    )
    assert response.json()["roles"] == ["attendee", "organizer"]
    csv = client.get("/api/v1/admin/exports/orders.csv", headers=admin)
    assert csv.headers["content-type"].startswith("text/csv")
    assert csv.text.lstrip("\ufeff").startswith("order_id,")
    assert client.get("/api/v1/admin/exports/events.csv", headers=admin).status_code == 200
