import hashlib
import time
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import delete, func, insert, select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from card_manager.catalog import private_response, require_write_header
from card_manager.descriptions import DescriptionSource
from card_manager.models import ai_chat_photos, ai_chats, scan_jobs, scan_photos
from card_manager.photo_storage import photo_response, read_photo_body, store_photo_files
from card_manager.pricing import PriceResearch

MAX_CHAT_PHOTOS = 6
ACTIVE = ("queued", "running")
PriceMode = Literal["none", "new", "used", "both"]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=350)]


class ChatQuestion(BaseModel):
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    prices: PriceMode = "none"


class ChatBook(BaseModel):
    title: Annotated[str, StringConstraints(max_length=240)] | None = None
    author: Annotated[str, StringConstraints(max_length=180)] | None = None
    isbn: Annotated[str, StringConstraints(max_length=32)] | None = None


class ChatPriceGroup(PriceResearch):
    condition: Literal["new", "used"]

    @model_validator(mode="after")
    def matching_condition(self):
        if any(offer.condition != self.condition for offer in self.offers):
            raise ValueError("У предложений должно совпадать состояние")
        return self


class ChatSource(DescriptionSource):
    excerpt: Annotated[str, StringConstraints(max_length=700)] | None = None


class ChatReply(BaseModel):
    answer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=6000)]
    explanation: Annotated[str, StringConstraints(max_length=900)] = ""
    observations: Annotated[list[Short], Field(max_length=6)] = Field(default_factory=list)
    book: ChatBook
    ocr: Annotated[list[Annotated[str, StringConstraints(max_length=3500)]], Field(max_length=MAX_CHAT_PHOTOS)]
    visual: bool
    model: Annotated[str, StringConstraints(min_length=1, max_length=120)]
    prices: Annotated[list[ChatPriceGroup], Field(max_length=2)] = Field(default_factory=list)
    sources: Annotated[list[ChatSource], Field(max_length=18)] = Field(default_factory=list)
    consulted: Annotated[list[Annotated[int, Field(ge=1, le=18)]], Field(max_length=18)] = Field(default_factory=list)

    def result(self):
        values = self.model_dump(mode="json")
        values["prices"] = [group.evidence() for group in self.prices]
        values["consulted"] = sorted({index for index in self.consulted if index <= len(self.sources)})
        return values


def _owned_chat(connection, chat_id, user_id, lock=False):
    query = select(ai_chats.c.id).where(ai_chats.c.id == chat_id, ai_chats.c.created_by == user_id)
    if lock:
        query = query.with_for_update()
    if connection.scalar(query) is None:
        raise HTTPException(404, "Диалог не найден")


def _photos(connection, chat_id):
    query = select(ai_chat_photos).where(ai_chat_photos.c.chat_id == chat_id)
    return connection.execute(query.order_by(ai_chat_photos.c.created_at, ai_chat_photos.c.id)).mappings().all()


def _chat_detail(connection, chat_id):
    jobs = connection.execute(select(
        scan_jobs.c.id, scan_jobs.c.chat_prompt, scan_jobs.c.chat_prices,
        scan_jobs.c.status, scan_jobs.c.proposal, scan_jobs.c.error,
    ).where(scan_jobs.c.chat_id == chat_id).order_by(scan_jobs.c.created_at.desc()).limit(16)).mappings().all()
    return {
        "id": chat_id, "photos": [photo["id"] for photo in _photos(connection, chat_id)],
        "turns": [
            {"id": job["id"], "prompt": job["chat_prompt"], "status": job["status"],
             "reply": job["proposal"], "error": job["error"]}
            for job in reversed(jobs)
        ],
    }


def worker_chat_context(connection, job):
    chat_id = job["chat_id"]
    query = select(scan_jobs.c.chat_prompt, scan_jobs.c.proposal).where(
        scan_jobs.c.chat_id == chat_id, scan_jobs.c.created_at < job["created_at"],
        scan_jobs.c.status == "ready",
    ).order_by(scan_jobs.c.created_at.desc()).limit(3)
    previous_turns = list(reversed(connection.execute(query).mappings().all()))
    history = [
        {"question": previous["chat_prompt"][:650], "answer": previous["proposal"]["answer"][:750]}
        for previous in previous_turns
    ]
    previous_book = previous_turns[-1]["proposal"].get("book") if previous_turns else None
    return {"prompt": job["chat_prompt"], "prices": job["chat_prices"], "history": history,
            "previous_book": previous_book}


def create_ai_chat_router(current_account, storage: Path) -> APIRouter:
    api = APIRouter(prefix="/api/ai-chats", tags=["AI chat"],
                    dependencies=[Depends(current_account), Depends(private_response)])
    write = [Depends(require_write_header)]

    @api.get("")
    def chats(request: Request, account=Depends(current_account)):
        last_prompt = select(scan_jobs.c.chat_prompt).where(scan_jobs.c.chat_id == ai_chats.c.id).order_by(
            scan_jobs.c.created_at.desc()
        ).limit(1).scalar_subquery()
        with request.app.state.engine.connect() as connection:
            records = connection.execute(
                select(ai_chats.c.id, last_prompt.label("label"))
                .where(ai_chats.c.created_by == account.id)
                .order_by(ai_chats.c.created_at.desc()).limit(20)
            ).mappings().all()
        return [{"id": record["id"], "label": (record["label"] or "Новый диалог")[:90]} for record in records]

    @api.put("/{chat_id}", dependencies=write)
    def start(chat_id: UUID, request: Request, account=Depends(current_account)):
        key = str(chat_id)
        engine = request.app.state.engine
        try:
            with engine.begin() as connection:
                connection.execute(insert(ai_chats).values(id=key, created_by=account.id, created_at=time.time_ns()))
        except IntegrityError:
            with engine.connect() as connection:
                _owned_chat(connection, key, account.id)
        return detail(chat_id, request, account)

    @api.get("/{chat_id}")
    def detail(chat_id: UUID, request: Request, account=Depends(current_account)):
        key = str(chat_id)
        with request.app.state.engine.connect() as connection:
            _owned_chat(connection, key, account.id)
            return _chat_detail(connection, key)

    @api.put("/{chat_id}/photos/{photo_id}", dependencies=write)
    async def upload(chat_id: UUID, photo_id: UUID, request: Request, account=Depends(current_account)):
        key, image_id = str(chat_id), str(photo_id)
        engine = request.app.state.engine
        match = (ai_chat_photos.c.chat_id == key, ai_chat_photos.c.id == image_id)

        def verify():
            with engine.connect() as connection:
                _owned_chat(connection, key, account.id)

        def save(data):
            digest = hashlib.sha256(data).hexdigest()
            with engine.begin() as connection:
                _owned_chat(connection, key, account.id, lock=True)
                previous = connection.scalar(select(ai_chat_photos.c.digest).where(*match))
                if previous is not None:
                    if previous != digest:
                        raise HTTPException(409, "Этот идентификатор уже занят другим снимком")
                    return {"id": image_id}
                count = connection.scalar(select(func.count()).select_from(ai_chat_photos)
                                          .where(ai_chat_photos.c.chat_id == key))
                if count >= MAX_CHAT_PHOTOS:
                    raise HTTPException(409, "В диалог можно добавить до шести фотографий")
                _, media_type = store_photo_files(storage, data, digest)
                connection.execute(insert(ai_chat_photos).values(
                    chat_id=key, id=image_id, digest=digest, media_type=media_type, created_at=time.time_ns(),
                ))
            return {"id": image_id}

        await run_in_threadpool(verify)
        return await run_in_threadpool(save, await read_photo_body(request))

    @api.delete("/{chat_id}/photos/{photo_id}", dependencies=write)
    def detach(chat_id: UUID, photo_id: UUID, request: Request, account=Depends(current_account)):
        key = str(chat_id)
        with request.app.state.engine.begin() as connection:
            _owned_chat(connection, key, account.id, lock=True)
            connection.execute(delete(ai_chat_photos).where(
                ai_chat_photos.c.chat_id == key, ai_chat_photos.c.id == str(photo_id),
            ))
        return {"id": str(photo_id)}

    @api.get("/{chat_id}/photos/{photo_id}")
    def preview(chat_id: UUID, photo_id: UUID, request: Request, account=Depends(current_account)):
        key = str(chat_id)
        with request.app.state.engine.connect() as connection:
            _owned_chat(connection, key, account.id)
            shot = connection.execute(select(ai_chat_photos).where(
                ai_chat_photos.c.chat_id == key, ai_chat_photos.c.id == str(photo_id),
            )).mappings().one_or_none()
        if shot is None:
            raise HTTPException(404, "Фото не найдено")
        return photo_response(storage, shot["digest"], shot["media_type"], thumbnail=True)

    @api.put("/{chat_id}/questions/{question_id}", dependencies=write)
    def ask(chat_id: UUID, question_id: UUID, supplied: ChatQuestion, request: Request, account=Depends(current_account)):
        key, job_id = str(chat_id), str(question_id)
        engine = request.app.state.engine
        try:
            with engine.begin() as connection:
                _owned_chat(connection, key, account.id, lock=True)
                previous = connection.execute(
                    select(scan_jobs.c.chat_id, scan_jobs.c.chat_prompt, scan_jobs.c.chat_prices)
                    .where(scan_jobs.c.id == job_id)
                ).one_or_none()
                if previous is not None:
                    if tuple(previous) != (key, supplied.prompt, supplied.prices):
                        raise HTTPException(409, "Идентификатор уже использован для другого вопроса")
                else:
                    active = connection.scalar(select(scan_jobs.c.id)
                        .where(scan_jobs.c.chat_id == key, scan_jobs.c.status.in_(ACTIVE)).limit(1))
                    if active is not None:
                        raise HTTPException(409, "Сначала дождитесь ответа на предыдущий вопрос")
                    connection.execute(insert(scan_jobs).values(
                        id=job_id, chat_id=key, created_by=account.id, created_at=time.time_ns(),
                        chat_prompt=supplied.prompt, chat_prices=supplied.prices, status="queued", attempts=0,
                    ))
                    snapshot = [{
                        "scan_id": job_id, "side": "lab", "photo_id": shot["id"], "created_at": shot["created_at"],
                        "digest": shot["digest"], "media_type": shot["media_type"],
                    } for shot in _photos(connection, key)]
                    if snapshot:
                        connection.execute(insert(scan_photos), snapshot)
        except IntegrityError as exc:
            raise HTTPException(409, "Идентификатор уже использован для другого вопроса") from exc
        return detail(chat_id, request, account)

    return api
