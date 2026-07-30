# TG Media Archiver

[简体中文](README.md) | English

TG Media Archiver is a self-hosted Telegram channel media backup service for any Docker Compose host. It uses a signed-in personal Telegram account through the MTProto API (Telethon). The account only needs normal access to the target channel; it does not need to be a channel administrator.

## Features

- MTProto-only design. No bot token or Bot API is required.
- Archive media from all history, from now on, or from a selected date.
- Select public or private channels from the signed-in account's dialog list.
- Store ordinary messages in sanitized text folders when available, falling back to `message_<message_id>`.
- Archive photos and videos from the channel's linked discussion comments and associate them with the original channel post.
- Backfill existing comments once, then use an independent discussion-group cursor to detect new comments on old posts.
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
├── telegram_api.json          # api_id/api_hash saved from the web console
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
        └── today-ai-tools-update-roundup-issue-1/
            ├── 10004_01.mp4
            ├── metadata.json
            └── comments/
                ├── comment_this-video-is-useful/
                │   ├── 21001_01.jpg
                │   └── metadata.json
                └── comment_album_8123456789/
                    ├── 21002_01.jpg
                    ├── 21003_01.mp4
                    └── metadata.json
```

Each folder contains `metadata.json` with provenance, source chat ID, message ID, root channel post ID, and archived filenames. Channel posts and discussion comments have separate source identities, so completed files are not downloaded again after a restart, incremental run, or retry.

## Discussion Comment Sync

- New channel configurations enable linked-comment synchronization by default.
- Telegram stores channel comments in the linked discussion supergroup. The service resolves the relationship between each forwarded discussion root and its original channel post, and ignores unrelated group chat.
- An initial `all` or `date` sync backfills comments for channel posts in scope. `now` records the current discussion cursor without downloading older comments.
- Later runs scan the discussion group incrementally, so a new comment on an old channel post is still archived.
- Single channel-post media uses the sanitized message text as the folder name when available; empty text falls back to `message_<message-id>`. Albums keep `album_<grouped-id>` so one Telegram album is not split across folders.
- Comment media is stored under `sanitized-root-post-text/comments/comment_<sanitized-comment-text>`; empty comment text falls back to `comment_<comment-id>`. Comment albums share `comments/comment_album_<grouped-id>`.
- Text folder names remove whitespace, newlines, emoji, avatar-like symbols, and unsupported punctuation. Chinese characters, English letters, digits, underscores, and hyphens are preserved.
- The signed-in account must be able to open the linked discussion. Deleted, inaccessible, or Telegram-protected media cannot be archived.

## Prerequisites

- Docker Engine with Docker Compose.
- A Telegram application `api_id` and `api_hash` created at [my.telegram.org/apps](https://my.telegram.org/apps).
- A personal Telegram account that is already a member of the channels to archive.

## Deployment

1. Update `compose.yaml` only for deployment options:

   - `APP_AUTH_ENABLED`, `APP_USERNAME`, and `APP_PASSWORD` when Basic Auth is needed
   - `PROXY_ENABLED`, `PROXY_SCHEME`, `PROXY_HOST`, and `PROXY_PORT` when Telegram needs a proxy
   - Ports `18080`, `15432`, and `16379` when the host already uses them

2. Start with the Docker Hub image.

   ```bash
   docker compose up -d
   ```

   To build the image from the current source and start the full stack, run:

   ```bash
   docker compose -f compose-build.yaml up -d --build
   ```

3. Open `http://<host-ip>:18080`.

   Select **Connect Telegram API**, enter `api_id`, `api_hash`, and the phone number in international format (for example, `+8613800000000`), then enter the code Telegram sends. The `api_id/api_hash` values are saved in the mounted `data/telegram_api.json` file, and the Telegram session is saved under `data/sessions`. Telegram often sends the code to an already signed-in Telegram device before using SMS. Enter the two-step verification password when applicable.

4. Create a channel. Use **Read channels** to choose a channel already visible to the account, then press **Start** to queue the first sync.

## Proxy Configuration

When the Docker host cannot directly reach Telegram, set the proxy values in `compose.yaml` or `compose-build.yaml`:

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
- **Comment progress** separately reports scanned comments, downloaded comment media, and comment failures for the current run.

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
docker compose ps
docker compose logs -f web
docker compose logs -f worker
docker compose restart worker
docker compose down
```

Deleting a channel removes its database configuration and history records. It does not delete media files from the mounted media directory.

## GitHub and Security

The repository keeps only two Compose files:

- `compose.yaml`: pull and run the Docker Hub image.
- `compose-build.yaml`: build the image from source and run the full stack.

Before pushing, verify that actual credentials, Telegram sessions, and downloaded media are not staged:

```bash
git status --short
git check-ignore -v data/telegram_api.json data/sessions/archive.session media
```

Never commit a real `api_hash`, Telegram session, database dump, proxy password, or downloaded media. If you edit Compose directly on a deployment host, restore placeholders before committing. The console has no login by default and should only be exposed on a trusted LAN. Enable `APP_AUTH_ENABLED=true` with a strong password, or protect the service with a reverse proxy, before exposing it to untrusted networks.

## Development Check

The archive-path unit tests do not require Telegram, PostgreSQL, or Redis:

```bash
python3 -m unittest discover -s tests -v
```

## License

See [LICENSE](LICENSE).
