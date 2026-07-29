"""Add Bot API ingestion state and message provenance.

Revision ID: 0002_add_bot_ingest
Revises: 0001_initial
Create Date: 2026-07-29
"""

from alembic import op
import sqlalchemy as sa


revision = "0002_add_bot_ingest"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "archived_messages",
        sa.Column("source", sa.String(16), nullable=False, server_default="telegram"),
    )
    op.create_table(
        "bot_state",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("update_offset", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("username", sa.String(255), nullable=True),
        sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("bot_state")
    op.drop_column("archived_messages", "source")
