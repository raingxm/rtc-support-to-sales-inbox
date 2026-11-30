from pathlib import Path
from tempfile import TemporaryDirectory

from api.inbox import Inbox, SAMPLES, SupportPerson, _Draft
from api.main import create_app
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
app = create_app(
    Inbox.open(SAMPLES, analyzer=FixedAnalyzer(), documents=TrtcDocuments(
        Path(_index.name) / "docs.sqlite3", fetch=reading_pages().__getitem__,
    )),
    staff={"playwright-support-token": SupportPerson(name="Riley Cho")},
)
