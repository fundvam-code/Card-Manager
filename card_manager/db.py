import os

from sqlalchemy import create_engine, make_url
from sqlalchemy.engine import URL


def database_url() -> URL:
    if url := os.environ.get("CARD_MANAGER_DATABASE_URL"):
        return make_url(url)

    return URL.create(
        "postgresql+psycopg",
        username="card_manager",
        password=os.environ["CARD_MANAGER_POSTGRES_PASSWORD"],
        host=os.environ.get("CARD_MANAGER_DB_HOST", "localhost"),
        database="card_manager",
    )


def database_engine():
    return create_engine(database_url(), pool_pre_ping=True, hide_parameters=True)
