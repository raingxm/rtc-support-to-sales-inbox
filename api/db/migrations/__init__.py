"""Apply and verify Alembic database migrations."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Engine

_MIGRATION_LOCK = 7492060001053
DEFAULT_LOCK_TIMEOUT = "5s"


class SchemaNotMigrated(RuntimeError):
    """Raised when the database schema is missing or does not match the expected Alembic head."""


def _alembic_config() -> Config:
    root = Path(__file__).resolve().parent
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root))
    return cfg


def expected_heads() -> tuple[str, ...]:
    return tuple(ScriptDirectory.from_config(_alembic_config()).get_heads())


def current_heads(engine: Engine) -> tuple[str, ...]:
    with engine.connect().execution_options(postgresql_readonly=True) as connection:
        return tuple(MigrationContext.configure(connection).get_current_heads())


def verify_schema(engine: Engine) -> None:
    expected = expected_heads()
    current = current_heads(engine)
    if set(current) != set(expected):
        found = ", ".join(current) if current else "none"
        want = ", ".join(expected)
        raise SchemaNotMigrated(
            f"Database schema revision ({found}) does not match expected head ({want}). "
            "Run `python -m api.db.migrations` first."
        )


def upgrade_schema(engine: Engine, *, lock_timeout: str | None = DEFAULT_LOCK_TIMEOUT) -> tuple[str, ...]:
    """Apply Alembic migrations on a connection that already has the caller's search_path."""
    cfg = _alembic_config()
    with engine.connect() as connection:
        connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": _MIGRATION_LOCK})
        connection.commit()
        try:
            if lock_timeout:
                connection.execute(text("SELECT set_config('lock_timeout', :timeout, false)"), {"timeout": lock_timeout})
                connection.commit()
            cfg.attributes["connection"] = connection
            command.upgrade(cfg, "head")
        finally:
            if lock_timeout:
                connection.rollback()
                connection.execute(text("RESET lock_timeout"))
                connection.commit()
            connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _MIGRATION_LOCK})
            connection.commit()
    return expected_heads()
