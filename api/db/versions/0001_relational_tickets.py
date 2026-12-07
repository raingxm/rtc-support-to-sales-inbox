"""Create the four relational ticket tables.

No JSON document is copied forward, and public-document tables stay outside this migration.

Revision ID: 0001_relational_tickets
Revises:
Create Date: 2026-12-07
"""

from alembic import op

revision = "0001_relational_tickets"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # A database still holding the previous JSON ticket document starts clean.
    # Rows in that document are not copied into the new tables.
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'rtc_tickets'
                  AND column_name = 'content'
            ) THEN
                DROP TABLE IF EXISTS rtc_handoffs;
                DROP TABLE rtc_tickets CASCADE;
            END IF;
        END $$;
    """)
    from api.tickets.tables import Base

    Base.metadata.create_all(op.get_bind())


def downgrade() -> None:
    from api.tickets.tables import Base

    Base.metadata.drop_all(op.get_bind())
