"""Store the media retrieval source for Bot API retries.

Revision ID: 0003_add_media_source
Revises: 0002_add_bot_ingest
Create Date: 2026-07-29
"""

from alembic import op
import sqlalchemy as sa


revision = "0003_add_media_source"
down_revision = "0002_add_bot_ingest"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "media_files",
        sa.Column("source", sa.String(16), nullable=False, server_default="telegram"),
    )
    op.add_column("media_files", sa.Column("source_file_id", sa.String(512), nullable=True))
    op.add_column("media_files", sa.Column("source_file_size", sa.BigInteger(), nullable=True))
    op.create_index("ix_media_files_source", "media_files", ["source"])


def downgrade() -> None:
    op.drop_index("ix_media_files_source", table_name="media_files")
    op.drop_column("media_files", "source_file_size")
    op.drop_column("media_files", "source_file_id")
    op.drop_column("media_files", "source")
