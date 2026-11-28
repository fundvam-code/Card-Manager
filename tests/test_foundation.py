import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, select, update

from card_manager.main import SESSION_COOKIE, create_app
from card_manager.models import metadata, sessions, users
from card_manager.security import hash_password, token_hash

TEST_PASSWORD = "long-test-passphrase"


@pytest.fixture
def api(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'books.db'}")
    metadata.create_all(engine)
    password_hash = hash_password(TEST_PASSWORD)
    with engine.begin() as connection:
        connection.execute(
            insert(users),
            [
                {"username": "manager", "password_hash": password_hash, "role": "manager", "active": True},
                {"username": "senior", "password_hash": password_hash, "role": "senior_manager", "active": True},
                {"username": "owner", "password_hash": password_hash, "role": "admin", "active": True},
            ],
        )
    try:
        with TestClient(create_app(engine), base_url="https://testserver") as client:
            yield client, engine
    finally:
        engine.dispose()


def login(client, username="manager", password=TEST_PASSWORD):
    return client.post("/auth/login", json={"username": username, "password": password})


def test_liveness_and_readiness(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'empty.db'}")
    try:
        with TestClient(create_app(engine)) as client:
            assert client.get("/healthz").json() == {"status": "ok"}
            assert client.get("/readyz").status_code == 503
            metadata.create_all(engine)
            assert client.get("/readyz").json() == {"status": "ready"}
    finally:
        engine.dispose()


def test_credentials_and_session_cookie(api):
    client, engine = api
    assert client.get("/auth/me").status_code == 401
    assert login(client, password="wrong-password").status_code == 401
    assert login(client, username="missing").status_code == 401
    reply = login(client, " Manager ")
    assert reply.status_code == 200
    assert set(reply.json()) == {"id", "username", "role"}
    assert reply.headers["cache-control"] == "no-store"
    cookie = reply.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=strict" in cookie
    token = client.cookies[SESSION_COOKIE]
    with engine.connect() as connection:
        assert connection.scalar(select(sessions.c.token_hash)) == token_hash(token)


def test_roles_checked_on_server(api):
    client, _ = api
    assert client.get("/admin/users").status_code == 401
    for username in ("manager", "senior"):
        assert login(client, username).status_code == 200
        assert client.get("/admin/users").status_code == 403

    assert login(client, "owner").status_code == 200
    accounts = client.get("/admin/users").json()
    assert [account["username"] for account in accounts] == ["manager", "senior", "owner"]
    assert all(set(account) == {"id", "username", "role"} for account in accounts)


def test_login_rotates_token_and_logout_revokes_it(api):
    client, engine = api
    assert login(client).status_code == 200
    first_token = client.cookies[SESSION_COOKIE]
    assert login(client).status_code == 200
    second_token = client.cookies[SESSION_COOKIE]
    assert first_token != second_token
    with engine.connect() as connection:
        assert connection.scalars(select(sessions.c.token_hash)).all() == [token_hash(second_token)]

    assert client.post("/auth/logout").status_code == 422
    assert client.get("/auth/me").status_code == 200
    assert client.post("/auth/logout", headers={"X-Card-Manager-Request": "1"}).status_code == 204
    client.cookies.set(SESSION_COOKIE, second_token)
    assert client.get("/auth/me").status_code == 401


def test_expired_and_disabled_accounts_are_rejected(api):
    client, engine = api
    assert login(client).status_code == 200
    with engine.begin() as connection:
        connection.execute(update(sessions).values(expires_at=int(time.time())))
    assert client.get("/auth/me").status_code == 401

    assert login(client).status_code == 200
    with engine.begin() as connection:
        connection.execute(update(users).where(users.c.username == "manager").values(active=False))
    assert client.get("/auth/me").status_code == 401
    assert login(client).status_code == 401
