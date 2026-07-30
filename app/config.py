from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote_plus

from arq.connections import RedisSettings
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    app_name: str = "TG Media Archiver"
    # Keep the local console frictionless by default. Enable only when the service is exposed beyond a trusted network.
    app_auth_enabled: bool = False
    app_username: str = "admin"
    app_password: str = "change-me"
    app_port: int = 8080
    log_level: str = "INFO"

    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432
    postgres_database: str = "tg_media_archiver"
    postgres_user: str = "tg_media_archiver"
    postgres_password: str = "change-me"
    postgres_ssl: str = "disable"
    postgres_pool_size: int = Field(default=5, ge=1, le=100)
    postgres_max_overflow: int = Field(default=5, ge=0, le=100)

    redis_host: str = "127.0.0.1"
    redis_port: int = 6379
    redis_password: str | None = None
    redis_database: int = 3

    telegram_api_id: int = 0
    telegram_api_hash: str = ""
    telegram_session_name: str = "archive"
    media_root: Path = Path("/media")
    data_root: Path = Path("/app/data")
    sync_interval_minutes: int = Field(default=10, ge=1, le=1440)
    max_download_concurrency: int = Field(default=2, ge=1, le=8)
    # One Telegram user session is intentionally serialized to avoid SQLite session-file contention and rate bursts.
    max_active_channels: int = Field(default=1, ge=1, le=1)
    download_delay_min_seconds: float = Field(default=0.4, ge=0, le=60)
    download_delay_max_seconds: float = Field(default=1.2, ge=0, le=60)
    media_download_timeout_seconds: int = Field(default=600, ge=30, le=7200)
    max_retries_per_run: int = Field(default=3, ge=0, le=100)
    sync_lock_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    sync_job_timeout_seconds: int = Field(default=7200, ge=300, le=86400)
    telegram_lock_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    telegram_lock_wait_seconds: int = Field(default=30, ge=0, le=300)

    proxy_enabled: bool = False
    proxy_scheme: str = "socks5"
    proxy_host: str = ""
    proxy_port: int = Field(default=0, ge=0, le=65535)
    proxy_username: str | None = None
    proxy_password: str | None = None

    @field_validator("redis_password", mode="before")
    @classmethod
    def empty_redis_password_is_none(cls, value: str | None) -> str | None:
        return None if value in (None, "") else value

    @field_validator("proxy_username", "proxy_password", mode="before")
    @classmethod
    def empty_proxy_values_are_none(cls, value: str | None) -> str | None:
        return None if value in (None, "") else value

    @field_validator("postgres_ssl")
    @classmethod
    def postgres_ssl_mode(cls, value: str) -> str:
        normalized = value.lower().strip()
        if normalized not in {"disable", "require"}:
            raise ValueError("POSTGRES_SSL must be disable or require")
        return normalized

    @model_validator(mode="after")
    def database_pool_can_support_download_workers(self):
        # A channel coordinator and every active media download retain a database connection.
        required_connections = self.max_active_channels * (self.max_download_concurrency + 1) + 1
        if self.postgres_pool_capacity < required_connections:
            raise ValueError(
                "POSTGRES_POOL_SIZE + POSTGRES_MAX_OVERFLOW must be at least "
                f"{required_connections} for the configured download concurrency"
            )
        return self

    @property
    def database_url(self) -> str:
        password = quote_plus(self.postgres_password)
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{password}@"
            f"{self.postgres_host}:{self.postgres_port}/{self.postgres_database}"
        )

    @property
    def postgres_pool_capacity(self) -> int:
        return self.postgres_pool_size + self.postgres_max_overflow

    @property
    def database_connect_args(self) -> dict[str, bool]:
        """Map the documented SSL setting to asyncpg's connection option."""
        return {"ssl": True} if self.postgres_ssl == "require" else {}

    @property
    def redis_settings(self) -> RedisSettings:
        return RedisSettings(
            host=self.redis_host,
            port=self.redis_port,
            database=self.redis_database,
            password=self.redis_password,
        )

    @property
    def session_path(self) -> Path:
        return self.data_root / "sessions" / self.telegram_session_name

    @property
    def telegram_api_config_path(self) -> Path:
        return self.data_root / "telegram_api.json"

    @property
    def telegram_lock_key(self) -> str:
        return f"tg-media-archiver:telegram-session:{self.telegram_session_name}"

    @property
    def telegram_api_configured(self) -> bool:
        api_id, api_hash = self.telegram_credentials
        return bool(api_id and api_hash)

    @property
    def telegram_credentials(self) -> tuple[int, str]:
        """Return Telegram API credentials from env or the persisted web-console config."""
        if self.telegram_api_id and self.telegram_api_hash:
            return self.telegram_api_id, self.telegram_api_hash
        try:
            payload = json.loads(self.telegram_api_config_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return 0, ""
        try:
            api_id = int(payload.get("api_id") or 0)
        except (TypeError, ValueError):
            api_id = 0
        api_hash = str(payload.get("api_hash") or "").strip()
        return api_id, api_hash

    def save_telegram_credentials(self, api_id: int, api_hash: str) -> None:
        """Persist credentials supplied from the web console for reuse by web and worker."""
        self.ensure_directories()
        payload = {"api_id": api_id, "api_hash": api_hash.strip()}
        self.telegram_api_config_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    @property
    def proxy_tuple(self):
        """Return the Telethon/python-socks proxy tuple without logging credentials."""
        if not self.proxy_enabled:
            return None
        if not self.proxy_host or not self.proxy_port:
            raise RuntimeError("Proxy is enabled but PROXY_HOST or PROXY_PORT is missing")
        from python_socks import ProxyType

        schemes = {"socks4": ProxyType.SOCKS4, "socks5": ProxyType.SOCKS5, "http": ProxyType.HTTP}
        proxy_type = schemes.get(self.proxy_scheme.lower())
        if proxy_type is None:
            raise RuntimeError("PROXY_SCHEME must be socks4, socks5 or http")
        return (proxy_type, self.proxy_host, self.proxy_port, True, self.proxy_username, self.proxy_password)

    def ensure_directories(self) -> None:
        self.media_root.mkdir(parents=True, exist_ok=True)
        self.session_path.parent.mkdir(parents=True, exist_ok=True)
        (self.data_root / "logs").mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
