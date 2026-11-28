import hashlib
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator
from sqlalchemy import insert, or_, select, update
from sqlalchemy.exc import IntegrityError

from card_manager.descriptions import DescriptionSource
from card_manager.models import editions, photos, stock_items
from card_manager.photo_storage import add_photo_routes
from card_manager.pricing import PriceResearch

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
Text180 = Annotated[str, StringConstraints(strip_whitespace=True, max_length=180)]


class EditionFields(BaseModel):
    title: Title | None = None
    author: Text180 | None = None
    isbn: Annotated[str, StringConstraints(max_length=32)] | None = None
    publisher: Text180 | None = None
    year: Annotated[int, Field(ge=1, le=2100)] | None = None
    binding: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] | None = None
    pages: Annotated[int, Field(ge=1, le=100_000)] | None = None
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=700)] | None = None

    @field_validator("isbn")
    @classmethod
    def normalize_isbn(cls, value):
        if value is None or not value.strip():
            return None
        isbn = value.replace("-", "").replace(" ", "").upper()
        if len(isbn) == 10 and isbn[:9].isascii() and isbn[:9].isdigit() and isbn[-1] in "0123456789X":
            digits = [int(digit) for digit in isbn[:9]] + [10 if isbn[-1] == "X" else int(isbn[-1])]
            if sum((10 - index) * digit for index, digit in enumerate(digits)) % 11 == 0:
                isbn = "978" + isbn[:9]
                total = sum(int(digit) * (1 if index % 2 == 0 else 3) for index, digit in enumerate(isbn))
                return isbn + str(-total % 10)
        if len(isbn) == 13 and isbn.startswith(("978", "979")) and isbn.isascii() and isbn.isdigit():
            if sum(int(digit) * (1 if index % 2 == 0 else 3) for index, digit in enumerate(isbn)) % 10 == 0:
                return isbn
        raise ValueError("Проверьте ISBN и контрольную цифру")


class EditionInput(EditionFields):
    title: Title


class Edition(EditionFields):
    id: str
    description_source: DescriptionSource | None = None


Location = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Quantity = Annotated[int, Field(ge=0, le=1_000_000)]


class StockFields(BaseModel):
    condition: Title | None = None
    location: Location | None = None
    quantity: Quantity | None = None


class StockInput(StockFields):
    condition: Title
    location: Location
    quantity: Quantity


class CreateStock(StockInput):
    edition: EditionInput | None = None
    edition_id: UUID | None = None

    @model_validator(mode="after")
    def exactly_one_edition(self):
        if (self.edition is None) == (self.edition_id is None):
            raise ValueError("Выберите издание или заполните данные новой книги")
        return self


class ChangeStock(StockInput):
    version: Annotated[int, Field(ge=1)]


class StoredPriceResearch(PriceResearch):
    median_rub: int | None = None


class StockItem(StockFields):
    id: str
    version: int
    edition: Edition
    photo_ids: list[str]
    price_research: StoredPriceResearch | None = None


def require_write_header(x_card_manager_request: Annotated[str, Header()]):
    if x_card_manager_request != "1":
        raise HTTPException(400, "Неверный заголовок запроса")


def private_response(response: Response):
    response.headers["Cache-Control"] = "private, no-store"


def item_not_found():
    return HTTPException(404, "Карточка не найдена")


def _edition_search(term: str):
    compact = term.replace("-", "").replace(" ", "")
    isbn = editions.c.isbn.icontains(compact, autoescape=True) if compact else False
    return or_(
        editions.c.title.icontains(term, autoescape=True),
        editions.c.author.icontains(term, autoescape=True),
        isbn,
    )


def _read_items(connection, query):
    records = connection.execute(query).all()
    if not records:
        return []
    photo_map = {record._mapping[stock_items.c.id]: [] for record in records}
    photo_query = (
        select(photos.c.item_id, photos.c.id)
        .where(photos.c.item_id.in_(list(photo_map)))
        .order_by(photos.c.created_at, photos.c.id)
    )
    for item_id, photo_id in connection.execute(photo_query):
        photo_map[item_id].append(photo_id)
    return [
        StockItem(
            **{field: record._mapping[stock_items.c[field]] for field in ("id", "condition", "location", "quantity", "version")},
            edition=Edition(**{col.name: record._mapping[col] for col in editions.c}),
            photo_ids=photo_map[record._mapping[stock_items.c.id]],
            price_research=record._mapping[stock_items.c.price_research],
        )
        for record in records
    ]


items_query = select(stock_items, editions).join(editions, stock_items.c.edition_id == editions.c.id)


def create_catalog_router(current_account, storage: Path) -> APIRouter:
    router = APIRouter(prefix="/catalog", tags=["catalog"], dependencies=[Depends(current_account), Depends(private_response)])
    write = [Depends(require_write_header)]

    @router.get("/editions")
    def find_editions(request: Request, q: Annotated[str, Query(min_length=2, max_length=240)]) -> list[Edition]:
        query = select(editions).where(_edition_search(q.strip())).order_by(editions.c.title).limit(12)
        with request.app.state.engine.connect() as connection:
            return [Edition.model_validate(dict(row)) for row in connection.execute(query).mappings()]

    @router.get("/items")
    def list_items(
        request: Request,
        q: Annotated[str, Query(max_length=240)] = "",
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=100)] = 30,
    ) -> list[StockItem]:
        query = items_query.order_by(editions.c.title, stock_items.c.id).offset(offset).limit(limit)
        if term := q.strip():
            query = query.where(or_(_edition_search(term), stock_items.c.location.icontains(term, autoescape=True)))
        with request.app.state.engine.connect() as connection:
            return _read_items(connection, query)

    @router.get("/items/{item_id}")
    def get_item(item_id: UUID, request: Request) -> StockItem:
        with request.app.state.engine.connect() as connection:
            result = _read_items(connection, items_query.where(stock_items.c.id == str(item_id)))
        if not result:
            raise item_not_found()
        return result[0]

    @router.put("/items/{item_id}", dependencies=write)
    def create_item(item_id: UUID, supplied: CreateStock, request: Request, account=Depends(current_account)) -> StockItem:
        key = str(item_id)
        exclude = {"edition": {"description"}} if supplied.edition and supplied.edition.description is None else None
        fingerprint = hashlib.sha256(supplied.model_dump_json(exclude=exclude).encode()).hexdigest()
        engine = request.app.state.engine
        try:
            with engine.begin() as connection:
                previous = connection.execute(
                    select(stock_items.c.created_by, stock_items.c.create_hash).where(stock_items.c.id == key)
                ).one_or_none()
                if previous is None:
                    edition_id = str(supplied.edition_id) if supplied.edition_id else key
                    if supplied.edition is not None:
                        connection.execute(insert(editions).values(id=edition_id, **supplied.edition.model_dump()))
                    elif connection.scalar(select(editions.c.id).where(editions.c.id == edition_id)) is None:
                        raise HTTPException(404, "Издание не найдено")
                    connection.execute(insert(stock_items).values(
                        id=key, edition_id=edition_id, version=1, created_by=account.id,
                        create_hash=fingerprint, **supplied.model_dump(exclude={"edition", "edition_id"}),
                    ))
                elif tuple(previous) != (account.id, fingerprint):
                    raise HTTPException(409, "Этот идентификатор уже использован для другой операции")
        except IntegrityError:
            with engine.connect() as connection:
                previous = connection.execute(
                    select(stock_items.c.created_by, stock_items.c.create_hash).where(stock_items.c.id == key)
                ).one_or_none()
            if previous is None:
                raise
            if tuple(previous) != (account.id, fingerprint):
                raise HTTPException(409, "Этот идентификатор уже использован для другой операции") from None
        return get_item(item_id, request)

    @router.patch("/items/{item_id}", dependencies=write)
    def edit_item(item_id: UUID, supplied: ChangeStock, request: Request) -> StockItem:
        key = str(item_id)
        with request.app.state.engine.begin() as connection:
            values = supplied.model_dump(exclude={"version"})
            current = connection.execute(select(stock_items.c.condition, stock_items.c.price_research).where(
                stock_items.c.id == key, stock_items.c.version == supplied.version,
            )).mappings().one_or_none()
            if current and current["price_research"] and (current["condition"] or "").casefold() != supplied.condition.casefold():
                values["price_research"] = PriceResearch(status="identity_changed").evidence()
            changed = connection.execute(
                update(stock_items)
                .where(stock_items.c.id == key, stock_items.c.version == supplied.version)
                .values(**values, version=stock_items.c.version + 1)
            )
            if not changed.rowcount:
                if connection.scalar(select(stock_items.c.id).where(stock_items.c.id == key)) is None:
                    raise item_not_found()
                raise HTTPException(409, "Карточку изменили. Откройте её заново перед сохранением")
            return _read_items(connection, items_query.where(stock_items.c.id == key))[0]

    add_photo_routes(router, storage, write)
    return router
