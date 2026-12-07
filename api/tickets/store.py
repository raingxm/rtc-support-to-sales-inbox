from collections.abc import Callable, Sequence
from datetime import datetime
from threading import Lock
from typing import Protocol

from api.tickets.domain import (
    STOPPED_WAITING, CustomerMessage, Owner, PendingReason, Reply, Ticket, TicketContent, TicketNotFound, Triage,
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
