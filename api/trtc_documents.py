"""Curated TRTC reading pages and their verified passages."""

import argparse
import asyncio
import gzip
import os
import re
import sqlite3
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from api.document_search import SearchExcerpt, SdkVersion, SectionVersion, create_index, replace_page, search, verified_at, web_corpus
from api.inbox import AnalysisFailed, Citation, Clarification, DocumentationPage
from api.model_analyzer import DocumentAnswer
from api.trtc_topics import PASSAGES, candidates, clarification, is_chinese, web_corpus_applies, web_sdk_version, web_version_reply


CACHE_LIFETIME = timedelta(hours=48)
DEFAULT_INDEX = Path(__file__).resolve().parents[1] / ".rtc-docs" / "passages.sqlite3"
_MAX_PAGE_BYTES = 2_000_000
_BLOCKS = {"div", "p", "li", "ol", "ul", "br", "pre", "table", "section", "h2", "h3", "h4"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}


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
            encoding = response.headers.get("Content-Encoding", "identity").lower()
            if encoding == "gzip":
                with gzip.GzipFile(fileobj=response) as compressed:
                    body = compressed.read(_MAX_PAGE_BYTES + 1)
            elif encoding == "identity":
                body = response.read(_MAX_PAGE_BYTES + 1)
            else:
                return ReadingPage(502)
            if len(body) > _MAX_PAGE_BYTES or response.headers.get_content_type() != "text/html":
                return ReadingPage(502)
            return ReadingPage(response.status, body.decode("utf-8", errors="replace"))
    except HTTPError as error:
        with error:
            return ReadingPage(error.code)
    except (URLError, OSError, EOFError, HTTPException):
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
            if tag in _HEADINGS:
                self.parts.append(f"\n\x00{tag[1]}:")
            else:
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
        if tag in _BLOCKS or tag in _HEADINGS or tag in {"tr", "td", "th"}:
            self.parts.append("\n")

    def lines(self) -> list[str]:
        return [line[3:] if line.startswith("\x00") else line
                for text in "".join(self.parts).splitlines() if (line := text.strip())]

    def sections(self) -> list[tuple[str, list[str]]]:
        sections: list[tuple[str, list[str]]] = [("", [])]
        headings: list[tuple[int, str]] = []
        for text in "".join(self.parts).splitlines():
            line = text.strip()
            if line.startswith("\x00"):
                level = int(line[1])
                while headings and headings[-1][0] >= level:
                    headings.pop()
                headings.append((level, line[3:]))
                sections.append((" > ".join(heading for _, heading in headings), []))
            elif line:
                sections[-1][1].append(line)
        return sections


class VerifiedPassage(DocumentationPage):
    passage_key: str


class RetrievedPage(DocumentationPage):
    sdk_version: SdkVersion | None


class TrtcDocuments:
    def __init__(
        self,
        index: Path,
        *,
        fetch: Callable[[str], ReadingPage] = fetch_reading_page,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        sources: Sequence[str] = (),
        section_versions: Sequence[SectionVersion] = (),
        answer: Callable[[Sequence[str], Sequence[SearchExcerpt]], DocumentAnswer] | None = None,
    ) -> None:
        self._index = index
        self._fetch = fetch
        self._now = now
        self._sources = tuple(dict.fromkeys(sources))
        self._section_versions = tuple(section_versions)
        self._answer = answer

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
            if self._sources:
                create_index(connection)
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
        parser = _ReadingText()
        if page.status == 200:
            parser.feed(page.html)
        sections = parser.sections() if url in self._sources else []
        scope_changed = page.status == 200 and any(
            rule.url == url and not any(rule.covers(url, heading) for heading, _ in sections)
            for rule in self._section_versions
        )
        status = 502 if scope_changed else page.status
        lines = parser.lines()
        quotes = {
            passage.key: quote for passage in PASSAGES
            if url in passage.urls and (quote := passage.extract(lines))
        }
        with connection:
            accepted = connection.execute(
                "UPDATE reading_checks SET applied = ? WHERE url = ? AND applied < ?",
                (check, url, check),
            ).rowcount
            if not accepted:
                return status
            previous = dict(connection.execute("SELECT key, quote FROM passages WHERE url = ?", (url,)))
            connection.execute("DELETE FROM passages WHERE url = ?", (url,))
            checked_at = self._now().isoformat()
            connection.executemany("INSERT INTO passages VALUES (?, ?, ?, ?)", (
                (key, url, quote, checked_at) for key, quote in quotes.items()
                if importing or previous.get(key, quote) == quote
            ))
            if url in self._sources:
                # A changed heading invalidates our mapping and the previously indexed evidence.
                replace_page(connection, url, [] if scope_changed else sections, checked_at)
        return status

    def _lookup(self, messages: Sequence[str]) -> DocumentationPage | Clarification | None:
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
        return self._retrieve(messages)

    def _retrieve(self, messages: Sequence[str]) -> DocumentationPage | Clarification | None:
        if self._answer is None or not self._sources or not web_corpus_applies(messages):
            return None
        history = [message[-2500:] for message in messages[-3:]]
        version = web_sdk_version(messages)
        if version is not None and version[0] != 5:
            return None
        query_index = len(history) - 1
        while query_index > 0 and web_version_reply(history[query_index]):
            query_index -= 1
        query = history[query_index]
        language = "zh" if is_chinese(query) else "en"
        previous = " ".join(history[:query_index])
        with closing(self._connect()) as connection:
            if version is None and self._section_versions:
                leading = search(connection, query, previous, language, sources=self._sources, limit=1)
                if leading and any(rule.covers(leading[0].url, leading[0].section) for rule in self._section_versions):
                    return Clarification(
                        "这个功能取决于 TRTC Web SDK 的版本。请提供完整的 SDK 版本号。"
                        if language == "zh" else
                        "This feature depends on the TRTC Web SDK version. What is your full SDK version?"
                    )
            excerpts = search(
                connection, query, previous, language,
                sources=self._sources, version=version, section_versions=self._section_versions,
            )
        if not excerpts:
            return None
        answer = self._answer(history, excerpts)
        if not answer.answer or not answer.answer.strip() or not 1 <= len(answer.evidence) <= 4:
            return None
        if re.search(r"https?://|\[[^\]]+\]\(", answer.answer, re.IGNORECASE):
            return None
        citations = []
        for evidence in answer.evidence:
            if not 0 <= evidence.excerpt < len(excerpts) or len(evidence.quote.strip()) < 12:
                return None
            item = excerpts[evidence.excerpt]
            if evidence.quote not in item.text:
                return None
            citation = Citation(url=item.url, quote=evidence.quote)
            if citation not in citations:
                citations.append(citation)

        def verify(url: str) -> int:
            with closing(self._connect()) as connection:
                return self._read(connection, url)

        with ThreadPoolExecutor(max_workers=4) as executor:
            statuses = list(executor.map(verify, dict.fromkeys(citation.url for citation in citations)))
        if any(status not in {200, 408, 429} and not 500 <= status < 600 for status in statuses):
            return None
        first, *rest = citations
        result = RetrievedPage(
            url=first.url, quote=first.quote, additional_citations=rest, explanation=answer.answer, sdk_version=version,
        )
        return result if self.can_publish(result, self._now()) else None

    async def open_turn(self, messages: Sequence[str]) -> DocumentationPage | Clarification | None:
        if question := clarification(messages):
            return Clarification(question)
        try:
            return await asyncio.to_thread(self._lookup, messages)
        except (AnalysisFailed, OSError, sqlite3.Error, ValueError):
            return None

    def can_publish(self, page: DocumentationPage, now: datetime) -> bool:
        if not isinstance(page, (VerifiedPassage, RetrievedPage)):
            return False
        try:
            with closing(self._connect()) as connection:
                if isinstance(page, RetrievedPage):
                    for citation in (Citation(url=page.url, quote=page.quote), *page.additional_citations):
                        if citation.url not in self._sources:
                            return False
                        saved = verified_at(
                            connection, citation.url, citation.quote, page.sdk_version, self._section_versions,
                        )
                        if saved is None or now >= datetime.fromisoformat(saved) + CACHE_LIFETIME:
                            return False
                    return True
                saved = connection.execute(
                    "SELECT verified_at FROM passages WHERE key = ? AND url = ? AND quote = ?",
                    (page.passage_key, page.url, page.quote),
                ).fetchone()
            return saved is not None and now < datetime.fromisoformat(saved[0]) + CACHE_LIFETIME
        except (OSError, sqlite3.Error, ValueError):
            return False

    def reimport(self) -> int:
        urls = dict.fromkeys([*(url for passage in PASSAGES for url in passage.urls), *sorted(self._sources)])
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


def configured_documents(
    answer: Callable[[Sequence[str], Sequence[SearchExcerpt]], DocumentAnswer] | None = None,
) -> TrtcDocuments:
    value = os.getenv("RTC_TRTC_DOC_INDEX", "").strip()
    enabled = os.getenv("RTC_TRTC_RAG", "").strip() == "1"
    sources, section_versions = web_corpus() if enabled else ((), ())
    return TrtcDocuments(
        Path(value).expanduser() if value else DEFAULT_INDEX,
        sources=sources, section_versions=section_versions,
        answer=answer if enabled else None,
    )


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv(DEFAULT_INDEX.parents[1] / ".env", override=False)
    parser = argparse.ArgumentParser(description="Refresh the curated TRTC document index.")
    parser.add_argument("--index", type=Path, help="Override RTC_TRTC_DOC_INDEX for this import.")
    parser.add_argument("--web-corpus", action="store_true", help="Also index the approved Web SDK reading pages.")
    args = parser.parse_args()
    value = os.getenv("RTC_TRTC_DOC_INDEX", "").strip()
    index = args.index or (Path(value).expanduser() if value else DEFAULT_INDEX)
    sources, section_versions = web_corpus() if args.web_corpus or os.getenv("RTC_TRTC_RAG", "").strip() == "1" else ((), ())
    source = TrtcDocuments(index, sources=sources, section_versions=section_versions)
    try:
        count = source.reimport()
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Imported {count} verified TRTC passages.")
    if sources:
        with closing(sqlite3.connect(index)) as connection:
            pages, sections = connection.execute(
                "SELECT COUNT(DISTINCT url), COUNT(*) FROM document_passages",
            ).fetchone()
        print(f"Searchable Web corpus: {sections} sections across {pages} reading pages.")


if __name__ == "__main__":
    main()
