"""Store official TRTC Markdown alongside the existing HTML evidence.

Revision ID: 0003_trtc_markdown
Revises: 0002_public_documents
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0003_trtc_markdown"
down_revision = "0002_public_documents"
branch_labels = None
depends_on = None

_PAGES = "rtc_document_pages"
_PASSAGES = "rtc_document_passages"


def upgrade() -> None:
    for column in ("content_hash", "title", "description", "language", "doc_type"):
        op.add_column(_PAGES, sa.Column(column, sa.Text))
    op.add_column(_PAGES, sa.Column("platforms", ARRAY(sa.Text)))
    op.add_column(_PAGES, sa.Column("markdown_verified_at", sa.DateTime(timezone=True)))
    op.add_column(_PAGES, sa.Column("markdown_check_applied", sa.BigInteger, nullable=False, server_default="0"))

    for column in ("chunk_hash", "doc_type"):
        op.add_column(_PASSAGES, sa.Column(column, sa.Text))
    op.add_column(_PASSAGES, sa.Column("platforms", ARRAY(sa.Text)))
    op.add_column(_PASSAGES, sa.Column("source_format", sa.Text, nullable=False, server_default="html"))
    op.drop_constraint("rtc_document_passages_pkey", _PASSAGES, type_="primary")
    op.create_primary_key("rtc_document_passages_pkey", _PASSAGES, ["url", "source_format", "ordinal"])


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM rtc_document_passages WHERE source_format = 'markdown'"))
    op.drop_constraint("rtc_document_passages_pkey", _PASSAGES, type_="primary")
    op.create_primary_key("rtc_document_passages_pkey", _PASSAGES, ["url", "ordinal"])
    for column in ("source_format", "platforms", "doc_type", "chunk_hash"):
        op.drop_column(_PASSAGES, column)
    for column in (
        "markdown_check_applied", "markdown_verified_at", "platforms",
        "doc_type", "language", "description", "title", "content_hash",
    ):
        op.drop_column(_PAGES, column)
