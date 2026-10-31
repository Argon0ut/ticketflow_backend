import pytest

from app.core import rate_limit
from app.core.config import Settings, settings
from app.core.csv_export import csv_response


def test_health_reports_database(client):
    assert client.get("/health").json() == {"status": "ok", "database": "up"}


def test_csv_cells_cannot_become_formulas():
    response = csv_response("x.csv", ["name"], [['=HYPERLINK("http://evil")'], ["Aru"]])
    lines = response.body.decode().lstrip("﻿").splitlines()
    assert lines[1].startswith("\"'=HYPERLINK")
    assert lines[2] == "Aru"


def test_upload_checks_real_file_type(client, factory):
    _, headers = factory.organizer()
    event = factory.event(headers)
    response = client.post(
        f"/api/v1/organizer/events/{event['id']}/cover",
        files={"file": ("cover.png", b"<html><script>alert(1)</script></html>", "image/png")},
        headers=headers,
    )
    assert response.json()["error"]["code"] == "unsupported_media_type"


class _FakeRedis:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    def incr(self, key: str) -> int:
        self.counts[key] = self.counts.get(key, 0) + 1
        return self.counts[key]

    def expire(self, key: str, seconds: int) -> None:
        pass


def test_login_rate_limit(client, factory, monkeypatch):
    user, _ = factory.user()
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_attempts", 3)
    monkeypatch.setattr(rate_limit, "_client", _FakeRedis())
    body = {"email": user.email, "password": "wrong-password"}
    codes = [client.post("/api/v1/auth/login", json=body).status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]


def test_rate_limit_fails_open_without_redis(client, factory, monkeypatch):
    user, _ = factory.user()

    class Broken:
        def incr(self, key):
            raise ConnectionError("redis down")

    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(rate_limit, "_client", Broken())
    response = client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": "password123"}
    )
    assert response.status_code == 200


def test_production_requires_real_secrets():
    with pytest.raises(RuntimeError):
        Settings(environment="production").check_production_secrets()
    Settings(
        environment="production", jwt_secret="x" * 40, ticket_qr_secret="y" * 40
    ).check_production_secrets()
