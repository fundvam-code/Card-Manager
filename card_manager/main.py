import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StringConstraints
from sqlalchemy import delete, insert, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from card_manager.ai_chat import create_ai_chat_router
from card_manager.catalog import create_catalog_router
from card_manager.db import database_engine
from card_manager.login_guard import LoginGuard
from card_manager.models import ai_chat_photos, ai_chats, editions, photos, scan_jobs, scan_photos, sessions, stock_items, users
from card_manager.scanning import create_scan_router
from card_manager.security import normalize_username, token_hash, verify_password

SESSION_COOKIE = "card_manager_session"
SESSION_SECONDS = 8 * 60 * 60
DUMMY_HASH = "00" * 16 + ":" + "00" * 32


class Credentials(BaseModel):
    username: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=256)]


class Account(BaseModel):
    id: int
    username: str
    role: str


def unauthorized() -> HTTPException:
    return HTTPException(status_code=401, detail="Требуется вход в систему")


def create_app(
    engine: Engine | None = None,
    secure_cookie: bool = True,
    photo_storage: Path | None = None,
    trust_client_ip_header: bool = False,
) -> FastAPI:
    login_guard = LoginGuard()
    storage = photo_storage or Path(os.environ.get("CARD_MANAGER_PHOTOS_DIR", "var/photos"))
    web_dist = Path(os.environ.get("CARD_MANAGER_WEB_DIST", "web/dist"))

    @asynccontextmanager
    async def lifespan(api: FastAPI):
        api.state.engine = engine if engine is not None else database_engine()
        try:
            yield
        finally:
            if engine is None:
                api.state.engine.dispose()

    api = FastAPI(title="Card Manager", lifespan=lifespan)
    account_columns = (users.c.id, users.c.username, users.c.role)
    cookie_options = {"secure": secure_cookie, "httponly": True, "samesite": "strict", "path": "/"}

    def current_account(
        token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
    ) -> Account:
        if not token or len(token) != 43:
            raise unauthorized()
        with api.state.engine.connect() as connection:
            row = connection.execute(
                select(*account_columns)
                .join(sessions, sessions.c.user_id == users.c.id)
                .where(
                    sessions.c.token_hash == token_hash(token),
                    sessions.c.expires_at > int(time.time()),
                    users.c.active.is_(True),
                )
            ).mappings().one_or_none()
        if row is None:
            raise unauthorized()
        return Account.model_validate(dict(row))

    def admin_account(account: Annotated[Account, Depends(current_account)]) -> Account:
        if account.role != "admin":
            raise HTTPException(status_code=403, detail="Требуется роль администратора")
        return account

    @api.get("/healthz")
    def health():
        return {"status": "ok"}

    @api.get("/readyz")
    def ready():
        try:
            with api.state.engine.connect() as connection:
                required_columns = (
                    (users.c.id,), (sessions.c.token_hash,), (editions.c.description_source,),
                    (stock_items.c.price_research,), (photos.c.id,),
                    (scan_jobs.c.has_damage, scan_jobs.c.rerun_version, scan_jobs.c.auto_save),
                    (scan_jobs.c.chat_id, scan_jobs.c.chat_prompt, scan_jobs.c.chat_prices),
                    (scan_photos.c.photo_id,), (ai_chats.c.id,), (ai_chat_photos.c.chat_id,),
                )
                for columns in required_columns:
                    connection.execute(select(*columns).limit(1))
        except SQLAlchemyError as exc:
            raise HTTPException(status_code=503, detail="База данных недоступна") from exc
        return {"status": "ready"}

    @api.post("/auth/login")
    def login(
        credentials: Credentials,
        request: Request,
        response: Response,
        content_type: Annotated[str | None, Header()] = None,
        previous_token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
    ) -> Account:
        if not content_type or content_type.split(";", 1)[0].strip().lower() != "application/json":
            raise HTTPException(status_code=415, detail="Ожидается JSON")
        try:
            username = normalize_username(credentials.username)
        except ValueError as exc:
            raise unauthorized() from exc
        client_ip = request.client.host if request.client else "unknown"
        if trust_client_ip_header:
            client_ip = request.headers.get("X-Card-Manager-Client-IP", client_ip)
        with login_guard.attempt(client_ip):
            with api.state.engine.connect() as connection:
                row = connection.execute(
                    select(*account_columns, users.c.password_hash, users.c.active)
                    .where(users.c.username == username)
                ).mappings().one_or_none()
            if not verify_password(credentials.password, row["password_hash"] if row else DUMMY_HASH):
                raise unauthorized()
        if row is None or not row["active"]:
            raise unauthorized()

        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with api.state.engine.begin() as connection:
            if previous_token and len(previous_token) == 43:
                connection.execute(delete(sessions).where(sessions.c.token_hash == token_hash(previous_token)))
            connection.execute(
                delete(sessions).where(sessions.c.user_id == row["id"], sessions.c.expires_at <= now)
            )
            connection.execute(
                insert(sessions).values(token_hash=token_hash(token), user_id=row["id"],
                                        expires_at=now + SESSION_SECONDS)
            )
        response.set_cookie(SESSION_COOKIE, token, max_age=SESSION_SECONDS, **cookie_options)
        response.headers["Cache-Control"] = "no-store"
        return Account.model_validate(dict(row))

    @api.post("/auth/logout", status_code=204)
    def logout(
        x_card_manager_request: Annotated[str, Header()],
        token: Annotated[str | None, Cookie(alias=SESSION_COOKIE)] = None,
    ) -> Response:
        if x_card_manager_request != "1":
            raise HTTPException(status_code=400, detail="Неверный заголовок запроса")
        if token and len(token) == 43:
            with api.state.engine.begin() as connection:
                connection.execute(delete(sessions).where(sessions.c.token_hash == token_hash(token)))
        response = Response(status_code=204, headers={"Cache-Control": "no-store"})
        response.delete_cookie(SESSION_COOKIE, **cookie_options)
        return response

    @api.get("/auth/me")
    def me(account: Annotated[Account, Depends(current_account)], response: Response) -> Account:
        response.headers["Cache-Control"] = "no-store"
        return account

    @api.get("/admin/users")
    def list_users(
        _: Annotated[Account, Depends(admin_account)], response: Response
    ) -> list[Account]:
        response.headers["Cache-Control"] = "no-store"
        with api.state.engine.connect() as connection:
            return [
                Account.model_validate(dict(row))
                for row in connection.execute(select(*account_columns).order_by(users.c.id)).mappings()
            ]

    api.include_router(create_catalog_router(current_account, storage))
    api.include_router(create_scan_router(current_account, storage))
    api.include_router(create_ai_chat_router(current_account, storage))
    if (web_dist / "index.html").is_file():
        api.mount("/assets", StaticFiles(directory=web_dist / "assets"), name="web-assets")

        @api.get("/", include_in_schema=False)
        @api.get("/ai-chat", include_in_schema=False)
        def web_index():
            return FileResponse(web_dist / "index.html", headers={"Cache-Control": "no-cache"})

    return api


application = create_app(
    secure_cookie=os.environ.get("CARD_MANAGER_COOKIE_SECURE", "true") != "false",
    trust_client_ip_header=os.environ.get("CARD_MANAGER_TRUST_CLIENT_IP_HEADER") == "true",
)
