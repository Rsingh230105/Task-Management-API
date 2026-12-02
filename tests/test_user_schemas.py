from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.models.user import User
from app.schemas.user import UserCreate, UserResponse

_VALID_EMAIL = "learner@example.com"
_VALID_PASSWORD = "Synthetic valid passphrase 123!"


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "email": _VALID_EMAIL,
        "password": _VALID_PASSWORD,
    }
    payload.update(overrides)
    return payload


def _email_with_domain_label_length(last_label_length: int) -> str:
    domain = ".".join(("b" * 63, "c" * 63, "d" * last_label_length, "com"))
    return f"{'x' * 64}@{domain}"


def test_accepts_valid_registration() -> None:
    request = UserCreate.model_validate(_payload())

    assert request.email == _VALID_EMAIL
    assert request.password.get_secret_value() == _VALID_PASSWORD


def test_email_is_trimmed_and_casefolded() -> None:
    request = UserCreate.model_validate(_payload(email="  Learner@Example.COM  "))

    assert request.email == "learner@example.com"


def test_accepts_internationalized_email() -> None:
    address = "learner@b\u00fccher.com"
    request = UserCreate.model_validate(_payload(email=address))

    assert request.email == address


@pytest.mark.parametrize("email", ["not-an-email", "a@", "@example.com"])
def test_rejects_invalid_email(email: str) -> None:
    with pytest.raises(ValidationError):
        UserCreate.model_validate(_payload(email=email))


def test_rejects_blank_email() -> None:
    with pytest.raises(ValidationError):
        UserCreate.model_validate(_payload(email="  \t "))


def test_email_length_matches_database_limit_after_normalization() -> None:
    maximum_email = _email_with_domain_label_length(57)
    too_long_email = _email_with_domain_label_length(58)
    assert len(maximum_email) == 254
    assert len(too_long_email) == 255

    assert (
        UserCreate.model_validate(_payload(email=maximum_email)).email
        == maximum_email
    )
    with pytest.raises(ValidationError):
        UserCreate.model_validate(_payload(email=too_long_email))


@pytest.mark.parametrize(
    "payload",
    [
        {"password": _VALID_PASSWORD},
        {"email": _VALID_EMAIL},
    ],
)
def test_requires_email_and_password(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        UserCreate.model_validate(payload)


def test_accepts_password_length_boundaries() -> None:
    minimum = "x" * 12
    maximum = "x" * 128

    assert (
        UserCreate.model_validate(_payload(password=minimum))
        .password.get_secret_value()
        == minimum
    )
    assert (
        UserCreate.model_validate(_payload(password=maximum))
        .password.get_secret_value()
        == maximum
    )


@pytest.mark.parametrize("password", ["x" * 11, "x" * 129])
def test_rejects_password_outside_length_bounds(password: str) -> None:
    with pytest.raises(ValidationError):
        UserCreate.model_validate(_payload(password=password))


def test_accepts_unicode_password_within_hashing_byte_limit() -> None:
    password = "\U0001f510" * 12
    request = UserCreate.model_validate(_payload(password=password))

    assert len(password) == 12
    assert len(password.encode("utf-8")) == 48
    assert request.password.get_secret_value() == password


def test_rejects_invalid_unicode_password() -> None:
    password = "Synthetic passphrase" + "\ud800"

    with pytest.raises(ValidationError):
        UserCreate.model_validate(_payload(password=password))


def test_preserves_leading_and_trailing_password_spaces() -> None:
    password = "  Synthetic passphrase  "
    request = UserCreate.model_validate(_payload(password=password))

    assert request.password.get_secret_value() == password


def test_rejects_whitespace_only_password() -> None:
    with pytest.raises(ValidationError):
        UserCreate.model_validate(_payload(password=" " * 12))


@pytest.mark.parametrize("password", [None, 123, ["synthetic"]])
def test_rejects_invalid_password_types(password: object) -> None:
    with pytest.raises(ValidationError):
        UserCreate.model_validate(_payload(password=password))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", 7),
        ("hashed_password", "synthetic-not-a-real-hash"),
        ("is_active", False),
        ("created_at", "synthetic timestamp"),
        ("updated_at", "synthetic timestamp"),
        ("user_id", 7),
        ("role", "admin"),
        ("is_admin", True),
    ],
)
def test_rejects_client_supplied_internal_fields(field: str, value: object) -> None:
    payload = _payload()
    payload[field] = value

    with pytest.raises(ValidationError):
        UserCreate.model_validate(payload)


def test_response_serializes_only_public_user_fields() -> None:
    user = User(
        id=7,
        email="Learner@Example.COM",
        hashed_password="synthetic-not-a-real-hash",
        is_active=True,
        created_at=datetime(2026, 1, 2, 3, 4, 5),
        updated_at=datetime(2026, 1, 2, 8, 34, 5),
    )
    response = UserResponse.model_validate(user)
    serialized = response.model_dump_json()

    assert set(response.model_dump()) == {
        "id",
        "email",
        "is_active",
        "created_at",
        "updated_at",
    }
    assert "hashed_password" not in serialized
    assert "synthetic-not-a-real-hash" not in serialized
    assert response.created_at == datetime(
        2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc
    )


def test_response_converts_aware_non_utc_timestamp_without_relabeling() -> None:
    aware_timestamp = datetime(
        2026,
        1,
        2,
        8,
        34,
        5,
        tzinfo=timezone(timedelta(hours=5, minutes=30)),
    )
    user = User(
        id=8,
        email=_VALID_EMAIL,
        hashed_password="synthetic-not-a-real-hash",
        is_active=False,
        created_at=datetime(2026, 1, 2, 3, 4, 5),
        updated_at=aware_timestamp,
    )
    response = UserResponse.model_validate(user)

    assert response.updated_at == aware_timestamp.astimezone(timezone.utc)
    assert response.updated_at.utcoffset() == timedelta(0)
