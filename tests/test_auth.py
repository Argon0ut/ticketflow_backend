from app.core import email


def test_register_verify_and_login(client):
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": "New@Example.com",
            "password": "secret-pass",
            "full_name": "Aru",
            "locale": "kk",
        },
    )
    assert response.status_code == 201
    user = response.json()
    assert user["email"] == "new@example.com"
    assert user["email_verified"] is False
    assert user["roles"] == ["attendee"]

    [verification] = email.outbox
    assert verification.subject == "BiletFlow email-ді растаңыз"
    token = verification.body.split("token=")[1].split()[0]
    response = client.post("/api/v1/auth/verify-email", json={"token": token})
    assert response.json()["email_verified"] is True
    # Tokens are single-use.
    response = client.post("/api/v1/auth/verify-email", json={"token": token})
    assert response.json()["error"]["code"] == "invalid_token"

    response = client.post(
        "/api/v1/auth/login", json={"email": "new@example.com", "password": "secret-pass"}
    )
    session = response.json()
    assert session["token_type"] == "bearer"
    me = client.get(
        "/api/v1/auth/me", headers={"Authorization": f"Bearer {session['access_token']}"}
    )
    assert me.json()["id"] == user["id"]


def test_duplicate_email_rejected(client, factory):
    user, _ = factory.user()
    response = client.post(
        "/api/v1/auth/register",
        json={"email": user.email.upper(), "password": "secret-pass", "full_name": "X"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_taken"


def test_wrong_password(client, factory):
    user, _ = factory.user()
    response = client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": "nope-nope"}
    )
    assert response.status_code == 401
    assert response.json() == {
        "error": {"code": "invalid_credentials", "message": "Wrong email or password"}
    }


def test_missing_and_bad_token(client):
    assert client.get("/api/v1/auth/me").json()["error"]["code"] == "unauthorized"
    response = client.get("/api/v1/auth/me", headers={"Authorization": "Bearer junk"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_logout_ends_session(client, factory):
    _, headers = factory.user()
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 204
    response = client.get("/api/v1/auth/me", headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_refresh_rotates_token(client, factory):
    user, _ = factory.user()
    session = client.post(
        "/api/v1/auth/login", json={"email": user.email, "password": "password123"}
    ).json()
    response = client.post("/api/v1/auth/refresh", json={"refresh_token": session["refresh_token"]})
    assert response.status_code == 200
    assert response.json()["refresh_token"] != session["refresh_token"]
    again = client.post("/api/v1/auth/refresh", json={"refresh_token": session["refresh_token"]})
    assert again.status_code == 401


def test_password_reset(client, factory):
    user, headers = factory.user()
    assert (
        client.post("/api/v1/auth/password-reset/request", json={"email": user.email}).status_code
        == 204
    )
    # Unknown emails get the same answer.
    assert (
        client.post(
            "/api/v1/auth/password-reset/request", json={"email": "ghost@example.com"}
        ).status_code
        == 204
    )
    [message] = email.outbox
    token = message.body.split("token=")[1].split()[0]
    response = client.post(
        "/api/v1/auth/password-reset/confirm", json={"token": token, "new_password": "brand-new-pw"}
    )
    assert response.status_code == 204
    # Existing sessions are signed out.
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
    assert factory.login(user.email, "brand-new-pw")


def test_validation_error_format(client):
    response = client.post("/api/v1/auth/register", json={"email": "bad"})
    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "validation_error"
    assert body["details"]
