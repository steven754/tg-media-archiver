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
    media_index: int = 1,
) -> MediaDestination:
    if not extension.startswith("."):
        extension = f".{extension}"
    folder = Path(slugify_folder(channel_folder)) / sent_at.strftime("%Y-%m-%d")
    item_folder = f"album_{grouped_id}" if grouped_id else f"message_{message_id}"
    filename = f"{message_id}_{media_index:02d}{extension.lower()}"
    return MediaDestination(folder / item_folder, filename)

