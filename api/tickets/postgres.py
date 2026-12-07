from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock

import psycopg
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, delete, event, nulls_last, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from api.documents.postgres_documents import publication_transaction
from api.http.customer_updates import CHANNEL
from api.tickets.domain import (
    Citation, CustomerMessage, Operation, Reply, Ticket, TicketContent, TicketNotFound, Triage,
)
from api.tickets.tables import MessageRecord, OperationRecord, OpportunityRecord, TicketRecord

_MIGRATION_LOCK = 7492060001053
_EARLIEST = datetime.min.replace(tzinfo=timezone.utc)
_engines: dict[str, Engine] = {}
_migrated: set[str] = set()
_guard = Lock()


def _prepare_connection(connection, _record) -> None:
    connection.autocommit = True
    cursor = connection.cursor()
    cursor.execute("SET TIME ZONE 'UTC'")
    cursor.close()
    connection.autocommit = False


def _engine(database_url: str) -> Engine:
    def connect():
        return psycopg.connect(database_url)

    with _guard:
        engine = _engines.get(database_url)
        if engine is None:
            engine = create_engine(
                "postgresql+psycopg://",
                creator=connect,
                pool_size=5,
                max_overflow=10,
                pool_pre_ping=True,
            )
            event.listen(engine, "connect", _prepare_connection)
            _engines[database_url] = engine
        return engine


def dispose_ticket_engines() -> None:
    with _guard:
        engines = list(_engines.values())
        _engines.clear()
        _migrated.clear()
    for engine in engines:
        engine.dispose()


def _alembic_config(database_url: str) -> Config:
    root = Path(__file__).resolve().parents[1] / "db"
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root))
    cfg.attributes["database_url"] = database_url
    return cfg


def _migrate(database_url: str) -> None:
    if database_url in _migrated:
        return
    engine = _engine(database_url)
    with _guard:
        if database_url in _migrated:
            return
        with engine.connect() as connection:
            connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": _MIGRATION_LOCK})
            connection.commit()
            try:
                command.upgrade(_alembic_config(database_url), "head")
            finally:
                connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _MIGRATION_LOCK})
                connection.commit()
        _migrated.add(database_url)


def _driver_connection(session: Session):
    sa_connection = session.connection()
    driver = getattr(sa_connection, "driver_connection", None)
    return driver if driver is not None else sa_connection.connection


def _owner(ticket: Ticket) -> str | None:
    return None if ticket.handoff is None else ticket.handoff.owner


def _triage_parts(triage: Triage | None) -> tuple[str | None, dict | None]:
    if triage is None:
        return None, None
    payload = triage.model_dump(mode="json")
    kind = payload.pop("kind")
    return str(kind), payload


def _column_values(ticket: Ticket | TicketContent) -> dict[str, object]:
    kind, payload = _triage_parts(ticket.triage)
    return {
        "title": ticket.title,
        "customer": ticket.customer,
        "credential": ticket.credential,
        "reply_draft": ticket.reply_draft,
        "reply_revision": ticket.reply_revision,
        "taken_over": ticket.taken_over,
        "handed_back_by": ticket.handed_back_by,
        "awaiting_reply": ticket.awaiting_reply,
        "pending_reason": ticket.pending_reason,
        "triage_kind": kind,
        "triage_payload": payload,
    }


def _citation_payload(reply: Reply) -> list[dict[str, str]] | None:
    citations = []
    if reply.citation is not None:
        citations.append(reply.citation.model_dump(mode="json"))
    citations.extend(item.model_dump(mode="json") for item in reply.additional_citations)
    return citations or None


def _customer_message(row: MessageRecord) -> CustomerMessage:
    return CustomerMessage(body=row.body, spoken_at=row.spoken_at)


def _reply(row: MessageRecord) -> Reply:
    stored = row.citations or ()
    citations = tuple(Citation.model_validate(item) for item in stored)
    return Reply(
        body=row.body,
        author=row.author,
        sent_at=row.sent_at,
        citation=citations[0] if citations else None,
        additional_citations=citations[1:],
    )


def _to_ticket(record: TicketRecord) -> Ticket:
    conversation = sorted(record.messages, key=lambda row: row.seq)
    customers = sorted(
        (row for row in conversation if row.kind == "customer"),
        key=lambda row: row.message_index if row.message_index is not None else 0,
    )
    opportunity = record.opportunity
    assigned = opportunity is not None and opportunity.owner is not None
    return Ticket.model_validate({
        "id": record.id,
        "origin": "sample" if record.sample_order is not None else "live",
        "title": record.title,
        "customer": record.customer,
        "credential": record.credential,
        "messages": [_customer_message(row) for row in customers],
        "replies": [_reply(row) for row in conversation if row.kind == "reply"],
        "triage": None if record.triage_kind is None else {"kind": record.triage_kind, **(record.triage_payload or {})},
        "reply_draft": record.reply_draft,
        "reply_revision": record.reply_revision,
        "taken_over": record.taken_over,
        "handed_back_by": record.handed_back_by,
        "awaiting_reply": record.awaiting_reply,
        "pending_reason": record.pending_reason,
        "operations": [
            {
                "kind": row.kind,
                "actor": row.actor,
                "at": row.at,
                "engineer": row.engineer,
            }
            for row in sorted(record.operations, key=lambda row: row.seq)
        ],
        "handoff": {"owner": opportunity.owner} if assigned and opportunity is not None else None,
        "confirmed_by": None if opportunity is None else opportunity.confirmed_by,
        "withdrawn_by": None if assigned or opportunity is None else opportunity.withdrawn_by,
    })


def _load(session: Session, ticket_id: str, *, lock: bool) -> TicketRecord | None:
    statement = select(TicketRecord).where(TicketRecord.id == ticket_id)
    if lock:
        statement = statement.with_for_update(of=TicketRecord)
    statement = statement.execution_options(populate_existing=True)
    return session.scalar(statement)


def _reread(session: Session, ticket_id: str) -> Ticket:
    session.flush()
    session.expire_all()
    record = _load(session, ticket_id, lock=False)
    assert record is not None
    return _to_ticket(record)


def _same_customer(row: MessageRecord, message: CustomerMessage, index: int) -> bool:
    return (
        row.kind == "customer"
        and row.message_index == index
        and row.body == message.body
        and row.spoken_at == message.spoken_at
        and row.author is None
        and row.sent_at is None
        and not row.citations
    )


def _same_reply(row: MessageRecord, reply: Reply) -> bool:
    return (
        row.kind == "reply"
        and row.body == reply.body
        and row.author == reply.author
        and row.sent_at == reply.sent_at
        and row.message_index is None
        and row.spoken_at is None
        and (row.citations or None) == _citation_payload(reply)
    )


def _message_record(seq: int, kind: str, index: int, value: CustomerMessage | Reply) -> MessageRecord:
    if kind == "customer":
        assert isinstance(value, CustomerMessage)
        return MessageRecord(
            seq=seq, kind="customer", body=value.body, spoken_at=value.spoken_at, message_index=index,
        )
    assert isinstance(value, Reply)
    return MessageRecord(
        seq=seq, kind="reply", body=value.body, author=value.author, sent_at=value.sent_at,
        citations=_citation_payload(value),
    )


def _sync_messages(session: Session, record: TicketRecord, ticket: Ticket) -> None:
    existing = list(record.messages)
    customers = [row for row in existing if row.kind == "customer"]
    replies = [row for row in existing if row.kind == "reply"]
    used: list[MessageRecord] = []
    fresh: list[tuple[str, int, CustomerMessage | Reply]] = []
    for index, message in enumerate(ticket.messages):
        row = customers[index] if index < len(customers) else None
        if row is not None and _same_customer(row, message, index):
            used.append(row)
        else:
            fresh.append(("customer", index, message))
    for index, reply in enumerate(ticket.replies):
        row = replies[index] if index < len(replies) else None
        if row is not None and _same_reply(row, reply):
            used.append(row)
        else:
            fresh.append(("reply", index, reply))
    next_seq = max((row.seq for row in existing), default=0) + 1
    for row in existing:
        if row not in used:
            record.messages.remove(row)
    if fresh and any(row not in used for row in existing):
        session.flush()

    def ordering(item: tuple[str, int, CustomerMessage | Reply]) -> tuple:
        kind, index, value = item
        moment = value.spoken_at if isinstance(value, CustomerMessage) else value.sent_at
        return (moment is None, moment or _EARLIEST, 0 if kind == "customer" else 1, index)

    for kind, index, value in sorted(fresh, key=ordering):
        record.messages.append(_message_record(next_seq, kind, index, value))
        next_seq += 1


def _same_operation(row: OperationRecord, operation: Operation) -> bool:
    return (
        row.kind == operation.kind
        and row.actor == operation.actor
        and row.at == operation.at
        and row.engineer == operation.engineer
    )


def _sync_operations(record: TicketRecord, ticket: Ticket) -> None:
    existing = list(record.operations)
    for index, operation in enumerate(ticket.operations):
        if index < len(existing):
            row = existing[index]
            if _same_operation(row, operation):
                continue
            row.kind = operation.kind
            row.actor = operation.actor
            row.at = operation.at
            row.engineer = operation.engineer
            continue
        record.operations.append(OperationRecord(
            seq=index + 1,
            kind=operation.kind,
            actor=operation.actor,
            at=operation.at,
            engineer=operation.engineer,
        ))
    for row in existing[len(ticket.operations):]:
        record.operations.remove(row)


def _apply_columns(record: TicketRecord, ticket: Ticket) -> None:
    for name, value in _column_values(ticket).items():
        setattr(record, name, value)


def _apply_opportunity(record: TicketRecord, previous: Ticket, ticket: Ticket) -> bool:
    if (
        _owner(previous) == _owner(ticket)
        and previous.confirmed_by == ticket.confirmed_by
        and previous.withdrawn_by == ticket.withdrawn_by
    ):
        return True
    owner = _owner(ticket)
    current = record.opportunity
    if owner is not None:
        if current is not None and current.owner is not None and (
            current.owner != owner or current.confirmed_by != ticket.confirmed_by
        ):
            return False
        if current is None:
            record.opportunity = OpportunityRecord(
                ticket_number=record.number,
                owner=owner,
                confirmed_by=ticket.confirmed_by,
                withdrawn_by=None,
            )
        else:
            current.owner = owner
            current.confirmed_by = ticket.confirmed_by
            current.withdrawn_by = None
        return True
    if current is None:
        return True
    current.owner = None
    current.withdrawn_by = ticket.withdrawn_by
    return True


class PostgresTicketStore:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url
        self._engine = _engine(database_url)
        _migrate(database_url)

    def seed(self, samples: Sequence[Ticket]) -> None:
        with Session(self._engine) as session:
            for position, sample in enumerate(samples):
                inserted = session.scalar(
                    insert(TicketRecord).values(
                        number=int(sample.id.removeprefix("RTC-")),
                        sample_order=position,
                        **_column_values(sample),
                    ).on_conflict_do_nothing(index_elements=[TicketRecord.number]).returning(TicketRecord.number)
                )
                if inserted is None:
                    continue
                record = session.get(TicketRecord, inserted)
                assert record is not None
                _sync_messages(session, record, sample)
                _sync_operations(record, sample)
            session.commit()

    def list_tickets(self) -> list[Ticket]:
        with Session(self._engine) as session:
            records = session.scalars(
                select(TicketRecord).order_by(nulls_last(TicketRecord.sample_order.asc()), TicketRecord.number.asc())
            ).all()
            return [_to_ticket(record) for record in records]

    def get(self, ticket_id: str) -> Ticket | None:
        with Session(self._engine) as session:
            record = _load(session, ticket_id, lock=False)
            return None if record is None else _to_ticket(record)

    def create(self, content: TicketContent) -> Ticket:
        with Session(self._engine) as session:
            record = TicketRecord(**_column_values(content))
            session.add(record)
            session.flush()
            ticket = Ticket(id=record.id, origin="live", **content.model_dump())
            _sync_messages(session, record, ticket)
            _sync_operations(record, ticket)
            stored = _reread(session, record.id)
            session.commit()
            return stored

    def update(self, ticket_id: str, change: Callable[[Ticket], Ticket]) -> Ticket:
        with Session(self._engine) as session:
            record = _load(session, ticket_id, lock=True)
            if record is None:
                raise TicketNotFound(ticket_id)
            latest = _to_ticket(record)
            with publication_transaction(self._database_url, _driver_connection(session)):
                updated = change(latest)
            if updated is latest:
                return latest
            stored = self._write(session, latest, updated)
            session.commit()
            return stored

    def delete(self, ticket_id: str) -> None:
        with Session(self._engine) as session:
            session.execute(delete(TicketRecord).where(TicketRecord.id == ticket_id))
            session.commit()

    def _write(self, session: Session, previous: Ticket, ticket: Ticket) -> Ticket:
        record = _load(session, ticket.id, lock=False)
        assert record is not None
        if not _apply_opportunity(record, previous, ticket):
            session.expire_all()
            reloaded = _load(session, ticket.id, lock=False)
            assert reloaded is not None
            return _to_ticket(reloaded)
        _apply_columns(record, ticket)
        _sync_messages(session, record, ticket)
        _sync_operations(record, ticket)
        session.flush()
        if ticket.customer_view_changed(previous):
            session.execute(text("SELECT pg_notify(" + CHANNEL + ", :ticket_id)"), {"ticket_id": ticket.id})
        return _reread(session, ticket.id)
