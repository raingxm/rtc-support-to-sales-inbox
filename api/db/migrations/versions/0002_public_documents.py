"""Create the public-document tables in the connection search_path.

Revision ID: 0002_public_documents
Revises: 0001_relational_tickets
Create Date: 2026-12-07
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, TSVECTOR

revision = "0002_public_documents"
down_revision = "0001_relational_tickets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rtc_document_pages",
        sa.Column("url", sa.Text, primary_key=True),
        sa.Column("check_started", sa.BigInteger, nullable=False),
        sa.Column("check_applied", sa.BigInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "rtc_document_passages",
        sa.Column("url", sa.Text, sa.ForeignKey("rtc_document_pages.url"), nullable=False),
        sa.Column("ordinal", sa.Integer, nullable=False),
        sa.Column("section", sa.Text, nullable=False),
        sa.Column("quote", sa.Text, nullable=False),
        sa.Column("language", sa.Text, nullable=False),
        sa.Column("minimum_version", ARRAY(sa.Integer)),
        sa.Column("heading_terms", ARRAY(sa.Text), nullable=False),
        sa.Column("body_terms", ARRAY(sa.Text), nullable=False),
        sa.Column("search_vector", TSVECTOR, nullable=False),
        sa.PrimaryKeyConstraint("url", "ordinal"),
    )
    op.create_index(
        "rtc_document_passages_fts",
        "rtc_document_passages",
        ["search_vector"],
        postgresql_using="gin",
    )
    op.create_table(
        "rtc_document_quotes",
        sa.Column("key", sa.Text, nullable=False),
        sa.Column("url", sa.Text, sa.ForeignKey("rtc_document_pages.url"), nullable=False),
        sa.Column("quote", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("key", "url"),
    )
    op.create_table(
        "rtc_document_revisions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("revision", sa.BigInteger, nullable=False),
        sa.CheckConstraint("id = 1", name="document_revision_singleton"),
    )


def downgrade() -> None:
    op.drop_table("rtc_document_quotes")
    op.drop_table("rtc_document_revisions")
    op.drop_index("rtc_document_passages_fts", table_name="rtc_document_passages")
    op.drop_table("rtc_document_passages")
    op.drop_table("rtc_document_pages")
