import io
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from PIL import Image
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
        with TestClient(create_app(engine, photo_storage=tmp_path / "photos"), base_url="https://testserver") as client:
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


WRITE = {"X-Card-Manager-Request": "1"}
EXAMPLE_STOCK = {"condition": "Хорошее", "location": "Полка А1", "quantity": 3}
EXAMPLE_EDITION = {"title": "Catalog Test", "author": "Test Writer", "isbn": "0-306-40615-2"}


def new_stock(client):
    item = f"/catalog/items/{uuid4()}"
    response = client.put(item, headers=WRITE, json={**EXAMPLE_STOCK, "edition": EXAMPLE_EDITION})
    assert response.status_code == 200, response.text
    return item, response.json()


def test_catalog_search_and_reuse_edition(api):
    client, _ = api
    assert client.get("/catalog/items").status_code == 401
    assert login(client).status_code == 200
    _, card = new_stock(client)
    isbn = card["edition"]["isbn"]
    assert isbn == "9780306406157"
    assert len(client.get("/catalog/editions", params={"q": "test writer"}).json()) == 1
    response = client.put(
        f"/catalog/items/{uuid4()}", headers=WRITE,
        json={**EXAMPLE_STOCK, "location": "Склад", "edition_id": card["edition"]["id"]},
    )
    assert response.status_code == 200
    assert response.json()["edition"]["id"] == card["edition"]["id"]
    assert len(client.get("/catalog/items", params={"q": isbn}).json()) == 2
    assert len(client.get("/catalog/items", params={"q": "Склад"}).json()) == 1


def test_catalog_writes_handle_retry_and_conflicting_stock_updates(api):
    client, _ = api
    assert login(client).status_code == 200
    item, card = new_stock(client)
    original = {**EXAMPLE_STOCK, "edition": EXAMPLE_EDITION}
    assert client.put(item, headers=WRITE, json=original).json() == card
    assert client.put(item, headers=WRITE, json={**original, "quantity": 2}).status_code == 409
    assert client.patch(item, json={**EXAMPLE_STOCK, "version": 1}).status_code == 422
    update_stock = {**EXAMPLE_STOCK, "quantity": 1, "version": 1}
    saved = client.patch(item, headers=WRITE, json=update_stock)
    assert saved.json()["version"] == 2
    assert client.patch(item, headers=WRITE, json=update_stock).status_code == 409
    assert client.get(item).json()["quantity"] == 1
    assert client.patch(item, headers=WRITE, json={**update_stock, "quantity": -1, "version": 2}).status_code == 422
    assert client.put(
        f"/catalog/items/{uuid4()}", headers=WRITE,
        json={**original, "edition": {"title": "Bad ISBN", "isbn": "9780306406158"}},
    ).status_code == 422


def test_photo_upload_retry_and_private_thumbnail(api):
    client, _ = api
    assert login(client).status_code == 200
    item, _ = new_stock(client)
    url = f"{item}/photos/{uuid4()}"
    other_url = f"{item}/photos/{uuid4()}"
    data = io.BytesIO()
    Image.new("RGB", (800, 600), "red").save(data, format="PNG")
    png = data.getvalue()
    first = client.put(url, headers=WRITE, content=png)
    assert first.status_code == 200, first.text
    assert client.put(url, headers=WRITE, content=png).json() == first.json()
    assert client.put(other_url, headers=WRITE, content=png).json() == first.json()
    assert client.put(url, headers=WRITE, content=b"other").status_code == 409
    assert client.put(other_url, headers=WRITE, content=b"<html>bad</html>").status_code == 415
    assert len(client.get(item).json()["photo_ids"]) == 1
    assert client.get(url).content == png
    thumb = client.get(url, params={"thumbnail": True})
    assert thumb.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(thumb.content)) as image:
        assert image.size == (640, 480)
    client.cookies.clear()
    assert client.get(url).status_code == 401


def test_login_rate_limit_ignores_spoofed_proxy_header(api, monkeypatch):
    client, _ = api
    monkeypatch.setattr("card_manager.login_guard.monotonic", lambda: 120.0)
    monkeypatch.setattr("card_manager.main.verify_password", lambda *_: False)
    for i in range(10):
        response = client.post(
            "/auth/login",
            headers={"X-Card-Manager-Client-IP": f"192.0.2.{i + 1}"},
            json={"username": "manager", "password": "incorrect"},
        )
        assert response.status_code == 401
    response = login(client, password="incorrect")
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "60"


def scan_photo(colour):
    data = io.BytesIO()
    Image.new("RGB", (80, 60), colour).save(data, format="JPEG")
    return data.getvalue()


def test_scan_creates_draft_then_catalogue_item(api, monkeypatch):
    client, _ = api
    token = "worker-api-test-token-longer-than-32-bytes"
    monkeypatch.setenv("CARD_MANAGER_WORKER_TOKEN", token)
    worker = {"Authorization": f"Bearer {token}"}
    assert client.post("/worker/claim").status_code == 401
    assert login(client).status_code == 200
    job_id = str(uuid4())
    job_url = f"/scan/jobs/{job_id}"
    assert client.put(job_url, headers=WRITE).json()["status"] == "draft"
    assert client.get("/catalog/items").json() == []
    assert client.post(f"{job_url}/submit", headers=WRITE).status_code == 409
    cover, back = scan_photo("red"), scan_photo("blue")
    assert client.put(f"{job_url}/photos/front", headers=WRITE, content=cover).status_code == 200
    assert client.put(f"{job_url}/photos/back", headers=WRITE, content=back).status_code == 200
    assert client.get(job_url).json()["sides"] == ["back", "front"]
    assert login(client, "senior").status_code == 200
    assert client.get(job_url).status_code == 404
    assert client.get(f"{job_url}/photos/front").status_code == 404
    assert login(client).status_code == 200
    assert client.post(f"{job_url}/submit", headers=WRITE).json()["status"] == "queued"
    assert client.put(f"{job_url}/photos/front", headers=WRITE, content=back).status_code == 409

    claim = client.post("/worker/claim", headers=worker).json()
    assert claim["id"] == job_id
    assert client.post("/worker/claim", headers=worker).json() is None
    leased = {**worker, "X-Scan-Lease": claim["lease"]}
    assert client.post(f"/worker/{job_id}/heartbeat", headers=leased).status_code == 200
    assert client.get(f"/worker/{job_id}/photos/front", headers=leased).content == cover
    result = {
        "lease": claim["lease"],
        "proposal": {
            "title": "Книга со снимка", "isbn": "9780306406158",
            "ocr": {"front": "Книга со снимка"}, "model": "test-qwen",
        },
    }
    assert client.post(f"/worker/{job_id}/complete", headers=worker, json=result).json()["status"] == "ready"
    assert client.post(f"/worker/{job_id}/complete", headers=worker, json=result).json()["status"] == "ready"
    draft = client.get(job_url).json()["proposal"]
    assert draft["title"] == "Книга со снимка" and draft["author"] is None and draft["isbn"] is None
    accepted = {**EXAMPLE_STOCK, "edition": {"title": draft["title"]}}
    response = client.post(f"{job_url}/accept", headers=WRITE, json=accepted)
    assert response.json() == {"id": job_id}, response.text
    assert client.post(f"{job_url}/accept", headers=WRITE, json=accepted).json() == response.json()
    card = client.get(f"/catalog/items/{job_id}").json()
    assert card["edition"]["title"] == draft["title"] and len(card["photo_ids"]) == 2
    assert client.get("/scan/jobs").json() == []


def test_expired_scan_lease_cannot_complete_a_reissued_job(api, monkeypatch):
    from card_manager.models import scan_jobs

    client, engine = api
    token = "worker-api-test-token-longer-than-32-bytes"
    monkeypatch.setenv("CARD_MANAGER_WORKER_TOKEN", token)
    worker = {"Authorization": f"Bearer {token}"}
    assert login(client).status_code == 200
    job_id = str(uuid4())
    job_url = f"/scan/jobs/{job_id}"
    client.put(job_url, headers=WRITE)
    client.put(f"{job_url}/photos/front", headers=WRITE, content=scan_photo("red"))
    client.post(f"{job_url}/submit", headers=WRITE)
    initial = client.post("/worker/claim", headers=worker).json()
    with engine.begin() as connection:
        connection.execute(update(scan_jobs).where(scan_jobs.c.id == job_id).values(expires_at=0))
    reissued = client.post("/worker/claim", headers=worker).json()
    assert reissued["id"] == initial["id"] and reissued["lease"] != initial["lease"]
    old = {"lease": initial["lease"], "error": "old response"}
    assert client.post(f"/worker/{job_id}/complete", headers=worker, json=old).status_code == 409


def test_optional_scan_fields_multiple_damage_and_rerun(api, monkeypatch):
    client, _ = api
    token = "worker-api-test-token-longer-than-32-bytes"
    monkeypatch.setenv("CARD_MANAGER_WORKER_TOKEN", token)
    worker = {"Authorization": f"Bearer {token}"}
    assert login(client).status_code == 200
    job_id = str(uuid4())
    url = f"/scan/jobs/{job_id}"
    assert client.put(url, headers=WRITE).status_code == 200
    first_id, second_id = str(uuid4()), str(uuid4())
    assert client.put(f"{url}/photos/front", headers=WRITE, content=scan_photo("red")).status_code == 200
    for id_value, colour in ((first_id, "blue"), (second_id, "green")):
        assert client.put(f"{url}/photos/defects/{id_value}", headers=WRITE, content=scan_photo(colour)).status_code == 200
    assert client.post(f"{url}/submit", headers=WRITE, json={"no_damage": True}).status_code == 409
    submitted = client.post(f"{url}/submit", headers=WRITE, json={"no_damage": None}).json()
    assert submitted["has_damage"] is True and len(submitted["photos"]) == 3

    job = client.post("/worker/claim", headers=worker).json()
    extended_headers = {**worker, "X-Scan-Lease": job["lease"]}
    image = client.get(f"/worker/{job_id}/photos/defects/{second_id}", headers=extended_headers)
    assert image.content == scan_photo("green")
    result = {
        "lease": job["lease"], "proposal": {"model": "test", "ocr": {"front": ""},
            "description": "Unsourced copy"},
    }
    assert client.post(f"/worker/{job_id}/complete", headers=worker, json=result).status_code == 200
    draft = client.get(url).json()["proposal"]
    assert draft["title"] is None and draft["description"] is None
    assert client.post(f"{url}/accept", headers=WRITE, json={"edition": {}, "location": "Полка А"}).status_code == 200
    catalog_url = f"/catalog/items/{job_id}"
    card = client.get(catalog_url).json()
    assert card["edition"]["title"] is None and card["quantity"] is None and card["condition"] == "С повреждениями"

    cleared = client.post(f"{url}/rerun", headers=WRITE).json()
    assert cleared["proposal"] is None and cleared["status"] == "queued"
    assert len(cleared["photos"]) == 3
    assert client.get(catalog_url).json() == card
    retry = client.post("/worker/claim", headers=worker).json()
    assert retry["lease"] != job["lease"]
    assert client.post(f"/worker/{job_id}/complete", headers=worker, json=result).status_code == 409

    proposal = {"title": "Новое название", "description": "Текст из источника.", "ocr": {}, "model": "test",
        "description_source": {"source": "Open Library", "url": "https://openlibrary.org/works/OL42W"}}
    assert client.post(f"/worker/{job_id}/complete", headers=worker,
                       json={"lease": retry["lease"], "proposal": proposal}).status_code == 200
    response = client.post(f"{url}/accept", headers=WRITE, json={"edition": {
        "title": proposal["title"], "description": proposal["description"],
    }})
    assert response.status_code == 200, response.text
    updated = client.get(catalog_url).json()
    assert updated["edition"]["description_source"]["url"] == proposal["description_source"]["url"]
    assert updated["edition"]["title"] == "Новое название"
    assert updated["location"] == card["location"]
    assert updated["photo_ids"] == card["photo_ids"]
    assert len(client.get("/catalog/items").json()) == 1


def test_confirmed_no_damage_sets_new_and_keeps_price_evidence(api, monkeypatch):
    client, _ = api
    token = "worker-api-test-token-longer-than-32-bytes"
    monkeypatch.setenv("CARD_MANAGER_WORKER_TOKEN", token)
    assert login(client).status_code == 200
    job_id = str(uuid4())
    url = f"/scan/jobs/{job_id}"
    assert client.put(url, headers=WRITE).status_code == 200
    assert client.put(f"{url}/photos/front", headers=WRITE, content=scan_photo("red")).status_code == 200
    assert client.post(f"{url}/submit", headers=WRITE, json={"no_damage": True}).json()["has_damage"] is False
    worker = {"Authorization": f"Bearer {token}"}
    lease = client.post("/worker/claim", headers=worker).json()["lease"]
    price = {"status": "found", "checked_on": "2026-11-28", "offers": [
        {"source": "Лабиринт", "url": "https://www.labirint.ru/books/42/", "price_rub": 800, "condition": "new"},
        {"source": "Читай-город", "url": "https://www.chitai-gorod.ru/product/book-42", "price_rub": 600, "condition": "new"},
    ]}
    assert client.post(f"/worker/{job_id}/complete", headers=worker, json={
        "lease": lease, "proposal": {"title": "Название", "model": "test", "ocr": {}, "price_research": price},
    }).status_code == 200
    assert client.post(f"{url}/accept", headers=WRITE, json={"edition": {"title": "Название"}}).status_code == 200
    card = client.get(f"/catalog/items/{job_id}").json()
    assert card["condition"] == "Новая"
    assert card["price_research"]["median_rub"] == 700


def test_ai_chat_keeps_photos_and_questions_private_and_replays_queue_safely(api, monkeypatch):
    client, _ = api
    token = "worker-api-test-token-longer-than-32-bytes"
    monkeypatch.setenv("CARD_MANAGER_WORKER_TOKEN", token)
    worker = {"Authorization": f"Bearer {token}"}
    chat_id, question_id = str(uuid4()), str(uuid4())
    chat_url = f"/api/ai-chats/{chat_id}"
    first_url = f"{chat_url}/questions/{question_id}"
    next_url = f"{chat_url}/questions/{uuid4()}"
    question = {"prompt": "Что за издание и какие цены?", "prices": "both"}
    assert client.get("/api/ai-chats").status_code == 401
    assert login(client).status_code == 200
    empty = {"id": chat_id, "photos": [], "turns": []}
    assert client.put(chat_url, headers=WRITE).json() == empty
    assert client.put(chat_url, headers=WRITE).json() == empty
    first_photo, second_photo = str(uuid4()), str(uuid4())
    front, back = scan_photo("red"), scan_photo("blue")
    front_url, back_url = (f"{chat_url}/photos/{shot}" for shot in (first_photo, second_photo))
    assert client.put(front_url, headers=WRITE, content=front).status_code == 200
    assert client.put(front_url, headers=WRITE, content=front).status_code == 200
    assert client.put(front_url, headers=WRITE, content=back).status_code == 409
    assert client.put(back_url, headers=WRITE, content=back).status_code == 200
    assert client.get(front_url).headers["cache-control"] == "private, no-store"

    pending = client.put(first_url, headers=WRITE, json=question).json()
    assert pending["photos"] == [first_photo, second_photo]
    assert pending["turns"] == [{"id": question_id, "prompt": question["prompt"],
                                 "status": "queued", "reply": None, "error": None}]
    assert client.put(first_url, headers=WRITE, json=question).json() == pending
    assert client.put(first_url, headers=WRITE, json={**question, "prices": "used"}).status_code == 409
    assert client.put(next_url, headers=WRITE, json=question).status_code == 409
    assert client.get("/scan/jobs").json() == []
    assert client.get(f"/scan/jobs/{question_id}").status_code == 404
    assert client.post("/worker/claim", headers=worker).json() is None

    assert client.delete(front_url, headers=WRITE).status_code == 200
    claim = client.post("/worker/claim?include_chat=true", headers=worker).json()
    assert claim["id"] == question_id
    assert claim["chat"] == {**question, "history": [], "previous_book": None}
    assert claim["photos"] == [{"side": "lab", "id": first_photo}, {"side": "lab", "id": second_photo}]
    leased = {**worker, "X-Scan-Lease": claim["lease"]}
    leased_photo = f"/worker/{question_id}/photos/lab/{first_photo}"
    assert client.get(leased_photo, headers=leased).content == front
    assert client.get(f"{leased_photo}?thumbnail=true", headers=leased).headers["content-type"] == "image/jpeg"
    complete = f"/worker/{question_id}/complete"
    assert client.post(complete, headers=worker, json={
        "lease": claim["lease"], "proposal": {"model": "test-qwen"},
    }).status_code == 422
    offer = {"source": "Тестовый магазин", "url": "https://books.example/one", "condition": "new", "price_rub": 800}
    answer = {"answer": "Книга о горах [1].", "explanation": "Заголовок совпал с предложением.",
              "book": {"title": "Книга о горах"}, "ocr": ["Книга о горах", "Сведения об издании"],
              "visual": True, "model": "test-qwen", "observations": ["Заголовок на обложке"],
              "sources": [{"source": offer["source"], "url": offer["url"]}], "consulted": [1, 4, 1],
              "prices": [{"condition": "new", "status": "found", "offers": [
                  offer, {**offer, "price_rub": 1200, "url": "https://books.example/two"},
              ]}, {"condition": "used", "status": "not_found"}]}
    assert client.post(complete, headers=worker, json={"lease": claim["lease"], "chat_reply": answer}).json() == {"status": "ready"}
    saved = client.get(chat_url).json()
    assert saved["photos"] == [second_photo]
    reply = saved["turns"][0]["reply"]
    assert reply["answer"] == answer["answer"] and reply["ocr"] == answer["ocr"]
    assert reply["consulted"] == [1] and reply["prices"][0]["median_rub"] == 1000
    assert client.get("/api/ai-chats").json() == [{"id": chat_id, "label": question["prompt"]}]
    assert client.get("/catalog/items").json() == []
    assert login(client, "senior").status_code == 200
    assert client.get("/api/ai-chats").json() == []
    assert client.get(chat_url).status_code == 404
    assert client.get(back_url).status_code == 404
    assert client.put(next_url, headers=WRITE, json=question).status_code == 404
    assert login(client).status_code == 200
    followup = {"prompt": "А есть независимое описание?", "prices": "none"}
    assert client.put(next_url, headers=WRITE, json=followup).status_code == 200
    second_claim = client.post("/worker/claim?include_chat=true", headers=worker).json()
    assert second_claim["photos"] == [{"side": "lab", "id": second_photo}]
    assert second_claim["chat"] == {**followup, "previous_book": reply["book"], "history": [
        {"question": question["prompt"], "answer": answer["answer"]},
    ]}
