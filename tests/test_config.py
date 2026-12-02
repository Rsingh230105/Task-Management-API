import secrets
from collections.abc import Iterator
from pathlib import Path

import pytest
from pydantic import ValidationError

import app.core.config as config_module
from app.core.config import (
    DatabaseSettings,
    Settings,
    get_database_settings,
    get_settings,
)


_SETTING_ENV_VARS = (
    "DATABASE_URL",
    "JWT_SECRET_KEY",
    "JWT_ALGORITHM",
    "JWT_ACCESS_TOKEN_EXPIRE_MINUTES",
    "JWT_ISSUER",
    "JWT_AUDIENCE",
)


@pytest.fixture(autouse=True)
def isolate_settings_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    for name in _SETTING_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    get_database_settings.cache_clear()
    yield
    get_settings.cache_clear()
    get_database_settings.cache_clear()


def _settings(secret: str | None = None, **overrides: object) -> Settings:
    return Settings(
        _env_file=None,
        jwt_secret_key=secrets.token_hex(32) if secret is None else secret,
        **overrides,
    )


def test_database_settings_load_without_jwt_secret() -> None:
    settings = DatabaseSettings(_env_file=None)

    assert settings.database_url == "sqlite:///./tasks.db"


def test_missing_jwt_secret_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.mark.parametrize(
    "case",
    (
        "empty",
        "short",
        "placeholder",
        "invalid_hex",
        "repeated_character",
        "surrounding_whitespace",
    ),
)
def test_invalid_jwt_secrets_are_rejected(case: str) -> None:
    valid_secret = secrets.token_hex(32)
    invalid_secrets = {
        "empty": "",
        "short": "a" * 63,
        "placeholder": "REPLACE_WITH_GENERATED_SECRET",
        "invalid_hex": "g" * 64,
        "repeated_character": "a" * 64,
        "surrounding_whitespace": f" {valid_secret} ",
    }

    with pytest.raises(ValidationError):
        _settings(invalid_secrets[case])


def test_secure_synthetic_jwt_secret_is_accepted() -> None:
    settings = _settings(secrets.token_hex(32))

    assert len(settings.jwt_secret_key.get_secret_value()) == 64


def test_hs256_is_accepted_and_unsupported_algorithm_is_rejected() -> None:
    assert _settings(jwt_algorithm="HS256").jwt_algorithm == "HS256"

    with pytest.raises(ValidationError):
        _settings(jwt_algorithm="HS512")


def test_token_expiration_default_is_30_minutes() -> None:
    assert _settings().jwt_access_token_expire_minutes == 30


@pytest.mark.parametrize("minutes", (5, 60))
def test_token_expiration_boundaries_are_accepted(minutes: int) -> None:
    settings = _settings(jwt_access_token_expire_minutes=minutes)

    assert settings.jwt_access_token_expire_minutes == minutes


@pytest.mark.parametrize("minutes", (4, 61))
def test_token_expiration_outside_allowed_range_is_rejected(minutes: int) -> None:
    with pytest.raises(ValidationError):
        _settings(jwt_access_token_expire_minutes=minutes)


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("jwt_issuer", ""),
        ("jwt_issuer", "   "),
        ("jwt_audience", ""),
        ("jwt_audience", "   "),
    ),
)
def test_blank_issuer_or_audience_is_rejected(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


def test_environment_variables_override_dotenv_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text(
        f"JWT_SECRET_KEY={secrets.token_hex(32)}\nJWT_ISSUER=from-dotenv\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("JWT_ISSUER", "from-environment")

    settings = Settings(_env_file=dotenv_file)

    assert settings.jwt_issuer == "from-environment"


def test_constructor_values_override_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JWT_ISSUER", "from-environment")

    settings = _settings(jwt_issuer="from-constructor")

    assert settings.jwt_issuer == "from-constructor"


def test_unknown_dotenv_fields_follow_model_configuration(
    tmp_path: Path,
) -> None:
    dotenv_file = tmp_path / ".env"
    dotenv_file.write_text(
        "DATABASE_URL=sqlite:///./isolated.db\n"
        f"JWT_SECRET_KEY={secrets.token_hex(32)}\n"
        "UNRECOGNIZED_SETTING=value\n",
        encoding="utf-8",
    )

    assert (
        DatabaseSettings(_env_file=dotenv_file).database_url
        == "sqlite:///./isolated.db"
    )
    with pytest.raises(ValidationError):
        Settings(_env_file=dotenv_file)


def test_secret_str_masks_normal_representations() -> None:
    settings = _settings()
    secret = settings.jwt_secret_key.get_secret_value()

    if secret in repr(settings.jwt_secret_key) or secret in repr(settings):
        pytest.fail("SecretStr exposed its value in a normal representation")


def test_formatted_validation_error_hides_sensitive_input() -> None:
    sensitive_input = "SYNTHETIC_INVALID_" + secrets.token_hex(32)

    with pytest.raises(ValidationError) as exc_info:
        _settings(sensitive_input)

    if sensitive_input in str(exc_info.value) or sensitive_input in repr(exc_info.value):
        pytest.fail("Validation error exposed its input value")


def test_get_settings_cache_reuses_and_reloads_after_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        config_module,
        "Settings",
        lambda: _settings(),
    )
    monkeypatch.setenv("JWT_ISSUER", "first-issuer")

    first = get_settings()
    assert get_settings() is first

    monkeypatch.setenv("JWT_ISSUER", "second-issuer")
    assert get_settings() is first

    get_settings.cache_clear()
    reloaded = get_settings()

    assert reloaded is not first
    assert reloaded.jwt_issuer == "second-issuer"


def test_get_database_settings_cache_reuses_and_reloads_after_clear(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        config_module,
        "DatabaseSettings",
        lambda: DatabaseSettings(_env_file=None),
    )
    monkeypatch.setenv("DATABASE_URL", "sqlite:///./first.db")

    first = get_database_settings()
    assert get_database_settings() is first

    monkeypatch.setenv("DATABASE_URL", "sqlite:///./second.db")
    assert get_database_settings() is first

    get_database_settings.cache_clear()
    reloaded = get_database_settings()

    assert reloaded is not first
    assert reloaded.database_url == "sqlite:///./second.db"
