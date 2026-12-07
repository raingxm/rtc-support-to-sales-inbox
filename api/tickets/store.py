from collections.abc import Callable, Sequence
from dataclasses import dataclass
from threading import Lock
from typing import Protocol

from api.tickets.domain import Ticket, TicketContent, TicketNotFound


@dataclass(frozen=True)
class TicketWrite:
    """The open PostgreSQL transaction for one ticket write."""

    session: object
    database_url: str


class TicketStore(Protocol):
    def seed(self, samples: Sequence[Ticket]) -> None: ...
    def list_tickets(self) -> list[Ticket]: ...
    def get(self, ticket_id: str) -> Ticket | None: ...
    def create(self, content: TicketContent) -> Ticket: ...
    def update(self, ticket_id: str, change: Callable[[Ticket, TicketWrite | None], Ticket]) -> Ticket: ...
    def delete(self, ticket_id: str) -> None: ...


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

    def create(self, content: TicketContent) -> Ticket:
        with self._lock:
            suffix = max((int(ticket_id.removeprefix("RTC-")) for ticket_id in self._tickets), default=1042)
            ticket = Ticket(id=f"RTC-{suffix + 1}", origin="live", **content.model_dump())
            self._tickets[ticket.id] = ticket
            return ticket

    def update(self, ticket_id: str, change: Callable[[Ticket, TicketWrite | None], Ticket]) -> Ticket:
        with self._lock:
            latest = self._tickets.get(ticket_id)
            if latest is None:
                raise TicketNotFound(ticket_id)
            updated = change(latest, None)
            if updated is latest:
                return latest
            return self._write_conversation(latest, updated)

    def delete(self, ticket_id: str) -> None:
        with self._lock:
            self._tickets.pop(ticket_id, None)
