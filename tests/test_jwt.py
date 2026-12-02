from datetime import datetime, timedelta, timezone
import secrets

import jwt
import pytest

from app.core.config import Settings
from app.core.security import (
    InvalidAccessTokenError,
    create_access_token,
    decode_access_token,
)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url="sqlite:///:memory:",
        jwt_secret_key=secrets.token_hex(32),
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=30,
        jwt_issuer="synthetic-test-issuer",
        jwt_audience="synthetic-test-audience",
    )


def _encode_claims(settings: Settings, **overrides: object) -> str:
    issued_at = datetime.now(timezone.utc)
    claims: dict[str, object] = {
        "sub": "17",
        "exp": issued_at + timedelta(minutes=30),
        "iat": issued_at,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }
    claims.update(overrides)
    return jwt.encode(
        claims,
        settings.jwt_secret_key.get_secret_value(),
        algorithm="HS256",
    )


def test_access_token_has_required_claims_and_round_trips(
    settings: Settings,
) -> None:
    token = create_access_token(17, settings)
    claims = jwt.decode(
        token,
        settings.jwt_secret_key.get_secret_value(),
        algorithms=["HS256"],
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
    )

    assert claims["sub"] == "17"
    assert claims["exp"] - claims["iat"] == 30 * 60
    assert isinstance(claims["iat"], int)
    assert claims["iss"] == settings.jwt_issuer
    assert claims["aud"] == settings.jwt_audience
    assert decode_access_token(token, settings) == 17


@pytest.mark.parametrize("user_id", [0, -1, True])
def test_access_token_rejects_invalid_user_ids(
    settings: Settings, user_id: int
) -> None:
    with pytest.raises(ValueError):
        create_access_token(user_id, settings)


@pytest.mark.parametrize("token", ["", "not-a-token", "a.b.c", "x" * 4097])
def test_decode_rejects_malformed_or_oversized_tokens(
    settings: Settings, token: str
) -> None:
    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, settings)


def test_decode_rejects_tampered_signature(settings: Settings) -> None:
    token = create_access_token(17, settings)
    header, payload, signature = token.split(".")
    replacement = "A" if signature[0] != "A" else "B"

    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(f"{header}.{payload}.{replacement}{signature[1:]}", settings)


def test_decode_rejects_expired_token(settings: Settings) -> None:
    expired_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    token = _encode_claims(
        settings,
        exp=expired_at,
        iat=expired_at - timedelta(minutes=30),
    )

    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, settings)


@pytest.mark.parametrize(
    "claim_overrides",
    [
        {"iss": "wrong-issuer"},
        {"aud": "wrong-audience"},
        {"sub": "0"},
        {"sub": "-1"},
        {"sub": "01"},
        {"sub": "not-an-id"},
        {"sub": 17},
        {"sub": "9223372036854775808"},
    ],
)
def test_decode_rejects_wrong_identity_or_invalid_subject(
    settings: Settings, claim_overrides: dict[str, object]
) -> None:
    token = _encode_claims(settings, **claim_overrides)

    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, settings)


@pytest.mark.parametrize("required_claim", ["sub", "exp", "iat", "iss", "aud"])
def test_decode_rejects_missing_required_claims(
    settings: Settings, required_claim: str
) -> None:
    claims = {
        "sub": "17",
        "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
        "iat": datetime.now(timezone.utc),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }
    claims.pop(required_claim)
    token = jwt.encode(
        claims,
        settings.jwt_secret_key.get_secret_value(),
        algorithm="HS256",
    )

    with pytest.raises(InvalidAccessTokenError):
        decode_access_token(token, settings)


def test_decode_rejects_wrong_signature_and_algorithm(settings: Settings) -> None:
    token_with_wrong_signature = _encode_claims(
        Settings(
            _env_file=None,
            database_url="sqlite:///:memory:",
            jwt_secret_key=secrets.token_hex(32),
            jwt_algorithm="HS256",
            jwt_access_token_expire_minutes=30,
            jwt_issuer=settings.jwt_issuer,
            jwt_audience=settings.jwt_audience,
        )
    )
    token_with_wrong_algorithm = jwt.encode(
        {
            "sub": "17",
            "exp": datetime.now(timezone.utc) + timedelta(minutes=30),
            "iat": datetime.now(timezone.utc),
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
        },
        settings.jwt_secret_key.get_secret_value(),
        algorithm="HS512",
    )

    for token in (token_with_wrong_signature, token_with_wrong_algorithm):
        with pytest.raises(InvalidAccessTokenError):
            decode_access_token(token, settings)
