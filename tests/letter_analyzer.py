import asyncio
from collections.abc import Sequence
from os import getenv
from pathlib import Path
from tempfile import TemporaryDirectory

from api.inbox import Clarification, DocumentationPage, Inbox, SAMPLES, SupportPerson, _Draft
from api.main import create_app
from api.postgres import PostgresTicketStore
from api.trtc_documents import TrtcDocuments
from tests.trtc_reading_pages import reading_pages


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
app = create_app(
    Inbox.open(
        SAMPLES, analyzer=FixedAnalyzer(),
        documents=ControlledDocuments(Path(_index.name) / "docs.sqlite3", fetch=reading_pages().__getitem__),
        store=PostgresTicketStore(_database_url) if _database_url else None,
        wait_limit=6,
    ),
    staff={"playwright-support-token": SupportPerson(name="Riley Cho")},
    database_url=_database_url,
)


@app.post("/__test__/documents/{turn}", status_code=204)
async def release_documents(turn: str) -> None:
    _document_releases.setdefault(turn, asyncio.Event()).set()
