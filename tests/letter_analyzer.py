import asyncio
from collections.abc import Sequence
from os import getenv
from pathlib import Path
from tempfile import TemporaryDirectory

from api.documents.trtc_documents import TrtcDocuments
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


_index = TemporaryDirectory()
_database_url = getenv("RTC_PLAYWRIGHT_DATABASE_URL")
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


_pages = reading_pages()
_pages[_auth_url] = reading_page(*_auth_quotes)
_documents = ControlledDocuments(
    Path(_index.name) / "docs.sqlite3", fetch=_pages.__getitem__, sources=(_auth_url,), answer=answer_from_fixture,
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
