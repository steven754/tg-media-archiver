"""Remove obsolete Bot API state from the MTProto-only service.

Revision ID: 0004_remove_bot_api
Revises: 0003_add_media_source
Create Date: 2026-07-29
"""

from alembic import op
import sqlalchemy as sa


revision = "0004_remove_bot_api"
down_revision = "0003_add_media_source"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_table("bot_state")
    op.drop_index("ix_media_files_source", table_name="media_files")
    op.drop_column("media_files", "source_file_size")
    op.drop_column("media_files", "source_file_id")
    op.drop_column("media_files", "source")
    op.drop_column("archived_messages", "source")


def downgrade() -> None:
    op.add_column(
        "archived_messages",
        sa.Column("source", sa.String(16), nullable=False, server_default="telegram"),
    )
    op.add_column(
        "media_files",
        sa.Column("source", sa.String(16), nullable=False, server_default="telegram"),
    )
    op.add_column("media_files", sa.Column("source_file_id", sa.String(512), nullable=True))
    op.add_column("media_files", sa.Column("source_file_size", sa.BigInteger(), nullable=True))
    op.create_index("ix_media_files_source", "media_files", ["source"])
    op.create_table(
        "bot_state",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("update_offset", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("username", sa.String(255), nullable=True),
        sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
