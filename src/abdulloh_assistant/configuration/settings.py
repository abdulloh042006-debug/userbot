"""Environment-based application settings.

All secrets come from the environment (or a local, git-ignored .env). Validation
errors never echo input values (hide_input_in_errors=True) so secrets cannot leak.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cryptography.fernet import Fernet
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_API_HASH_RE = re.compile(r"^[0-9a-fA-F]{32}$")
MIN_BACKUP_KEY_LENGTH = 32
_REQUIRED_DB_SCHEME = "postgresql+asyncpg://"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
        hide_input_in_errors=True,
    )

    # Telegram profile and official Secretary Mode bot.
    telegram_api_id: int = Field(gt=0)
    telegram_api_hash: SecretStr
    owner_telegram_id: int = Field(gt=0)
    bot_token: SecretStr | None = None
    # No hosted AI or legacy free GET endpoint is enabled by default.
    private_ai_url: str = ""
    private_ai_model: str = ""
    private_ai_token: SecretStr | None = None
    private_ai_confirmed: bool = False

    # Infrastructure.
    database_url: SecretStr
    data_dir: Path = Path("/data")

    # Encryption material.
    session_encryption_key: SecretStr
    backup_encryption_key: SecretStr

    # Presentation / logging.
    timezone: str = "Asia/Tashkent"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # Sync tuning.
    sync_batch_size: int = Field(default=100, ge=1, le=100)
    sync_requests_per_second: float = Field(default=1.0, gt=0, le=5)
    reconnect_initial_delay_seconds: float = Field(default=1.0, gt=0)
    reconnect_max_delay_seconds: float = Field(default=300.0, gt=0)

    # Saved Messages reminders stay off; business auto-replies use the same 3-minute delay.
    reply_reminders_enabled: bool = False
    reply_reminder_delay_seconds: int = Field(default=180, ge=60, le=300)

    # Runtime state is persisted in PostgreSQL and can be changed with /auto.
    auto_reply_enabled: bool = False

    @field_validator("telegram_api_hash")
    @classmethod
    def _check_api_hash(cls, value: SecretStr) -> SecretStr:
        if not _API_HASH_RE.fullmatch(value.get_secret_value()):
            raise ValueError("TELEGRAM_API_HASH must be a 32-character hex string")
        return value

    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(_REQUIRED_DB_SCHEME):
            raise ValueError(f"DATABASE_URL must start with {_REQUIRED_DB_SCHEME}")
        return value

    @field_validator("session_encryption_key")
    @classmethod
    def _check_session_key(cls, value: SecretStr) -> SecretStr:
        try:
            Fernet(value.get_secret_value().encode())
        except ValueError:
            raise ValueError("SESSION_ENCRYPTION_KEY is not a valid Fernet key") from None
        return value

    @field_validator("backup_encryption_key")
    @classmethod
    def _check_backup_key(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < MIN_BACKUP_KEY_LENGTH:
            raise ValueError(
                f"BACKUP_ENCRYPTION_KEY must be at least {MIN_BACKUP_KEY_LENGTH} characters"
            )
        return value

    @field_validator("timezone")
    @classmethod
    def _check_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("TIMEZONE is not a valid IANA timezone") from None
        return value

    @model_validator(mode="after")
    def _check_cross_field(self) -> Settings:
        if (
            self.session_encryption_key.get_secret_value()
            == self.backup_encryption_key.get_secret_value()
        ):
            raise ValueError("session and backup encryption keys must differ")
        if self.reconnect_max_delay_seconds < self.reconnect_initial_delay_seconds:
            raise ValueError("RECONNECT_MAX_DELAY_SECONDS must be >= the initial delay")
        return self

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def session_file(self) -> Path:
        return self.data_dir / "session" / "telegram.session.enc"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
