import hashlib
import hmac
import os
import time
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import and_, delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from card_manager.ai_chat import ChatReply, worker_chat_context
from card_manager.catalog import EditionFields, StockFields, private_response, require_write_header
from card_manager.descriptions import DescriptionSource, changed_edition
from card_manager.models import editions, photos, scan_jobs, scan_photos, stock_items
from card_manager.photo_storage import photo_response, read_photo_body, store_photo_files
from card_manager.pricing import PriceResearch

Side = Literal[
    "front", "back", "spine", "fore_edge", "head", "tail",
    "title_page", "imprint", "last_page", "contents", "barcode", "defects",
]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=180)]
LEASE_SECONDS = 1800
MAX_ATTEMPTS = 3
MAX_DAMAGE_PHOTOS = 12
PRIMARY_PHOTO = "00000000-0000-0000-0000-000000000000"
EvidenceKey = Annotated[str, StringConstraints(pattern=r"^[a-z_]{1,20}(:[0-9a-f-]{36})?$")]


class RecognizedFields(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)] | None = None
    author: ShortText | None = None
    isbn: Annotated[str, StringConstraints(max_length=32)] | None = None
    publisher: ShortText | None = None
    year: Annotated[int, Field(ge=1, le=2100)] | None = None
    binding: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)] | None = None
    pages: Annotated[int, Field(ge=1, le=100_000)] | None = None
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=700)] | None = None


class Proposal(RecognizedFields):
    ocr: Annotated[dict[EvidenceKey, Annotated[str, StringConstraints(max_length=4000)]], Field(max_length=26)]
    price_research: PriceResearch | None = None
    description_source: DescriptionSource | None = None
    model: Annotated[str, StringConstraints(min_length=1, max_length=120)]


class WorkerResult(BaseModel):
    lease: UUID
    proposal: Proposal | None = None
    chat_reply: ChatReply | None = None
    error: Annotated[str, StringConstraints(min_length=1, max_length=300)] | None = None

    @model_validator(mode="after")
    def one_outcome(self):
        if sum(value is not None for value in (self.proposal, self.chat_reply, self.error)) != 1:
            raise ValueError("Ожидается результат или ошибка")
        return self


class ScanMode(BaseModel):
    auto_save: bool | None = None


class SubmitScan(ScanMode):
    no_damage: bool | None = None


class AcceptScan(StockFields):
    edition: EditionFields


def _owner_job(connection, job_id: str, account_id: int, lock: bool = False):
    query = select(scan_jobs).where(
        scan_jobs.c.id == job_id, scan_jobs.c.created_by == account_id, scan_jobs.c.chat_id.is_(None),
    )
    if lock:
        query = query.with_for_update()
    row = connection.execute(query).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "Съёмка не найдена")
    return row


def _shots(connection, job_id: str):
    return connection.execute(
        select(scan_photos).where(scan_photos.c.scan_id == job_id).order_by(
            scan_photos.c.side, scan_photos.c.created_at, scan_photos.c.photo_id
        )
    ).mappings().all()


def _shot_list(connection, job_id):
    return [
        {"side": shot["side"], "id": shot["photo_id"]}
        for shot in _shots(connection, job_id)
    ]


def _shot_match(job_id, side, photo_id):
    return scan_photos.c.scan_id == job_id, scan_photos.c.side == side, scan_photos.c.photo_id == photo_id


def _scan_data(connection, job):
    shots = _shot_list(connection, job["id"])
    stock = None
    if job["rerun_version"] is not None:
        stock = connection.execute(
            select(stock_items.c.condition, stock_items.c.location, stock_items.c.quantity)
            .where(stock_items.c.id == job["id"])
        ).mappings().one_or_none()
    return {
        "id": job["id"], "status": job["status"], "proposal": job["proposal"],
        "error": job["error"], "sides": list(dict.fromkeys(shot["side"] for shot in shots)),
        "photos": shots, "has_damage": job["has_damage"], "auto_save": job["auto_save"],
        "stock": dict(stock) if stock else None,
    }


def _price_for_accepted_card(job, card, condition):
    proposal = job["proposal"] or {}
    evidence = proposal.get("price_research")
    if not evidence or not evidence.get("offers"):
        return evidence
    expected = {False: "новая", True: "с повреждениями"}.get(job["has_damage"])
    if changed_edition(proposal, card.edition.model_dump()) or (expected and (condition or "").casefold() != expected):
        return PriceResearch(status="identity_changed").evidence()
    return evidence


def _edition_for_accepted_card(job, card):
    proposal = job["proposal"] or {}
    edition = card.edition.model_dump()
    source = proposal.get("description_source")
    if changed_edition(proposal, edition):
        if source and edition["description"] == proposal.get("description"):
            edition["description"] = None
        source = None
    edition["description_source"] = source if edition["description"] else None
    return edition


def _rerun_stock(connection, job):
    return connection.execute(select(
        stock_items.c.condition, stock_items.c.location, stock_items.c.quantity,
    ).where(
        stock_items.c.id == job["id"], stock_items.c.version == job["rerun_version"],
    ).with_for_update()).mappings().one_or_none()


def _save_scan_card(connection, job, card, stock=None):
    key = job["id"]
    fields = card.model_dump(exclude={"edition"})
    if stock is not None:
        for field in fields.keys() - card.model_fields_set:
            fields[field] = stock[field]
    if not fields["condition"] and job["has_damage"] is not None and (stock is None or not job["auto_save"]):
        fields["condition"] = "С повреждениями" if job["has_damage"] else "Новая"
    price_research = _price_for_accepted_card(job, card, fields["condition"])
    edition_values = _edition_for_accepted_card(job, card)
    if stock is not None:
        edition_id = str(uuid4())
        connection.execute(insert(editions).values(id=edition_id, **edition_values))
        connection.execute(update(stock_items).where(stock_items.c.id == key).values(
            edition_id=edition_id, version=stock_items.c.version + 1, price_research=price_research, **fields,
        ))
        return

    connection.execute(insert(editions).values(id=key, **edition_values))
    connection.execute(insert(stock_items).values(
        id=key, edition_id=key, created_by=job["created_by"], version=1,
        create_hash=hashlib.sha256(card.model_dump_json().encode()).hexdigest(),
        price_research=price_research, **fields,
    ))
    ordered_shots = sorted(_shots(connection, key), key=lambda shot: shot["side"] != "front")
    digests = set()
    for shot in ordered_shots:
        if shot["digest"] in digests:
            continue
        digests.add(shot["digest"])
        connection.execute(insert(photos).values(
            item_id=key, id=str(uuid4()), digest=shot["digest"],
            media_type=shot["media_type"], created_at=time.time_ns(),
        ))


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
            scan_jobs.c.created_by == account.id, scan_jobs.c.status != "saved", scan_jobs.c.chat_id.is_(None),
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
    @scanner.put("/{job_id}/photos/{side}/{photo_id}", dependencies=write)
    async def upload(
        job_id: UUID, side: Side, request: Request, photo_id: UUID | None = None,
        account=Depends(current_account),
    ):
        engine = request.app.state.engine
        key = str(job_id)
        shot_id = str(photo_id) if photo_id else PRIMARY_PHOTO
        if side != "defects" and shot_id != PRIMARY_PHOTO:
            raise HTTPException(400, "Для этого ракурса сохраняется один снимок")

        def uploadable(connection, lock=False):
            if _owner_job(connection, key, account.id, lock=lock)["status"] != "draft":
                raise HTTPException(409, "Съёмка уже передана на распознавание")

        def check_owner():
            with engine.connect() as connection:
                uploadable(connection)

        def save_photo(data):
            digest, media_type = store_photo_files(storage, data)
            match = _shot_match(key, side, shot_id)
            with engine.begin() as connection:
                uploadable(connection, lock=True)
                if side == "defects":
                    ids = connection.scalars(select(scan_photos.c.photo_id).where(
                        scan_photos.c.scan_id == key, scan_photos.c.side == side,
                    )).all()
                    if len(ids) >= MAX_DAMAGE_PHOTOS and shot_id not in ids:
                        raise HTTPException(409, "Можно приложить до 12 снимков повреждений")
                connection.execute(delete(scan_photos).where(*match))
                connection.execute(insert(scan_photos).values(
                    scan_id=key, side=side, photo_id=shot_id, created_at=time.time_ns(),
                    digest=digest, media_type=media_type,
                ))
            return {"side": side, "id": shot_id}

        await run_in_threadpool(check_owner)
        return await run_in_threadpool(save_photo, await read_photo_body(request))

    @scanner.delete("/{job_id}/photos/{side}/{photo_id}", dependencies=write)
    def remove(job_id: UUID, side: Side, photo_id: UUID, request: Request, account=Depends(current_account)):
        key = str(job_id)
        with request.app.state.engine.begin() as connection:
            if _owner_job(connection, key, account.id, lock=True)["status"] != "draft":
                raise HTTPException(409, "Съёмка уже передана на распознавание")
            connection.execute(delete(scan_photos).where(*_shot_match(key, side, str(photo_id))))
        return {"id": str(photo_id)}

    @scanner.get("/{job_id}/photos/{side}")
    @scanner.get("/{job_id}/photos/{side}/{photo_id}")
    def preview(
        job_id: UUID, side: Side, request: Request, photo_id: UUID | None = None,
        account=Depends(current_account),
    ):
        key = str(job_id)
        with request.app.state.engine.connect() as connection:
            _owner_job(connection, key, account.id)
            photo = connection.execute(select(scan_photos).where(
                *_shot_match(key, side, str(photo_id) if photo_id else PRIMARY_PHOTO)
            )).mappings().one_or_none()
        if photo is None:
            raise HTTPException(404, "Фото не найдено")
        return photo_response(storage, photo["digest"], photo["media_type"], thumbnail=True)

    @scanner.post("/{job_id}/submit", dependencies=write)
    def submit(
        job_id: UUID, request: Request, supplied: SubmitScan | None = None,
        account=Depends(current_account),
    ):
        key = str(job_id)
        with request.app.state.engine.begin() as connection:
            job = _owner_job(connection, key, account.id, lock=True)
            if job["status"] in ("draft", "failed"):
                shots = _shots(connection, key)
                if not shots:
                    raise HTTPException(409, "Добавьте хотя бы один снимок книги")
                damage_photos = any(shot["side"] == "defects" for shot in shots)
                has_damage = True if damage_photos else job["has_damage"]
                if supplied is not None and supplied.no_damage is not None:
                    if supplied.no_damage and damage_photos:
                        raise HTTPException(409, "Уберите фото повреждений или измените отметку о состоянии")
                    if not supplied.no_damage and not damage_photos:
                        raise HTTPException(409, "Добавьте фото повреждений")
                    has_damage = not supplied.no_damage
                mode = supplied.auto_save if supplied is not None else None
                connection.execute(update(scan_jobs).where(scan_jobs.c.id == key).values(
                    status="queued", attempts=0, error=None, lease=None, expires_at=None, has_damage=has_damage,
                    auto_save=job["auto_save"] if mode is None else mode,
                ))
        return read(job_id, request, account)

    @scanner.post("/{job_id}/rerun", dependencies=write)
    def rerun(job_id: UUID, request: Request, supplied: ScanMode | None = None, account=Depends(current_account)):
        key = str(job_id)
        with request.app.state.engine.begin() as connection:
            job = _owner_job(connection, key, account.id, lock=True)
            if job["status"] in ("queued", "running"):
                return _scan_data(connection, job)
            if job["status"] not in ("ready", "failed", "saved"):
                raise HTTPException(409, "Сначала отправьте снимки на распознавание")
            version = connection.scalar(select(stock_items.c.version).where(stock_items.c.id == key))
            mode = supplied.auto_save if supplied is not None else None
            connection.execute(update(scan_jobs).where(scan_jobs.c.id == key).values(
                status="queued", attempts=0, error=None, lease=None, expires_at=None,
                proposal=None, rerun_version=version, auto_save=job["auto_save"] if mode is None else mode,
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
            stock = None
            if job["rerun_version"] is not None:
                stock = _rerun_stock(connection, job)
                if stock is None:
                    raise HTTPException(409, "Карточка изменилась. Запустите повторный прогон ещё раз.")
            _save_scan_card(connection, job, card, stock)
            connection.execute(update(scan_jobs).where(scan_jobs.c.id == key).values(
                status="saved", rerun_version=None, error=None,
            ))
        return {"id": key}

    @worker.post("/claim")
    def claim(request: Request, include_chat: bool = False, include_opencode: bool = False):
        now = int(time.time())
        expired = and_(scan_jobs.c.status == "running", scan_jobs.c.expires_at <= now)
        with request.app.state.engine.begin() as connection:
            connection.execute(update(scan_jobs).where(expired, scan_jobs.c.attempts >= MAX_ATTEMPTS).values(
                status="failed", error="Mac не завершил обработку. Можно повторить распознавание.",
            ))
            query = select(scan_jobs).where(
                or_(scan_jobs.c.status == "queued", expired), scan_jobs.c.attempts < MAX_ATTEMPTS,
            )
            if not include_chat:
                query = query.where(scan_jobs.c.chat_id.is_(None))
            if not include_opencode:
                query = query.where(scan_jobs.c.auto_save.is_(False))
            job = connection.execute(query.order_by(scan_jobs.c.created_at).limit(1)
                                     .with_for_update(skip_locked=True)).mappings().first()
            if job is None:
                return None
            lease = str(uuid4())
            connection.execute(update(scan_jobs).where(scan_jobs.c.id == job["id"]).values(
                status="running", attempts=job["attempts"] + 1, lease=lease, expires_at=now + LEASE_SECONDS,
            ))
            shots = _shot_list(connection, job["id"])
            result = {
                "id": job["id"], "lease": lease, "has_damage": job["has_damage"], "photos": shots,
                "sides": [shot["side"] for shot in shots if shot["id"] == PRIMARY_PHOTO],
            }
            if job["chat_id"] is not None:
                result["chat"] = worker_chat_context(connection, job)
            return result

    @worker.post("/{job_id}/heartbeat")
    def heartbeat(job_id: UUID, request: Request, x_scan_lease: Annotated[UUID, Header()]):
        with request.app.state.engine.begin() as connection:
            _active_lease(_leased_job(connection, str(job_id), x_scan_lease, lock=True))
            connection.execute(update(scan_jobs).where(scan_jobs.c.id == str(job_id)).values(
                expires_at=int(time.time()) + LEASE_SECONDS,
            ))
        return {"status": "running"}

    @worker.get("/{job_id}/photos/{side}")
    @worker.get("/{job_id}/photos/{side}/{photo_id}")
    def worker_photo(
        job_id: UUID, side: Side | Literal["lab"], request: Request, x_scan_lease: Annotated[UUID, Header()],
        photo_id: UUID | None = None, thumbnail: bool = False,
    ):
        key = str(job_id)
        with request.app.state.engine.connect() as connection:
            _active_lease(_leased_job(connection, key, x_scan_lease))
            photo = connection.execute(select(scan_photos).where(
                *_shot_match(key, side, str(photo_id) if photo_id else PRIMARY_PHOTO)
            )).mappings().one_or_none()
        if photo is None:
            raise HTTPException(404, "Фото не найдено")
        return photo_response(storage, photo["digest"], photo["media_type"], thumbnail=thumbnail)

    @worker.post("/{job_id}/description-reference")
    def description_reference(
        job_id: UUID, supplied: RecognizedFields, request: Request, x_scan_lease: Annotated[UUID, Header()],
    ):
        key = str(job_id)
        with request.app.state.engine.connect() as connection:
            _active_lease(_leased_job(connection, key, x_scan_lease))
            try:
                isbn = EditionFields.normalize_isbn(supplied.isbn)
            except ValueError:
                isbn = None
            if isbn:
                match = editions.c.isbn == isbn
                if supplied.title:
                    match = and_(match, func.lower(editions.c.title) == supplied.title.lower())
            elif supplied.title and supplied.author and supplied.year and supplied.publisher:
                match = and_(
                    func.lower(editions.c.title) == supplied.title.lower(),
                    func.lower(editions.c.author) == supplied.author.lower(),
                    editions.c.year == supplied.year,
                    func.lower(editions.c.publisher) == supplied.publisher.lower(),
                )
            else:
                return None
            other_item = select(stock_items.c.id).where(
                stock_items.c.edition_id == editions.c.id, stock_items.c.id != key,
            ).exists()
            entry = connection.execute(select(editions.c.id, editions.c.description, editions.c.description_source)
                .where(match, other_item, editions.c.description.is_not(None))
                .order_by(editions.c.id).limit(1)).mappings().first()
        if entry is None or not entry["description"]:
            return None
        source = entry["description_source"] or {"source": "Карточка Card Manager", "edition_id": entry["id"]}
        return {"text": entry["description"], "source": source, "use_as_is": True}

    @worker.post("/{job_id}/complete")
    def complete(job_id: UUID, supplied: WorkerResult, request: Request):
        key = str(job_id)
        with request.app.state.engine.begin() as connection:
            job = _leased_job(connection, key, supplied.lease, lock=True)
            if job["status"] in ("ready", "failed", "saved"):
                return {"status": job["status"]}
            _active_lease(job)
            is_chat = job["chat_id"] is not None
            if (is_chat and supplied.proposal) or (not is_chat and supplied.chat_reply):
                raise HTTPException(422, "Формат результата не соответствует заданию")
            if supplied.chat_reply:
                connection.execute(update(scan_jobs).where(scan_jobs.c.id == key).values(
                    status="ready", proposal=supplied.chat_reply.result(), error=None, expires_at=None,
                ))
                return {"status": "ready"}
            proposal = supplied.proposal.model_dump(mode="json") if supplied.proposal else None
            if proposal and not proposal["description_source"]:
                proposal["description"] = None
            invalid_isbn = False
            if proposal and proposal["isbn"]:
                try:
                    proposal["isbn"] = EditionFields.normalize_isbn(proposal["isbn"])
                except ValueError:
                    proposal["isbn"] = None
                    invalid_isbn = True
            if proposal is not None and supplied.proposal.price_research is not None:
                proposal["price_research"] = supplied.proposal.price_research.evidence()
                found = proposal["price_research"]["offers"]
                unknown_condition = job["has_damage"] is None
                condition = "used" if job["has_damage"] else "new"
                if found and (invalid_isbn or unknown_condition or any(offer["condition"] != condition for offer in found)):
                    proposal["price_research"] = PriceResearch(status="not_found").evidence()
            status = "ready" if proposal is not None else "failed"
            error = supplied.error
            if proposal is not None and job["auto_save"]:
                stock = _rerun_stock(connection, job) if job["rerun_version"] is not None else None
                if job["rerun_version"] is not None and stock is None:
                    error = "За время обработки карточка изменилась. Запустите повторный прогон ещё раз."
                elif not (proposal["title"] or proposal["isbn"]):
                    error = "Название и ISBN не распознаны. Проверьте черновик по снимкам."
                else:
                    card = AcceptScan(edition=EditionFields.model_validate(proposal))
                    _save_scan_card(connection, {**job, "proposal": proposal}, card, stock)
                    status = "saved"
            connection.execute(update(scan_jobs).where(scan_jobs.c.id == key).values(
                status=status, proposal=proposal, error=error, expires_at=None,
                rerun_version=None if status == "saved" else job["rerun_version"],
            ))
        return {"status": status}

    root.include_router(scanner)
    root.include_router(worker)
    return root
