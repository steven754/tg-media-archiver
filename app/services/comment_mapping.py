from __future__ import annotations

from typing import Any


def discussion_root(discussion: Any, channel_post_id: int) -> Any | None:
    """Select the discussion-group forward created for one channel post."""
    for message in getattr(discussion, "messages", []):
        if getattr(getattr(message, "fwd_from", None), "channel_post", None) == channel_post_id:
            return message
    return next(iter(getattr(discussion, "messages", [])), None)


def reply_root_id(message: Any) -> int | None:
    """Return the top-level discussion message for direct and nested comments."""
    reply_to = getattr(message, "reply_to", None)
    if reply_to is None:
        return None
    return getattr(reply_to, "reply_to_top_id", None) or getattr(reply_to, "reply_to_msg_id", None)
