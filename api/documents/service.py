"""Orchestration for curated TRTC reading pages and official Web SDK RAG."""

import argparse
import asyncio
import os
import re
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from psycopg import Error as PostgresError

from api.db.engine import get_engine
from api.db.migrations import SchemaNotMigrated, verify_schema
from api.documents.fetcher import ReadingPage, ReadingText, fetch_reading_page
from api.documents.postgres import DEFAULT_CANDIDATE_LIMIT, PostgresDocumentIndex
from api.documents.search import SdkVersion, SearchExcerpt, web_corpus
from api.documents.topics import (
    PASSAGES, candidates, clarification, is_chinese, web_corpus_applies, web_sdk_version, web_version_reply,
)
from api.model_analyzer import DocumentAnswer
from api.tickets.domain import AnalysisFailed, Citation, Clarification, DocumentationPage


CACHE_LIFETIME = timedelta(hours=48)
_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class VerifiedPassage(DocumentationPage):
    passage_key: str


class RetrievedPage(DocumentationPage):
    sdk_version: SdkVersion | None


class TrtcDocuments:
    def __init__(
        self,
        index: PostgresDocumentIndex,
        *,
        fetch: Callable[[str], ReadingPage] = fetch_reading_page,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
        answer: Callable[[Sequence[str], Sequence[SearchExcerpt]], DocumentAnswer] | None = None,
    ) -> None:
        self._index = index
        self._fetch = fetch
        self._now = now
        self._sources = index.sources
        self._section_versions = index.section_versions
        self._answer = answer

    def _open_reading_text(self, url: str) -> tuple[int, ReadingText | None]:
        page = self._fetch(url)
        if page.status not in {200, 404, 410}:
            return page.status, None
        parser = ReadingText()
        if page.status == 200:
            parser.feed(page.html)
        return page.status, parser

    def _curated_quotes(self, url: str, lines: Sequence[str]) -> dict[str, str]:
        return {
            passage.key: quote for passage in PASSAGES
            if url in passage.urls and (quote := passage.extract(lines))
        }

    def _scope_changed(self, url: str, sections: Sequence[tuple[str, list[str]]]) -> bool:
        return any(
            rule.url == url and not any(rule.covers(url, heading) for heading, _ in sections)
            for rule in self._section_versions
        )

    def _read_page(self, url: str, *, importing: bool = False) -> int:
        check = self._index.begin_check(url)
        status, parser = self._open_reading_text(url)
        if parser is None:
            return status
        searchable = url in self._sources
        sections = parser.sections() if searchable else []
        scope_changed = status == 200 and searchable and self._scope_changed(url, sections)
        # A changed heading invalidates our mapping and the previously indexed evidence.
        self._index.replace_page(
            url, check, [] if scope_changed else sections, self._now(),
            self._curated_quotes(url, parser.lines()), importing=importing,
        )
        return 502 if scope_changed else status

    def _saved_passage(self, key: str, url: str) -> tuple[str, datetime] | None:
        return self._index.curated(key, url)

    def _lookup(self, messages: Sequence[str]) -> DocumentationPage | Clarification | None:
        trial_candidates = candidates(messages)
        if not trial_candidates:
            return self._retrieve(messages)
        chinese = is_chinese(messages[-1])
        for passage, url in trial_candidates:
            status = self._read_page(url)
            if status not in {200, 408, 429} and not 500 <= status < 600:
                continue
            saved = self._saved_passage(passage.key, url)
            if saved is not None and self._now() < saved[1] + CACHE_LIFETIME:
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
        if version is None and self._section_versions:
            leading = self._search(query, previous, language, version, restrict_versions=False, limit=1)
            if leading and any(rule.covers(leading[0].url, leading[0].section) for rule in self._section_versions):
                return Clarification(
                    "这个功能取决于 TRTC Web SDK 的版本。请提供完整的 SDK 版本号。"
                    if language == "zh" else
                    "This feature depends on the TRTC Web SDK version. What is your full SDK version?"
                )
        excerpts = self._search(query, previous, language, version)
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

        with ThreadPoolExecutor(max_workers=4) as executor:
            statuses = list(executor.map(self._read_page, dict.fromkeys(citation.url for citation in citations)))
        if any(status not in {200, 408, 429} and not 500 <= status < 600 for status in statuses):
            return None
        first, *rest = citations
        result = RetrievedPage(
            url=first.url, quote=first.quote, additional_citations=rest, explanation=answer.answer, sdk_version=version,
        )
        return result if self.can_publish(result, self._now()) else None

    def _search(
        self, query: str, previous: str, language: str, version: SdkVersion | None,
        *, restrict_versions: bool = True, limit: int = 12,
    ) -> list[SearchExcerpt]:
        return self._index.search(
            query, previous, language, version=version, restrict_versions=restrict_versions, limit=limit,
        )

    async def open_turn(self, messages: Sequence[str]) -> DocumentationPage | Clarification | None:
        if question := clarification(messages):
            return Clarification(question)
        try:
            return await asyncio.to_thread(self._lookup, messages)
        except (AnalysisFailed, OSError, PostgresError, ValueError):
            return None

    def can_publish(self, page: DocumentationPage, now: datetime, session: object = None) -> bool:
        if not isinstance(page, (VerifiedPassage, RetrievedPage)):
            return False
        try:
            if isinstance(page, RetrievedPage):
                return self._index.verifies(
                    [(page.url, page.quote),
                     *((citation.url, citation.quote) for citation in page.additional_citations)],
                    page.sdk_version, now - CACHE_LIFETIME, session,
                )
            return self._index.verifies_curated(page.passage_key, page.url, page.quote, now - CACHE_LIFETIME, session)
        except (OSError, PostgresError, ValueError):
            return False

    def reimport(self) -> int:
        urls = dict.fromkeys([*(url for passage in PASSAGES for url in passage.urls), *sorted(self._sources)])
        failures = []
        for url in urls:
            status = self._read_page(url, importing=True)
            if status not in {200, 404, 410}:
                failures.append(f"{url} (HTTP {status})")
        if failures:
            raise ValueError("Could not refresh: " + ", ".join(failures))
        return self._index.count()


def configured_documents(
    answer: Callable[[Sequence[str], Sequence[SearchExcerpt]], DocumentAnswer] | None = None,
    *, database_url: str = "", fetch: Callable[[str], ReadingPage] = fetch_reading_page,
) -> TrtcDocuments:
    if not database_url:
        raise ValueError("DATABASE_URL is required for public documents.")
    enabled = os.getenv("RTC_TRTC_RAG", "").strip() == "1"
    sources, section_versions = web_corpus()
    return TrtcDocuments(
        PostgresDocumentIndex(database_url, sources, section_versions, candidate_limit=_candidate_limit()),
        fetch=fetch,
        answer=answer if enabled else None,
    )


def _candidate_limit() -> int:
    raw = os.getenv("RTC_TRTC_CANDIDATE_LIMIT", "").strip()
    if not raw:
        return DEFAULT_CANDIDATE_LIMIT
    if not raw.isdigit() or int(raw) < 1:
        raise ValueError("RTC_TRTC_CANDIDATE_LIMIT must be a positive integer.")
    return int(raw)


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv(_ENV_FILE, override=False)
    parser = argparse.ArgumentParser(description="Refresh curated TRTC passages and Web SDK pages in PostgreSQL.")
    parser.add_argument(
        "--web-corpus", action="store_true",
        help="Accepted for existing import commands. Approved Web SDK pages are always indexed.",
    )
    parser.parse_args()
    database_url = os.getenv("DATABASE_URL", "").strip()
    try:
        if not database_url:
            raise ValueError("DATABASE_URL is required for public documents.")
        verify_schema(get_engine(database_url))
        sources, section_versions = web_corpus()
        index = PostgresDocumentIndex(database_url, sources, section_versions, candidate_limit=_candidate_limit())
        source = TrtcDocuments(index)
        count = source.reimport()
    except (OSError, PostgresError, SchemaNotMigrated, ValueError) as error:
        parser.exit(1, f"{error}\n")
    print(f"Imported {index.quote_count()} verified TRTC passages and {count} searchable sections into PostgreSQL.")


if __name__ == "__main__":
    main()
