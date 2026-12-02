import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url


PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = PROJECT_ROOT / ".env"

_PLACEHOLDER_SECRETS = frozenset(
    {
        "changeme",
        "change-me",
        "your-secret",
        "your-secret-key",
        "replace-me",
        "replace_with_generated_secret",
    }
)
_HEX_SECRET_PATTERN = re.compile(r"[0-9a-fA-F]{64}\Z")


def resolve_database_url(database_url: str) -> URL:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite":
        return url

    database = url.database
    if not database or database == ":memory:" or database.startswith("file:"):
        return url

    path = Path(database)
    if path.drive and not path.is_absolute():
        raise ValueError("Drive-relative SQLite paths are not supported")
    if not path.is_absolute():
        absolute_path = (PROJECT_ROOT / path).resolve()
        url = url.set(database=str(absolute_path))
    return url


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    database_url: str = "sqlite:///./tasks.db"

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("DATABASE_URL must not be empty")
        return value


class Settings(DatabaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="forbid",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    jwt_secret_key: SecretStr
    jwt_algorithm: Literal["HS256"] = "HS256"
    jwt_access_token_expire_minutes: int = Field(default=30, ge=5, le=60)
    jwt_issuer: str = Field(default="task-management-api", min_length=1)
    jwt_audience: str = Field(default="task-management-api-client", min_length=1)

    @field_validator("jwt_secret_key")
    @classmethod
    def validate_jwt_secret_key(cls, value: SecretStr) -> SecretStr:
        secret = value.get_secret_value()

        if not secret:
            raise ValueError("JWT_SECRET_KEY must not be empty")
        if secret != secret.strip():
            raise ValueError("JWT_SECRET_KEY must not contain surrounding whitespace")
        if secret.casefold() in _PLACEHOLDER_SECRETS:
            raise ValueError("JWT_SECRET_KEY must not be a placeholder")
        if not _HEX_SECRET_PATTERN.fullmatch(secret):
            raise ValueError(
                "JWT_SECRET_KEY must contain exactly 64 hexadecimal characters"
            )
        if len(set(secret)) == 1:
            raise ValueError("JWT_SECRET_KEY must not repeat a single character")

        return value

    @field_validator("jwt_issuer", "jwt_audience")
    @classmethod
    def validate_nonempty_identity_setting(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("JWT issuer and audience must not be empty")
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


@lru_cache(maxsize=1)
def get_database_settings() -> DatabaseSettings:
    return DatabaseSettings()
