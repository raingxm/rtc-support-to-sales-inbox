"""Create the four relational ticket tables.

Revision ID: 0001_relational_tickets
Revises:
Create Date: 2026-12-07
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001_relational_tickets"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Replace a database that still stores the ticket as one JSON document.
    # Those rows are not copied into the new tables.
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
    op.create_table(
        "rtc_tickets",
        sa.Column("number", sa.BigInteger, sa.Identity(start=1043), primary_key=True),
        sa.Column(
            "id",
            sa.Text,
            sa.Computed("'RTC-' || number::text", persisted=True),
            nullable=False,
        ),
        sa.Column("sample_order", sa.Integer),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("customer", sa.Text, nullable=False),
        sa.Column("credential", sa.Text, nullable=False, server_default=sa.text("''")),
        sa.Column("reply_draft", sa.Text),
        sa.Column("reply_revision", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("taken_over", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("handed_back_by", sa.Text),
        sa.Column("awaiting_reply", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("pending_reason", sa.Text),
        sa.Column("triage_kind", sa.Text),
        sa.Column("triage_payload", JSONB(none_as_null=True)),
        sa.CheckConstraint(
            "pending_reason IS NULL OR pending_reason IN ('stopped-waiting', 'documentation-unopened')",
            name="pending_reason_kind",
        ),
        sa.CheckConstraint(
            "triage_kind IS NULL OR triage_kind IN ('mixed', 'support', 'clarify')",
            name="triage_kind_value",
        ),
        sa.CheckConstraint("(triage_kind IS NULL) = (triage_payload IS NULL)", name="triage_snapshot"),
        sa.CheckConstraint("reply_revision >= 0", name="reply_revision_nonnegative"),
        sa.UniqueConstraint("id"),
        sa.UniqueConstraint("sample_order"),
    )
    op.create_table(
        "rtc_handoffs",
        sa.Column(
            "ticket_number",
            sa.BigInteger,
            sa.ForeignKey("rtc_tickets.number", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("owner", sa.Text),
        sa.Column("confirmed_by", sa.Text),
        sa.Column("withdrawn_by", sa.Text),
    )
    op.create_table(
        "rtc_ticket_messages",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "ticket_number",
            sa.BigInteger,
            sa.ForeignKey("rtc_tickets.number", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("message_index", sa.Integer),
        sa.Column("body", sa.Text, nullable=False),
        sa.Column("author", sa.Text),
        sa.Column("occurred_at", sa.DateTime(timezone=True)),
        sa.Column("citations", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.UniqueConstraint("ticket_number", "seq", name="ticket_message_seq"),
        sa.CheckConstraint("seq >= 0", name="message_seq_nonnegative"),
        sa.CheckConstraint("kind IN ('customer', 'reply')", name="message_kind"),
        sa.CheckConstraint(
            "message_index IS NULL OR message_index >= 0",
            name="message_index_nonnegative",
        ),
        sa.CheckConstraint(
            "(kind = 'customer') = (message_index IS NOT NULL)",
            name="customer_message_index",
        ),
    )
    op.create_index(
        "customer_message_index_key",
        "rtc_ticket_messages",
        ["ticket_number", "message_index"],
        unique=True,
        postgresql_where=sa.text("message_index IS NOT NULL"),
    )
    op.create_table(
        "rtc_ticket_operations",
        sa.Column("id", sa.BigInteger, sa.Identity(always=True), primary_key=True),
        sa.Column(
            "ticket_number",
            sa.BigInteger,
            sa.ForeignKey("rtc_tickets.number", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("actor", sa.Text, nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("engineer", sa.Text),
        sa.UniqueConstraint("ticket_number", "seq", name="ticket_operation_seq"),
        sa.CheckConstraint("seq >= 0", name="operation_seq_nonnegative"),
        sa.CheckConstraint(
            "kind IN ('takeover', 'hand-back', 'confirm', 'withdraw')",
            name="operation_kind",
        ),
    )


def downgrade() -> None:
    op.drop_table("rtc_ticket_operations")
    op.drop_index("customer_message_index_key", table_name="rtc_ticket_messages")
    op.drop_table("rtc_ticket_messages")
    op.drop_table("rtc_handoffs")
    op.drop_table("rtc_tickets")
