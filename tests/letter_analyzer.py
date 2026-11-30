from os import getenv
from pathlib import Path
from tempfile import TemporaryDirectory

from api.inbox import Inbox, SAMPLES, SupportPerson, _Draft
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


_index = TemporaryDirectory()
_database_url = getenv("RTC_PLAYWRIGHT_DATABASE_URL")
app = create_app(
    Inbox.open(
        SAMPLES, analyzer=FixedAnalyzer(),
        documents=TrtcDocuments(Path(_index.name) / "docs.sqlite3", fetch=reading_pages().__getitem__),
        store=PostgresTicketStore(_database_url) if _database_url else None,
    ),
    staff={"playwright-support-token": SupportPerson(name="Riley Cho")},
    database_url=_database_url,
)
