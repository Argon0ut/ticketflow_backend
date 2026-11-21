from datetime import timedelta

from app.core.config import settings
from app.core.db import utcnow
from app.models import Role


def test_organizer_profile_requires_verified_email(client, factory):
    _, headers = factory.user(verified=False)
    body = {"display_name": "Org", "contact_email": "org@example.com"}
    response = client.put("/api/v1/me/organizer-profile", json=body, headers=headers)
    assert response.json()["error"]["code"] == "email_not_verified"


def test_profile_grants_organizer_role(client, factory):
    _, headers = factory.user()
    body = {"display_name": "Org", "contact_email": "org@example.com"}
    assert client.put("/api/v1/me/organizer-profile", json=body, headers=headers).status_code == 200
    assert "organizer" in client.get("/api/v1/auth/me", headers=headers).json()["roles"]


def test_attendee_cannot_create_events(client, factory):
    _, headers = factory.user()
    response = client.post("/api/v1/organizer/events", json={}, headers=headers)
    assert response.json()["error"]["code"] == "forbidden_role"


def test_create_publish_and_list(client, factory):
    _, headers = factory.organizer()
    draft = factory.event(headers, publish=False)
    assert draft["status"] == "draft"
    assert draft["phase"] == "draft"
    # The organizer is automatically an event admin of their event.
    assert "event_admin" in client.get("/api/v1/auth/me", headers=headers).json()["roles"]

    assert client.get("/api/v1/events").json()["total"] == 0
    assert client.get(f"/api/v1/events/{draft['id']}").status_code == 404
    # Organizer preview of the draft works.
    assert client.get(f"/api/v1/events/{draft['id']}", headers=headers).status_code == 200

    response = client.post(f"/api/v1/organizer/events/{draft['id']}/publish", headers=headers)
    assert response.json()["phase"] == "upcoming"
    listing = client.get("/api/v1/events", params={"city": "almaty", "q": "meetup"}).json()
    assert [e["id"] for e in listing["items"]] == [draft["id"]]
    page = client.get(f"/api/v1/events/{draft['id']}").json()
    assert page["on_sale"] is True
    assert page["ticket_types"][0]["available"] == 100


def test_publish_requires_ticket_type(client, factory):
    _, headers = factory.organizer()
    starts = utcnow() + timedelta(days=3)
    event = client.post(
        "/api/v1/organizer/events",
        json={
            "title": "Empty",
            "category": "other",
            "venue_name": "V",
            "venue_address": "A",
            "venue_city": "Astana",
            "starts_at": starts.isoformat(),
            "ends_at": (starts + timedelta(hours=1)).isoformat(),
        },
        headers=headers,
    ).json()
    response = client.post(f"/api/v1/organizer/events/{event['id']}/publish", headers=headers)
    assert response.json()["error"]["code"] == "no_ticket_types"


def test_invalid_schedule_and_timezone(client, factory):
    _, headers = factory.organizer()
    starts = utcnow() + timedelta(days=3)
    base = {
        "title": "T",
        "category": "other",
        "venue_name": "V",
        "venue_address": "A",
        "venue_city": "Astana",
        "starts_at": starts.isoformat(),
    }
    bad_end = client.post(
        "/api/v1/organizer/events",
        json={**base, "ends_at": (starts - timedelta(hours=1)).isoformat()},
        headers=headers,
    )
    assert bad_end.json()["error"]["code"] == "invalid_schedule"
    bad_tz = client.post(
        "/api/v1/organizer/events",
        json={
            **base,
            "ends_at": (starts + timedelta(hours=1)).isoformat(),
            "timezone": "Mars/Base",
        },
        headers=headers,
    )
    assert bad_tz.json()["error"]["code"] == "validation_error"


def test_paid_ticket_type_not_on_sale_before_activation(client, factory):
    _, headers = factory.organizer()
    event = factory.event(headers)
    response = client.post(
        f"/api/v1/organizer/events/{event['id']}/ticket-types",
        json={"name": "VIP", "quantity": 10, "price": 5000},
        headers=headers,
    )
    assert response.status_code == 201

    public = client.get(f"/api/v1/events/{event['id']}").json()
    assert public["paid_sales_open"] is False
    on_sale = {t["name"]: t["on_sale"] for t in public["ticket_types"]}
    assert on_sale == {"General": True, "VIP": False}


def test_private_event_needs_key(client, factory):
    _, headers = factory.organizer()
    event = factory.event(headers, visibility="private")
    assert client.get("/api/v1/events").json()["total"] == 0
    assert client.get(f"/api/v1/events/{event['id']}").status_code == 404
    response = client.get(f"/api/v1/events/{event['id']}", params={"key": event["access_key"]})
    assert response.status_code == 200
    assert f"key={event['access_key']}" in event["url"]


def test_unlisted_event_reachable_by_link_only(client, factory):
    _, headers = factory.organizer()
    event = factory.event(headers, visibility="unlisted")
    assert client.get("/api/v1/events").json()["total"] == 0
    assert client.get(f"/api/v1/events/{event['id']}").status_code == 200


def test_other_organizer_cannot_manage(client, factory):
    _, owner = factory.organizer()
    _, other = factory.organizer()
    event = factory.event(owner)
    response = client.patch(
        f"/api/v1/organizer/events/{event['id']}", json={"title": "Hijack"}, headers=other
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


def test_update_notifies_ticket_holders(client, factory, db):
    from app.core import email

    _, headers = factory.organizer()
    event = factory.event(headers)
    _, attendee = factory.user()
    assert factory.register(attendee, event).status_code == 201
    email.outbox.clear()

    new_start = utcnow() + timedelta(days=8)
    response = client.patch(
        f"/api/v1/organizer/events/{event['id']}",
        json={
            "starts_at": new_start.isoformat(),
            "ends_at": (new_start + timedelta(hours=2)).isoformat(),
        },
        headers=headers,
    )
    assert response.status_code == 200
    assert len(email.outbox) == 1
    notifications = client.get("/api/v1/notifications", headers=attendee).json()
    assert notifications["items"][0]["type"] == "event_updated"
    assert notifications["unread"] == 2  # order confirmation + update


def test_capacity_cannot_drop_below_registrations(client, factory):
    _, headers = factory.organizer()
    event = factory.event(headers)
    _, attendee = factory.user()
    factory.register(attendee, event, quantity=3)
    response = client.patch(
        f"/api/v1/organizer/events/{event['id']}", json={"capacity": 2}, headers=headers
    )
    assert response.json()["error"]["code"] == "capacity_below_registered"


def test_cancel_event_invalidates_tickets(client, factory):
    _, headers = factory.organizer()
    event = factory.event(headers)
    _, attendee = factory.user()
    order = factory.register(attendee, event, quantity=2).json()

    response = client.post(
        f"/api/v1/organizer/events/{event['id']}/cancel",
        json={"reason": "Venue closed"},
        headers=headers,
    )
    assert response.json()["phase"] == "cancelled"
    order = client.get(f"/api/v1/me/orders/{order['id']}", headers=attendee).json()
    assert order["status"] == "cancelled"
    assert {t["status"] for t in order["tickets"]} == {"cancelled"}
    types = [
        n["type"] for n in client.get("/api/v1/notifications", headers=attendee).json()["items"]
    ]
    assert "event_cancelled" in types
    # Cancelled events are read-only.
    response = client.patch(
        f"/api/v1/organizer/events/{event['id']}", json={"title": "x"}, headers=headers
    )
    assert response.json()["error"]["code"] == "event_cancelled"


def test_duplicate_copies_configuration_only(client, factory):
    _, headers = factory.organizer()
    event = factory.event(headers)
    _, attendee = factory.user()
    factory.register(attendee, event)

    copy = client.post(f"/api/v1/organizer/events/{event['id']}/duplicate", headers=headers).json()
    assert copy["status"] == "draft"
    assert copy["duplicated_from_id"] == event["id"]
    assert copy["registered"] == 0
    assert [t["name"] for t in copy["ticket_types"]] == ["General"]
    assert copy["ticket_types"][0]["id"] != event["ticket_types"][0]["id"]


def test_ticket_type_quantity_cannot_drop_below_sold(client, factory):
    _, headers = factory.organizer()
    event = factory.event(headers)
    _, attendee = factory.user()
    factory.register(attendee, event, quantity=3)
    ticket_type_id = event["ticket_types"][0]["id"]
    url = f"/api/v1/organizer/events/{event['id']}/ticket-types/{ticket_type_id}"
    assert client.patch(url, json={"quantity": 2}, headers=headers).json()["error"]["code"] == (
        "quantity_below_sold"
    )
    assert client.delete(url, headers=headers).json()["error"]["code"] == "ticket_type_in_use"
    hidden = client.patch(url, json={"is_hidden": True}, headers=headers).json()
    assert hidden["is_hidden"] is True
    assert hidden["sold"] == 3


def test_staff_assignment(client, factory):
    _, headers = factory.organizer()
    event = factory.event(headers)
    staff, _ = factory.user("staff")
    url = f"/api/v1/organizer/events/{event['id']}/staff"
    response = client.post(url, json={"email": staff.email}, headers=headers)
    assert response.status_code == 201
    assert client.post(url, json={"email": staff.email}, headers=headers).status_code == 409
    missing = client.post(url, json={"email": "nobody@example.com"}, headers=headers)
    assert missing.json()["error"]["code"] == "user_not_found"
    assert len(client.get(url, headers=headers).json()) == 2  # organizer + staff


def test_cover_upload(client, factory):
    _, headers = factory.organizer()
    event = factory.event(headers)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 100
    response = client.post(
        f"/api/v1/organizer/events/{event['id']}/cover",
        files={"file": ("cover.png", png, "image/png")},
        headers=headers,
    )
    assert response.json()["cover_image_url"].endswith(".png")
    bad = client.post(
        f"/api/v1/organizer/events/{event['id']}/cover",
        files={"file": ("x.txt", b"hello", "text/plain")},
        headers=headers,
    )
    assert bad.json()["error"]["code"] == "unsupported_media_type"


def test_cover_upload_rejects_oversized_image(client, factory, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_bytes", 1024)
    _, headers = factory.organizer()
    event = factory.event(headers)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 2048
    response = client.post(
        f"/api/v1/organizer/events/{event['id']}/cover",
        files={"file": ("cover.png", png, "image/png")},
        headers=headers,
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


def test_history_timeline(client, factory):
    _, headers = factory.organizer()
    event = factory.event(headers)
    history = client.get(f"/api/v1/organizer/events/{event['id']}/history", headers=headers).json()
    actions = [e["action"] for e in history["items"]]
    assert actions[::-1] == ["event_created", "ticket_type_created", "event_published"]
    filtered = client.get(
        f"/api/v1/organizer/events/{event['id']}/history",
        params={"action": "event_published"},
        headers=headers,
    ).json()
    assert filtered["total"] == 1
    assert filtered["items"][0]["actor_name"]


def test_report_event(client, factory):
    _, headers = factory.organizer()
    event = factory.event(headers)
    _, attendee = factory.user()
    response = client.post(
        f"/api/v1/events/{event['id']}/reports",
        json={"reason": "Looks like a scam"},
        headers=attendee,
    )
    assert response.status_code == 201


def test_platform_admin_can_manage_any_event(client, factory):
    _, organizer = factory.organizer()
    _, admin = factory.user("admin", Role.PLATFORM_ADMIN)
    event = factory.event(organizer)
    assert client.get(f"/api/v1/organizer/events/{event['id']}", headers=admin).status_code == 200
