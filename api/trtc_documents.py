"""Curated TRTC reading pages and their verified passages."""

import argparse
import asyncio
import os
import re
import sqlite3
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from api.inbox import Clarification, DocumentationPage
from api.trtc_topics import PASSAGES, Passage, candidates, clarification, is_chinese


CACHE_LIFETIME = timedelta(hours=48)
DEFAULT_INDEX = Path(__file__).resolve().parents[1] / ".rtc-docs" / "passages.sqlite3"
_MAX_PAGE_BYTES = 2_000_000
_BLOCKS = {"div", "p", "li", "ol", "ul", "br", "pre", "table", "section", "h2", "h3", "h4"}


@dataclass(frozen=True)
class ReadingPage:
    status: int
    html: str = ""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_reading_page(url: str) -> ReadingPage:
    request = Request(url, headers={"Accept": "text/html", "User-Agent": "RTC-Pilot-Docs/1.0"})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=8) as response:
            body = response.read(_MAX_PAGE_BYTES + 1)
            if len(body) > _MAX_PAGE_BYTES or response.headers.get_content_type() != "text/html":
                return ReadingPage(502)
            return ReadingPage(response.status, body.decode("utf-8", errors="replace"))
    except HTTPError as error:
        with error:
            return ReadingPage(error.code)
    except (URLError, OSError, HTTPException):
        return ReadingPage(503)


class _ReadingText(HTMLParser):
    """Read the rendered document body, excluding navigation and embedded data."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.root: str | None = None
        self.depth = 0
        self.hidden: str | None = None

    def handle_starttag(self, tag, attrs):
        if self.root is None:
            if tag == "article" or dict(attrs).get("data-slate-editor") == "true":
                self.root = tag
                self.depth = 1
            return
        if tag == self.root:
            self.depth += 1
        if tag in {"script", "style"}:
            self.hidden = tag
        if not self.hidden:
            self._boundary(tag)

    def handle_endtag(self, tag):
        if self.root is None:
            return
        if tag == self.hidden:
            self.hidden = None
        if not self.hidden:
            self._boundary(tag)
        if tag == self.root:
            self.depth -= 1
            if not self.depth:
                self.root = None

    def handle_data(self, data):
        if self.root and not self.hidden:
            self.parts.append(data.replace("\ufeff", ""))

    def _boundary(self, tag: str) -> None:
        if tag in _BLOCKS or tag in {"tr", "td", "th"}:
            self.parts.append("\n")

    def lines(self) -> list[str]:
        return [line for text in "".join(self.parts).splitlines() if (line := text.strip())]


def _extract(page: ReadingPage, url: str) -> dict[str, str]:
    parser = _ReadingText()
    parser.feed(page.html)
    lines = parser.lines()
    return {
        passage.key: quote for passage in PASSAGES
        if url in passage.urls and (quote := passage.extract(lines))
    }


class VerifiedPassage(DocumentationPage):
    passage_key: str


class TrtcDocuments:
    def __init__(
        self,
        index: Path,
        *,
        fetch: Callable[[str], ReadingPage] = fetch_reading_page,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._index = index
        self._fetch = fetch
        self._now = now

    def _connect(self) -> sqlite3.Connection:
        self._index.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self._index)
        try:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS passages (
                    key TEXT NOT NULL,
                    url TEXT NOT NULL,
                    quote TEXT NOT NULL,
                    verified_at TEXT NOT NULL,
                    PRIMARY KEY (key, url)
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS reading_checks (
                    url TEXT PRIMARY KEY,
                    started INTEGER NOT NULL,
                    applied INTEGER NOT NULL
                )
            """)
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def _read(
        self, connection: sqlite3.Connection, url: str, *, importing: bool = False,
    ) -> int:
        # Record when verification starts, including across API and importer processes.
        with connection:
            check, = connection.execute("""
                INSERT INTO reading_checks (url, started, applied) VALUES (?, 1, 0)
                ON CONFLICT (url) DO UPDATE SET started = started + 1
                RETURNING started
            """, (url,)).fetchone()
        page = self._fetch(url)
        if page.status not in {200, 404, 410}:
            return page.status
        quotes = _extract(page, url) if page.status == 200 else {}
        with connection:
            accepted = connection.execute(
                "UPDATE reading_checks SET applied = ? WHERE url = ? AND applied < ?",
                (check, url, check),
            ).rowcount
            if not accepted:
                return page.status
            previous = dict(connection.execute("SELECT key, quote FROM passages WHERE url = ?", (url,)))
            connection.execute("DELETE FROM passages WHERE url = ?", (url,))
            checked_at = self._now().isoformat()
            connection.executemany("INSERT INTO passages VALUES (?, ?, ?, ?)", (
                (key, url, quote, checked_at) for key, quote in quotes.items()
                if importing or previous.get(key, quote) == quote
            ))
        return page.status

    def _lookup(self, messages: Sequence[str]) -> DocumentationPage | None:
        chinese = is_chinese(messages[-1])
        with closing(self._connect()) as connection:
            for passage, url in candidates(messages):
                status = self._read(connection, url)
                if status not in {200, 408, 429} and not 500 <= status < 600:
                    continue
                saved = connection.execute(
                    "SELECT quote, verified_at FROM passages WHERE key = ? AND url = ?",
                    (passage.key, url),
                ).fetchone()
                if saved is not None and self._now() < datetime.fromisoformat(saved[1]) + CACHE_LIFETIME:
                    return VerifiedPassage(
                        passage_key=passage.key, url=url, quote=saved[0], explanation=passage.explanation(chinese),
                    )
        return None

    async def open_turn(self, messages: Sequence[str]) -> DocumentationPage | Clarification | None:
        if question := clarification(messages):
            return Clarification(question)
        try:
            return await asyncio.to_thread(self._lookup, messages)
        except (OSError, sqlite3.Error, ValueError):
            return None

    def can_publish(self, page: DocumentationPage, now: datetime) -> bool:
        if not isinstance(page, VerifiedPassage):
            return False
        try:
            with closing(self._connect()) as connection:
                saved = connection.execute(
                    "SELECT verified_at FROM passages WHERE key = ? AND url = ? AND quote = ?",
                    (page.passage_key, page.url, page.quote),
                ).fetchone()
            return saved is not None and now < datetime.fromisoformat(saved[0]) + CACHE_LIFETIME
        except (OSError, sqlite3.Error, ValueError):
            return False

    def reimport(self) -> int:
        urls = dict.fromkeys(url for passage in PASSAGES for url in passage.urls)
        failures = []
        with closing(self._connect()) as connection:
            for url in urls:
                status = self._read(connection, url, importing=True)
                if status not in {200, 404, 410}:
                    failures.append(f"{url} (HTTP {status})")
            count, = connection.execute("SELECT COUNT(*) FROM passages").fetchone()
        if failures:
            raise ValueError("Could not refresh: " + ", ".join(failures))
        return count


def configured_documents() -> TrtcDocuments:
    value = os.getenv("RTC_TRTC_DOC_INDEX", "").strip()
    return TrtcDocuments(Path(value).expanduser() if value else DEFAULT_INDEX)


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv(DEFAULT_INDEX.parents[1] / ".env", override=False)
    parser = argparse.ArgumentParser(description="Refresh the curated TRTC document index.")
    parser.add_argument("--index", type=Path, help="Override RTC_TRTC_DOC_INDEX for this import.")
    args = parser.parse_args()
    source = TrtcDocuments(args.index) if args.index else configured_documents()
    try:
        count = source.reimport()
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Imported {count} verified TRTC passages.")


if __name__ == "__main__":
    main()
