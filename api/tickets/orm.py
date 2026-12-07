"""Ticket tables. Only the Postgres adapter imports this module."""

from datetime import datetime

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Computed, DateTime, ForeignKey, Identity, Index, Integer, Text,
    UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from api.db.base import Base


class TicketRecord(Base):
    __tablename__ = "rtc_tickets"
    __table_args__ = (
        CheckConstraint(
            "pending_reason IS NULL OR pending_reason IN ('stopped-waiting', 'documentation-unopened')",
            name="pending_reason_kind",
        ),
        CheckConstraint(
            "triage_kind IS NULL OR triage_kind IN ('mixed', 'support', 'clarify')",
            name="triage_kind_value",
        ),
        CheckConstraint("(triage_kind IS NULL) = (triage_payload IS NULL)", name="triage_snapshot"),
        CheckConstraint("reply_revision >= 0", name="reply_revision_nonnegative"),
    )

    number: Mapped[int] = mapped_column(BigInteger, Identity(start=1043), primary_key=True)
    id: Mapped[str] = mapped_column(Text, Computed("'RTC-' || number::text", persisted=True), unique=True)
    sample_order: Mapped[int | None] = mapped_column(Integer, unique=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    customer: Mapped[str] = mapped_column(Text, nullable=False)
    credential: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    reply_draft: Mapped[str | None] = mapped_column(Text)
    reply_revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    taken_over: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    handed_back_by: Mapped[str | None] = mapped_column(Text)
    awaiting_reply: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    pending_reason: Mapped[str | None] = mapped_column(Text)
    triage_kind: Mapped[str | None] = mapped_column(Text)
    triage_payload: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))

    messages: Mapped[list["MessageRecord"]] = relationship(
        back_populates="ticket",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="MessageRecord.seq",
        lazy="selectin",
    )
    operations: Mapped[list["OperationRecord"]] = relationship(
        back_populates="ticket",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="OperationRecord.seq",
        lazy="selectin",
    )
    handoff: Mapped["HandoffRecord | None"] = relationship(
        back_populates="ticket",
        cascade="all, delete-orphan",
        passive_deletes=True,
        uselist=False,
        lazy="selectin",
    )


class HandoffRecord(Base):
    __tablename__ = "rtc_handoffs"

    ticket_number: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rtc_tickets.number", ondelete="CASCADE"), primary_key=True,
    )
    owner: Mapped[str | None] = mapped_column(Text)
    confirmed_by: Mapped[str | None] = mapped_column(Text)
    withdrawn_by: Mapped[str | None] = mapped_column(Text)
    ticket: Mapped[TicketRecord] = relationship(back_populates="handoff")


class MessageRecord(Base):
    __tablename__ = "rtc_ticket_messages"
    __table_args__ = (
        UniqueConstraint("ticket_number", "seq", name="ticket_message_seq"),
        CheckConstraint("seq >= 0", name="message_seq_nonnegative"),
        CheckConstraint("kind IN ('customer', 'reply')", name="message_kind"),
        CheckConstraint("message_index IS NULL OR message_index >= 0", name="message_index_nonnegative"),
        CheckConstraint("(kind = 'customer') = (message_index IS NOT NULL)", name="customer_message_index"),
        Index(
            "customer_message_index_key",
            "ticket_number",
            "message_index",
            unique=True,
            postgresql_where=text("message_index IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ticket_number: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rtc_tickets.number", ondelete="CASCADE"), nullable=False,
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    message_index: Mapped[int | None] = mapped_column(Integer)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    author: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    citations: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    ticket: Mapped[TicketRecord] = relationship(back_populates="messages")


class OperationRecord(Base):
    __tablename__ = "rtc_ticket_operations"
    __table_args__ = (
        UniqueConstraint("ticket_number", "seq", name="ticket_operation_seq"),
        CheckConstraint("seq >= 0", name="operation_seq_nonnegative"),
        CheckConstraint(
            "kind IN ('takeover', 'hand-back', 'confirm', 'withdraw')",
            name="operation_kind",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    ticket_number: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rtc_tickets.number", ondelete="CASCADE"), nullable=False,
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(Text, nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    engineer: Mapped[str | None] = mapped_column(Text)
    ticket: Mapped[TicketRecord] = relationship(back_populates="operations")
