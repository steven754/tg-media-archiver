"""Track the active media transfer for live sync progress.

Revision ID: 0005_add_sync_file_progress
Revises: 0004_remove_bot_api
Create Date: 2026-07-29
"""

from alembic import op
import sqlalchemy as sa


revision = "0005_add_sync_file_progress"
down_revision = "0004_remove_bot_api"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sync_runs", sa.Column("current_file_name", sa.String(512), nullable=True))
    op.add_column(
        "sync_runs",
        sa.Column("current_file_downloaded_bytes", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.add_column(
        "sync_runs",
        sa.Column("current_file_total_bytes", sa.BigInteger(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("sync_runs", "current_file_total_bytes")
    op.drop_column("sync_runs", "current_file_downloaded_bytes")
    op.drop_column("sync_runs", "current_file_name")
