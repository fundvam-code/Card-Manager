from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator


class DescriptionSource(BaseModel):
    source: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    url: Annotated[str, StringConstraints(max_length=1000)] | None = None
    edition_id: UUID | None = None

    @field_validator("url")
    @classmethod
    def source_url(cls, value):
        if value is None:
            return value
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Ожидается HTTPS-ссылка на источник")
        return value

    @model_validator(mode="after")
    def identified_source(self):
        if self.url is None and self.edition_id is None:
            raise ValueError("Укажите ссылку или карточку-источник")
        return self


DESCRIPTION_FIELDS = ("title", "author", "isbn", "publisher", "year", "binding")


def changed_edition(expected, actual):
    return any(
        str(expected.get(key) or "").strip().casefold() != str(actual.get(key) or "").strip().casefold()
        for key in DESCRIPTION_FIELDS
    )
