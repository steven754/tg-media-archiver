from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import ArchivedMessage, Channel, MediaFile
from app.services.archive_paths import build_destination

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ArchivePayload:
    """Normalized metadata for one Telegram user-account media message."""

    telegram_message_id: int
    sent_at: datetime
    grouped_id: str | None
    text: str | None
    media_type: str
    original_name: str | None
    extension: str
    source_type: str = "channel_post"
    source_chat_id: int = 0
    root_post_id: int | None = None
    root_post_sent_at: datetime | None = None
    root_post_text: str | None = None


Downloader = Callable[[Path], Awaitable[Path | None]]


class ArchiveWriter:
    """Persist one media item using a channel and Telegram message identity."""

    _metadata_locks: dict[Path, asyncio.Lock] = {}

    def __init__(self, settings: Settings):
        self.settings = settings

    async def archive(
        self,
        session: AsyncSession,
        channel: Channel,
        payload: ArchivePayload,
        download: Downloader,
    ) -> bool:
        message = await session.scalar(
            select(ArchivedMessage).where(
                ArchivedMessage.channel_id == channel.id,
                ArchivedMessage.source_type == payload.source_type,
                ArchivedMessage.source_chat_id == payload.source_chat_id,
                ArchivedMessage.telegram_message_id == payload.telegram_message_id,
            )
        )
        # Rows created before comment support used source_chat_id=0. Adopt them instead of
        # downloading existing channel media again after the migration.
        if message is None and payload.source_type == "channel_post" and payload.source_chat_id:
            message = await session.scalar(
                select(ArchivedMessage).where(
                    ArchivedMessage.channel_id == channel.id,
                    ArchivedMessage.source_type == "channel_post",
                    ArchivedMessage.source_chat_id == 0,
                    ArchivedMessage.telegram_message_id == payload.telegram_message_id,
                )
            )
            if message is not None:
                message.source_chat_id = payload.source_chat_id
        if message is None:
            message = ArchivedMessage(
                channel_id=channel.id,
                telegram_message_id=payload.telegram_message_id,
                source_type=payload.source_type,
                source_chat_id=payload.source_chat_id,
                root_post_id=payload.root_post_id,
                root_post_sent_at=payload.root_post_sent_at,
                grouped_id=payload.grouped_id,
                sent_at=payload.sent_at,
                text=payload.text,
            )
            session.add(message)
            await session.flush()

        media = await session.scalar(
            select(MediaFile).where(MediaFile.message_id == message.id, MediaFile.media_index == 1)
        )
        grouped_folder_id = int(payload.grouped_id) if payload.grouped_id and payload.grouped_id.isdigit() else None
        root_post_text = payload.root_post_text
        if payload.source_type == "comment" and payload.root_post_id and not root_post_text:
            root_message = await session.scalar(
                select(ArchivedMessage).where(
                    ArchivedMessage.channel_id == channel.id,
                    ArchivedMessage.source_type == "channel_post",
                    ArchivedMessage.telegram_message_id == payload.root_post_id,
                )
            )
            root_post_text = root_message.text if root_message else None
        destination = build_destination(
            channel.folder_name,
            payload.sent_at,
            payload.telegram_message_id,
            grouped_folder_id,
            payload.extension,
            text=payload.text,
            source_type=payload.source_type,
            root_post_id=payload.root_post_id,
            root_post_sent_at=payload.root_post_sent_at,
            root_post_text=root_post_text,
        )
        target = self.settings.media_root / destination.relative_path
        if media and media.status == "completed" and target.exists():
            logger.debug("media already archived channel=%s message=%s", channel.id, payload.telegram_message_id)
            return False

        if media is None:
            media = MediaFile(
                message_id=message.id,
                media_index=1,
                media_type=payload.media_type,
                original_name=payload.original_name,
                relative_path=destination.relative_path.as_posix(),
                status="pending",
            )
            session.add(media)
            await session.flush()
        else:
            media.status = "pending"
            media.error = None
            media.media_type = payload.media_type
            media.original_name = payload.original_name
            media.relative_path = destination.relative_path.as_posix()

        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(f"{target.suffix}.part")
        try:
            downloaded_path = await asyncio.wait_for(
                download(partial), timeout=self.settings.media_download_timeout_seconds
            )
            if downloaded_path is not None and downloaded_path != partial and downloaded_path.exists():
                partial = downloaded_path
            if not partial.exists():
                raise RuntimeError("Telegram did not return a downloaded file")
            os.replace(partial, target)
            media.status = "completed"
            media.file_size = target.stat().st_size
            media.downloaded_at = datetime.now(UTC)
            media.retry_count = 0
            media.next_retry_at = None
            metadata_lock = self._metadata_locks.setdefault(target.parent, asyncio.Lock())
            async with metadata_lock:
                await self._write_metadata(target.parent, channel, message, media)
            logger.info(
                "media archived channel=%s message=%s type=%s path=%s",
                channel.id,
                payload.telegram_message_id,
                payload.media_type,
                destination.relative_path,
            )
            return True
        except Exception as exc:
            media.status = "failed"
            media.error = str(exc)[:2000]
            media.retry_count += 1
            retry_delay = min(60 * (2 ** min(media.retry_count, 6)), 3600)
            media.next_retry_at = datetime.now(UTC) + timedelta(seconds=retry_delay)
            if exc.__class__.__name__ == "FloodWaitError" and getattr(exc, "seconds", None):
                media.next_retry_at = datetime.now(UTC) + timedelta(seconds=exc.seconds)
                logger.warning(
                    "telegram rate limit channel=%s message=%s wait_seconds=%s",
                    channel.id,
                    payload.telegram_message_id,
                    exc.seconds,
                )
            logger.exception("media archive failed channel=%s message=%s", channel.id, payload.telegram_message_id)
            raise

    async def _write_metadata(
        self,
        folder: Path,
        channel: Channel,
        message: ArchivedMessage,
        media: MediaFile,
    ) -> None:
        """Maintain one message/album manifest without including account credentials."""
        metadata_path = folder / "metadata.json"
        payload: dict[str, object] = {"channel": channel.title, "channel_ref": channel.chat_ref, "items": []}
        if metadata_path.exists():
            try:
                payload = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                logger.warning("metadata manifest is unreadable path=%s", metadata_path)
        item = {
            "message_id": message.telegram_message_id,
            "source_type": message.source_type,
            "source_chat_id": message.source_chat_id,
            "root_post_id": message.root_post_id,
            "grouped_id": message.grouped_id,
            "sent_at": message.sent_at.isoformat(),
            "text": message.text,
            "media_type": media.media_type,
            "file": Path(media.relative_path).name,
            "size": media.file_size,
        }
        entries = [
            entry
            for entry in payload.get("items", [])
            if (entry.get("source_chat_id"), entry.get("message_id"))
            != (item["source_chat_id"], item["message_id"])
        ]
        entries.append(item)
        entries.sort(key=lambda value: (value.get("source_chat_id", 0), value["message_id"]))
        payload["items"] = entries
        metadata_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
