import atexit
import asyncio
from collections.abc import Sequence
from os import getenv
from uuid import uuid4

from psycopg import connect, sql
from psycopg.conninfo import make_conninfo

from api.db.engine import get_engine
from api.db.migrations import upgrade_schema
from api.documents.postgres import PostgresDocumentIndex
from api.documents.service import TrtcDocuments
from api.http.app import create_app
from api.model_analyzer import DocumentAnswer, DocumentEvidence
from api.tickets.domain import Clarification, DocumentationPage, SupportPerson, _Draft
from api.tickets.inbox import Inbox, SAMPLES
from api.tickets.postgres import PostgresTicketStore
from tests.trtc_reading_pages import reading_page, reading_pages


class FixedAnalyzer:
    async def draft(self, body: str) -> _Draft:
        return _Draft(
            title="Recording failures and pilot",
            kind="mixed",
            summary="Check the recording failures and follow up on the pilot.",
            support_steps=["Ask when the recordings failed."],
            evidence=["launch a pilot next month"],
            questions=["What will the pilot cover?"],
        )


_document_releases: dict[str, asyncio.Event] = {}


class ControlledDocuments(TrtcDocuments):
    async def open_turn(self, messages: Sequence[str]) -> DocumentationPage | Clarification | None:
        question, marker, turn = messages[-1].rpartition(" [release-documents:")
        if marker and turn.endswith("]"):
            key = turn.removesuffix("]")
            await _document_releases.setdefault(key, asyncio.Event()).wait()
            del _document_releases[key]
            messages = (*messages[:-1], question)
        return await super().open_turn(messages)


_auth_url = "https://trtc.io/document/35166"
_auth_quotes = (
    "Generate a temporary UserSig in the TRTC console when testing locally.",
    "Generate a UserSig on your application server for production.",
)


def answer_from_fixture(messages, excerpts):
    if "temporary UserSig" not in messages[-1] or not excerpts:
        return DocumentAnswer(answer=None, evidence=[])
    return DocumentAnswer(
        answer="Use the console in development and your application server in production.",
        evidence=[DocumentEvidence(excerpt=0, quote=quote) for quote in _auth_quotes],
    )


def _schema_dsn(database_url: str, schema_name: str, *, drop: bool) -> str:
    schema = sql.Identifier(schema_name)
    with connect(database_url) as connection:
        connection.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(schema))
    if drop:
        def drop_schema() -> None:
            from api.tickets.postgres import dispose_ticket_engines

            dispose_ticket_engines()
            with connect(database_url) as connection:
                connection.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(schema))

        atexit.register(drop_schema)
    return make_conninfo(database_url, options=f"-c search_path={schema.as_string()}")


def _document_dsn() -> str:
    shared = getenv("RTC_PLAYWRIGHT_DATABASE_URL")
    database_url = shared or getenv("RTC_TEST_DATABASE_URL") or getenv("DATABASE_URL") or ""
    if not database_url:
        raise RuntimeError(
            "Public documents use PostgreSQL. Set RTC_PLAYWRIGHT_DATABASE_URL, "
            "RTC_TEST_DATABASE_URL, or DATABASE_URL."
        )
    if shared:
        return _schema_dsn(database_url, "rtc_playwright", drop=False)
    return _schema_dsn(database_url, f"rtc_playwright_{uuid4().hex}", drop=True)


_document_database_url = _document_dsn()
upgrade_schema(get_engine(_document_database_url))
_database_url = _document_database_url if getenv("RTC_PLAYWRIGHT_DATABASE_URL") else None
_pages = reading_pages()
_pages[_auth_url] = reading_page(*_auth_quotes)
_documents = ControlledDocuments(
    PostgresDocumentIndex(_document_database_url, (_auth_url,), ()),
    fetch=_pages.__getitem__, answer=answer_from_fixture,
)
_documents.reimport()
app = create_app(
    Inbox.open(
        SAMPLES, analyzer=FixedAnalyzer(),
        documents=_documents,
        store=PostgresTicketStore(_database_url) if _database_url else None,
        wait_limit=6,
    ),
    staff={
        "playwright-support-token": SupportPerson(name="Riley Cho"),
        "playwright-sam-token": SupportPerson(name="Sam Adeyemi"),
    },
    database_url=_database_url,
)


@app.post("/__test__/documents/{turn}", status_code=204)
async def release_documents(turn: str) -> None:
    _document_releases.setdefault(turn, asyncio.Event()).set()
