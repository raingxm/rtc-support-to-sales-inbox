"""Apply the ticket schema on a connection that already has the caller's search_path."""

from pathlib import Path
from threading import Lock

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Engine

_MIGRATION_LOCK = 7492060001053
_migrated: set[int] = set()
_guard = Lock()


def upgrade_schema(engine: Engine) -> None:
    identity = id(engine)
    if identity in _migrated:
        return
    root = Path(__file__).resolve().parent
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root))
    with _guard:
        if identity in _migrated:
            return
        with engine.connect() as connection:
            connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": _MIGRATION_LOCK})
            connection.commit()
            try:
                cfg.attributes["connection"] = connection
                command.upgrade(cfg, "head")
            finally:
                connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _MIGRATION_LOCK})
                connection.commit()
        _migrated.add(identity)


def forget_schema(engine: Engine) -> None:
    with _guard:
        _migrated.discard(id(engine))
