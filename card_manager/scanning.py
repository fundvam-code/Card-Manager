import hashlib
import hmac
import os
import time
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import and_, delete, insert, or_, select, update
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from card_manager.catalog import EditionInput, StockInput, private_response, require_write_header
from card_manager.models import editions, photos, scan_jobs, scan_photos, stock_items
from card_manager.photo_storage import photo_response, read_photo_body, store_photo_files

Side = Literal[
    "front", "back", "spine", "fore_edge", "head", "tail",
    "title_page", "imprint", "barcode", "defects",
]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
LEASE_SECONDS = 1800
MAX_ATTEMPTS = 3


class RecognizedFields(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)] | None = None
    author: ShortText | None = None
    isbn: Annotated[str, StringConstraints(max_length=32)] | None = None
    publisher: ShortText | None = None
    year: Annotated[int, Field(ge=1, le=2100)] | None = None
    binding: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] | None = None
    pages: Annotated[int, Field(ge=1, le=100_000)] | None = None


class Proposal(RecognizedFields):
    ocr: Annotated[dict[Side, Annotated[str, StringConstraints(max_length=4000)]], Field(max_length=10)]
    model: Annotated[str, StringConstraints(min_length=1, max_length=120)]


class WorkerResult(BaseModel):
    lease: UUID
    proposal: Proposal | None = None
    error: Annotated[str, StringConstraints(min_length=1, max_length=300)] | None = None

    @model_validator(mode="after")
    def one_outcome(self):
        if (self.proposal is None) == (self.error is None):
            raise ValueError("Ожидается результат или ошибка")
        return self


class AcceptScan(StockInput):
    edition: EditionInput


def _owner_job(connection, job_id: str, account_id: int, lock: bool = False):
    query = select(scan_jobs).where(scan_jobs.c.id == job_id, scan_jobs.c.created_by == account_id)
    if lock:
        query = query.with_for_update()
    row = connection.execute(query).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "Съёмка не найдена")
    return row


def _shots(connection, job_id: str):
    return connection.execute(
        select(scan_photos).where(scan_photos.c.scan_id == job_id).order_by(scan_photos.c.side)
    ).mappings().all()


def _scan_data(connection, job):
    return {
        "id": job["id"], "status": job["status"], "proposal": job["proposal"],
        "error": job["error"], "sides": [shot["side"] for shot in _shots(connection, job["id"])],
    }


def _worker_auth(authorization: Annotated[str | None, Header()] = None):
    worker_token = os.environ.get("CARD_MANAGER_WORKER_TOKEN", "")
    if len(worker_token) < 32:
        raise HTTPException(503, "Обработчик распознавания не настроен")
    if not authorization or not hmac.compare_digest(authorization.encode(), f"Bearer {worker_token}".encode()):
        raise HTTPException(401, "Требуется токен обработчика")


def _leased_job(connection, job_id: str, lease: UUID, lock: bool = False):
    query = select(scan_jobs).where(scan_jobs.c.id == job_id, scan_jobs.c.lease == str(lease))
    if lock:
        query = query.with_for_update()
    row = connection.execute(query).mappings().one_or_none()
    if row is None:
        raise HTTPException(409, "Аренда задания недействительна")
    return row


def _active_lease(row):
    if row["status"] != "running" or row["expires_at"] is None or row["expires_at"] <= int(time.time()):
        raise HTTPException(409, "Срок аренды задания истёк")


def create_scan_router(current_account, storage: Path) -> APIRouter:
    root = APIRouter(dependencies=[Depends(private_response)])
    scanner = APIRouter(prefix="/scan/jobs", dependencies=[Depends(current_account)], tags=["scan"])
    worker = APIRouter(prefix="/worker", dependencies=[Depends(_worker_auth)], tags=["worker"])
    write = [Depends(require_write_header)]

    @scanner.get("")
    def scans(request: Request, account=Depends(current_account)):
        query = select(scan_jobs).where(
            scan_jobs.c.created_by == account.id, scan_jobs.c.status != "saved",
        ).order_by(scan_jobs.c.created_at.desc()).limit(30)
        with request.app.state.engine.connect() as connection:
            return [_scan_data(connection, job) for job in connection.execute(query).mappings().all()]

    @scanner.put("/{job_id}", dependencies=write)
    def start(job_id: UUID, request: Request, account=Depends(current_account)):
        engine = request.app.state.engine
        key = str(job_id)
        try:
            with engine.begin() as connection:
                connection.execute(insert(scan_jobs).values(
                    id=key, created_by=account.id, created_at=time.time_ns(), status="draft", attempts=0,
                ))
        except IntegrityError:
            with engine.connect() as connection:
                _owner_job(connection, key, account.id)
        return read(job_id, request, account)

    @scanner.get("/{job_id}")
    def read(job_id: UUID, request: Request, account=Depends(current_account)):
        with request.app.state.engine.connect() as connection:
            return _scan_data(connection, _owner_job(connection, str(job_id), account.id))

    @scanner.put("/{job_id}/photos/{side}", dependencies=write)
    async def upload(job_id: UUID, side: Side, request: Request, account=Depends(current_account)):
        engine = request.app.state.engine
        key = str(job_id)

        def uploadable(connection, lock=False):
            if _owner_job(connection, key, account.id, lock=lock)["status"] != "draft":
                raise HTTPException(409, "Съёмка уже передана на распознавание")

        def check_owner():
            with engine.connect() as connection:
                uploadable(connection)

        def save_photo(data):
            digest, media_type = store_photo_files(storage, data)
            match = (scan_photos.c.scan_id == key, scan_photos.c.side == side)
            with engine.begin() as connection:
                uploadable(connection, lock=True)
                connection.execute(delete(scan_photos).where(*match))
                connection.execute(insert(scan_photos).values(
                    scan_id=key, side=side, digest=digest, media_type=media_type,
                ))
            return {"side": side}

        await run_in_threadpool(check_owner)
        return await run_in_threadpool(save_photo, await read_photo_body(request))

    @scanner.get("/{job_id}/photos/{side}")
    def preview(job_id: UUID, side: Side, request: Request, account=Depends(current_account)):
        key = str(job_id)
        with request.app.state.engine.connect() as connection:
            _owner_job(connection, key, account.id)
            photo = connection.execute(select(scan_photos).where(
                scan_photos.c.scan_id == key, scan_photos.c.side == side,
            )).mappings().one_or_none()
        if photo is None:
            raise HTTPException(404, "Фото не найдено")
        return photo_response(storage, photo["digest"], photo["media_type"], thumbnail=True)

    @scanner.post("/{job_id}/submit", dependencies=write)
    def submit(job_id: UUID, request: Request, account=Depends(current_account)):
        key = str(job_id)
        with request.app.state.engine.begin() as connection:
            job = _owner_job(connection, key, account.id, lock=True)
            if job["status"] in ("draft", "failed"):
                if not _shots(connection, key):
                    raise HTTPException(409, "Добавьте хотя бы один снимок книги")
                connection.execute(update(scan_jobs).where(scan_jobs.c.id == key).values(
                    status="queued", attempts=0, error=None, lease=None, expires_at=None,
                ))
        return read(job_id, request, account)

    @scanner.post("/{job_id}/accept", dependencies=write)
    def accept(job_id: UUID, card: AcceptScan, request: Request, account=Depends(current_account)):
        key = str(job_id)
        with request.app.state.engine.begin() as connection:
            job = _owner_job(connection, key, account.id, lock=True)
            if job["status"] == "saved":
                return {"id": key}
            if job["status"] != "ready":
                raise HTTPException(409, "Распознавание ещё не завершено")
            connection.execute(insert(editions).values(id=key, **card.edition.model_dump()))
            connection.execute(insert(stock_items).values(
                id=key, edition_id=key, created_by=account.id, version=1,
                create_hash=hashlib.sha256(card.model_dump_json().encode()).hexdigest(),
                **card.model_dump(exclude={"edition"}),
            ))
            unique_shots = {shot["digest"]: shot for shot in _shots(connection, key)}
            for shot in unique_shots.values():
                connection.execute(insert(photos).values(
                    item_id=key, id=str(uuid4()), digest=shot["digest"],
                    media_type=shot["media_type"], created_at=time.time_ns(),
                ))
            connection.execute(update(scan_jobs).where(scan_jobs.c.id == key).values(status="saved"))
        return {"id": key}

    @worker.post("/claim")
    def claim(request: Request):
        now = int(time.time())
        expired = and_(scan_jobs.c.status == "running", scan_jobs.c.expires_at <= now)
        with request.app.state.engine.begin() as connection:
            connection.execute(update(scan_jobs).where(expired, scan_jobs.c.attempts >= MAX_ATTEMPTS).values(
                status="failed", error="Mac не завершил обработку. Можно повторить распознавание.",
            ))
            job = connection.execute(
                select(scan_jobs)
                .where(or_(scan_jobs.c.status == "queued", expired), scan_jobs.c.attempts < MAX_ATTEMPTS)
                .order_by(scan_jobs.c.created_at).limit(1).with_for_update(skip_locked=True)
            ).mappings().first()
            if job is None:
                return None
            lease = str(uuid4())
            connection.execute(update(scan_jobs).where(scan_jobs.c.id == job["id"]).values(
                status="running", attempts=job["attempts"] + 1, lease=lease, expires_at=now + LEASE_SECONDS,
            ))
            return {"id": job["id"], "lease": lease, "sides": [s["side"] for s in _shots(connection, job["id"])]}

    @worker.post("/{job_id}/heartbeat")
    def heartbeat(job_id: UUID, request: Request, x_scan_lease: Annotated[UUID, Header()]):
        with request.app.state.engine.begin() as connection:
            _active_lease(_leased_job(connection, str(job_id), x_scan_lease, lock=True))
            connection.execute(update(scan_jobs).where(scan_jobs.c.id == str(job_id)).values(
                expires_at=int(time.time()) + LEASE_SECONDS,
            ))
        return {"status": "running"}

    @worker.get("/{job_id}/photos/{side}")
    def worker_photo(job_id: UUID, side: Side, request: Request, x_scan_lease: Annotated[UUID, Header()]):
        key = str(job_id)
        with request.app.state.engine.connect() as connection:
            _active_lease(_leased_job(connection, key, x_scan_lease))
            photo = connection.execute(select(scan_photos).where(
                scan_photos.c.scan_id == key, scan_photos.c.side == side,
            )).mappings().one_or_none()
        if photo is None:
            raise HTTPException(404, "Фото не найдено")
        return photo_response(storage, photo["digest"], photo["media_type"])

    @worker.post("/{job_id}/complete")
    def complete(job_id: UUID, supplied: WorkerResult, request: Request):
        key = str(job_id)
        with request.app.state.engine.begin() as connection:
            job = _leased_job(connection, key, supplied.lease, lock=True)
            if job["status"] in ("ready", "failed", "saved"):
                return {"status": job["status"]}
            _active_lease(job)
            proposal = supplied.proposal.model_dump() if supplied.proposal else None
            if proposal and proposal["isbn"]:
                try:
                    proposal["isbn"] = EditionInput.normalize_isbn(proposal["isbn"])
                except ValueError:
                    proposal["isbn"] = None
            status = "ready" if proposal is not None else "failed"
            connection.execute(update(scan_jobs).where(scan_jobs.c.id == key).values(
                status=status, proposal=proposal, error=supplied.error, expires_at=None,
            ))
        return {"status": status}

    root.include_router(scanner)
    root.include_router(worker)
    return root
