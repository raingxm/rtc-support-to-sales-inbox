"""SQLAlchemy engine and pool for the ticket database."""

from threading import Lock

import psycopg
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine

_engines: dict[str, Engine] = {}
_guard = Lock()


def normalize_database_url(database_url: str) -> str:
    """Accept postgres:// and postgresql:// the same way psycopg does."""
    if database_url.startswith("postgres://"):
        return "postgresql://" + database_url[len("postgres://"):]
    return database_url


def _prepare_connection(connection, _record) -> None:
    connection.autocommit = True
    cursor = connection.cursor()
    cursor.execute("SET TIME ZONE 'UTC'")
    cursor.close()
    connection.autocommit = False


def get_engine(database_url: str) -> Engine:
    libpq_url = normalize_database_url(database_url)
    with _guard:
        engine = _engines.get(database_url)
        if engine is None:
            engine = create_engine(
                "postgresql+psycopg://",
                creator=lambda: psycopg.connect(libpq_url),
                pool_size=5,
                max_overflow=10,
                pool_pre_ping=True,
            )
            event.listen(engine, "connect", _prepare_connection)
            _engines[database_url] = engine
        return engine


def dispose_engines() -> None:
    from api.db.migrations import forget_schema

    with _guard:
        engines = list(_engines.values())
        _engines.clear()
    for engine in engines:
        forget_schema(engine)
        engine.dispose()
