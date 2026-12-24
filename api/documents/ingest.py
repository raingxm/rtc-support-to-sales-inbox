"""Ingest the official TRTC Markdown corpus into PostgreSQL."""

import argparse
import os
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path
from time import monotonic, sleep as wait
from urllib.error import HTTPError

from dotenv import load_dotenv
from psycopg import Error as PostgresError
from sqlalchemy.exc import SQLAlchemyError

from api.db.engine import get_engine
from api.db.migrations import SchemaNotMigrated, verify_schema
from api.documents.fetcher import fetch_markdown_text
from api.documents.postgres import IngestOutcome, PostgresDocumentIndex
from api.documents.trtc_markdown import (
    DEFAULT_LANGUAGES, LANGUAGE_CODE, PLATFORMS, MarkdownSource, index_url, parse_index, preferred_doc_type,
)

_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"
_DEFAULT_CONCURRENCY = 5
_FETCH_ATTEMPTS = 3


@dataclass(frozen=True)
class IngestReport:
    discovered: int
    selected: int
    added: int
    updated: int
    skipped: int
    failures: tuple[str, ...]
    seconds: float


def _fetch_with_retry(url: str, fetch: Callable[[str], str], sleep: Callable[[float], None]) -> str:
    for attempt in range(_FETCH_ATTEMPTS):
        try:
            return fetch(url)
        except HTTPError as error:
            with error:
                if error.code not in {404, 408, 429} and not 500 <= error.code < 600:
                    raise
                if attempt + 1 == _FETCH_ATTEMPTS:
                    raise
        except (OSError, HTTPException, EOFError):
            if attempt + 1 == _FETCH_ATTEMPTS:
                raise
        sleep(0.5 * 2 ** attempt)
    raise AssertionError("The final fetch attempt must return or raise.")


def _merge_source(first: MarkdownSource, second: MarkdownSource) -> MarkdownSource:
    doc_type = preferred_doc_type(first.doc_type, second.doc_type)
    source = first if first.doc_type == doc_type else second
    return replace(source, platforms=tuple(sorted(set(first.platforms).union(second.platforms))))


def ingest(
    index: PostgresDocumentIndex, languages: Sequence[str], platforms: Sequence[str],
    *, limit: int | None = None, concurrency: int = _DEFAULT_CONCURRENCY,
    fetch: Callable[[str], str] = fetch_markdown_text, sleep: Callable[[float], None] = wait,
) -> IngestReport:
    started = monotonic()
    failures = []
    discovered: dict[str, MarkdownSource] = {}

    def load_index(scope: tuple[str, str]) -> tuple[list[MarkdownSource], str | None]:
        language, platform = scope
        url = index_url(language, platform)
        try:
            sources = parse_index(_fetch_with_retry(url, fetch, sleep), language, platform)
            if not sources:
                raise ValueError("Index contains no official Markdown document links.")
        except (OSError, HTTPException, EOFError, ValueError) as error:
            return [], f"{url}: {error}"
        return sources, None

    def load_page(source: MarkdownSource) -> tuple[IngestOutcome | None, str | None]:
        try:
            check = index.begin_check(source.url)
            raw = _fetch_with_retry(source.markdown_url, fetch, sleep)
            return index.ingest_markdown(source, check, raw, datetime.now(timezone.utc)), None
        except (OSError, HTTPException, EOFError, ValueError, PostgresError, SQLAlchemyError) as error:
            detail = str(error).splitlines()
            return None, f"{source.markdown_url}: {detail[0] if detail else type(error).__name__}"

    counts: Counter[IngestOutcome] = Counter()
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        scopes = [(language, platform) for language in languages for platform in platforms]
        for sources, failure in executor.map(load_index, scopes):
            if failure:
                failures.append(failure)
            for source in sources:
                previous = discovered.get(source.url)
                discovered[source.url] = _merge_source(previous, source) if previous else source

        selected = list(discovered.values())[:limit]
        for outcome, failure in executor.map(load_page, selected):
            if failure:
                failures.append(failure)
            if outcome:
                counts[outcome] += 1

    return IngestReport(len(discovered), len(selected), counts["added"], counts["updated"], counts["skipped"],
                        tuple(failures), monotonic() - started)


def _csv(value: str) -> tuple[str, ...]:
    items = tuple(dict.fromkeys(item.strip().lower() for item in value.split(",")))
    if not all(items):
        raise argparse.ArgumentTypeError("Expected a comma-separated list of nonempty values.")
    return items


def _languages(value: str) -> tuple[str, ...]:
    languages = _csv(value)
    if any(not LANGUAGE_CODE.fullmatch(language) for language in languages):
        raise argparse.ArgumentTypeError("Expected language codes such as zh,en or ja,ko.")
    return languages


def _platforms(value: str) -> tuple[str, ...]:
    platforms = _csv(value)
    if any(platform not in PLATFORMS for platform in platforms):
        raise argparse.ArgumentTypeError(f"Choose platforms from {','.join(PLATFORMS)}.")
    return platforms


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("Expected a positive integer.")
    return number


def main(argv: list[str] | None = None) -> int:
    load_dotenv(_ENV_FILE, override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--languages", type=_languages, default=DEFAULT_LANGUAGES, help="Default: zh,en.")
    parser.add_argument("--platforms", type=_platforms, default=PLATFORMS,
                        help=f"Default: {','.join(PLATFORMS)}.")
    parser.add_argument("--limit", type=_positive_int, help="Only fetch the first N unique discovered pages.")
    parser.add_argument("--concurrency", type=_positive_int, default=_DEFAULT_CONCURRENCY,
                        help=f"Concurrent requests. Default: {_DEFAULT_CONCURRENCY}.")
    args = parser.parse_args(argv)
    database_url = os.getenv("DATABASE_URL", "").strip()
    try:
        if not database_url:
            raise ValueError("DATABASE_URL is required to ingest TRTC Markdown.")
        verify_schema(get_engine(database_url))
        index = PostgresDocumentIndex(database_url, [], [])
        report = ingest(index, args.languages, args.platforms, limit=args.limit, concurrency=args.concurrency)
    except (OSError, PostgresError, SQLAlchemyError, SchemaNotMigrated, ValueError) as error:
        parser.exit(1, f"{error}\n")

    for failure in report.failures:
        print(failure, file=sys.stderr)
    print(
        f"Discovered {report.discovered} | Selected {report.selected} | Added {report.added} | "
        f"Updated {report.updated} | Skipped {report.skipped} | Failed {len(report.failures)} | "
        f"Elapsed {report.seconds:.1f}s",
    )
    return int(bool(report.failures))


if __name__ == "__main__":
    raise SystemExit(main())
