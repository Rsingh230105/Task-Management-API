from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import jwt
from argon2 import Type
from argon2 import extract_parameters as extract_argon2_parameters
from argon2.exceptions import InvalidHashError
from pwdlib import PasswordHash
from pwdlib.exceptions import (
    HashGenerationError,
    HashVerificationError,
    UnknownHashError,
)
from pwdlib.hashers.argon2 import Argon2Hasher
from jwt.exceptions import InvalidTokenError

if TYPE_CHECKING:
    from app.core.config import Settings

_MAX_PASSWORD_BYTES = 1024
_MAX_STORED_HASH_CHARS = 255
_MAX_ACCESS_TOKEN_CHARS = 4096
_ARGON2_MIN_MEMORY_KIB = 19_456
_ARGON2_MAX_MEMORY_KIB = 65_536
_ARGON2_MIN_TIME_COST = 2
_ARGON2_MAX_TIME_COST = 3
_ARGON2_MAX_PARALLELISM = 4
_ARGON2_MIN_SALT_LENGTH = 16
_ARGON2_MAX_SALT_LENGTH = 64
_ARGON2_MIN_HASH_LENGTH = 16
_ARGON2_MAX_HASH_LENGTH = 64

_PASSWORD_HASH = PasswordHash(
    (
        Argon2Hasher(
            time_cost=3,
            memory_cost=65_536,
            parallelism=4,
            hash_len=32,
            salt_len=16,
            type=Type.ID,
        ),
    )
)


class InvalidAccessTokenError(Exception):
    """Raised when an access token is invalid or fails validation."""


def _stored_hash_parameters_are_safe(hashed_password: str) -> bool:
    try:
        parameters = extract_argon2_parameters(hashed_password)
    except InvalidHashError:
        return False

    return (
        parameters.type is Type.ID
        and parameters.version == 19
        and _ARGON2_MIN_MEMORY_KIB
        <= parameters.memory_cost
        <= _ARGON2_MAX_MEMORY_KIB
        and parameters.time_cost <= _ARGON2_MAX_TIME_COST
        and parameters.time_cost >= _ARGON2_MIN_TIME_COST
        and 1 <= parameters.parallelism <= _ARGON2_MAX_PARALLELISM
        and parameters.memory_cost >= 8 * parameters.parallelism
        and _ARGON2_MIN_SALT_LENGTH
        <= parameters.salt_len
        <= _ARGON2_MAX_SALT_LENGTH
        and _ARGON2_MIN_HASH_LENGTH
        <= parameters.hash_len
        <= _ARGON2_MAX_HASH_LENGTH
    )


def _fits_password_limit(password: str) -> bool:
    if len(password) > _MAX_PASSWORD_BYTES:
        return False

    try:
        return len(password.encode("utf-8")) <= _MAX_PASSWORD_BYTES
    except UnicodeEncodeError:
        return False


def hash_password(password: str) -> str:
    """Hash a non-empty, bounded password using Argon2id.

    Raises TypeError or ValueError for invalid input and RuntimeError if hashing
    fails internally.
    """
    if not isinstance(password, str):
        raise TypeError("password must be a string")
    if not password:
        raise ValueError("password must not be empty")
    if not _fits_password_limit(password):
        raise ValueError("password exceeds the supported UTF-8 size")

    try:
        return _PASSWORD_HASH.hash(password)
    except HashGenerationError:
        raise RuntimeError("Password hashing failed internally.") from None


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password without treating internal failures as mismatches.

    Unknown formats, mismatches, and oversized inputs return False. A hash that
    pwdlib recognizes but cannot verify raises a generic RuntimeError.
    """
    if not isinstance(plain_password, str):
        raise TypeError("plain_password must be a string")
    if not isinstance(hashed_password, str):
        raise TypeError("hashed_password must be a string")
    if not _fits_password_limit(plain_password):
        return False
    if len(hashed_password) > _MAX_STORED_HASH_CHARS:
        return False
    if not _stored_hash_parameters_are_safe(hashed_password):
        return False

    try:
        return _PASSWORD_HASH.verify(plain_password, hashed_password)
    except UnknownHashError:
        return False
    except HashVerificationError:
        raise RuntimeError("Password verification failed internally.") from None


def create_access_token(
    user_id: int, settings: Settings | None = None
) -> str:
    """Create an HS256 access token for a positive user ID."""
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id <= 0:
        raise ValueError("user_id must be a positive integer")

    if settings is None:
        from app.core.config import get_settings

        active_settings = get_settings()
    else:
        active_settings = settings
    if active_settings.jwt_algorithm != "HS256":
        raise RuntimeError("Only HS256 access tokens are supported.")

    issued_at = datetime.now(timezone.utc)
    expires_at = issued_at + timedelta(
        minutes=active_settings.jwt_access_token_expire_minutes
    )
    claims = {
        "sub": str(user_id),
        "exp": expires_at,
        "iat": issued_at,
        "iss": active_settings.jwt_issuer,
        "aud": active_settings.jwt_audience,
    }

    try:
        return jwt.encode(
            claims,
            active_settings.jwt_secret_key.get_secret_value(),
            algorithm="HS256",
        )
    except jwt.PyJWTError:
        raise RuntimeError("Access token creation failed internally.") from None


def decode_access_token(
    token: str, settings: Settings | None = None
) -> int:
    """Validate an access token and return its positive SQLite user ID."""
    if not isinstance(token, str) or not token or len(token) > _MAX_ACCESS_TOKEN_CHARS:
        raise InvalidAccessTokenError

    if settings is None:
        from app.core.config import get_settings

        active_settings = get_settings()
    else:
        active_settings = settings
    try:
        claims = jwt.decode(
            token,
            active_settings.jwt_secret_key.get_secret_value(),
            algorithms=["HS256"],
            issuer=active_settings.jwt_issuer,
            audience=active_settings.jwt_audience,
            options={
                "require": ["sub", "exp", "iat", "iss", "aud"],
                "verify_exp": True,
                "verify_iat": True,
                "verify_iss": True,
                "verify_aud": True,
                "verify_sub": True,
            },
        )
    except InvalidTokenError:
        raise InvalidAccessTokenError from None

    subject = claims.get("sub")
    if (
        not isinstance(subject, str)
        or not subject.isascii()
        or not subject.isdecimal()
        or len(subject) > 19
    ):
        raise InvalidAccessTokenError

    user_id = int(subject)
    if (
        user_id <= 0
        or user_id > 9_223_372_036_854_775_807
        or str(user_id) != subject
    ):
        raise InvalidAccessTokenError

    return user_id
