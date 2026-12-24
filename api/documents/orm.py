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
    markdown_check_applied: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default=text("0"))
    markdown_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    content_hash: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(Text)
    platforms: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    doc_type: Mapped[str | None] = mapped_column(Text)


class DocumentPassageRecord(Base):
    __tablename__ = "rtc_document_passages"
    __table_args__ = (
        Index("rtc_document_passages_fts", "search_vector", postgresql_using="gin"),
    )

    url: Mapped[str] = mapped_column(Text, ForeignKey("rtc_document_pages.url"), primary_key=True)
    source_format: Mapped[str] = mapped_column(Text, primary_key=True, server_default="html")
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    section: Mapped[str] = mapped_column(Text, nullable=False)
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(Text, nullable=False)
    chunk_hash: Mapped[str | None] = mapped_column(Text)
    platforms: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    doc_type: Mapped[str | None] = mapped_column(Text)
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
