from datetime import timedelta

from app.core.db import utcnow


def _campaign(client, headers, event, **body):
    payload = {"name": "Instagram", "discount_type": "percent", "discount_value": 20, **body}
    response = client.post(
        f"/api/v1/organizer/events/{event['id']}/campaigns", json=payload, headers=headers
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_campaign_link_and_qr(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    campaign = _campaign(client, organizer, event, code="spring25")
    assert campaign["code"] == "SPRING25"
    assert campaign["link"].startswith(f"http://localhost:3000/events/{event['id']}?c=")
    # The link carries an opaque token, never the discount.
    query = campaign["link"].split("?", 1)[1]
    assert query.startswith("c=") and "&" not in query and "discount" not in query
    svg = client.get(
        f"/api/v1/organizer/events/{event['id']}/campaigns/{campaign['id']}/qr.svg",
        headers=organizer,
    )
    assert svg.headers["content-type"].startswith("image/svg+xml")
    assert b"#1d4ed8" in svg.content
    png = client.get(
        f"/api/v1/organizer/events/{event['id']}/campaigns/{campaign['id']}/qr.png",
        headers=organizer,
    )
    assert png.content.startswith(b"\x89PNG")


def test_campaign_qr_token_applies_code(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    campaign = _campaign(client, organizer, event)
    token = campaign["link"].split("?c=")[1]

    promo = client.get(f"/api/v1/events/{event['id']}/promo", params={"c": token}).json()
    assert promo["code"] == campaign["code"]

    _, attendee = factory.user()
    preview = client.post(
        f"/api/v1/events/{event['id']}/orders/preview",
        json={
            "items": [{"ticket_type_id": event["ticket_types"][0]["id"], "quantity": 1}],
            "campaign_token": token,
        },
        headers=attendee,
    ).json()
    assert preview["promo"]["code"] == campaign["code"]
    assert preview["total"] == 0

    order = factory.register(attendee, event, campaign_token=token).json()
    assert order["promo_code"] == campaign["code"]
    stats = client.get(
        f"/api/v1/organizer/events/{event['id']}/campaigns/{campaign['id']}", headers=organizer
    ).json()["stats"]
    assert stats["redemptions"] == 1
    assert stats["tickets_sold"] == 1


def test_redemption_limit(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    campaign = _campaign(client, organizer, event, max_redemptions=1)
    _, first = factory.user()
    _, second = factory.user()
    assert factory.register(first, event, promo_code=campaign["code"].lower()).status_code == 201
    response = factory.register(second, event, promo_code=campaign["code"])
    assert response.json()["error"]["code"] == "promo_exhausted"


def test_rejected_codes(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    _, attendee = factory.user()
    assert factory.register(attendee, event, promo_code="NOPE").json()["error"]["code"] == (
        "promo_invalid"
    )

    expired = _campaign(
        client,
        organizer,
        event,
        valid_from=(utcnow() - timedelta(days=2)).isoformat(),
        valid_until=(utcnow() - timedelta(days=1)).isoformat(),
    )
    assert (
        factory.register(attendee, event, promo_code=expired["code"]).json()["error"]["code"]
        == "promo_expired"
    )

    disabled = _campaign(client, organizer, event)
    client.patch(
        f"/api/v1/organizer/events/{event['id']}/campaigns/{disabled['id']}",
        json={"is_active": False},
        headers=organizer,
    )
    assert (
        factory.register(attendee, event, promo_code=disabled["code"]).json()["error"]["code"]
        == "promo_disabled"
    )

    other_type = client.post(
        f"/api/v1/organizer/events/{event['id']}/ticket-types",
        json={"name": "Student", "quantity": 10},
        headers=organizer,
    ).json()
    narrow = _campaign(client, organizer, event, ticket_type_ids=[other_type["id"]])
    assert (
        factory.register(attendee, event, promo_code=narrow["code"]).json()["error"]["code"]
        == "promo_not_applicable"
    )

    history = client.get(
        f"/api/v1/organizer/events/{event['id']}/history",
        params={"action": ["promo_created", "promo_disabled"]},
        headers=organizer,
    ).json()
    assert history["total"] == 4  # three created, one disabled


def test_code_from_other_event_rejected(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    other = factory.event(organizer)
    campaign = _campaign(client, organizer, other)
    _, attendee = factory.user()
    response = factory.register(attendee, event, promo_code=campaign["code"])
    assert response.json()["error"]["code"] == "promo_invalid"


def test_percent_over_100_rejected(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer)
    response = client.post(
        f"/api/v1/organizer/events/{event['id']}/campaigns",
        json={"name": "x", "discount_type": "percent", "discount_value": 150},
        headers=organizer,
    )
    assert response.status_code == 422
