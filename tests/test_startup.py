import secrets
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, event

import app.core.config as core_config
import app.main as main_module
from app.core.config import (
    DatabaseSettings,
    Settings,
    get_database_settings,
    get_settings,
    resolve_database_url,
)
from app.database import configure_sqlite_foreign_keys


PROJECT_ROOT = Path(__file__).resolve().parents[1]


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


def _test_settings(database_url: str) -> Settings:
    return Settings(
        _env_file=None,
        database_url=database_url,
        jwt_secret_key=secrets.token_hex(32),
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=30,
        jwt_issuer="task-management-api-test",
        jwt_audience="task-management-api-test-client",
    )


def test_valid_synthetic_settings_start_and_health_is_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    database_path = (tmp_path / "valid-startup.db").resolve()
    database_url = f"sqlite:///{database_path.as_posix()}"
    database_settings = DatabaseSettings(
        _env_file=None,
        database_url=database_url,
    )
    resolved_database = resolve_database_url(database_settings.database_url)
    if Path(resolved_database.database).resolve() != database_path:
        raise RuntimeError("Alembic test target is outside pytest's temporary directory")
    monkeypatch.setattr(
        core_config,
        "get_database_settings",
        lambda: database_settings,
    )
    command.upgrade(Config(str(PROJECT_ROOT / "alembic.ini")), "head")

    engine = create_engine(
        database_url, connect_args={"check_same_thread": False}
    )
    configure_sqlite_foreign_keys(engine)
    settings = _test_settings(database_url)
    monkeypatch.setattr(main_module, "engine", engine)
    monkeypatch.setattr(main_module, "get_settings", lambda: settings)

    try:
        with TestClient(main_module.app) as client:
            response = client.get("/health")
    finally:
        engine.dispose()

    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


def test_outdated_revision_fails_startup_without_auto_migrating(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = (tmp_path / "outdated-startup.db").resolve()
    database_url = f"sqlite:///{database_path.as_posix()}"
    database_settings = DatabaseSettings(
        _env_file=None,
        database_url=database_url,
    )
    resolved_database = resolve_database_url(database_settings.database_url)
    if Path(resolved_database.database).resolve() != database_path:
        raise RuntimeError("Alembic test target is outside pytest's temporary directory")
    monkeypatch.setattr(
        core_config,
        "get_database_settings",
        lambda: database_settings,
    )
    command.upgrade(Config(str(PROJECT_ROOT / "alembic.ini")), "75b4fe1b7638")

    engine = create_engine(
        database_url, connect_args={"check_same_thread": False}
    )
    configure_sqlite_foreign_keys(engine)
    monkeypatch.setattr(main_module, "engine", engine)
    monkeypatch.setattr(
        main_module,
        "get_settings",
        lambda: _test_settings(database_url),
    )

    try:
        with pytest.raises(
            RuntimeError,
            match="Database schema revision does not match this application",
        ):
            with TestClient(main_module.app):
                pass
    finally:
        engine.dispose()

    connection = sqlite3.connect(
        f"file:{database_path.as_posix()}?mode=ro",
        uri=True,
    )
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "tasks" in tables
        assert "users" not in tables
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall() == [("75b4fe1b7638",)]
    finally:
        connection.close()


def test_missing_sqlite_database_fails_without_creating_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = (tmp_path / "missing-startup.db").resolve()
    database_url = f"sqlite:///{database_path.as_posix()}"
    engine = create_engine(
        database_url, connect_args={"check_same_thread": False}
    )
    configure_sqlite_foreign_keys(engine)
    monkeypatch.setattr(main_module, "engine", engine)
    monkeypatch.setattr(
        main_module,
        "get_settings",
        lambda: _test_settings(database_url),
    )

    try:
        with pytest.raises(
            RuntimeError,
            match="Database file is missing; initialize it with Alembic",
        ):
            with TestClient(main_module.app):
                pass
        assert not database_path.exists()
    finally:
        engine.dispose()


@pytest.mark.parametrize("failure", ("missing_secret", "invalid_secret"))
def test_invalid_settings_fail_before_database_operations(
    failure: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "must-not-open.db"
    database_url = f"sqlite:///{database_path.as_posix()}"
    engine = create_engine(
        database_url, connect_args={"check_same_thread": False}
    )
    configure_sqlite_foreign_keys(engine)
    connection_attempts: list[bool] = []
    event.listen(
        engine,
        "connect",
        lambda *_: connection_attempts.append(True),
    )
    sensitive_input: str | None = None

    if failure == "missing_secret":
        settings_provider = lambda: Settings(
            _env_file=None,
            database_url=database_url,
        )
    else:
        sensitive_input = "SYNTHETIC_INVALID_" + secrets.token_hex(32)
        settings_provider = lambda: Settings(
            _env_file=None,
            database_url=database_url,
            jwt_secret_key=sensitive_input,
        )

    monkeypatch.setattr(main_module, "engine", engine)
    monkeypatch.setattr(main_module, "get_settings", settings_provider)

    try:
        with pytest.raises(ValidationError) as exc_info:
            with TestClient(main_module.app):
                pass
        if sensitive_input is not None and sensitive_input in str(exc_info.value):
            pytest.fail("Startup validation error exposed its input value")
        assert connection_attempts == []
        assert not database_path.exists()
    finally:
        engine.dispose()
