from __future__ import annotations

import asyncio
import logging
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from redis.asyncio import Redis
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from telethon import utils
from telethon.errors import RPCError
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.functions.messages import GetDiscussionMessageRequest

from app.config import Settings
from app.models import ArchivedMessage, Channel, MediaFile, SyncRun
from app.services.archive_writer import ArchivePayload, ArchiveWriter
from app.services.comment_mapping import discussion_root, reply_root_id
from app.services.redis_lease import RedisLease
from app.services.telegram_client import make_client

logger = logging.getLogger(__name__)


def empty_counters() -> dict[str, int]:
    return {
        "processed": 0,
        "downloaded": 0,
        "skipped": 0,
        "failed": 0,
        "comment_total": 0,
        "comment_processed": 0,
        "comment_downloaded": 0,
        "comment_skipped": 0,
        "comment_failed": 0,
    }


class SyncEngine:
    def __init__(self, settings: Settings, session_factory: async_sessionmaker[AsyncSession], redis: Redis):
        self.settings = settings
        self.session_factory = session_factory
        self.redis = redis
        self.archive_writer = ArchiveWriter(settings)

    async def sync_channel(
        self,
        channel_id: str,
        trigger: str = "scheduled",
        retry_media_id: str | None = None,
    ) -> dict[str, int]:
        """Synchronize channel posts and their linked discussion comments."""
        channel_lease = RedisLease(
            self.redis,
            f"tg-media-archiver:channel:{channel_id}:lock",
            self.settings.sync_lock_ttl_seconds,
            f"channel:{channel_id}",
        )
        if not await channel_lease.acquire():
            logger.info("sync skipped because another worker owns channel=%s", channel_id)
            return empty_counters()

        counters = empty_counters()
        run_id: str | None = None
        client = None
        telegram_lease = RedisLease(
            self.redis,
            self.settings.telegram_lock_key,
            self.settings.telegram_lock_ttl_seconds,
            "telegram-session",
        )
        try:
            # Web and worker share one Telethon SQLite session, so all Telegram access is serialized.
            if not await telegram_lease.acquire(self.settings.telegram_lock_wait_seconds):
                logger.warning("sync deferred because Telegram session is busy channel=%s", channel_id)
                return counters

            async with self.session_factory() as session:
                channel = await session.get(Channel, channel_id)
                if not channel or (not channel.enabled and not retry_media_id):
                    logger.info("sync skipped because channel is missing or disabled channel=%s", channel_id)
                    return counters

                run = SyncRun(channel_id=channel.id, trigger=trigger, status="running")
                session.add(run)
                previous_channel_status = channel.status
                channel.status = "syncing"
                channel.last_error = None
                await session.commit()
                run_id = run.id
                logger.info("sync started channel=%s trigger=%s run=%s", channel.id, trigger, run.id)

                client = make_client(self.settings)
                await client.connect()
                if not await client.is_user_authorized():
                    raise RuntimeError("Telegram account is not connected. Complete login in the web console first.")

                if retry_media_id:
                    interruption = await self._retry_failed_media(
                        session,
                        client,
                        channel,
                        run.id,
                        counters,
                        only_media_id=retry_media_id,
                        ignore_channel_disabled=True,
                    )
                    if interruption:
                        return await self._finish_interrupted(session, channel, run, counters, interruption)
                    if channel.enabled:
                        await self._complete_run(session, channel, run, counters)
                    else:
                        channel.status = previous_channel_status
                        channel.last_synced_at = datetime.now(UTC)
                        run.status = "completed"
                        self._copy_counters_to_run(run, counters)
                        run.finished_at = datetime.now(UTC)
                        run.current_file_name = None
                        run.current_file_downloaded_bytes = 0
                        run.current_file_total_bytes = 0
                        await session.commit()
                    logger.info("manual retry completed channel=%s media=%s", channel.id, retry_media_id)
                    return counters

                interruption = await self._interruption_state(session, channel)
                if interruption:
                    return await self._finish_interrupted(session, channel, run, counters, interruption)

                entity = await client.get_entity(channel.chat_ref)
                channel.telegram_chat_id = utils.get_peer_id(entity)
                channel.title = getattr(entity, "title", None) or channel.title
                initial_main_cursor = channel.last_message_id

                discussion_entity = None
                if channel.sync_comments:
                    discussion_entity = await self._resolve_discussion_entity(client, channel, entity)

                needs_comment_initialization = bool(
                    discussion_entity is not None and not channel.comments_initialized
                )
                comment_baseline = 0
                if needs_comment_initialization:
                    comment_baseline = await self._latest_message_id(client, discussion_entity)

                total = await client.get_messages(entity, limit=0, min_id=channel.last_message_id)
                run.total_count = getattr(total, "total", 0) or 0
                await session.commit()

                if channel.last_message_id == 0 and channel.start_mode == "now":
                    latest = await client.get_messages(entity, limit=1)
                    channel.last_message_id = latest[0].id if latest else 0
                    run.total_count = 0
                    run.current_message_id = channel.last_message_id or None
                    if needs_comment_initialization:
                        channel.last_comment_message_id = comment_baseline
                        channel.comments_initialized = True
                        await session.commit()
                    interruption = await self._sync_incremental_comments(
                        session, client, channel, run, counters, discussion_entity
                    )
                    if interruption:
                        return await self._finish_interrupted(session, channel, run, counters, interruption)
                    interruption = await self._retry_failed_media(
                        session, client, channel, run.id, counters, only_media_id=retry_media_id
                    )
                    if interruption:
                        return await self._finish_interrupted(session, channel, run, counters, interruption)
                    await self._complete_run(session, channel, run, counters)
                    logger.info("sync cursors initialized channel=%s", channel.id)
                    return counters

                pending_downloads: list[tuple[Any, str]] = []

                async def flush_download_batch() -> None:
                    nonlocal pending_downloads
                    if not pending_downloads:
                        return
                    batch = pending_downloads
                    pending_downloads = []
                    results = await asyncio.gather(
                        *(
                            self._archive_message_in_own_session(
                                channel.id,
                                run.id,
                                client,
                                item,
                                media_type,
                                source_type="channel_post",
                                source_chat_id=channel.telegram_chat_id or 0,
                            )
                            for item, media_type in batch
                        ),
                        return_exceptions=True,
                    )
                    for result in results:
                        if isinstance(result, Exception):
                            counters["failed"] += 1
                        else:
                            counters["downloaded" if result else "skipped"] += 1
                    channel.last_message_id = batch[-1][0].id
                    await self._persist_progress(session, channel, run, counters, channel.last_message_id)

                async for message in client.iter_messages(entity, min_id=channel.last_message_id, reverse=True):
                    interruption = await self._interruption_state(session, channel)
                    if interruption:
                        return await self._finish_interrupted(session, channel, run, counters, interruption)
                    counters["processed"] += 1
                    if channel.start_date and message.date.date() < channel.start_date:
                        await flush_download_batch()
                        channel.last_message_id = message.id
                        counters["skipped"] += 1
                        await self._persist_progress(session, channel, run, counters, message.id)
                        continue

                    if needs_comment_initialization:
                        interruption = await self._sync_comment_thread(
                            session, client, channel, run, counters, entity, discussion_entity, message
                        )
                        if interruption:
                            return await self._finish_interrupted(session, channel, run, counters, interruption)

                    media_type = self._media_type(message)
                    if media_type is None:
                        await flush_download_batch()
                        channel.last_message_id = message.id
                        counters["skipped"] += 1
                        await self._persist_progress(session, channel, run, counters, message.id)
                        continue

                    pending_downloads.append((message, media_type))
                    if len(pending_downloads) >= self.settings.max_download_concurrency:
                        await flush_download_batch()

                interruption = await self._interruption_state(session, channel)
                if interruption:
                    return await self._finish_interrupted(session, channel, run, counters, interruption)
                await flush_download_batch()

                # Existing installations already have a post cursor. Their first upgraded run must
                # independently walk historical posts once to discover old comment threads.
                if needs_comment_initialization and initial_main_cursor > 0:
                    interruption = await self._backfill_comment_history(
                        session, client, channel, run, counters, entity, discussion_entity
                    )
                    if interruption:
                        return await self._finish_interrupted(session, channel, run, counters, interruption)

                if needs_comment_initialization:
                    channel.last_comment_message_id = comment_baseline
                    channel.comments_initialized = True
                    await session.commit()

                # The group-wide cursor catches comments added later to old channel posts.
                interruption = await self._sync_incremental_comments(
                    session, client, channel, run, counters, discussion_entity
                )
                if interruption:
                    return await self._finish_interrupted(session, channel, run, counters, interruption)

                interruption = await self._retry_failed_media(
                    session, client, channel, run.id, counters, only_media_id=retry_media_id
                )
                if interruption:
                    return await self._finish_interrupted(session, channel, run, counters, interruption)

                await self._complete_run(session, channel, run, counters)
                logger.info(
                    "sync completed channel=%s posts=%s comments=%s downloaded=%s failed=%s",
                    channel.id,
                    counters["processed"],
                    counters["comment_processed"],
                    counters["downloaded"],
                    counters["failed"] + counters["comment_failed"],
                )
                return counters
        except Exception as exc:
            logger.exception("sync failed channel=%s", channel_id)
            async with self.session_factory() as session:
                channel = await session.get(Channel, channel_id)
                if channel:
                    channel.status = "error"
                    channel.last_error = str(exc)[:2000]
                if run_id:
                    run = await session.get(SyncRun, run_id)
                    if run:
                        run.status = "failed"
                        run.error = str(exc)[:2000]
                        run.finished_at = datetime.now(UTC)
                        self._copy_counters_to_run(run, counters)
                        run.failed_count += 1
                await session.commit()
            raise
        finally:
            if client:
                try:
                    await client.disconnect()
                except Exception:
                    logger.warning("Telegram client disconnect failed channel=%s", channel_id, exc_info=True)
            await telegram_lease.release()
            await channel_lease.release()

    async def _resolve_discussion_entity(self, client: Any, channel: Channel, entity: Any) -> Any | None:
        """Resolve the linked discussion supergroup and reset its cursor when linkage changes."""
        if not getattr(entity, "broadcast", False):
            return None
        try:
            full = await client(GetFullChannelRequest(entity))
            linked_chat_id = getattr(full.full_chat, "linked_chat_id", None)
            if not linked_chat_id:
                if channel.discussion_chat_id is not None:
                    channel.discussion_chat_id = None
                    channel.last_comment_message_id = 0
                    channel.comments_initialized = False
                return None
            discussion = next((chat for chat in full.chats if getattr(chat, "id", None) == linked_chat_id), None)
            if discussion is None:
                discussion = await client.get_entity(linked_chat_id)
            canonical_id = utils.get_peer_id(discussion)
            if channel.discussion_chat_id != canonical_id:
                logger.info(
                    "discussion group linkage changed channel=%s old=%s new=%s",
                    channel.id,
                    channel.discussion_chat_id,
                    canonical_id,
                )
                channel.discussion_chat_id = canonical_id
                channel.last_comment_message_id = 0
                channel.comments_initialized = False
            return discussion
        except (RPCError, ValueError) as exc:
            logger.warning("unable to resolve discussion group channel=%s error=%s", channel.id, exc)
            return None

    @staticmethod
    async def _latest_message_id(client: Any, entity: Any) -> int:
        latest = await client.get_messages(entity, limit=1)
        return latest[0].id if latest else 0

    async def _backfill_comment_history(
        self,
        session: AsyncSession,
        client: Any,
        channel: Channel,
        run: SyncRun,
        counters: dict[str, int],
        channel_entity: Any,
        discussion_entity: Any,
    ) -> str | None:
        """Discover every historical thread once for channels configured before this feature."""
        logger.info("comment history backfill started channel=%s", channel.id)
        async for post in client.iter_messages(channel_entity):
            interruption = await self._interruption_state(session, channel)
            if interruption:
                return interruption
            if channel.start_date and post.date.date() < channel.start_date:
                break
            interruption = await self._sync_comment_thread(
                session, client, channel, run, counters, channel_entity, discussion_entity, post
            )
            if interruption:
                return interruption
        logger.info("comment history backfill completed channel=%s", channel.id)
        return None

    async def _sync_comment_thread(
        self,
        session: AsyncSession,
        client: Any,
        channel: Channel,
        run: SyncRun,
        counters: dict[str, int],
        channel_entity: Any,
        discussion_entity: Any,
        post: Any,
    ) -> str | None:
        """Backfill all replies for one channel post without advancing the group-wide cursor."""
        replies = getattr(post, "replies", None)
        if not replies or not getattr(replies, "replies", 0):
            return None
        try:
            discussion = await client(GetDiscussionMessageRequest(peer=channel_entity, msg_id=post.id))
        except (RPCError, ValueError) as exc:
            counters["comment_failed"] += 1
            logger.warning("discussion thread unavailable channel=%s post=%s error=%s", channel.id, post.id, exc)
            await self._persist_comment_progress(session, run, counters)
            return None

        root = discussion_root(discussion, post.id)
        if root is None:
            logger.warning("discussion root missing channel=%s post=%s", channel.id, post.id)
            return None

        pending: list[tuple[Any, str]] = []

        async def flush() -> None:
            nonlocal pending
            if not pending:
                return
            batch = pending
            pending = []
            results = await asyncio.gather(
                *(
                    self._archive_message_in_own_session(
                        channel.id,
                        run.id,
                        client,
                        comment,
                        media_type,
                        source_type="comment",
                        source_chat_id=channel.discussion_chat_id or utils.get_peer_id(discussion_entity),
                        root_post_id=post.id,
                        root_post_sent_at=post.date,
                        root_post_text=getattr(post, "message", None),
                    )
                    for comment, media_type in batch
                ),
                return_exceptions=True,
            )
            for result in results:
                if isinstance(result, Exception):
                    counters["failed"] += 1
                    counters["comment_failed"] += 1
                elif result:
                    counters["downloaded"] += 1
                    counters["comment_downloaded"] += 1
                else:
                    counters["skipped"] += 1
                    counters["comment_skipped"] += 1
            await self._persist_comment_progress(session, run, counters)

        async for comment in client.iter_messages(discussion_entity, reply_to=root.id, reverse=True):
            interruption = await self._interruption_state(session, channel)
            if interruption:
                await flush()
                return interruption
            counters["comment_total"] += 1
            counters["comment_processed"] += 1
            media_type = self._media_type(comment)
            if media_type is None:
                await flush()
                counters["comment_skipped"] += 1
                await self._persist_comment_progress(session, run, counters)
                continue
            pending.append((comment, media_type))
            if len(pending) >= self.settings.max_download_concurrency:
                await flush()
        await flush()
        return None

    async def _sync_incremental_comments(
        self,
        session: AsyncSession,
        client: Any,
        channel: Channel,
        run: SyncRun,
        counters: dict[str, int],
        discussion_entity: Any | None,
    ) -> str | None:
        """Scan new discussion-group messages and map each reply back to its channel post."""
        if not channel.sync_comments or discussion_entity is None or not channel.comments_initialized:
            return None

        total = await client.get_messages(
            discussion_entity,
            limit=0,
            min_id=channel.last_comment_message_id,
        )
        counters["comment_total"] += getattr(total, "total", 0) or 0
        root_cache: dict[int, tuple[int, datetime, str | None] | None] = {}
        pending: list[tuple[Any, str, int, datetime, str | None]] = []

        async def flush() -> None:
            nonlocal pending
            if not pending:
                return
            batch = pending
            pending = []
            results = await asyncio.gather(
                *(
                    self._archive_message_in_own_session(
                        channel.id,
                        run.id,
                        client,
                        comment,
                        media_type,
                        source_type="comment",
                        source_chat_id=channel.discussion_chat_id or utils.get_peer_id(discussion_entity),
                        root_post_id=root_post_id,
                        root_post_sent_at=root_post_sent_at,
                        root_post_text=root_post_text,
                    )
                    for comment, media_type, root_post_id, root_post_sent_at, root_post_text in batch
                ),
                return_exceptions=True,
            )
            for result in results:
                if isinstance(result, Exception):
                    counters["failed"] += 1
                    counters["comment_failed"] += 1
                elif result:
                    counters["downloaded"] += 1
                    counters["comment_downloaded"] += 1
                else:
                    counters["skipped"] += 1
                    counters["comment_skipped"] += 1
            channel.last_comment_message_id = batch[-1][0].id
            await self._persist_comment_progress(session, run, counters)

        async for comment in client.iter_messages(
            discussion_entity,
            min_id=channel.last_comment_message_id,
            reverse=True,
        ):
            interruption = await self._interruption_state(session, channel)
            if interruption:
                await flush()
                return interruption
            counters["comment_processed"] += 1
            root_id = reply_root_id(comment)
            if root_id is None:
                await flush()
                channel.last_comment_message_id = comment.id
                counters["comment_skipped"] += 1
                await self._persist_comment_progress(session, run, counters)
                continue

            if root_id not in root_cache:
                root_cache[root_id] = await self._resolve_root_post(
                    client, channel, discussion_entity, root_id
                )
            root_post = root_cache[root_id]
            if root_post is None or (
                channel.start_date and root_post[1].date() < channel.start_date
            ):
                await flush()
                channel.last_comment_message_id = comment.id
                counters["comment_skipped"] += 1
                await self._persist_comment_progress(session, run, counters)
                continue

            media_type = self._media_type(comment)
            if media_type is None:
                await flush()
                channel.last_comment_message_id = comment.id
                counters["comment_skipped"] += 1
                await self._persist_comment_progress(session, run, counters)
                continue

            pending.append((comment, media_type, root_post[0], root_post[1], root_post[2]))
            if len(pending) >= self.settings.max_download_concurrency:
                await flush()
        await flush()
        return None

    async def _resolve_root_post(
        self,
        client: Any,
        channel: Channel,
        discussion_entity: Any,
        root_id: int,
    ) -> tuple[int, datetime, str | None] | None:
        root = await client.get_messages(discussion_entity, ids=root_id)
        forward = getattr(root, "fwd_from", None) if root else None
        post_id = getattr(forward, "channel_post", None)
        source_peer = getattr(forward, "from_id", None)
        if not post_id or source_peer is None:
            return None
        try:
            source_chat_id = utils.get_peer_id(source_peer)
        except TypeError:
            return None
        if channel.telegram_chat_id and source_chat_id != channel.telegram_chat_id:
            return None
        return post_id, root.date, getattr(root, "message", None)

    async def _retry_failed_media(
        self,
        session: AsyncSession,
        client: Any,
        channel: Channel,
        run_id: str,
        counters: dict[str, int],
        only_media_id: str | None = None,
        ignore_channel_disabled: bool = False,
    ) -> str | None:
        conditions = [
            ArchivedMessage.channel_id == channel.id,
            MediaFile.status == "failed",
            or_(MediaFile.next_retry_at.is_(None), MediaFile.next_retry_at <= datetime.now(UTC)),
        ]
        if only_media_id:
            conditions.append(MediaFile.id == only_media_id)
        result = await session.execute(
            select(MediaFile, ArchivedMessage)
            .join(ArchivedMessage, MediaFile.message_id == ArchivedMessage.id)
            .where(*conditions)
            .limit(self.settings.max_retries_per_run)
        )
        for media, stored_message in result.all():
            if not ignore_channel_disabled:
                interruption = await self._interruption_state(session, channel)
                if interruption:
                    return interruption
            source_ref: int | str = stored_message.source_chat_id or channel.chat_ref
            source_entity = await client.get_entity(source_ref)
            remote = await client.get_messages(source_entity, ids=stored_message.telegram_message_id)
            if not remote:
                continue
            media_type = self._media_type(remote)
            if not media_type:
                continue
            try:
                downloaded = await self._archive_message(
                    session,
                    client,
                    channel,
                    remote,
                    media_type,
                    run_id,
                    source_type=stored_message.source_type,
                    source_chat_id=stored_message.source_chat_id,
                    root_post_id=stored_message.root_post_id,
                    root_post_sent_at=stored_message.root_post_sent_at,
                    root_post_text=stored_message.text if stored_message.source_type == "channel_post" else None,
                )
                counters["downloaded" if downloaded else "skipped"] += 1
                if stored_message.source_type == "comment":
                    counters["comment_downloaded" if downloaded else "comment_skipped"] += 1
            except Exception:
                counters["failed"] += 1
                if stored_message.source_type == "comment":
                    counters["comment_failed"] += 1
                logger.exception(
                    "retry failed channel=%s source=%s message=%s",
                    channel.id,
                    stored_message.source_type,
                    stored_message.telegram_message_id,
                )
            await session.commit()
        return None

    async def _interruption_state(self, session: AsyncSession, channel: Channel) -> str | None:
        await session.refresh(channel)
        if channel.status in {"stopping", "stopped"}:
            return "stopped"
        if not channel.enabled or channel.status in {"pausing", "paused"}:
            return "paused"
        return None

    async def _finish_interrupted(
        self,
        session: AsyncSession,
        channel: Channel,
        run: SyncRun,
        counters: dict[str, int],
        status: str,
    ) -> dict[str, int]:
        channel.enabled = False
        channel.status = status
        run.status = status
        self._copy_counters_to_run(run, counters)
        run.finished_at = datetime.now(UTC)
        await session.commit()
        logger.info("sync %s channel=%s run=%s", status, channel.id, run.id)
        return counters

    async def _complete_run(
        self,
        session: AsyncSession,
        channel: Channel,
        run: SyncRun,
        counters: dict[str, int],
    ) -> None:
        channel.status = "idle"
        channel.last_synced_at = datetime.now(UTC)
        run.status = "completed"
        self._copy_counters_to_run(run, counters)
        run.finished_at = datetime.now(UTC)
        run.current_file_name = None
        run.current_file_downloaded_bytes = 0
        run.current_file_total_bytes = 0
        await session.commit()

    @staticmethod
    def _copy_counters_to_run(run: SyncRun, counters: dict[str, int]) -> None:
        run.processed_count = counters["processed"]
        run.downloaded_count = counters["downloaded"]
        run.skipped_count = counters["skipped"]
        run.failed_count = counters["failed"]
        run.comment_total_count = counters["comment_total"]
        run.comment_processed_count = counters["comment_processed"]
        run.comment_downloaded_count = counters["comment_downloaded"]
        run.comment_skipped_count = counters["comment_skipped"]
        run.comment_failed_count = counters["comment_failed"]

    async def _persist_progress(
        self,
        session: AsyncSession,
        channel: Channel,
        run: SyncRun,
        counters: dict[str, int],
        current_message_id: int,
    ) -> None:
        self._copy_counters_to_run(run, counters)
        run.current_message_id = current_message_id
        run.current_file_name = None
        run.current_file_downloaded_bytes = 0
        run.current_file_total_bytes = 0
        await session.commit()

    async def _persist_comment_progress(
        self,
        session: AsyncSession,
        run: SyncRun,
        counters: dict[str, int],
    ) -> None:
        self._copy_counters_to_run(run, counters)
        run.current_file_name = None
        run.current_file_downloaded_bytes = 0
        run.current_file_total_bytes = 0
        await session.commit()

    async def _archive_message_in_own_session(
        self,
        channel_id: str,
        run_id: str,
        client: Any,
        remote: Any,
        media_type: str,
        *,
        source_type: str,
        source_chat_id: int,
        root_post_id: int | None = None,
        root_post_sent_at: datetime | None = None,
        root_post_text: str | None = None,
    ) -> bool:
        async with self.session_factory() as session:
            channel = await session.get(Channel, channel_id)
            if not channel:
                raise RuntimeError("Channel disappeared while its media was being archived")
            try:
                downloaded = await self._archive_message(
                    session,
                    client,
                    channel,
                    remote,
                    media_type,
                    run_id,
                    source_type=source_type,
                    source_chat_id=source_chat_id,
                    root_post_id=root_post_id,
                    root_post_sent_at=root_post_sent_at,
                    root_post_text=root_post_text,
                )
                await session.commit()
                return downloaded
            except Exception:
                await session.commit()
                raise

    @staticmethod
    def _media_type(message: Any) -> str | None:
        if getattr(message, "photo", None):
            return "photo"
        document = getattr(message, "document", None)
        mime_type = getattr(document, "mime_type", "") or ""
        if getattr(message, "video", None) or mime_type.startswith("video/"):
            return "video"
        return None

    async def _archive_message(
        self,
        session: AsyncSession,
        client: Any,
        channel: Channel,
        remote: Any,
        media_type: str,
        run_id: str | None = None,
        *,
        source_type: str = "channel_post",
        source_chat_id: int = 0,
        root_post_id: int | None = None,
        root_post_sent_at: datetime | None = None,
        root_post_text: str | None = None,
    ) -> bool:
        grouped_id = str(remote.grouped_id) if getattr(remote, "grouped_id", None) else None
        payload = ArchivePayload(
            telegram_message_id=remote.id,
            sent_at=remote.date,
            grouped_id=grouped_id,
            text=getattr(remote, "message", None),
            media_type=media_type,
            original_name=getattr(getattr(remote, "file", None), "name", None),
            extension=self._extension(remote, media_type),
            source_type=source_type,
            source_chat_id=source_chat_id,
            root_post_id=root_post_id,
            root_post_sent_at=root_post_sent_at,
            root_post_text=root_post_text,
        )

        file_name = payload.original_name or f"message-{payload.telegram_message_id}{payload.extension}"
        last_progress_write = 0.0

        async def download(partial: Path) -> Path | None:
            nonlocal last_progress_write
            delay = random.uniform(
                self.settings.download_delay_min_seconds,
                max(self.settings.download_delay_min_seconds, self.settings.download_delay_max_seconds),
            )
            if delay:
                await asyncio.sleep(delay)

            async def report_progress(received: int, total: int) -> None:
                nonlocal last_progress_write
                if not run_id:
                    return
                now = asyncio.get_running_loop().time()
                if received != total and now - last_progress_write < 0.75:
                    return
                last_progress_write = now
                await self._persist_transfer_progress(run_id, file_name, received, total)

            result = await client.download_media(remote, file=str(partial), progress_callback=report_progress)
            return Path(result) if result else None

        return await self.archive_writer.archive(session, channel, payload, download)

    async def _persist_transfer_progress(
        self,
        run_id: str,
        file_name: str,
        downloaded_bytes: int,
        total_bytes: int,
    ) -> None:
        async with self.session_factory() as session:
            run = await session.get(SyncRun, run_id)
            if not run or run.status != "running":
                return
            run.current_file_name = file_name
            run.current_file_downloaded_bytes = downloaded_bytes
            run.current_file_total_bytes = total_bytes
            await session.commit()

    @staticmethod
    def _extension(remote: Any, media_type: str) -> str:
        extension = getattr(getattr(remote, "file", None), "ext", None)
        if extension:
            return extension
        return ".jpg" if media_type == "photo" else ".mp4"
