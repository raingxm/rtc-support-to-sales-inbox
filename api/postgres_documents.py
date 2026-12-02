"""Official reading page storage and search for the PostgreSQL document backend."""

from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import datetime
from math import log

from psycopg import IsolationLevel, connect

from api.document_search import (
    SdkVersion, SearchExcerpt, SectionVersion, chunk_sections, document_language, document_terms, heading_terms,
    query_terms, rank_excerpts,
)


_PILOT_CANDIDATE_LIMIT = 96
_ELIGIBLE_VERSION = "(minimum_version IS NULL OR minimum_version <= %s::integer[])"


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
    def __init__(self, database_url: str, sources: Sequence[str], rules: Sequence[SectionVersion]) -> None:
        self._database_url = database_url
        self._sources = list(sources)
        self._rules = tuple(rules)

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

    def begin_check(self, url: str) -> int:
        with connect(self._database_url, connect_timeout=5) as connection:
            check, = connection.execute("""
                INSERT INTO rtc_document_pages (url, check_started) VALUES (%s, 1)
                ON CONFLICT (url) DO UPDATE SET check_started = rtc_document_pages.check_started + 1
                RETURNING check_started
            """, (url,)).fetchone()
        return check

    def replace_page(self, url: str, check: int, sections: Sequence[tuple[str, list[str]]], at: datetime) -> None:
        language = document_language(url)
        rows = []
        for ordinal, (section, quote) in enumerate(chunk_sections(sections)):
            minimum = max((rule.minimum for rule in self._rules if rule.covers(url, section)), default=None)
            heading, body = heading_terms(section), document_terms(quote)
            rows.append((url, ordinal, section, quote, language, list(minimum) if minimum else None,
                         heading, body, _search_vector(heading, body)))
        with connect(self._database_url, connect_timeout=5) as connection:
            applied = connection.execute("""
                UPDATE rtc_document_pages SET check_applied = %s, verified_at = %s
                WHERE url = %s AND check_applied < %s
            """, (check, at if rows else None, url, check)).rowcount
            if not applied:
                return
            connection.execute("DELETE FROM rtc_document_passages WHERE url = %s", (url,))
            with connection.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO rtc_document_passages (url, ordinal, section, quote, language,
                        minimum_version, heading_terms, body_terms, search_vector)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::tsvector)
                """, rows)

    def count(self) -> int:
        with connect(self._database_url, connect_timeout=5) as connection:
            count, = connection.execute("""
                SELECT count(*) FROM rtc_document_passages WHERE url = ANY(%s)
            """, (self._sources,)).fetchone()
        return count

    def search(
        self, latest: str, previous: str, language: str, *, version: SdkVersion | None = None,
        restrict_versions: bool = True, limit: int = 12,
    ) -> list[SearchExcerpt]:
        terms = query_terms(latest)
        if not terms:
            return []
        expression = " | ".join(f"'{term}'" for term in terms)
        with connect(self._database_url, connect_timeout=5) as connection:
            # Candidates and BM25 statistics must describe the same committed corpus.
            connection.isolation_level = IsolationLevel.REPEATABLE_READ
            connection.read_only = True
            candidates = connection.execute(f"""
                SELECT url, quote, section, language, ordinal, heading_terms, body_terms
                FROM rtc_document_passages CROSS JOIN (SELECT %s::tsquery AS needle) AS query
                WHERE search_vector @@ needle AND url = ANY(%s) AND (NOT %s OR {_ELIGIBLE_VERSION})
                ORDER BY ts_rank_cd(ARRAY[0.5, 0.5, 0.5, 1.0]::real[], search_vector, needle) DESC,
                    url COLLATE "C", ordinal
                LIMIT %s
            """, (expression, self._sources, restrict_versions, list(version) if version else None,
                  _PILOT_CANDIDATE_LIMIT)).fetchall()
            if not candidates:
                return []
            total, average = connection.execute("""
                SELECT count(*), avg(cardinality(heading_terms) + cardinality(body_terms))::float8
                FROM rtc_document_passages WHERE url = ANY(%s)
            """, (self._sources,)).fetchone()
            frequencies = connection.execute("""
                SELECT term, (SELECT count(*) FROM rtc_document_passages
                    WHERE url = ANY(%s) AND search_vector @@ quote_literal(term)::tsquery)
                FROM unnest(%s::text[]) AS terms(term)
            """, (self._sources, terms)).fetchall()
        idf = {term: max(1e-6, log((total - count + 0.5) / (count + 0.5))) for term, count in frequencies}
        if not average:
            return []
        scored = [(url, quote, section, lang, _bm25(heading, body, idf, average), ordinal)
                  for url, quote, section, lang, ordinal, heading, body in candidates]
        scored.sort(key=lambda row: (-row[4], row[0], row[5]))
        return rank_excerpts(
            [(url, quote, section, lang, score) for url, quote, section, lang, score, _ in scored],
            latest, previous, language, limit,
        )

    def verifies(
        self, citations: Sequence[tuple[str, str]], version: SdkVersion | None, verified_after: datetime,
    ) -> bool:
        urls, quotes = zip(*citations, strict=True)
        with connect(self._database_url, connect_timeout=5) as connection:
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
