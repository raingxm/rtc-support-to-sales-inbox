"""Create the public-document tables in the connection search_path.

Revision ID: 0002_public_documents
Revises: 0001_relational_tickets
Create Date: 2026-12-07
"""

from alembic import op

revision = "0002_public_documents"
down_revision = "0001_relational_tickets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE rtc_document_pages (
            url text PRIMARY KEY,
            check_started bigint NOT NULL,
            check_applied bigint NOT NULL DEFAULT 0,
            verified_at timestamptz
        )
    """)
    op.execute("""
        CREATE TABLE rtc_document_passages (
            url text NOT NULL REFERENCES rtc_document_pages(url),
            ordinal integer NOT NULL,
            section text NOT NULL,
            quote text NOT NULL,
            language text NOT NULL,
            minimum_version integer[],
            heading_terms text[] NOT NULL,
            body_terms text[] NOT NULL,
            search_vector tsvector NOT NULL,
            PRIMARY KEY (url, ordinal)
        )
    """)
    op.execute("""
        CREATE INDEX rtc_document_passages_fts
        ON rtc_document_passages USING GIN (search_vector)
    """)
    op.execute("""
        CREATE TABLE rtc_document_quotes (
            key text NOT NULL,
            url text NOT NULL REFERENCES rtc_document_pages(url),
            quote text NOT NULL,
            PRIMARY KEY (key, url)
        )
    """)
    op.execute("""
        CREATE TABLE rtc_document_revisions (
            id integer PRIMARY KEY CHECK (id = 1),
            revision bigint NOT NULL
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS rtc_document_quotes")
    op.execute("DROP TABLE IF EXISTS rtc_document_passages")
    op.execute("DROP TABLE IF EXISTS rtc_document_revisions")
    op.execute("DROP TABLE IF EXISTS rtc_document_pages")
