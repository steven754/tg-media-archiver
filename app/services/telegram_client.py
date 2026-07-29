from __future__ import annotations

from telethon import TelegramClient, utils

from app.config import Settings


def make_client(settings: Settings) -> TelegramClient:
    if not settings.telegram_api_id or not settings.telegram_api_hash:
        raise RuntimeError("Telegram API ID and API hash are not configured")
    settings.ensure_directories()
    return TelegramClient(
        str(settings.session_path),
        settings.telegram_api_id,
        settings.telegram_api_hash,
        proxy=settings.proxy_tuple,
    )


async def request_login_code(settings: Settings, phone: str) -> dict[str, str | int | None]:
    """Request a login code and return the verification context for a later sign-in."""
    client = make_client(settings)
    try:
        await client.connect()
        sent_code = await client.send_code_request(phone)
        return {
            "phone_code_hash": sent_code.phone_code_hash,
            "delivery_type": sent_code.type.__class__.__name__,
            "timeout": getattr(sent_code, "timeout", None),
        }
    finally:
        await client.disconnect()


async def verify_login_code(
    settings: Settings,
    phone: str,
    code: str,
    password: str | None,
    phone_code_hash: str,
) -> bool:
    """Complete sign-in with the hash returned by the matching send-code request."""
    client = make_client(settings)
    try:
        await client.connect()
        try:
            await client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash)
        except Exception as exc:
            if exc.__class__.__name__ != "SessionPasswordNeededError" or not password:
                raise
            await client.sign_in(password=password)
        return await client.is_user_authorized()
    finally:
        await client.disconnect()


async def list_available_channels(settings: Settings, limit: int = 500) -> list[dict[str, str | int]]:
    """Return the logged-in account's channel metadata without fetching any messages."""
    client = make_client(settings)
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError("Connect a Telegram account before listing its channels")
        channels: list[dict[str, str | int]] = []
        async for dialog in client.iter_dialogs(limit=limit):
            if not dialog.is_channel:
                continue
            entity = dialog.entity
            peer_id = utils.get_peer_id(entity)
            username = getattr(entity, "username", None)
            title = dialog.name or str(peer_id)
            channels.append(
                {
                    "id": peer_id,
                    "title": title,
                    "chat_ref": f"@{username}" if username else str(peer_id),
                    "kind": "频道" if getattr(entity, "broadcast", False) else "超级群",
                }
            )
        channels.sort(key=lambda item: str(item["title"]).casefold())
        return channels
    finally:
        await client.disconnect()
