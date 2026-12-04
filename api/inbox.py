import asyncio
import re
import secrets
from collections.abc import Callable, Collection
from datetime import datetime, timezone
from math import ceil
from threading import Lock
from typing import Annotated, Literal, NamedTuple, Protocol, Sequence, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, model_validator

Owner = Literal["Maya Chen", "Jordan Lee"]
STOPPED_WAITING = "stopped-waiting"
DOCUMENTATION_UNOPENED = "documentation-unopened"
QuoteFailure = Literal[
    "not-in-letter",
    "empty-quote",
    "duplicate-quote",
    "mixed-without-evidence",
    "evidence-on-non-mixed",
]


class AnalysisUnavailable(Exception):
    pass


class AnalysisFailed(Exception):
    pass


class QuoteRejected(Exception):
    def __init__(self, quote: str, reason: QuoteFailure) -> None:
        self.quote = quote
        self.reason = reason
        super().__init__(reason)


class TicketNotFound(Exception):
    pass


class NotAuthenticated(Exception):
    pass


class SupportPerson(BaseModel):
    model_config = ConfigDict(frozen=True)
    name: str = Field(min_length=1)


class HandoffRejected(Exception):
    pass


class WithdrawalRejected(Exception):
    pass


class SolutionEngineerRejected(Exception):
    pass


class ReplyContextChanged(Exception):
    pass


class HandbackRejected(Exception):
    pass


class Span(BaseModel):
    """Half-open Unicode code point offsets into one customer message."""

    model_config = ConfigDict(frozen=True)
    message: int = Field(default=0, ge=0)
    start: int = Field(ge=0)
    end: int = Field(gt=0)

    @model_validator(mode="after")
    def check_order(self) -> "Span":
        if self.end <= self.start:
            raise ValueError("An evidence span must be nonempty.")
        return self


class _TriageText(BaseModel):
    model_config = ConfigDict(frozen=True)
    summary: str
    support_steps: tuple[str, ...]
    questions: tuple[str, ...]


class MixedTriage(_TriageText):
    kind: Literal["mixed"]
    evidence: tuple[Span, ...] = Field(min_length=1)


class OtherTriage(_TriageText):
    kind: Literal["support", "clarify"]


Triage = Annotated[MixedTriage | OtherTriage, Field(discriminator="kind")]


class Handoff(BaseModel):
    model_config = ConfigDict(frozen=True)
    owner: Owner


class Letter(BaseModel):
    model_config = ConfigDict(frozen=True)
    customer: str
    body: str

    @model_validator(mode="after")
    def check_content(self) -> "Letter":
        if not self.customer.strip() or not self.body.strip():
            raise ValueError("Customer and letter are required.")
        return self


class CustomerMessage(BaseModel):
    model_config = ConfigDict(frozen=True)
    body: str
    spoken_at: datetime | None = None

    @model_validator(mode="after")
    def check_content(self) -> "CustomerMessage":
        if not self.body.strip():
            raise ValueError("A customer message is required.")
        return self


class Citation(BaseModel):
    model_config = ConfigDict(frozen=True)
    quote: str
    url: str


class Reply(BaseModel):
    model_config = ConfigDict(frozen=True)
    body: str
    author: str | None = None
    sent_at: datetime | None = None
    citation: Citation | None = None
    additional_citations: tuple[Citation, ...] = ()

    @model_validator(mode="after")
    def check_body(self) -> "Reply":
        if not self.body.strip():
            raise ValueError("A reply is required.")
        return self


class DocumentationPage(BaseModel):
    """One sentence copied from an opened documentation page, with that page's address."""

    model_config = ConfigDict(frozen=True)
    url: str = Field(min_length=1)
    quote: str = Field(min_length=1)
    explanation: str | None = None
    additional_citations: tuple[Citation, ...] = ()

    @model_validator(mode="after")
    def check_content(self) -> "DocumentationPage":
        if not self.url.strip() or not self.quote.strip():
            raise ValueError("An opened page needs an address and a sentence.")
        return self


PendingReason = Literal["stopped-waiting", "documentation-unopened"]


class Pending(BaseModel):
    """Support-only waiting state. The customer entrance never receives this."""

    model_config = ConfigDict(frozen=True)
    reason: PendingReason
    waiting_seconds: int = Field(ge=0)


OperationKind = Literal["takeover", "hand-back", "confirm", "withdraw"]


class Operation(BaseModel):
    """One signed support action. The customer entrance never receives these."""

    model_config = ConfigDict(frozen=True)
    kind: OperationKind
    actor: str = Field(min_length=1)
    at: datetime
    engineer: Owner | None = None


class CustomerView(BaseModel):
    """What the customer entrance shows: the conversation, never pending work."""

    model_config = ConfigDict(frozen=True)
    id: str
    customer: str
    title: str
    messages: tuple[CustomerMessage, ...]
    replies: tuple[Reply, ...] = ()
    awaiting_reply: bool = False
    reply_wait_ms: int | None = None


class TicketContent(BaseModel):
    model_config = ConfigDict(frozen=True)
    title: str = Field(min_length=1)
    customer: str = Field(min_length=1)
    messages: tuple[CustomerMessage, ...] = Field(min_length=1)
    triage: Triage | None = None
    credential: str = ""
    replies: tuple[Reply, ...] = ()
    pending_reason: PendingReason | None = None
    awaiting_reply: bool = False
    reply_draft: str | None = None
    reply_revision: int = 0
    taken_over: bool = False
    handed_back_by: str | None = None
    operations: tuple[Operation, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def letter_body_is_one_message(cls, data: object) -> object:
        if isinstance(data, dict) and "messages" not in data and "body" in data:
            return {**data, "messages": [{"body": data["body"]}]}
        return data

    @model_validator(mode="after")
    def check_evidence_bounds(self) -> "TicketContent":
        if isinstance(self.triage, MixedTriage):
            for span in self.triage.evidence:
                if span.message >= len(self.messages):
                    raise ValueError("Evidence span does not match a customer message.")
                quote_text(self.messages[span.message].body, span)
        return self


class Ticket(TicketContent):
    id: str
    origin: Literal["sample", "live"]
    status: Literal["open"] = "open"
    handoff: Handoff | None = None
    confirmed_by: str | None = None
    withdrawn_by: str | None = None
    pending: Pending | None = None

    def customer_view_changed(self, previous: "Ticket") -> bool:
        return (
            self.messages != previous.messages
            or self.replies != previous.replies
            or self.awaiting_reply != previous.awaiting_reply
        )

    def _record(self, kind: OperationKind, actor: str, at: datetime, engineer: Owner | None = None) -> tuple[Operation, ...]:
        return (*self.operations, Operation(kind=kind, actor=actor, at=at, engineer=engineer))

    def assign_handoff(self, owner: Owner, confirmed_by: str, at: datetime) -> "Ticket":
        if not isinstance(self.triage, MixedTriage):
            raise HandoffRejected
        if self.handoff is not None:
            return self
        return self.model_copy(update={
            "handoff": Handoff(owner=owner),
            "confirmed_by": confirmed_by,
            "withdrawn_by": None,
            "operations": self._record("confirm", confirmed_by, at, owner),
        })

    def withdraw_handoff(self, withdrawn_by: str, at: datetime) -> "Ticket":
        if self.handoff is None:
            raise WithdrawalRejected
        return self.model_copy(update={
            "handoff": None,
            "withdrawn_by": withdrawn_by,
            "operations": self._record("withdraw", withdrawn_by, at),
        })

    def hand_back(self, handed_back_by: str, at: datetime) -> "Ticket":
        if not self.taken_over:
            raise HandbackRejected
        return self.model_copy(update={
            "taken_over": False,
            "handed_back_by": handed_back_by,
            "pending_reason": None,
            "reply_draft": None,
            "reply_revision": self.reply_revision + 1,
            "operations": self._record("hand-back", handed_back_by, at),
        })

    def with_customer_message(self, message: CustomerMessage, *, awaiting_reply: bool = False) -> "Ticket":
        return self.model_copy(update={
            "messages": (*self.messages, message),
            "awaiting_reply": awaiting_reply and not self.taken_over,
            "reply_draft": None,
            "reply_revision": self.reply_revision + 1,
        })

    def without_rejected_message(self, saved: "Ticket", prior_draft: str | None) -> "Ticket":
        if self.messages != saved.messages:
            return self
        update: dict[str, object] = {
            "messages": self.messages[:-1],
            "reply_revision": self.reply_revision + 1,
        }
        if self.reply_revision == saved.reply_revision:
            update["reply_draft"] = prior_draft
        return self.model_copy(update=update)

    def with_support_reply(self, reply: Reply, expected_revision: int | None) -> "Ticket":
        if expected_revision is not None and expected_revision != self.reply_revision:
            raise ReplyContextChanged
        operations = self.operations
        if not self.taken_over and reply.author and reply.sent_at is not None:
            operations = self._record("takeover", reply.author, reply.sent_at)
        return self.model_copy(update={
            "replies": (*self.replies, reply),
            "pending_reason": None,
            "taken_over": True,
            "awaiting_reply": False,
            "reply_draft": None,
            "reply_revision": self.reply_revision + 1,
            "operations": operations,
        })

    def with_analysis(
        self,
        started: "Ticket",
        triage: Triage | None,
        title: str,
        publication: Callable[[], tuple[Reply | None, PendingReason | None]] | None,
        *,
        late: bool,
    ) -> "Ticket":
        if self.messages != started.messages:
            return self
        update: dict[str, object] = {}
        if triage is not None and self.handoff is None:
            update.update(triage=triage, title=title)
        if publication is not None and not started.taken_over:
            reply, pending_reason = publication()
            if not self.taken_over and self.reply_revision == started.reply_revision:
                update["awaiting_reply"] = False
                if reply is not None:
                    update.update(replies=(*self.replies, reply), reply_revision=self.reply_revision + 1)
                    update["pending_reason"] = pending_reason
                elif pending_reason is not None or (not late and self.handoff is None):
                    update["pending_reason"] = pending_reason
            elif late and reply is not None and self.taken_over and (
                self.reply_revision == started.reply_revision + 1
            ):
                # The first support reply was the only change since analysis began.
                citations = (reply.citation, *reply.additional_citations) if reply.citation else ()
                update["reply_draft"] = "\n\n".join((reply.body, *(
                    f"{citation.quote}\n{citation.url}" for citation in citations
                )))
        return self.model_copy(update=update) if update else self


class _SampleTriage(_TriageText):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["mixed", "support", "clarify"]
    evidence: tuple[str, ...]


class _SampleRecord(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    title: str
    customer: str
    body: str
    triage: _SampleTriage


class _Draft(_SampleTriage):
    title: str = Field(min_length=1)


class _Analyzer(Protocol):
    async def draft(self, body: str) -> _Draft: ...


class _Documents(Protocol):
    async def open(self, body: str) -> DocumentationPage | None: ...


class Clarification(NamedTuple):
    body: str


@runtime_checkable
class TurnDocuments(Protocol):
    async def open_turn(self, messages: Sequence[str]) -> DocumentationPage | Clarification | None: ...

    def can_publish(self, page: DocumentationPage, now: datetime) -> bool: ...


class _Settled(NamedTuple):
    title: str
    triage: Triage | None
    page: DocumentationPage | Clarification | None
    checked_documents: bool


class _Clock(Protocol):
    def now(self) -> datetime: ...


def quote_text(body: str, span: Span) -> str:
    if span.end > len(body):
        raise ValueError("Evidence span extends beyond the original letter.")
    return body[span.start : span.end]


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


def _title_from_message(body: str) -> str:
    line = next((line.strip() for line in body.splitlines() if line.strip()), "Ticket")
    return line[:80]


def _same_credential(stored: str, offered: str) -> bool:
    if not stored or not offered:
        return False
    return secrets.compare_digest(stored.encode(), offered.encode())


_CREDENTIAL = re.compile(
    r"""(?x)
    [`"']?
    (?i:UserSig|SDKSecretKey)
    [`"']?
    [ \t]*[=:：][ \t]*
    (?:
        (?: "[^"\n]*" | '[^'\n]*' | `[^`\n]*` | \S+ ) [ \t]*\n?
        | \n[ \t]*\S+[ \t]*(?:\n|$)
    )
    """
)


def _redacted_messages(messages: Sequence[CustomerMessage]) -> list[str]:
    return [_CREDENTIAL.sub("", message.body) for message in messages]


def _transcript(messages: Sequence[CustomerMessage]) -> str:
    return "\n\n".join(_redacted_messages(messages))


def _locate(messages: Sequence[CustomerMessage], quote: str) -> Span:
    if not quote:
        raise QuoteRejected(quote, "empty-quote")
    for index, message in enumerate(messages):
        start = message.body.find(quote)
        if start >= 0:
            return Span(message=index, start=start, end=start + len(quote))
    raise QuoteRejected(quote, "not-in-letter")


def _check(messages: Sequence[CustomerMessage], draft: _Draft) -> Triage:
    seen: set[str] = set()
    spans: list[Span] = []
    for quote in draft.evidence:
        if quote in seen:
            raise QuoteRejected(quote, "duplicate-quote")
        spans.append(_locate(messages, quote))
        seen.add(quote)

    if draft.kind == "mixed":
        if not spans:
            raise QuoteRejected("", "mixed-without-evidence")
        return MixedTriage(
            kind="mixed",
            summary=draft.summary,
            support_steps=draft.support_steps,
            questions=draft.questions,
            evidence=tuple(spans),
        )
    if spans:
        raise QuoteRejected(draft.evidence[0], "evidence-on-non-mixed")
    return OtherTriage(
        kind=draft.kind,
        summary=draft.summary,
        support_steps=draft.support_steps,
        questions=draft.questions,
    )


class TicketStore(Protocol):
    def seed(self, samples: Sequence[Ticket]) -> None: ...
    def list_tickets(self) -> list[Ticket]: ...
    def get(self, ticket_id: str) -> Ticket | None: ...
    def append(self, content: TicketContent) -> Ticket: ...
    def append_message(
        self, ticket_id: str, message: CustomerMessage, *, awaiting_reply: bool = False,
    ) -> tuple[Ticket, str | None]: ...
    def drop_last_message(self, saved: Ticket, prior_draft: str | None) -> Ticket: ...
    def confirm_handoff(self, ticket_id: str, owner: Owner, confirmed_by: str, at: datetime) -> Ticket: ...
    def withdraw_handoff(self, ticket_id: str, withdrawn_by: str, at: datetime) -> Ticket: ...
    def hand_back(self, ticket_id: str, handed_back_by: str, at: datetime) -> Ticket: ...
    def delete(self, ticket_id: str) -> None: ...
    def mark_stopped_waiting(self, started: Ticket) -> Ticket: ...
    def land_analysis(
        self,
        started: Ticket,
        triage: Triage | None,
        title: str,
        publication: Callable[[], tuple[Reply | None, PendingReason | None]] | None,
        *,
        late: bool,
    ) -> Ticket: ...
    def add_reply(self, ticket_id: str, reply: Reply, expected_revision: int | None) -> Ticket: ...


class _MemoryTicketStore:
    def __init__(self) -> None:
        self._tickets: dict[str, Ticket] = {}
        self._lock = Lock()
        self.customer_updated: Callable[[str], None] | None = None

    def _write_conversation(self, previous: Ticket, updated: Ticket) -> Ticket:
        self._tickets[updated.id] = updated
        if (notify := self.customer_updated) is not None and updated.customer_view_changed(previous):
            notify(updated.id)
        return updated

    def seed(self, samples: Sequence[Ticket]) -> None:
        with self._lock:
            for sample in samples:
                self._tickets.setdefault(sample.id, sample)

    def list_tickets(self) -> list[Ticket]:
        with self._lock:
            return list(self._tickets.values())

    def get(self, ticket_id: str) -> Ticket | None:
        with self._lock:
            return self._tickets.get(ticket_id)

    def append(self, content: TicketContent) -> Ticket:
        with self._lock:
            suffix = max((int(ticket_id.removeprefix("RTC-")) for ticket_id in self._tickets), default=1042)
            ticket = Ticket(id=f"RTC-{suffix + 1}", origin="live", **content.model_dump())
            self._tickets[ticket.id] = ticket
            return ticket

    def append_message(
        self, ticket_id: str, message: CustomerMessage, *, awaiting_reply: bool = False,
    ) -> tuple[Ticket, str | None]:
        with self._lock:
            latest = self._tickets.get(ticket_id)
            if latest is None:
                raise TicketNotFound(ticket_id)
            updated = latest.with_customer_message(message, awaiting_reply=awaiting_reply)
            return self._write_conversation(latest, updated), latest.reply_draft

    def drop_last_message(self, saved: Ticket, prior_draft: str | None) -> Ticket:
        with self._lock:
            latest = self._tickets.get(saved.id)
            if latest is None:
                raise TicketNotFound(saved.id)
            updated = latest.without_rejected_message(saved, prior_draft)
            return self._write_conversation(latest, updated)

    def confirm_handoff(self, ticket_id: str, owner: Owner, confirmed_by: str, at: datetime) -> Ticket:
        with self._lock:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                raise TicketNotFound(ticket_id)
            updated = ticket.assign_handoff(owner, confirmed_by, at)
            self._tickets[ticket_id] = updated
            return updated

    def withdraw_handoff(self, ticket_id: str, withdrawn_by: str, at: datetime) -> Ticket:
        with self._lock:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                raise TicketNotFound(ticket_id)
            updated = ticket.withdraw_handoff(withdrawn_by, at)
            self._tickets[ticket_id] = updated
            return updated

    def delete(self, ticket_id: str) -> None:
        with self._lock:
            self._tickets.pop(ticket_id, None)

    def mark_stopped_waiting(self, started: Ticket) -> Ticket:
        with self._lock:
            latest = self._tickets.get(started.id)
            if latest is None:
                raise TicketNotFound(started.id)
            if latest.reply_revision == started.reply_revision:
                updated = latest.model_copy(update={"pending_reason": STOPPED_WAITING, "awaiting_reply": False})
                return self._write_conversation(latest, updated)
            return latest

    def land_analysis(
        self,
        started: Ticket,
        triage: Triage | None,
        title: str,
        publication: Callable[[], tuple[Reply | None, PendingReason | None]] | None,
        *,
        late: bool,
    ) -> Ticket:
        with self._lock:
            latest = self._tickets.get(started.id)
            if latest is None:
                raise TicketNotFound(started.id)
            updated = latest.with_analysis(started, triage, title, publication, late=late)
            return self._write_conversation(latest, updated)

    def add_reply(self, ticket_id: str, reply: Reply, expected_revision: int | None) -> Ticket:
        with self._lock:
            latest = self._tickets.get(ticket_id)
            if latest is None:
                raise TicketNotFound(ticket_id)
            updated = latest.with_support_reply(reply, expected_revision)
            return self._write_conversation(latest, updated)

    def hand_back(self, ticket_id: str, handed_back_by: str, at: datetime) -> Ticket:
        with self._lock:
            ticket = self._tickets.get(ticket_id)
            if ticket is None:
                raise TicketNotFound(ticket_id)
            updated = ticket.hand_back(handed_back_by, at)
            self._tickets[ticket_id] = updated
            return updated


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
            self._store.land_analysis, started, triage, draft.title, None, late=False,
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
        return self._present(await asyncio.to_thread(self._store.mark_stopped_waiting, started))

    def _remaining_wait(self, ticket: Ticket) -> float:
        spoken_at = ticket.messages[-1].spoken_at
        elapsed = 0 if spoken_at is None else (self._now() - spoken_at).total_seconds()
        return max(0, self._wait_limit - elapsed)

    async def _land_analysis(self, started: Ticket, settled: _Settled, *, late: bool) -> Ticket:
        def publication() -> tuple[Reply | None, PendingReason | None]:
            page = settled.page
            documents = self._documents
            if isinstance(page, DocumentationPage) and (
                not isinstance(documents, TurnDocuments) or documents.can_publish(page, self._now())
            ):
                return self._timed_reply(_quoted_reply(page)), None
            if not late and started.awaiting_reply and self._remaining_wait(started) == 0:
                return None, STOPPED_WAITING
            if isinstance(page, Clarification):
                return (self._timed_reply(Reply(body=page.body)), started.pending_reason) if not late else (None, None)
            if not late and settled.checked_documents:
                return self._timed_reply(Reply(body=_cannot_answer(started.messages))), DOCUMENTATION_UNOPENED
            return None, None

        return self._present(await asyncio.to_thread(
            self._store.land_analysis,
            started,
            settled.triage,
            settled.title,
            publication,
            late=late,
        ))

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
        ticket = await asyncio.to_thread(self._store.append, TicketContent(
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
        saved, prior_draft = await asyncio.to_thread(
            self._store.append_message, ticket_id, message,
            awaiting_reply=acknowledge and self._documents is not None,
        )
        if acknowledge:
            self._track(asyncio.create_task(self._resolve_customer(saved)))
            return self._present(saved)
        if saved.handoff is not None and (self._analyzer is None or self._documents is None):
            return self._present(saved)
        try:
            return await self._resolve(saved)
        except QuoteRejected:
            await asyncio.to_thread(self._store.drop_last_message, saved, prior_draft)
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
        return self._present(self._store.confirm_handoff(ticket_id, owner, person.name, self._now()))

    def withdraw_handoff(self, ticket_id: str, *, person: SupportPerson | None = None) -> Ticket:
        person = _signed_in(person)
        return self._present(self._store.withdraw_handoff(ticket_id, person.name, self._now()))

    def hand_back(self, ticket_id: str, *, person: SupportPerson | None = None) -> Ticket:
        person = _signed_in(person)
        return self._present(self._store.hand_back(ticket_id, person.name, self._now()))

    def reply(
        self,
        ticket_id: str,
        body: str,
        *,
        person: SupportPerson,
        expected_revision: int | None = None,
    ) -> Ticket:
        reply = self._timed_reply(Reply(body=body, author=_signed_in(person).name))
        return self._present(self._store.add_reply(ticket_id, reply, expected_revision))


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
