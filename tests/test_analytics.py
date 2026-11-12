def test_event_analytics(client, factory):
    _, organizer = factory.organizer()
    event = factory.event(organizer, quantity=10)
    campaign = client.post(
        f"/api/v1/organizer/events/{event['id']}/campaigns",
        json={"name": "Telegram", "discount_type": "percent", "discount_value": 10},
        headers=organizer,
    ).json()
    _, first = factory.user()
    _, second = factory.user()
    factory.register(first, event, quantity=3)
    order = factory.register(second, event, quantity=2, promo_code=campaign["code"]).json()
    client.post(
        f"/api/v1/staff/events/{event['id']}/tickets/{order['tickets'][0]['id']}/check-in",
        headers=organizer,
    )

    data = client.get(f"/api/v1/organizer/events/{event['id']}/analytics", headers=organizer).json()
    assert data["capacity"] == 10
    assert data["tickets_sold"] == 5
    assert data["tickets_remaining"] == 5
    assert data["percentage_sold"] == 50.0
    assert data["revenue"] == {
        "currency": "KZT",
        "gross_sales": 0,
        "discounts": 0,
        "refunds": 0,
        "net_revenue": 0,
        "processing_fees": 0,
        "estimated_payout": 0,
        "simulated": True,
    }
    assert sum(p["tickets"] for p in data["sales_over_time"]) == 5
    assert data["by_ticket_type"][0]["sold"] == 5
    assert data["campaigns"][0]["redemptions"] == 1
    assert data["campaigns"][0]["tickets_sold"] == 2
    assert data["attendance"] == {"checked_in": 1, "absent": 4, "check_in_percentage": 20.0}

    filtered = client.get(
        f"/api/v1/organizer/events/{event['id']}/analytics",
        params={"date_from": "2000-01-01", "date_to": "2000-01-02"},
        headers=organizer,
    ).json()
    assert filtered["tickets_sold"] == 0


def test_analytics_are_private(client, factory):
    _, organizer = factory.organizer()
    _, other = factory.organizer()
    event = factory.event(organizer)
    response = client.get(f"/api/v1/organizer/events/{event['id']}/analytics", headers=other)
    assert response.status_code == 403


def test_dashboard(client, factory):
    _, organizer = factory.organizer()
    factory.event(organizer)
    factory.event(organizer, publish=False)
    data = client.get("/api/v1/organizer/dashboard", headers=organizer).json()
    assert data["counts"]["upcoming"] == 1
    assert data["counts"]["draft"] == 1
    past = client.get("/api/v1/organizer/events", params={"past": True}, headers=organizer).json()
    assert past["total"] == 0
