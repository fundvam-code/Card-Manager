import hashlib
import io
import os
import tempfile
import time
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from PIL import Image, ImageOps, UnidentifiedImageError
from pillow_heif import register_heif_opener
from sqlalchemy import insert, or_, select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from card_manager.models import photos, stock_items

MAX_BYTES = 12 * 1024 * 1024
MAX_PIXELS = 32_000_000
MEDIA_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp", "HEIF": "image/heic"}
register_heif_opener()


def _store_file(path: Path, data: bytes):
    if path.is_file():
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        try:
            temporary.write(data)
            temporary.flush()
            os.fsync(temporary.fileno())
            os.replace(temporary.name, path)
        finally:
            Path(temporary.name).unlink(missing_ok=True)


def store_photo_files(folder: Path, data: bytes, digest: str | None = None):
    digest = digest or hashlib.sha256(data).hexdigest()
    try:
        with Image.open(io.BytesIO(data), formats=list(MEDIA_TYPES)) as image:
            if image.width * image.height > MAX_PIXELS:
                raise HTTPException(413, "Снимок превышает 32 мегапикселя")
            media_type = MEDIA_TYPES[image.format]
            thumbnail = ImageOps.exif_transpose(image)
            thumbnail.thumbnail((640, 640))
            encoded = io.BytesIO()
            thumbnail.convert("RGB").save(encoded, format="JPEG", quality=82)
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, ValueError) as exc:
        raise HTTPException(415, "Не удалось прочитать снимок. Используйте JPEG, PNG, WebP или HEIC") from exc

    directory = folder / digest[:2] / digest
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    _store_file(directory / "original", data)
    _store_file(directory / "thumbnail", encoded.getvalue())
    return digest, media_type


async def read_photo_body(request: Request) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, "Максимальный размер фотографии — 12 МБ")
        data.extend(chunk)
    if not data:
        raise HTTPException(400, "Выберите фотографию")
    return bytes(data)


def photo_response(storage: Path, digest: str, media_type: str, thumbnail: bool = False):
    path = storage / digest[:2] / digest / ("thumbnail" if thumbnail else "original")
    if not path.is_file():
        raise HTTPException(404, "Файл фотографии не найден")
    return FileResponse(
        path, media_type="image/jpeg" if thumbnail else media_type,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


def _find_photo(connection, item_id: str, photo_id: str, digest: str | None = None):
    identity = photos.c.id == photo_id
    if digest is not None:
        identity = or_(identity, photos.c.digest == digest)
    query = select(photos).where(photos.c.item_id == item_id, identity)
    return connection.execute(query.order_by((photos.c.id == photo_id).desc())).mappings().first()


def _store_photo(engine, folder: Path, item_id: str, photo_id: str, data: bytes) -> dict[str, str]:
    digest = hashlib.sha256(data).hexdigest()

    def response(previous):
        if previous["digest"] != digest:
            raise HTTPException(409, "Этот идентификатор уже использован для другого снимка")
        return {"id": previous["id"]}

    with engine.connect() as connection:
        previous = _find_photo(connection, item_id, photo_id, digest)
        if previous:
            return response(previous)

    _, media_type = store_photo_files(folder, data, digest)
    try:
        with engine.begin() as connection:
            connection.execute(insert(photos).values(
                item_id=item_id, id=photo_id, digest=digest, media_type=media_type, created_at=time.time_ns()
            ))
    except IntegrityError:
        with engine.connect() as connection:
            previous = _find_photo(connection, item_id, photo_id, digest)
            if not previous:
                raise
            return response(previous)
    return {"id": photo_id}


def add_photo_routes(router: APIRouter, storage: Path, write):
    @router.put("/items/{item_id}/photos/{photo_id}", dependencies=write)
    async def upload(item_id: UUID, photo_id: UUID, request: Request) -> dict[str, str]:
        engine = request.app.state.engine

        def item_exists():
            with engine.connect() as connection:
                return connection.scalar(select(stock_items.c.id).where(stock_items.c.id == str(item_id)))

        if not await run_in_threadpool(item_exists):
            raise HTTPException(404, "Карточка не найдена")
        data = await read_photo_body(request)
        return await run_in_threadpool(_store_photo, engine, storage, str(item_id), str(photo_id), data)

    @router.get("/items/{item_id}/photos/{photo_id}", response_class=FileResponse)
    def download(item_id: UUID, photo_id: UUID, request: Request, thumbnail: bool = False):
        with request.app.state.engine.connect() as connection:
            photo = _find_photo(connection, str(item_id), str(photo_id))
        if photo is None:
            raise HTTPException(404, "Фотография не найдена")
        return photo_response(storage, photo["digest"], photo["media_type"], thumbnail)
