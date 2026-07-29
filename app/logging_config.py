"""Central logging setup for both the HTTP process and the sync worker."""

from __future__ import annotations

import logging

from app.config import get_settings


def configure_logging() -> None:
    """Send structured, timestamped operational events to container stdout."""
    settings = get_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

