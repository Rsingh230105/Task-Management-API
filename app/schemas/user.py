from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, EmailStr, SecretStr, field_validator

from app.core.email import normalize_email

MAX_EMAIL_LENGTH = 254
REGISTRATION_PASSWORD_MIN_LENGTH = 12
REGISTRATION_PASSWORD_MAX_LENGTH = 128


class UserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: SecretStr

    @field_validator("email", mode="before")
    @classmethod
    def normalize_email_input(cls, value: object) -> object:
        if not isinstance(value, str):
            return value

        return normalize_email(value)

    @field_validator("email")
    @classmethod
    def enforce_email_length(cls, value: str) -> str:
        if len(value) > MAX_EMAIL_LENGTH:
            raise ValueError("email must be 254 characters or fewer")
        return value

    @field_validator("password")
    @classmethod
    def validate_registration_password(cls, value: SecretStr) -> SecretStr:
        password = value.get_secret_value()

        if len(password) < REGISTRATION_PASSWORD_MIN_LENGTH:
            raise ValueError("password must contain at least 12 characters")
        if len(password) > REGISTRATION_PASSWORD_MAX_LENGTH:
            raise ValueError("password must contain no more than 128 characters")
        if not password.strip():
            raise ValueError("password must not be whitespace-only")

        try:
            password.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("password must be valid Unicode") from None

        return value


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    id: int
    email: str
    is_active: bool
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def normalize_timestamp_to_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
