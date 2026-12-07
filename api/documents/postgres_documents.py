"""Official reading page storage and search for the PostgreSQL document backend."""

import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from math import log
from pathlib import Path
from threading import Lock
from uuid import uuid4

from psycopg import Connection, IsolationLevel, connect

from api.documents.document_search import (
    SdkVersion, SearchExcerpt, SectionVersion, chunk_sections, create_index, document_language, document_terms,
    heading_terms, query_terms, rank_excerpts,
)


DEFAULT_CANDIDATE_LIMIT = 96
_ELIGIBLE_VERSION = "(minimum_version IS NULL OR minimum_version <= %s::integer[])"
_PUBLICATION_CONNECTION: ContextVar[tuple[str, Connection] | None] = ContextVar(
    "rtc_publication_connection", default=None,
)


@dataclass(frozen=True)
class _CorpusStats:
    revision: int
    total: int
    average_length: float
    doc_frequencies: Mapping[str, int]


@contextmanager
def publication_transaction(database_url: str, connection: Connection) -> Iterator[None]:
    """Share the ticket write transaction with citation checks on the same database."""
    token = _PUBLICATION_CONNECTION.set((database_url, connection))
    try:
        yield
    finally:
        _PUBLICATION_CONNECTION.reset(token)


def _search_vector(heading: list[str], body: list[str]) -> str:
    # Use the same lexemes for indexing and querying, including identifiers with underscores.
    positions: dict[str, list[str]] = defaultdict(list)
    for position, term in enumerate(heading, 1):
        positions[term].append(f"{position}A")
    for position, term in enumerate(body, len(heading) + 1):
        positions[term].append(f"{position}D")
    return " ".join(f"'{term}':{','.join(offsets)}" for term, offsets in positions.items())


def _bm25(heading: list[str], body: list[str], idf: dict[str, float], average_length: float) -> float:
    heading_counts, body_counts = Counter(heading), Counter(body)
    length_factor = 1.2 * (0.25 + 0.75 * (len(heading) + len(body)) / average_length)
    score = 0.0
    for term, weight in idf.items():
        frequency = 2 * heading_counts[term] + body_counts[term]
        score += weight * (frequency * 2.2) / (frequency + length_factor)
    return score


class PostgresDocumentIndex:
    def __init__(
        self, database_url: str, sources: Sequence[str], rules: Sequence[SectionVersion],
        *, candidate_limit: int = DEFAULT_CANDIDATE_LIMIT,
    ) -> None:
        if candidate_limit < 1:
            raise ValueError("candidate_limit must be at least 1.")
        self._database_url = database_url
        self._sources = list(sources)
        self._rules = tuple(rules)
        self._candidate_limit = candidate_limit
        self._initialized = False
        self._stats_lock = Lock()
        self._stats_cache: _CorpusStats | None = None
        self.stats_loads = 0

    @property
    def candidate_limit(self) -> int:
        return self._candidate_limit

    @property
    def cached_revision(self) -> int | None:
        with self._stats_lock:
            return None if self._stats_cache is None else self._stats_cache.revision

    def _ready(self) -> None:
        if not self._initialized:
            self.initialize()

    def initialize(self) -> None:
        with connect(self._database_url, connect_timeout=5) as connection:
            connection.execute("SELECT pg_advisory_xact_lock(7492060000037)")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS rtc_document_pages (
                    url text PRIMARY KEY,
                    check_started bigint NOT NULL,
                    check_applied bigint NOT NULL DEFAULT 0,
                    verified_at timestamptz
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS rtc_document_passages (
                    url text NOT NULL REFERENCES rtc_document_pages(url),
                    ordinal integer NOT NULL,
                    section text NOT NULL,
                    quote text NOT NULL,
                    language text NOT NULL,
                    minimum_version integer[],
                    heading_terms text[] NOT NULL,
                    body_terms text[] NOT NULL,
                    search_vector tsvector NOT NULL,
                    PRIMARY KEY (url, ordinal)
                )
            """)
            connection.execute("""
                CREATE INDEX IF NOT EXISTS rtc_document_passages_fts
                ON rtc_document_passages USING GIN (search_vector)
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS rtc_document_quotes (
                    key text NOT NULL,
                    url text NOT NULL REFERENCES rtc_document_pages(url),
                    quote text NOT NULL,
                    PRIMARY KEY (key, url)
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS rtc_document_revisions (
                    id integer PRIMARY KEY CHECK (id = 1),
                    revision bigint NOT NULL
                )
            """)
        self._initialized = True

    def begin_check(self, url: str) -> int:
        self._ready()
        with connect(self._database_url, connect_timeout=5) as connection:
            check, = connection.execute("""
                INSERT INTO rtc_document_pages (url, check_started) VALUES (%s, 1)
                ON CONFLICT (url) DO UPDATE SET check_started = rtc_document_pages.check_started + 1
                RETURNING check_started
            """, (url,)).fetchone()
        return check

    def replace_page(
        self, url: str, check: int, sections: Sequence[tuple[str, list[str]]], at: datetime,
        quotes: Mapping[str, str] | None = None, *, importing: bool = False,
    ) -> None:
        """Apply one completed page check unless a check that started later has already been applied.

        Searchable passages, their SDK scopes and curated quotes change together with the page's
        verification time, so other instances never see half of a refresh.
        """
        self._ready()
        language = document_language(url)
        rows = []
        for ordinal, (section, quote) in enumerate(chunk_sections(sections)):
            minimum = max((rule.minimum for rule in self._rules if rule.covers(url, section)), default=None)
            heading, body = heading_terms(section), document_terms(quote)
            rows.append((url, ordinal, section, quote, language, list(minimum) if minimum else None,
                         heading, body, _search_vector(heading, body)))
        quotes = dict(quotes or {})
        with connect(self._database_url, connect_timeout=5) as connection:
            applied = connection.execute("""
                UPDATE rtc_document_pages SET check_applied = %s
                WHERE url = %s AND check_applied < %s
            """, (check, url, check)).rowcount
            if not applied:
                return
            previous = dict(connection.execute(
                "DELETE FROM rtc_document_quotes WHERE url = %s RETURNING key, quote", (url,),
            ).fetchall())
            # A check during service never swaps in changed wording; only a manual import accepts it.
            kept = [(key, url, quote) for key, quote in quotes.items()
                    if importing or previous.get(key, quote) == quote]
            connection.execute(
                "UPDATE rtc_document_pages SET verified_at = %s WHERE url = %s",
                (at if rows or kept else None, url),
            )
            connection.execute("DELETE FROM rtc_document_passages WHERE url = %s", (url,))
            with connection.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO rtc_document_passages (url, ordinal, section, quote, language,
                        minimum_version, heading_terms, body_terms, search_vector)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::tsvector)
                """, rows)
                cursor.executemany("INSERT INTO rtc_document_quotes (key, url, quote) VALUES (%s, %s, %s)", kept)
            connection.execute("""
                INSERT INTO rtc_document_revisions (id, revision) VALUES (1, 1)
                ON CONFLICT (id) DO UPDATE SET revision = rtc_document_revisions.revision + 1
            """)

    def count(self) -> int:
        self._ready()
        with connect(self._database_url, connect_timeout=5) as connection:
            count, = connection.execute("""
                SELECT count(*) FROM rtc_document_passages WHERE url = ANY(%s)
            """, (self._sources,)).fetchone()
        return count

    def quote_count(self) -> int:
        self._ready()
        with connect(self._database_url, connect_timeout=5) as connection:
            count, = connection.execute("SELECT count(*) FROM rtc_document_quotes").fetchone()
        return count

    def curated(self, key: str, url: str) -> tuple[str, datetime] | None:
        self._ready()
        with connect(self._database_url, connect_timeout=5) as connection:
            row = connection.execute("""
                SELECT q.quote, p.verified_at FROM rtc_document_quotes q JOIN rtc_document_pages p USING (url)
                WHERE q.key = %s AND q.url = %s AND p.verified_at IS NOT NULL
            """, (key, url)).fetchone()
        return None if row is None else (row[0], row[1])

    @contextmanager
    def _publication_connection(self) -> Iterator[Connection]:
        active = _PUBLICATION_CONNECTION.get()
        if active is not None and active[0] == self._database_url and not active[1].closed:
            with active[1].transaction():
                yield active[1]
            return
        with connect(self._database_url, connect_timeout=5) as connection:
            yield connection

    def verifies_curated(self, key: str, url: str, quote: str, verified_after: datetime) -> bool:
        self._ready()
        with self._publication_connection() as connection:
            if connection.execute("SELECT 1 FROM rtc_document_pages WHERE url = %s FOR SHARE", (url,)).fetchone() is None:
                return False
            row = connection.execute("""
                SELECT 1 FROM rtc_document_quotes q JOIN rtc_document_pages p USING (url)
                WHERE q.key = %s AND q.url = %s AND q.quote = %s AND p.verified_at > %s
            """, (key, url, quote, verified_after)).fetchone()
        return row is not None

    def _corpus_stats(self, connection: Connection, revision: int) -> _CorpusStats:
        with self._stats_lock:
            if self._stats_cache is not None and self._stats_cache.revision == revision:
                return self._stats_cache
        rows = connection.execute(
            "SELECT heading_terms, body_terms FROM rtc_document_passages WHERE url = ANY(%s)",
            (self._sources,),
        ).fetchall()
        total = len(rows)
        average = sum(len(heading) + len(body) for heading, body in rows) / total if total else 0.0
        frequencies: Counter[str] = Counter()
        for heading, body in rows:
            frequencies.update(set(heading) | set(body))
        stats = _CorpusStats(revision=revision, total=total, average_length=average, doc_frequencies=dict(frequencies))
        with self._stats_lock:
            self.stats_loads += 1
            if self._stats_cache is None or revision >= self._stats_cache.revision:
                self._stats_cache = stats
        return stats

    def search_with_candidates(
        self, latest: str, previous: str, language: str, *, version: SdkVersion | None = None,
        restrict_versions: bool = True, limit: int = 12, candidate_limit: int | None = None,
    ) -> tuple[list[SearchExcerpt], list[SearchExcerpt]]:
        terms = query_terms(latest)
        if not terms or not self._sources:
            return [], []
        cap = self._candidate_limit if candidate_limit is None else candidate_limit
        if cap < 1:
            return [], []
        self._ready()
        expression = " | ".join(f"'{term}'" for term in terms)
        with connect(self._database_url, connect_timeout=5) as connection:
            # Candidates and BM25 statistics must describe the same committed corpus revision.
            connection.isolation_level = IsolationLevel.REPEATABLE_READ
            connection.read_only = True
            revision, = connection.execute(
                "SELECT COALESCE((SELECT revision FROM rtc_document_revisions WHERE id = 1), 0)"
            ).fetchone()
            candidates = connection.execute(f"""
                SELECT url, quote, section, language, ordinal, heading_terms, body_terms
                FROM rtc_document_passages CROSS JOIN (SELECT %s::tsquery AS needle) AS query
                WHERE search_vector @@ needle AND url = ANY(%s) AND (NOT %s OR {_ELIGIBLE_VERSION})
                ORDER BY ts_rank_cd(ARRAY[0.5, 0.5, 0.5, 1.0]::real[], search_vector, needle) DESC,
                    url COLLATE "C", ordinal
                LIMIT %s
            """, (expression, self._sources, restrict_versions, list(version) if version else None,
                  cap)).fetchall()
            if not candidates:
                return [], []
            stats = self._corpus_stats(connection, revision)
        if not stats.average_length:
            return [], []
        idf = {
            term: max(1e-6, log((stats.total - stats.doc_frequencies.get(term, 0) + 0.5)
                                / (stats.doc_frequencies.get(term, 0) + 0.5)))
            for term in terms
        }
        raw_excerpts = [SearchExcerpt(url, quote, section) for url, quote, section, *_ in candidates]
        scored = [(url, quote, section, lang, _bm25(heading, body, idf, stats.average_length), ordinal)
                  for url, quote, section, lang, ordinal, heading, body in candidates]
        scored.sort(key=lambda row: (-row[4], row[0], row[5]))
        ranked = rank_excerpts(
            [(url, quote, section, lang, score) for url, quote, section, lang, score, _ in scored],
            latest, previous, language, limit,
        )
        return raw_excerpts, ranked

    def search(
        self, latest: str, previous: str, language: str, *, version: SdkVersion | None = None,
        restrict_versions: bool = True, limit: int = 12, candidate_limit: int | None = None,
    ) -> list[SearchExcerpt]:
        return self.search_with_candidates(
            latest, previous, language, version=version, restrict_versions=restrict_versions,
            limit=limit, candidate_limit=candidate_limit,
        )[1]

    def diagnose_miss(
        self, urls: Sequence[str], quote: str, version: SdkVersion | None, candidates: Sequence[SearchExcerpt],
    ) -> str:
        self._ready()
        allowed = [url for url in urls if url in self._sources] if urls else list(self._sources)
        if any(item.url in allowed and quote in item.text for item in candidates):
            return "outside top 12"
        with connect(self._database_url, connect_timeout=5) as connection:
            if allowed and connection.execute(f"""
                SELECT 1 FROM rtc_document_passages
                WHERE url = ANY(%s) AND strpos(quote, %s) > 0 AND {_ELIGIBLE_VERSION}
                LIMIT 1
            """, (allowed, quote, list(version) if version else None)).fetchone():
                return "outside candidate cap"
            if allowed and connection.execute("""
                SELECT 1 FROM rtc_document_passages
                WHERE url = ANY(%s) AND strpos(quote, %s) > 0
                LIMIT 1
            """, (allowed, quote)).fetchone():
                return "excluded by SDK version"
            probe = list(urls) if urls else list(self._sources)
            if probe and connection.execute(
                "SELECT 1 FROM rtc_document_passages WHERE url = ANY(%s) LIMIT 1", (probe,),
            ).fetchone():
                return "source indexed, expected text absent"
        return "source not indexed"

    def verifies(
        self, citations: Sequence[tuple[str, str]], version: SdkVersion | None, verified_after: datetime,
    ) -> bool:
        self._ready()
        urls, quotes = zip(*citations, strict=True)
        distinct_urls = sorted(set(urls))
        with self._publication_connection() as connection:
            locked = connection.execute("""
                SELECT url FROM rtc_document_pages
                WHERE url = ANY(%s)
                ORDER BY url COLLATE "C"
                FOR SHARE
            """, (distinct_urls,)).fetchall()
            if len(locked) != len(distinct_urls):
                return False
            result, = connection.execute(f"""
                SELECT NOT EXISTS (
                    SELECT 1 FROM unnest(%s::text[], %s::text[]) AS citation(url, quote)
                    WHERE NOT EXISTS (
                        SELECT 1 FROM rtc_document_passages p JOIN rtc_document_pages USING (url)
                        WHERE p.url = citation.url AND p.url = ANY(%s)
                          AND strpos(p.quote, citation.quote) > 0 AND {_ELIGIBLE_VERSION}
                          AND verified_at > %s
                    )
                )
            """, (list(urls), list(quotes), self._sources, list(version) if version else None,
                  verified_after)).fetchone()
        return result

    def export_to_sqlite(self, sqlite_path: Path) -> tuple[int, int]:
        """Atomically overwrite a SQLite index with PostgreSQL's current valid quotes and passages.

        Pages or quotes revoked in PostgreSQL are excluded, and original verified_at timestamps and
        check counters are preserved so rolling back to SQLite cannot revive revoked citations.
        """
        self._ready()
        with connect(self._database_url, connect_timeout=5) as connection:
            connection.isolation_level = IsolationLevel.REPEATABLE_READ
            connection.read_only = True
            pages = connection.execute(
                "SELECT url, check_started, check_applied FROM rtc_document_pages ORDER BY url"
            ).fetchall()
            quotes = connection.execute("""
                SELECT q.key, q.url, q.quote, p.verified_at
                FROM rtc_document_quotes q JOIN rtc_document_pages p USING (url)
                WHERE p.verified_at IS NOT NULL
                ORDER BY q.url, q.key
            """).fetchall()
            passages = connection.execute("""
                SELECT p.url, p.quote, p.language, p.section, p.heading_terms, p.body_terms, pg.verified_at
                FROM rtc_document_passages p JOIN rtc_document_pages pg USING (url)
                WHERE pg.verified_at IS NOT NULL AND p.url = ANY(%s)
                ORDER BY p.url, p.ordinal
            """, (self._sources,)).fetchall()

        sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = sqlite_path.with_name(f".{sqlite_path.name}.{uuid4().hex}.tmp")
        try:
            with closing(sqlite3.connect(temp_path)) as target:
                with target:
                    target.execute("""
                        CREATE TABLE passages (
                            key TEXT NOT NULL,
                            url TEXT NOT NULL,
                            quote TEXT NOT NULL,
                            verified_at TEXT NOT NULL,
                            PRIMARY KEY (key, url)
                        )
                    """)
                    target.execute("""
                        CREATE TABLE reading_checks (
                            url TEXT PRIMARY KEY,
                            started INTEGER NOT NULL,
                            applied INTEGER NOT NULL
                        )
                    """)
                    create_index(target)
                    target.executemany("INSERT INTO reading_checks (url, started, applied) VALUES (?, ?, ?)", pages)
                    target.executemany(
                        "INSERT INTO passages (key, url, quote, verified_at) VALUES (?, ?, ?, ?)",
                        [(key, url, quote, verified_at.isoformat()) for key, url, quote, verified_at in quotes],
                    )
                    for url, quote, language, section, h_terms, b_terms, verified_at in passages:
                        row = target.execute(
                            "INSERT INTO document_passages (url, quote, checked_at, language, section) "
                            "VALUES (?, ?, ?, ?, ?)",
                            (url, quote, verified_at.isoformat(), language, section),
                        )
                        target.execute(
                            "INSERT INTO document_terms (rowid, headings, terms) VALUES (?, ?, ?)",
                            (row.lastrowid, " ".join(h_terms), " ".join(b_terms)),
                        )
            for suffix in ("-wal", "-shm"):
                wal = sqlite_path.with_name(sqlite_path.name + suffix)
                if wal.exists():
                    wal.unlink()
            temp_path.replace(sqlite_path)
        finally:
            if temp_path.exists():
                temp_path.unlink()
        return len(quotes), len(passages)
