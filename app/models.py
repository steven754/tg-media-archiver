from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, Date, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def new_id() -> str:
    return str(uuid.uuid4())


class Channel(Base):
    __tablename__ = "channels"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    chat_ref: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, nullable=True)
    title: Mapped[str] = mapped_column(String(255))
    folder_name: Mapped[str] = mapped_column(String(160), unique=True)
    start_mode: Mapped[str] = mapped_column(String(16), default="all")
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(16), default="idle")
    last_message_id: Mapped[int] = mapped_column(BigInteger, default=0)
    sync_comments: Mapped[bool] = mapped_column(Boolean, default=True)
    discussion_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_comment_message_id: Mapped[int] = mapped_column(BigInteger, default=0)
    comments_initialized: Mapped[bool] = mapped_column(Boolean, default=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    messages: Mapped[list[ArchivedMessage]] = relationship(back_populates="channel", cascade="all, delete-orphan")
    runs: Mapped[list[SyncRun]] = relationship(back_populates="channel", cascade="all, delete-orphan")


class ArchivedMessage(Base):
    __tablename__ = "archived_messages"
    __table_args__ = (
        UniqueConstraint(
            "channel_id",
            "source_type",
            "source_chat_id",
            "telegram_message_id",
            name="uq_channel_source_message",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    channel_id: Mapped[str] = mapped_column(ForeignKey("channels.id", ondelete="CASCADE"), index=True)
    telegram_message_id: Mapped[int] = mapped_column(BigInteger)
    source_type: Mapped[str] = mapped_column(String(16), default="channel_post")
    source_chat_id: Mapped[int] = mapped_column(BigInteger, default=0)
    root_post_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    root_post_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    grouped_id: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    channel: Mapped[Channel] = relationship(back_populates="messages")
    media: Mapped[list[MediaFile]] = relationship(back_populates="message", cascade="all, delete-orphan")


class MediaFile(Base):
    __tablename__ = "media_files"
    __table_args__ = (UniqueConstraint("message_id", "media_index", name="uq_message_media_index"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    message_id: Mapped[str] = mapped_column(ForeignKey("archived_messages.id", ondelete="CASCADE"), index=True)
    media_index: Mapped[int] = mapped_column(Integer, default=1)
    media_type: Mapped[str] = mapped_column(String(16))
    original_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    relative_path: Mapped[str] = mapped_column(String(1024))
    file_size: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    downloaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    message: Mapped[ArchivedMessage] = relationship(back_populates="media")


class SyncRun(Base):
    __tablename__ = "sync_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    channel_id: Mapped[str] = mapped_column(ForeignKey("channels.id", ondelete="CASCADE"), index=True)
    trigger: Mapped[str] = mapped_column(String(16), default="scheduled")
    status: Mapped[str] = mapped_column(String(16), default="running")
    total_count: Mapped[int] = mapped_column(Integer, default=0)
    processed_count: Mapped[int] = mapped_column(Integer, default=0)
    downloaded_count: Mapped[int] = mapped_column(Integer, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    comment_total_count: Mapped[int] = mapped_column(Integer, default=0)
    comment_processed_count: Mapped[int] = mapped_column(Integer, default=0)
    comment_downloaded_count: Mapped[int] = mapped_column(Integer, default=0)
    comment_skipped_count: Mapped[int] = mapped_column(Integer, default=0)
    comment_failed_count: Mapped[int] = mapped_column(Integer, default=0)
    current_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    current_file_name: Mapped[str | None] = mapped_column(String(512), nullable=True)
    current_file_downloaded_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    current_file_total_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    channel: Mapped[Channel] = relationship(back_populates="runs")
