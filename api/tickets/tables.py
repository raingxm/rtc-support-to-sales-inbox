"""Ticket tables private to the Postgres adapter. Domain and HTTP do not import this module."""

from datetime import datetime

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Computed, DateTime, ForeignKey, Identity, Index, Integer, Text,
    UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

_ENGINEERS = "'Maya Chen', 'Jordan Lee'"


class Base(DeclarativeBase):
    pass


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
    title: Mapped[str] = mapped_column(Text)
    customer: Mapped[str] = mapped_column(Text)
    credential: Mapped[str] = mapped_column(Text)
    reply_draft: Mapped[str | None] = mapped_column(Text)
    reply_revision: Mapped[int] = mapped_column(Integer)
    taken_over: Mapped[bool] = mapped_column(Boolean)
    handed_back_by: Mapped[str | None] = mapped_column(Text)
    awaiting_reply: Mapped[bool] = mapped_column(Boolean)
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
    opportunity: Mapped["OpportunityRecord | None"] = relationship(
        back_populates="ticket",
        cascade="all, delete-orphan",
        passive_deletes=True,
        uselist=False,
        lazy="selectin",
    )


class OpportunityRecord(Base):
    __tablename__ = "rtc_opportunities"
    __table_args__ = (
        CheckConstraint(f"owner IS NULL OR owner IN ({_ENGINEERS})", name="opportunity_owner"),
        Index(
            "one_current_solution_engineer",
            "ticket_number",
            unique=True,
            postgresql_where=text("owner IS NOT NULL"),
        ),
    )

    ticket_number: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rtc_tickets.number", ondelete="CASCADE"), primary_key=True,
    )
    owner: Mapped[str | None] = mapped_column(Text)
    confirmed_by: Mapped[str | None] = mapped_column(Text)
    withdrawn_by: Mapped[str | None] = mapped_column(Text)
    ticket: Mapped[TicketRecord] = relationship(back_populates="opportunity")


class MessageRecord(Base):
    __tablename__ = "rtc_messages"
    __table_args__ = (
        UniqueConstraint("ticket_number", "message_index", name="customer_message_index"),
        CheckConstraint("kind IN ('customer', 'reply')", name="message_kind"),
        CheckConstraint(
            "(kind = 'customer' AND message_index IS NOT NULL AND author IS NULL"
            " AND sent_at IS NULL AND citations IS NULL)"
            " OR (kind = 'reply' AND message_index IS NULL AND spoken_at IS NULL)",
            name="message_shape",
        ),
    )

    ticket_number: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rtc_tickets.number", ondelete="CASCADE"), primary_key=True,
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)
    spoken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    message_index: Mapped[int | None] = mapped_column(Integer)
    author: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    citations: Mapped[list | None] = mapped_column(JSONB(none_as_null=True))
    ticket: Mapped[TicketRecord] = relationship(back_populates="messages")


class OperationRecord(Base):
    __tablename__ = "rtc_operations"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('takeover', 'hand-back', 'confirm', 'withdraw')",
            name="operation_kind",
        ),
        CheckConstraint(f"engineer IS NULL OR engineer IN ({_ENGINEERS})", name="operation_engineer"),
    )

    ticket_number: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("rtc_tickets.number", ondelete="CASCADE"), primary_key=True,
    )
    seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    engineer: Mapped[str | None] = mapped_column(Text)
    ticket: Mapped[TicketRecord] = relationship(back_populates="operations")
