"""Add linked discussion comment synchronization state.

Revision ID: 0006_add_comment_sync
Revises: 0005_add_sync_file_progress
Create Date: 2026-07-30
"""

from alembic import op
import sqlalchemy as sa


revision = "0006_add_comment_sync"
down_revision = "0005_add_sync_file_progress"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("channels", sa.Column("sync_comments", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column("channels", sa.Column("discussion_chat_id", sa.BigInteger(), nullable=True))
    op.add_column(
        "channels", sa.Column("last_comment_message_id", sa.BigInteger(), nullable=False, server_default="0")
    )
    op.add_column(
        "channels", sa.Column("comments_initialized", sa.Boolean(), nullable=False, server_default=sa.false())
    )

    op.add_column(
        "archived_messages",
        sa.Column("source_type", sa.String(16), nullable=False, server_default="channel_post"),
    )
    op.add_column(
        "archived_messages", sa.Column("source_chat_id", sa.BigInteger(), nullable=False, server_default="0")
    )
    op.add_column("archived_messages", sa.Column("root_post_id", sa.BigInteger(), nullable=True))
    op.add_column("archived_messages", sa.Column("root_post_sent_at", sa.DateTime(timezone=True), nullable=True))
    op.drop_constraint("uq_channel_message", "archived_messages", type_="unique")
    op.create_unique_constraint(
        "uq_channel_source_message",
        "archived_messages",
        ["channel_id", "source_type", "source_chat_id", "telegram_message_id"],
    )
    op.create_index(
        "ix_archived_messages_source_identity",
        "archived_messages",
        ["source_chat_id", "telegram_message_id"],
    )

    for name in (
        "comment_total_count",
        "comment_processed_count",
        "comment_downloaded_count",
        "comment_skipped_count",
        "comment_failed_count",
    ):
        op.add_column("sync_runs", sa.Column(name, sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    for name in (
        "comment_failed_count",
        "comment_skipped_count",
        "comment_downloaded_count",
        "comment_processed_count",
        "comment_total_count",
    ):
        op.drop_column("sync_runs", name)

    # The legacy schema cannot represent a channel post and discussion comment that share
    # the same numeric message ID, so comment rows must be removed before restoring it.
    op.execute("DELETE FROM archived_messages WHERE source_type = 'comment'")
    op.drop_index("ix_archived_messages_source_identity", table_name="archived_messages")
    op.drop_constraint("uq_channel_source_message", "archived_messages", type_="unique")
    op.create_unique_constraint(
        "uq_channel_message", "archived_messages", ["channel_id", "telegram_message_id"]
    )
    op.drop_column("archived_messages", "root_post_sent_at")
    op.drop_column("archived_messages", "root_post_id")
    op.drop_column("archived_messages", "source_chat_id")
    op.drop_column("archived_messages", "source_type")

    op.drop_column("channels", "comments_initialized")
    op.drop_column("channels", "last_comment_message_id")
    op.drop_column("channels", "discussion_chat_id")
    op.drop_column("channels", "sync_comments")
