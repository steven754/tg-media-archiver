from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field, field_validator, model_validator


class ChannelCreate(BaseModel):
    chat_ref: str = Field(min_length=2, max_length=255)
    title: str = Field(min_length=1, max_length=255)
    folder_name: str | None = Field(default=None, max_length=160)
    start_mode: str = Field(default="all", pattern="^(all|now|date)$")
    start_date: date | None = None
    enabled: bool = True
    sync_comments: bool = True

    @field_validator("chat_ref")
    @classmethod
    def clean_chat_ref(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def date_mode_requires_date(self):
        if self.start_mode == "date" and self.start_date is None:
            raise ValueError("start_date is required when start_mode is date")
        return self


class ChannelUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    folder_name: str | None = Field(default=None, min_length=1, max_length=160)
    enabled: bool | None = None
    start_mode: str | None = Field(default=None, pattern="^(all|now|date)$")
    start_date: date | None = None
    sync_comments: bool | None = None


class TelegramCodeRequest(BaseModel):
    api_id: int = Field(gt=0)
    api_hash: str = Field(min_length=16, max_length=128)
    phone: str = Field(min_length=6, max_length=32)


class TelegramCodeVerify(BaseModel):
    phone: str = Field(min_length=6, max_length=32)
    code: str = Field(min_length=3, max_length=16)
    password: str | None = Field(default=None, max_length=256)


class ChannelView(BaseModel):
    id: str
    chat_ref: str
    telegram_chat_id: int | None
    title: str
    folder_name: str
    start_mode: str
    start_date: date | None
    enabled: bool
    status: str
    last_message_id: int
    sync_comments: bool
    discussion_chat_id: int | None
    last_comment_message_id: int
    comments_initialized: bool
    last_synced_at: datetime | None
    last_error: str | None


class RunView(BaseModel):
    id: str
    channel_id: str
    channel_title: str | None = None
    trigger: str
    status: str
    processed_count: int
    downloaded_count: int
    skipped_count: int
    failed_count: int
    comment_total_count: int
    comment_processed_count: int
    comment_downloaded_count: int
    comment_skipped_count: int
    comment_failed_count: int
    error: str | None
    started_at: datetime
    finished_at: datetime | None
