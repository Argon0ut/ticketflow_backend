import os
from datetime import timedelta

# Configure before any app import: settings and the Celery app read these at import time.
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://biletflow:biletflow@localhost:5440/biletflow_test"
)
os.environ["EMAIL_BACKEND"] = "memory"
os.environ["CELERY_TASK_ALWAYS_EAGER"] = "true"
os.environ["STORAGE_BACKEND"] = "local"
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["LOCAL_MEDIA_DIR"] = "/tmp/biletflow-test-media"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

import app.models  # noqa: E402, F401
from app.core import email  # noqa: E402
from app.core.db import Base, SessionLocal, engine, utcnow  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.main import app  # noqa: E402
from app.models import OrganizerProfile, Role, User  # noqa: E402

PASSWORD = "password123"


def _ensure_database() -> None:
    url = make_url(os.environ["DATABASE_URL"])
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        exists = conn.scalar(
            text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": url.database}
        )
        if not exists:
            conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()


@pytest.fixture(scope="session", autouse=True)
def _schema():
    _ensure_database()
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def _clean():
    yield
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} CASCADE"))
    email.outbox.clear()


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


class Factory:
    def __init__(self, client: TestClient) -> None:
        self.client = client
        self._n = 0

    def user(self, name: str = "user", *roles: Role, verified: bool = True) -> tuple[User, dict]:
        self._n += 1
        address = f"{name}{self._n}@example.com"
        with SessionLocal() as session:
            user = User(
                email=address,
                password_hash=hash_password(PASSWORD),
                full_name=f"{name.title()} {self._n}",
                roles=[Role.ATTENDEE.value, *(r.value for r in roles)],
                email_verified_at=utcnow() if verified else None,
            )
            session.add(user)
            session.flush()
            if Role.ORGANIZER in roles:
                session.add(
                    OrganizerProfile(
                        user_id=user.id, display_name=f"Org {self._n}", contact_email=address
                    )
                )
            session.commit()
        return user, self.login(address)

    def login(self, address: str, password: str = PASSWORD) -> dict:
        response = self.client.post(
            "/api/v1/auth/login", json={"email": address, "password": password}
        )
        assert response.status_code == 200, response.text
        return {"Authorization": f"Bearer {response.json()['access_token']}"}

    def organizer(self) -> tuple[User, dict]:
        return self.user("organizer", Role.ORGANIZER)

    def event(
        self, headers: dict, *, publish: bool = True, quantity: int = 100, **overrides
    ) -> dict:
        starts = utcnow() + timedelta(days=7)
        body = {
            "title": "Tech Meetup",
            "category": "meetup",
            "venue_name": "Hall A",
            "venue_address": "Abay Ave 1",
            "venue_city": "Almaty",
            "starts_at": starts.isoformat(),
            "ends_at": (starts + timedelta(hours=3)).isoformat(),
            **overrides,
        }
        response = self.client.post("/api/v1/organizer/events", json=body, headers=headers)
        assert response.status_code == 201, response.text
        event = response.json()
        response = self.client.post(
            f"/api/v1/organizer/events/{event['id']}/ticket-types",
            json={"name": "General", "quantity": quantity},
            headers=headers,
        )
        assert response.status_code == 201, response.text
        if publish:
            response = self.client.post(
                f"/api/v1/organizer/events/{event['id']}/publish", headers=headers
            )
            assert response.status_code == 200, response.text
        return self.client.get(f"/api/v1/organizer/events/{event['id']}", headers=headers).json()

    def register(self, headers: dict, event: dict, quantity: int = 1, **extra):
        body = {
            "items": [{"ticket_type_id": event["ticket_types"][0]["id"], "quantity": quantity}],
            **extra,
        }
        return self.client.post(f"/api/v1/events/{event['id']}/orders", json=body, headers=headers)


@pytest.fixture
def factory(client: TestClient) -> Factory:
    return Factory(client)
