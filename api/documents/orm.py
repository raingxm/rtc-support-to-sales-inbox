"""Public document tables. Only the Postgres adapter imports this module."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, Text, text
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from api.db.base import Base


class DocumentPageRecord(Base):
    __tablename__ = "rtc_document_pages"

    url: Mapped[str] = mapped_column(Text, primary_key=True)
    check_started: Mapped[int] = mapped_column(BigInteger, nullable=False)
    check_applied: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DocumentPassageRecord(Base):
    __tablename__ = "rtc_document_passages"
    __table_args__ = (
        Index("rtc_document_passages_fts", "search_vector", postgresql_using="gin"),
    )

    url: Mapped[str] = mapped_column(Text, ForeignKey("rtc_document_pages.url"), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    section: Mapped[str] = mapped_column(Text, nullable=False)
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(Text, nullable=False)
    minimum_version: Mapped[list[int] | None] = mapped_column(ARRAY(Integer))
    heading_terms: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    body_terms: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    search_vector: Mapped[str] = mapped_column(TSVECTOR, nullable=False)


class DocumentQuoteRecord(Base):
    __tablename__ = "rtc_document_quotes"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    url: Mapped[str] = mapped_column(Text, ForeignKey("rtc_document_pages.url"), primary_key=True)
    quote: Mapped[str] = mapped_column(Text, nullable=False)


class DocumentRevisionRecord(Base):
    __tablename__ = "rtc_document_revisions"
    __table_args__ = (
        CheckConstraint("id = 1", name="document_revision_singleton"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
