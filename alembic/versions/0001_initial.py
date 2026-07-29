"""Create archive tables.

Revision ID: 0001_initial
Revises:
Create Date: 2026-07-29
"""
from alembic import op
import sqlalchemy as sa


revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "channels",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("chat_ref", sa.String(255), nullable=False, unique=True),
        sa.Column("telegram_chat_id", sa.BigInteger(), nullable=True, unique=True),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("folder_name", sa.String(160), nullable=False, unique=True),
        sa.Column("start_mode", sa.String(16), nullable=False, server_default="all"),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("status", sa.String(16), nullable=False, server_default="idle"),
        sa.Column("last_message_id", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_channels_chat_ref", "channels", ["chat_ref"])
    op.create_table(
        "archived_messages",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("channel_id", sa.String(36), sa.ForeignKey("channels.id", ondelete="CASCADE"), nullable=False),
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=False),
        sa.Column("grouped_id", sa.String(32), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("channel_id", "telegram_message_id", name="uq_channel_message"),
    )
    op.create_index("ix_archived_messages_channel_id", "archived_messages", ["channel_id"])
    op.create_index("ix_archived_messages_grouped_id", "archived_messages", ["grouped_id"])
    op.create_index("ix_archived_messages_sent_at", "archived_messages", ["sent_at"])
    op.create_table(
        "media_files",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("message_id", sa.String(36), sa.ForeignKey("archived_messages.id", ondelete="CASCADE"), nullable=False),
        sa.Column("media_index", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("media_type", sa.String(16), nullable=False),
        sa.Column("original_name", sa.String(512), nullable=True),
        sa.Column("relative_path", sa.String(1024), nullable=False),
        sa.Column("file_size", sa.BigInteger(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("downloaded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.UniqueConstraint("message_id", "media_index", name="uq_message_media_index"),
    )
    op.create_index("ix_media_files_message_id", "media_files", ["message_id"])
    op.create_table(
        "sync_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("channel_id", sa.String(36), sa.ForeignKey("channels.id", ondelete="CASCADE"), nullable=False),
        sa.Column("trigger", sa.String(16), nullable=False, server_default="scheduled"),
        sa.Column("status", sa.String(16), nullable=False, server_default="running"),
        sa.Column("total_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("processed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("downloaded_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("skipped_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("current_message_id", sa.BigInteger(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_sync_runs_channel_id", "sync_runs", ["channel_id"])


def downgrade() -> None:
    op.drop_index("ix_sync_runs_channel_id", table_name="sync_runs")
    op.drop_table("sync_runs")
    op.drop_index("ix_media_files_message_id", table_name="media_files")
    op.drop_table("media_files")
    op.drop_index("ix_archived_messages_sent_at", table_name="archived_messages")
    op.drop_index("ix_archived_messages_grouped_id", table_name="archived_messages")
    op.drop_index("ix_archived_messages_channel_id", table_name="archived_messages")
    op.drop_table("archived_messages")
    op.drop_index("ix_channels_chat_ref", table_name="channels")
    op.drop_table("channels")
