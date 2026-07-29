# Security Policy

## Do not commit

- `compose.local.yaml`, which contains application, PostgreSQL, Redis and Telegram API credentials.
- The host-mounted `data/sessions/` directory. Telegram session files grant account access.
- Any exported PostgreSQL backups or downloaded media.

## Deployment

Keep the web console accessible only on the trusted LAN or behind an authenticated reverse proxy. Change `APP_PASSWORD` before the first start and use a dedicated PostgreSQL user limited to the `tg_media_archiver` database.

## Scope

The project only accesses channels that the connected Telegram account can normally access. It does not implement bypasses for Telegram protected content.
