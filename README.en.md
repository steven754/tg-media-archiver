# TG Media Archiver

[简体中文](README.md) | English

TG Media Archiver is a self-hosted Telegram channel media backup service for any Docker Compose host. It uses a signed-in personal Telegram account through the MTProto API (Telethon). The account only needs normal access to the target channel; it does not need to be a channel administrator.

## Features

- MTProto-only design. No bot token or Bot API is required.
- Archive media from all history, from now on, or from a selected date.
- Select public or private channels from the signed-in account's dialog list.
- Store grouped Telegram media in one `album_<grouped_id>` folder and ordinary messages in `message_<message_id>` folders.
- Persist channels, messages, media state, progress, retry state, and run history in PostgreSQL.
- Run manual jobs, scheduled syncs, and retries with Redis and ARQ.
- Prevent duplicated work with per-channel and Telegram-session Redis leases.
- Show message progress plus current file name, transferred bytes, total bytes, and file percentage while media is downloading.
- Start, pause, and stop an individual channel from the web console.
- Retry or cancel individual failed downloads without blocking later media.
- Support SOCKS4, SOCKS5, and HTTP proxies for Telegram traffic.

## Archive Layout

```text
./data/
├── sessions/                  # Telegram login session, never commit this directory
└── logs/

./media/
└── channel-folder/
    └── 2026-07-29/
        ├── album_7234567890/
        │   ├── 10001_01.jpg
        │   ├── 10002_01.jpg
        │   ├── 10003_01.mp4
        │   └── metadata.json
        └── message_10004/
            ├── 10004_01.mp4
            └── metadata.json
```

Each folder contains `metadata.json` with message metadata and archived filenames. The database unique key `(channel ID, message ID, media index)` makes the archive idempotent: completed files are not downloaded again after a restart or retry.

## Prerequisites

- Docker Engine with Docker Compose.
- PostgreSQL and Redis reachable from the application containers.
- A Telegram application `api_id` and `api_hash` created at [my.telegram.org/apps](https://my.telegram.org/apps).
- A personal Telegram account that is already a member of the channels to archive.

## Deployment

1. Create the database and user in PostgreSQL.

   ```sql
   CREATE USER tg_media_archiver WITH PASSWORD 'replace-this-password';
   CREATE DATABASE tg_media_archiver OWNER tg_media_archiver;
   ```

2. Create your ignored local configuration file.

   ```bash
   cp compose.local.example.yaml compose.local.yaml
   ```

3. Update `compose.local.yaml` with your real PostgreSQL, Redis, and Telegram values. Keep this file local.

   ```yaml
   TELEGRAM_API_ID: "123456"
   TELEGRAM_API_HASH: "replace-with-your-api-hash"
   ```

4. Start the stack.

   ```bash
   docker compose -f compose.yaml -f compose.local.yaml up -d --build
   ```

5. Open `http://<host-ip>:18080`.

   Select **Connect Telegram API**, enter the phone number in international format (for example, `+8613800000000`), then enter the code Telegram sends. Telegram often sends the code to an already signed-in Telegram device before using SMS. Enter the two-step verification password when applicable.

6. Create a channel. Use **Read channels** to choose a channel already visible to the account, then press **Start** to queue the first sync.

The local development-only `compose.dev.local.yaml` is intentionally ignored and is not part of the public deployment instructions.

## Proxy Configuration

When the Docker host cannot directly reach Telegram, add proxy settings to the ignored `compose.local.yaml` file:

```yaml
PROXY_ENABLED: "true"
PROXY_SCHEME: "http" # socks4, socks5, or http
PROXY_HOST: "proxy-host"
PROXY_PORT: "7890"
PROXY_USERNAME: ""
PROXY_PASSWORD: ""
```

The image includes Telethon's asynchronous proxy dependency. The web console shows whether HTTP/SOCKS proxying is enabled. On Docker Desktop, use `host.docker.internal` as `PROXY_HOST` to reach a proxy running on the Mac or Windows host. On Linux, use an address reachable from the Docker network.

## Sync Controls and Progress

- **Start** enables the channel and immediately enqueues a sync.
- **Pause** prevents later messages from being processed. An in-flight media batch stops at a safe checkpoint and retains the saved cursor.
- **Stop** ends the current run at a safe checkpoint while retaining downloaded media and the cursor. The next start resumes from that cursor.
- **File progress** shows the actual byte transfer for the active media file. Message totals are scan-oriented; file byte progress is the actual transfer progress.

If the worker restarts, unfinished runs are marked as `interrupted`. Completed media remains intact, and starting the channel again resumes from its last saved cursor.

## Retries and Rate Limits

- A file exceeding `MEDIA_DOWNLOAD_TIMEOUT_SECONDS` (default: 600 seconds) becomes a failed item and does not block later messages.
- Failed media retries with exponential backoff. Telegram Flood Wait responses use the delay requested by Telegram.
- Use **Retry now** to enqueue a failed file immediately, or **Cancel** to prevent automatic retries for that file.
- One channel is synchronized at a time because a Telegram user account shares one SQLite session file. `MAX_ACTIVE_CHANNELS` is intentionally fixed at `1`.
- `MAX_DOWNLOAD_CONCURRENCY` controls parallel downloads within that one channel. Start with the default value of `2`.

Do not increase concurrency or remove delays to evade Telegram limits.

## Access and Content Protection

- The signed-in account only needs to be a member of the target channel; it does not need admin privileges.
- Private channels must already be accessible to that account.
- The project only downloads content the account can normally access.
- Telegram's protected-content / restricted-saving setting is enforced by Telegram. This project does not bypass it. A rejected media item appears in **Failed downloads** with the Telegram error.
- The current scope is images and videos. Documents, audio, stickers, and other media types are not archived yet.

## Operations

```bash
docker compose -f compose.yaml -f compose.local.yaml ps
docker compose -f compose.yaml -f compose.local.yaml logs -f web
docker compose -f compose.yaml -f compose.local.yaml logs -f worker
docker compose -f compose.yaml -f compose.local.yaml restart worker
docker compose -f compose.yaml -f compose.local.yaml down
```

Deleting a channel removes its database configuration and history records. It does not delete media files from the mounted media directory.

## GitHub and Security

The repository only contains placeholders in `compose.yaml` and `compose.local.example.yaml`. The following local files and directories are ignored by Git:

- `compose.local.yaml`
- `compose.override.yaml`
- `compose.dev.local.yaml`
- `data/`, Telegram `.session` files, and `media/`

Before pushing, verify that actual credentials and session files are ignored:

```bash
git status --short
git check-ignore -v compose.local.yaml data/sessions/archive.session media
```

Never commit a real `api_hash`, Telegram session, database dump, proxy password, or downloaded media. The console has no login by default and should only be exposed on a trusted LAN. Enable `APP_AUTH_ENABLED=true` with a strong password, or protect the service with a reverse proxy, before exposing it to untrusted networks.

## Development Check

The archive-path unit tests do not require Telegram, PostgreSQL, or Redis:

```bash
python3 -m unittest discover -s tests -v
```

## License

See [LICENSE](LICENSE).
