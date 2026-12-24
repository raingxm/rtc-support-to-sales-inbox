"""Official reading page storage and search in PostgreSQL via SQLAlchemy."""

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime

from psycopg import Error as PostgresError
from sqlalchemy import ARRAY, Integer, cast, delete, func, insert, literal, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from api.db.engine import get_engine
from api.db.migrations import upgrade_schema
from api.documents.orm import (
    DocumentPageRecord, DocumentPassageRecord, DocumentQuoteRecord, DocumentRevisionRecord,
)
from api.documents.search import (
    CorpusStatsCache, SdkVersion, SearchExcerpt, SectionVersion, bm25_idf, bm25_score, chunk_sections,
    document_language, document_terms, heading_terms, query_terms, rank_excerpts, search_vector,
)


DEFAULT_CANDIDATE_LIMIT = 96

_CANDIDATES_SQL = text("""
    SELECT url, quote, section, language, ordinal, heading_terms, body_terms
    FROM rtc_document_passages
    CROSS JOIN (SELECT CAST(:expression AS tsquery) AS needle) AS query
    WHERE search_vector @@ needle
      AND url = ANY(CAST(:sources AS text[]))
      AND (NOT :restrict_versions OR minimum_version IS NULL OR minimum_version <= CAST(:version AS integer[]))
    ORDER BY ts_rank_cd(ARRAY[0.5, 0.5, 0.5, 1.0]::real[], search_vector, needle) DESC,
        url COLLATE "C", ordinal
    LIMIT :cap
""")

_VERIFY_CITATIONS_SQL = text("""
    SELECT NOT EXISTS (
        SELECT 1 FROM unnest(CAST(:urls AS text[]), CAST(:quotes AS text[])) AS citation(url, quote)
        WHERE NOT EXISTS (
            SELECT 1 FROM rtc_document_passages p JOIN rtc_document_pages USING (url)
            WHERE p.url = citation.url
              AND p.url = ANY(CAST(:sources AS text[]))
              AND strpos(p.quote, citation.quote) > 0
              AND (p.minimum_version IS NULL OR p.minimum_version <= CAST(:version AS integer[]))
              AND verified_at > :verified_after
        )
    )
""")


def _raise_driver_error(error: Exception) -> None:
    """Surface psycopg/OS errors wrapped by SQLAlchemy so callers handle outages uniformly."""
    if isinstance(error, (PostgresError, OSError, ValueError)):
        raise error
    if isinstance(error, SQLAlchemyError) and isinstance(error.orig, (PostgresError, OSError)):
        raise error.orig from error
    raise error


def _version_eligible(version: SdkVersion | None):
    bound = cast(list(version) if version else None, ARRAY(Integer))
    return or_(DocumentPassageRecord.minimum_version.is_(None), DocumentPassageRecord.minimum_version <= bound)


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
        self._stats = CorpusStatsCache()

    @property
    def sources(self) -> tuple[str, ...]:
        return tuple(self._sources)

    @property
    def section_versions(self) -> tuple[SectionVersion, ...]:
        return self._rules

    @property
    def candidate_limit(self) -> int:
        return self._candidate_limit

    @property
    def cached_revision(self) -> int | None:
        return self._stats.revision

    @property
    def stats_loads(self) -> int:
        return self._stats.loads

    def _ready(self) -> None:
        if not self._initialized:
            self.initialize()

    def initialize(self) -> None:
        """Apply Alembic migrations. Table definitions live in api/documents/orm.py and api/db/migrations."""
        try:
            upgrade_schema(get_engine(self._database_url))
        except Exception as error:
            _raise_driver_error(error)
        self._initialized = True

    @contextmanager
    def _session(
        self, session: Session | None = None, *, repeatable_read: bool = False,
    ) -> Iterator[Session]:
        engine = get_engine(self._database_url)
        if isinstance(session, Session) and session.get_bind() is engine and session.is_active:
            try:
                with session.begin_nested():
                    yield session
            except Exception as error:
                _raise_driver_error(error)
            return

        try:
            if repeatable_read:
                with engine.connect().execution_options(
                    isolation_level="REPEATABLE READ", postgresql_readonly=True,
                ) as connection:
                    with Session(bind=connection) as read_session:
                        yield read_session
                        read_session.commit()
            else:
                with Session(engine) as owned_session:
                    with owned_session.begin():
                        yield owned_session
        except Exception as error:
            _raise_driver_error(error)

    def begin_check(self, url: str) -> int:
        self._ready()
        stmt = (
            pg_insert(DocumentPageRecord)
            .values(url=url, check_started=1)
            .on_conflict_do_update(
                index_elements=[DocumentPageRecord.url],
                set_={"check_started": DocumentPageRecord.check_started + 1},
            )
            .returning(DocumentPageRecord.check_started)
        )
        with self._session() as session:
            return session.execute(stmt).scalar_one()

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
        passage_rows = []
        for ordinal, (section, quote) in enumerate(chunk_sections(sections)):
            minimum = max((rule.minimum for rule in self._rules if rule.covers(url, section)), default=None)
            heading, body = heading_terms(section), document_terms(quote)
            passage_rows.append({
                "url": url,
                "ordinal": ordinal,
                "section": section,
                "quote": quote,
                "language": language,
                "minimum_version": list(minimum) if minimum else None,
                "heading_terms": heading,
                "body_terms": body,
                "search_vector": search_vector(heading, body),
            })
        quotes = dict(quotes or {})
        with self._session() as session:
            applied = session.execute(
                update(DocumentPageRecord)
                .where(DocumentPageRecord.url == url, DocumentPageRecord.check_applied < check)
                .values(check_applied=check)
            ).rowcount
            if not applied:
                return
            previous = dict(session.execute(
                delete(DocumentQuoteRecord)
                .where(DocumentQuoteRecord.url == url)
                .returning(DocumentQuoteRecord.key, DocumentQuoteRecord.quote)
            ).all())
            # A check during service never swaps in changed wording; only a manual import accepts it.
            kept_rows = [
                {"key": key, "url": url, "quote": quote}
                for key, quote in quotes.items()
                if importing or previous.get(key, quote) == quote
            ]
            session.execute(
                update(DocumentPageRecord)
                .where(DocumentPageRecord.url == url)
                .values(verified_at=at if passage_rows or kept_rows else None)
            )
            session.execute(delete(DocumentPassageRecord).where(DocumentPassageRecord.url == url))
            if passage_rows:
                session.execute(insert(DocumentPassageRecord), passage_rows)
            if kept_rows:
                session.execute(insert(DocumentQuoteRecord), kept_rows)
            session.execute(
                pg_insert(DocumentRevisionRecord)
                .values(id=1, revision=1)
                .on_conflict_do_update(
                    index_elements=[DocumentRevisionRecord.id],
                    set_={"revision": DocumentRevisionRecord.revision + 1},
                )
            )

    def count(self) -> int:
        self._ready()
        if not self._sources:
            return 0
        with self._session() as session:
            return session.execute(
                select(func.count())
                .select_from(DocumentPassageRecord)
                .where(DocumentPassageRecord.url.in_(self._sources))
            ).scalar_one()

    def quote_count(self) -> int:
        self._ready()
        with self._session() as session:
            return session.execute(select(func.count()).select_from(DocumentQuoteRecord)).scalar_one()

    def curated(self, key: str, url: str) -> tuple[str, datetime] | None:
        self._ready()
        with self._session() as session:
            row = session.execute(
                select(DocumentQuoteRecord.quote, DocumentPageRecord.verified_at)
                .join(DocumentPageRecord, DocumentQuoteRecord.url == DocumentPageRecord.url)
                .where(
                    DocumentQuoteRecord.key == key,
                    DocumentQuoteRecord.url == url,
                    DocumentPageRecord.verified_at.is_not(None),
                )
            ).first()
        return None if row is None else (row[0], row[1])

    def verifies_curated(
        self, key: str, url: str, quote: str, verified_after: datetime, session: Session | None = None,
    ) -> bool:
        self._ready()
        with self._session(session) as active:
            locked = active.execute(
                select(DocumentPageRecord.url)
                .where(DocumentPageRecord.url == url)
                .with_for_update(read=True)
            ).first()
            if locked is None:
                return False
            row = active.execute(
                select(literal(1))
                .select_from(DocumentQuoteRecord)
                .join(DocumentPageRecord, DocumentQuoteRecord.url == DocumentPageRecord.url)
                .where(
                    DocumentQuoteRecord.key == key,
                    DocumentQuoteRecord.url == url,
                    DocumentQuoteRecord.quote == quote,
                    DocumentPageRecord.verified_at > verified_after,
                )
            ).first()
        return row is not None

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
        with self._session(repeatable_read=True) as session:
            # Candidates and BM25 statistics must describe the same committed corpus revision.
            revision = session.execute(
                select(DocumentRevisionRecord.revision).where(DocumentRevisionRecord.id == 1)
            ).scalar_one_or_none() or 0
            candidates = session.execute(_CANDIDATES_SQL, {
                "expression": expression,
                "sources": self._sources,
                "restrict_versions": restrict_versions,
                "version": list(version) if version else None,
                "cap": cap,
            }).all()
            if not candidates:
                return [], []
            stats = self._stats.get_or_load(
                revision,
                lambda: session.execute(
                    select(DocumentPassageRecord.heading_terms, DocumentPassageRecord.body_terms)
                    .where(DocumentPassageRecord.url.in_(self._sources))
                ).all(),
            )
        if not stats.average_length:
            return [], []
        idf = bm25_idf(terms, stats)
        raw_excerpts = [SearchExcerpt(url, quote, section) for url, quote, section, *_ in candidates]
        scored = [
            (url, quote, section, lang, bm25_score(heading, body, idf, stats.average_length), ordinal)
            for url, quote, section, lang, ordinal, heading, body in candidates
        ]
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
        with self._session() as session:
            if allowed and session.execute(
                select(literal(1))
                .select_from(DocumentPassageRecord)
                .where(
                    DocumentPassageRecord.url.in_(allowed),
                    func.strpos(DocumentPassageRecord.quote, quote) > 0,
                    _version_eligible(version),
                )
                .limit(1)
            ).first():
                return "outside candidate cap"
            if allowed and session.execute(
                select(literal(1))
                .select_from(DocumentPassageRecord)
                .where(
                    DocumentPassageRecord.url.in_(allowed),
                    func.strpos(DocumentPassageRecord.quote, quote) > 0,
                )
                .limit(1)
            ).first():
                return "excluded by SDK version"
            probe = list(urls) if urls else list(self._sources)
            if probe and session.execute(
                select(literal(1))
                .select_from(DocumentPassageRecord)
                .where(DocumentPassageRecord.url.in_(probe))
                .limit(1)
            ).first():
                return "source indexed, expected text absent"
        return "source not indexed"

    def verifies(
        self, citations: Sequence[tuple[str, str]], version: SdkVersion | None, verified_after: datetime,
        session: Session | None = None,
    ) -> bool:
        self._ready()
        urls, quotes = zip(*citations, strict=True)
        distinct_urls = sorted(set(urls))
        with self._session(session) as active:
            locked = active.execute(
                select(DocumentPageRecord.url)
                .where(DocumentPageRecord.url.in_(distinct_urls))
                .order_by(DocumentPageRecord.url.collate("C"))
                .with_for_update(read=True)
            ).all()
            if len(locked) != len(distinct_urls):
                return False
            return bool(active.execute(_VERIFY_CITATIONS_SQL, {
                "urls": list(urls),
                "quotes": list(quotes),
                "sources": self._sources,
                "version": list(version) if version else None,
                "verified_after": verified_after,
            }).scalar_one())
