from datetime import date
from statistics import median
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator

PriceStatus = Literal["found", "not_found", "disabled", "unavailable", "identity_changed"]


class Offer(BaseModel):
    source: Annotated[str, StringConstraints(min_length=1, max_length=70)]
    url: Annotated[str, StringConstraints(min_length=9, max_length=1000)]
    price_rub: Annotated[int, Field(ge=1, le=10_000_000)]
    condition: Literal["new", "used"]

    @field_validator("url")
    @classmethod
    def https_only(cls, value):
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("Ожидается HTTPS-ссылка на предложение")
        return value


class PriceResearch(BaseModel):
    status: PriceStatus
    checked_on: date | None = None
    offers: Annotated[list[Offer], Field(max_length=8)] = Field(default_factory=list)

    @model_validator(mode="after")
    def consistent_evidence(self):
        if (self.status == "found") != bool(self.offers):
            raise ValueError("Статус цен должен соответствовать найденным предложениям")
        return self

    def evidence(self):
        result = self.model_dump(mode="json")
        unique = {offer["url"]: offer for offer in result["offers"]}
        result["offers"] = list(unique.values())
        result["median_rub"] = round(median(offer["price_rub"] for offer in unique.values())) if unique else None
        return result
