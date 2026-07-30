from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


def slugify_folder(value: str) -> str:
    value = value.strip().lower()
    value = re.sub(r"[^a-z0-9\u4e00-\u9fff_-]+", "-", value)
    value = re.sub(r"[-_]{2,}", "-", value).strip("-_")
    return value[:150] or "telegram-channel"


def slugify_text_folder(value: str | None, fallback: str, prefix: str = "") -> str:
    """Build a compact folder name from message text while staying filesystem-safe."""
    if not value:
        return fallback
    value = re.sub(r"\s+", "", value.strip())
    value = re.sub(
        r"[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U00002B00-\U00002BFF\U0000FE00-\U0000FE0F]+",
        "",
        value,
    )
    value = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "-", value)
    value = re.sub(r"[-_]{2,}", "-", value).strip("-_")
    value = value[:120]
    return f"{prefix}{value}" if value else fallback


@dataclass(frozen=True)
class MediaDestination:
    relative_folder: Path
    filename: str

    @property
    def relative_path(self) -> Path:
        return self.relative_folder / self.filename


def build_destination(
    channel_folder: str,
    sent_at: datetime,
    message_id: int,
    grouped_id: int | None,
    extension: str,
    text: str | None = None,
    media_index: int = 1,
    source_type: str = "channel_post",
    root_post_id: int | None = None,
    root_post_sent_at: datetime | None = None,
    root_post_text: str | None = None,
) -> MediaDestination:
    if not extension.startswith("."):
        extension = f".{extension}"
    archive_date = root_post_sent_at if source_type == "comment" and root_post_sent_at else sent_at
    folder = Path(slugify_folder(channel_folder)) / archive_date.strftime("%Y-%m-%d")
    if source_type == "comment":
        if root_post_id is None:
            raise ValueError("root_post_id is required for comment media")
        root_folder = slugify_text_folder(root_post_text, f"message_{root_post_id}")
        folder = folder / root_folder / "comments"
        item_folder = (
            f"comment_album_{grouped_id}"
            if grouped_id
            else slugify_text_folder(text, f"comment_{message_id}", prefix="comment_")
        )
    else:
        item_folder = f"album_{grouped_id}" if grouped_id else slugify_text_folder(text, f"message_{message_id}")
    filename = f"{message_id}_{media_index:02d}{extension.lower()}"
    return MediaDestination(folder / item_folder, filename)
