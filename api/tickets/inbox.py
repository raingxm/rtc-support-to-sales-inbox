import asyncio
import secrets
from collections.abc import Callable, Collection, Sequence
from datetime import datetime, timezone
from math import ceil
from typing import NamedTuple, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict

from api.tickets.domain import (
    DOCUMENTATION_UNOPENED, STOPPED_WAITING, AnalysisFailed, AnalysisUnavailable, Citation, Clarification,
    CustomerMessage, CustomerView, DocumentationPage, Letter, NotAuthenticated, Owner, Pending, PendingReason,
    QuoteRejected, Reply, SolutionEngineerRejected, SupportPerson, Ticket, TicketContent, TicketNotFound, Triage,
    _Draft, _SampleTriage, _check, _redacted_messages, _same_credential, _title_from_message, _transcript,
)
from api.tickets.store import TicketStore, TicketWrite, _MemoryTicketStore


class _SampleRecord(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    title: str
    customer: str
    body: str
    triage: _SampleTriage


class _Analyzer(Protocol):
    async def draft(self, body: str) -> _Draft: ...


class _Documents(Protocol):
    async def open(self, body: str) -> DocumentationPage | None: ...


@runtime_checkable
class TurnDocuments(Protocol):
    async def open_turn(self, messages: Sequence[str]) -> DocumentationPage | Clarification | None: ...

    def can_publish(self, page: DocumentationPage, now: datetime, session: object = None) -> bool: ...


class _Settled(NamedTuple):
    title: str
    triage: Triage | None
    page: DocumentationPage | Clarification | None
    checked_documents: bool


class _Clock(Protocol):
    def now(self) -> datetime: ...


def _signed_in(person: SupportPerson | None) -> SupportPerson:
    if person is None or not person.name.strip():
        raise NotAuthenticated
    return person


def _quoted_reply(page: DocumentationPage) -> Reply:
    if page.explanation is not None:
        return Reply(
            body=page.explanation, citation=Citation(quote=page.quote, url=page.url),
            additional_citations=page.additional_citations,
        )
    return Reply(body=f"{page.quote}\n{page.url}")


def _cannot_answer(messages: Sequence[CustomerMessage]) -> str:
    latest = messages[-1].body if messages else ""
    if any("\u4e00" <= character <= "\u9fff" for character in latest):
        return "这次答不了。"
    return "I can't answer this."


class Inbox:
    def __init__(
        self,
        analyzer: _Analyzer | None = None,
        *,
        store: TicketStore | None = None,
        documents: _Documents | TurnDocuments | None = None,
        clock: _Clock | None = None,
        wait_limit: float = 30,
        support_names: Collection[str] = (),
    ) -> None:
        self._analyzer = analyzer
        self._store = store if store is not None else _MemoryTicketStore()
        self._documents = documents
        self._clock = clock
        self._wait_limit = wait_limit
        self._support_names = frozenset(name.strip() for name in support_names if name.strip())
        self._background: set[asyncio.Task[None]] = set()

    def _now(self) -> datetime:
        return self._clock.now() if self._clock is not None else datetime.now(timezone.utc)

    def _timed_reply(self, reply: Reply) -> Reply:
        if reply.sent_at is not None:
            return reply
        return reply.model_copy(update={"sent_at": self._now()})

    def _present(self, ticket: Ticket) -> Ticket:
        spoken_at = next(
            (message.spoken_at for message in reversed(ticket.messages) if message.spoken_at is not None),
            None,
        )
        elapsed = 0 if spoken_at is None else (self._now() - spoken_at).total_seconds()
        waiting = ticket.awaiting_reply and elapsed < self._wait_limit
        reason = STOPPED_WAITING if ticket.awaiting_reply and not waiting else ticket.pending_reason
        if reason is None:
            return ticket
        return ticket.model_copy(update={
            "awaiting_reply": waiting,
            "pending": Pending(reason=reason, waiting_seconds=max(0, int(elapsed))),
        })

    async def _draft(self, messages: Sequence[CustomerMessage]) -> _Draft:
        analyzer = self._analyzer
        if analyzer is None:
            raise AnalysisUnavailable
        return await analyzer.draft(_transcript(messages))

    def _track(self, task: asyncio.Task[None]) -> None:
        self._background.add(task)

        def done(finished: asyncio.Task[None]) -> None:
            self._background.discard(finished)
            if not finished.cancelled():
                finished.exception()

        task.add_done_callback(done)

    async def _documentation(
        self, messages: Sequence[CustomerMessage],
    ) -> DocumentationPage | Clarification | None:
        documents = self._documents
        if isinstance(documents, TurnDocuments):
            return await documents.open_turn(_redacted_messages(messages))
        if documents is not None:
            return await documents.open(_transcript(messages))
        return None

    async def _land_customer_triage(self, started: Ticket) -> None:
        try:
            draft = await self._draft(started.messages)
            triage = _check(started.messages, draft)
        except (AnalysisUnavailable, AnalysisFailed, QuoteRejected):
            return
        await asyncio.to_thread(
            self._store.update,
            started.id,
            lambda latest, _write: latest.with_analysis(started, triage, draft.title, None, late=False),
        )

    async def _attempt(self, started: Ticket, *, customer: bool, check_documents: bool) -> _Settled:
        messages = started.messages
        if customer:
            return _Settled(started.title, None, await self._documentation(messages), True)
        draft = await self._draft(messages)
        triage = _check(messages, draft)
        checked_documents = check_documents and self._documents is not None
        page = await self._documentation(messages) if checked_documents else None
        return _Settled(draft.title, triage, page, checked_documents)

    async def _stop(self, started: Ticket) -> Ticket:
        return self._present(await asyncio.to_thread(
            self._store.update, started.id, lambda latest, _write: latest.stop_waiting(started),
        ))

    def _remaining_wait(self, ticket: Ticket) -> float:
        spoken_at = ticket.messages[-1].spoken_at
        elapsed = 0 if spoken_at is None else (self._now() - spoken_at).total_seconds()
        return max(0, self._wait_limit - elapsed)

    async def _land_analysis(self, started: Ticket, settled: _Settled, *, late: bool) -> Ticket:
        def publication(write: TicketWrite | None) -> tuple[Reply | None, PendingReason | None]:
            page = settled.page
            documents = self._documents
            session = None if write is None else write.session
            if isinstance(page, DocumentationPage) and (
                not isinstance(documents, TurnDocuments) or documents.can_publish(page, self._now(), session)
            ):
                return self._timed_reply(_quoted_reply(page)), None
            if not late and started.awaiting_reply and self._remaining_wait(started) == 0:
                return None, STOPPED_WAITING
            if isinstance(page, Clarification):
                return (self._timed_reply(Reply(body=page.body)), started.pending_reason) if not late else (None, None)
            if not late and settled.checked_documents:
                return self._timed_reply(Reply(body=_cannot_answer(started.messages))), DOCUMENTATION_UNOPENED
            return None, None

        def change(latest: Ticket, write: TicketWrite | None) -> Ticket:
            return latest.with_analysis(
                started, settled.triage, settled.title, lambda: publication(write), late=late,
            )

        return self._present(await asyncio.to_thread(self._store.update, started.id, change))

    async def _land_late(self, attempt: asyncio.Task[_Settled], started: Ticket) -> None:
        try:
            settled = await attempt
        except (TimeoutError, AnalysisFailed, AnalysisUnavailable, QuoteRejected):
            return
        await self._land_analysis(started, settled, late=True)

    async def _resolve(
        self, started: Ticket, *, customer: bool = False, check_documents: bool = True,
    ) -> Ticket:
        attempt = asyncio.create_task(self._attempt(started, customer=customer, check_documents=check_documents))
        wait = self._remaining_wait(started) if customer else self._wait_limit
        try:
            settled = await asyncio.wait_for(asyncio.shield(attempt), wait)
        except AnalysisFailed:
            attempt.exception()
            return await self._stop(started)
        except TimeoutError:
            if not attempt.done():
                stopped = await self._stop(started)
                self._track(asyncio.create_task(self._land_late(attempt, started)))
                return stopped
            error = attempt.exception()
            if error is None:
                settled = attempt.result()
            elif isinstance(error, (TimeoutError, AnalysisFailed)):
                return await self._stop(started)
            else:
                raise error
        return await self._land_analysis(started, settled, late=False)

    @classmethod
    def open(
        cls,
        samples: Sequence[_SampleRecord],
        analyzer: _Analyzer | None = None,
        *,
        store: TicketStore | None = None,
        documents: _Documents | TurnDocuments | None = None,
        clock: _Clock | None = None,
        wait_limit: float = 30,
        support_names: Collection[str] = (),
    ) -> "Inbox":
        inbox = cls(
            analyzer,
            store=store,
            documents=documents,
            clock=clock,
            wait_limit=wait_limit,
            support_names=support_names,
        )
        tickets = []
        for sample in samples:
            messages = (CustomerMessage(body=sample.body),)
            draft = _Draft(title=sample.title, **sample.triage.model_dump())
            tickets.append(Ticket(
                id=sample.id,
                title=sample.title,
                customer=sample.customer,
                messages=messages,
                origin="sample",
                credential=secrets.token_urlsafe(32),
                triage=_check(messages, draft),
            ))
        inbox._store.seed(tickets)
        return inbox

    def list_tickets(self, person: SupportPerson | None = None) -> list[Ticket]:
        _signed_in(person)
        return [self._present(ticket) for ticket in self._store.list_tickets()]

    def get(self, ticket_id: str, person: SupportPerson | None = None) -> Ticket | None:
        _signed_in(person)
        ticket = self._store.get(ticket_id)
        return None if ticket is None else self._present(ticket)

    async def _resolve_customer(self, started: Ticket) -> None:
        if self._analyzer is not None:
            self._track(asyncio.create_task(self._land_customer_triage(started)))
        if self._documents is not None and not started.taken_over:
            await self._resolve(started, customer=True)

    async def submit(
        self, letter: Letter, *, acknowledge: bool = False, check_documents: bool = True,
    ) -> Ticket:
        if self._analyzer is None and not acknowledge:
            raise AnalysisUnavailable
        messages = (CustomerMessage(body=letter.body, spoken_at=self._now()),)
        ticket = await asyncio.to_thread(self._store.create, TicketContent(
            title=_title_from_message(letter.body),
            customer=letter.customer,
            messages=messages,
            credential=secrets.token_urlsafe(32),
            awaiting_reply=acknowledge and self._documents is not None,
        ))
        if acknowledge:
            self._track(asyncio.create_task(self._resolve_customer(ticket)))
            return self._present(ticket)
        try:
            return await self._resolve(ticket, check_documents=check_documents)
        except QuoteRejected:
            await asyncio.to_thread(self._store.delete, ticket.id)
            raise

    def open_customer(self, ticket_id: str, credential: str) -> CustomerView:
        ticket = self._store.get(ticket_id)
        if ticket is None or not _same_credential(ticket.credential, credential):
            raise TicketNotFound(ticket_id)
        return self.customer_view(ticket)

    def customer_view(self, ticket: Ticket) -> CustomerView:
        wait_ms = ceil(self._remaining_wait(ticket) * 1000) if ticket.awaiting_reply else 0
        return CustomerView(
            id=ticket.id,
            customer=ticket.customer,
            title=_title_from_message(ticket.messages[0].body),
            messages=ticket.messages,
            replies=ticket.replies,
            awaiting_reply=wait_ms > 0,
            reply_wait_ms=wait_ms or None,
        )

    async def append_customer_message(
        self, ticket_id: str, body: str, *, credential: str, acknowledge: bool = False,
    ) -> Ticket:
        message = CustomerMessage(body=body, spoken_at=self._now())
        current = await asyncio.to_thread(self._store.get, ticket_id)
        if current is None or not _same_credential(current.credential, credential):
            raise TicketNotFound(ticket_id)
        if current.handoff is None and self._analyzer is None and not acknowledge:
            raise AnalysisUnavailable
        prior_draft: str | None = None

        def add_message(latest: Ticket, _write: TicketWrite | None) -> Ticket:
            nonlocal prior_draft
            prior_draft = latest.reply_draft
            return latest.with_customer_message(
                message, awaiting_reply=acknowledge and self._documents is not None,
            )

        saved = await asyncio.to_thread(self._store.update, ticket_id, add_message)
        if acknowledge:
            self._track(asyncio.create_task(self._resolve_customer(saved)))
            return self._present(saved)
        if saved.handoff is not None and (self._analyzer is None or self._documents is None):
            return self._present(saved)
        try:
            return await self._resolve(saved)
        except QuoteRejected:
            await asyncio.to_thread(
                self._store.update, saved.id,
                lambda latest, _write: latest.without_rejected_message(saved, prior_draft),
            )
            raise

    def use_support_names(self, names: Collection[str]) -> None:
        self._support_names = frozenset(name.strip() for name in names if name.strip())

    def use_local_customer_updates(self, notify: Callable[[str], None] | None) -> None:
        if isinstance(self._store, _MemoryTicketStore):
            self._store.customer_updated = notify

    def confirm_handoff(self, ticket_id: str, owner: Owner, *, person: SupportPerson | None = None) -> Ticket:
        person = _signed_in(person)
        if owner == person.name or owner in self._support_names:
            raise SolutionEngineerRejected
        confirmed_by = person.name
        at = self._now()
        return self._present(self._store.update(
            ticket_id, lambda ticket, _write: ticket.assign_handoff(owner, confirmed_by, at),
        ))

    def withdraw_handoff(self, ticket_id: str, *, person: SupportPerson | None = None) -> Ticket:
        person = _signed_in(person)
        withdrawn_by = person.name
        at = self._now()
        return self._present(self._store.update(
            ticket_id, lambda ticket, _write: ticket.withdraw_handoff(withdrawn_by, at),
        ))

    def hand_back(self, ticket_id: str, *, person: SupportPerson | None = None) -> Ticket:
        person = _signed_in(person)
        handed_back_by = person.name
        at = self._now()
        return self._present(self._store.update(
            ticket_id, lambda ticket, _write: ticket.hand_back(handed_back_by, at),
        ))

    def reply(
        self,
        ticket_id: str,
        body: str,
        *,
        person: SupportPerson,
        expected_revision: int | None = None,
    ) -> Ticket:
        reply = self._timed_reply(Reply(body=body, author=_signed_in(person).name))
        return self._present(self._store.update(
            ticket_id, lambda ticket, _write: ticket.with_support_reply(reply, expected_revision),
        ))


SAMPLES = (
    _SampleRecord(
        id="RTC-1042",
        title="Intermittent recording failures and a migration pilot",
        customer="Harborline Labs",
        body=(
            "Recordings occasionally fail in our web calls. "
            "We’re evaluating a move from Twilio Video and want to launch a pilot next month."
        ),
        triage=_SampleTriage(
            kind="mixed",
            summary=(
                "Keep investigating the recording failures and route the migration pilot "
                "to a solutions engineer."
            ),
            support_steps=[
                "Ask for the failure time and time zone.",
                "Request the affected call or recording ID.",
            ],
            evidence=[
                "evaluating a move from Twilio Video",
                "launch a pilot next month",
            ],
            questions=[
                "How many concurrent calls do you expect during the pilot?",
                "How do you need recordings to be delivered?",
            ],
        ),
    ),
    _SampleRecord(
        id="RTC-1041",
        title="Invalid token when joining a room in Flutter",
        customer="Northwind Studio",
        body=(
            "How do I join a room in the Flutter SDK? "
            "My join call returns an invalid token error."
        ),
        triage=_SampleTriage(
            kind="support",
            summary="Troubleshoot Flutter room authentication.",
            support_steps=[
                "Confirm the Flutter SDK version and the exact error code.",
                "Check the token expiry and whether its identity and room match the join request.",
            ],
            evidence=[],
            questions=[],
        ),
    ),
    _SampleRecord(
        id="RTC-1040",
        title="Cloud recording availability",
        customer="Cedarline Media",
        body="Do you support cloud recording?",
        triage=_SampleTriage(
            kind="clarify",
            summary="Ask about the recording use case before deciding on a handoff.",
            support_steps=["Confirm what the customer needs to record."],
            evidence=[],
            questions=[
                "What kind of calls or streams do you need to record?",
                "Do you have a planned launch date?",
            ],
        ),
    ),
)
