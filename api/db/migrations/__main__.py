"""Standalone CLI to apply Alembic database migrations before starting the app."""

import argparse
import os
from pathlib import Path

from dotenv import load_dotenv
from psycopg import Error as PostgresError
from sqlalchemy.exc import SQLAlchemyError

from api.db.engine import dispose_engines, get_engine
from api.db.migrations import DEFAULT_LOCK_TIMEOUT, upgrade_schema

_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


def main(argv: list[str] | None = None) -> None:
    load_dotenv(_ENV_FILE, override=False)
    parser = argparse.ArgumentParser(description="Apply PostgreSQL schema migrations to head.")
    parser.add_argument(
        "--database-url",
        default="",
        help="PostgreSQL connection URL. Defaults to DATABASE_URL.",
    )
    parser.add_argument(
        "--lock-timeout",
        default=DEFAULT_LOCK_TIMEOUT,
        help=f"PostgreSQL lock_timeout for DDL statements (default: {DEFAULT_LOCK_TIMEOUT}; use '0' to disable).",
    )
    args = parser.parse_args(argv)
    database_url = (args.database_url or os.getenv("DATABASE_URL", "")).strip()
    if not database_url:
        parser.exit(1, "DATABASE_URL is required to run database migrations.\n")
    lock_timeout = None if args.lock_timeout in {"", "0", "0s", "0ms"} else args.lock_timeout
    try:
        heads = upgrade_schema(get_engine(database_url), lock_timeout=lock_timeout)
    except (OSError, PostgresError, SQLAlchemyError, ValueError) as error:
        parser.exit(1, f"{error}\n")
    finally:
        dispose_engines()
    print(f"Database schema upgraded to head ({', '.join(heads)}).")


if __name__ == "__main__":
    main()
