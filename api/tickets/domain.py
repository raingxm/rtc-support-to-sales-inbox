import re
import secrets
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Literal, NamedTuple, Sequence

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

    def stop_waiting(self, started: "Ticket") -> "Ticket":
        if self.reply_revision != started.reply_revision:
            return self
        return self.model_copy(update={"pending_reason": STOPPED_WAITING, "awaiting_reply": False})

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


class _Draft(_SampleTriage):
    title: str = Field(min_length=1)


class Clarification(NamedTuple):
    body: str


def quote_text(body: str, span: Span) -> str:
    if span.end > len(body):
        raise ValueError("Evidence span extends beyond the original letter.")
    return body[span.start : span.end]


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
