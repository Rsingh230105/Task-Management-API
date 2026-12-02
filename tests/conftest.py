import secrets
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

import app.core.config as core_config
import app.main as main_module
from app.core.config import (
    DatabaseSettings,
    Settings,
    get_database_settings,
    get_settings,
    resolve_database_url,
)
from app.core.security import create_access_token
from app.database import configure_sqlite_foreign_keys, get_db
from app.main import app
from app.repositories.user_repository import create_user


PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    original_overrides = app.dependency_overrides.copy()
    get_settings.cache_clear()
    get_database_settings.cache_clear()

    test_database_url = f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
    test_database_settings = DatabaseSettings(
        _env_file=None,
        database_url=test_database_url,
    )
    resolved_test_database = resolve_database_url(
        test_database_settings.database_url
    )
    expected_test_database = (tmp_path / "test.db").resolve()
    if Path(resolved_test_database.database).resolve() != expected_test_database:
        raise RuntimeError("Alembic test target is outside pytest's temporary directory")
    monkeypatch.setattr(
        core_config,
        "get_database_settings",
        lambda: test_database_settings,
    )
    command.upgrade(Config(str(PROJECT_ROOT / "alembic.ini")), "head")

    test_engine = create_engine(
        test_database_url,
        connect_args={"check_same_thread": False},
        hide_parameters=True,
    )
    configure_sqlite_foreign_keys(test_engine)
    test_session_factory = sessionmaker(
        bind=test_engine,
        autoflush=False,
        expire_on_commit=False,
    )
    test_settings = Settings(
        _env_file=None,
        database_url=test_database_url,
        jwt_secret_key=secrets.token_hex(32),
        jwt_algorithm="HS256",
        jwt_access_token_expire_minutes=30,
        jwt_issuer="task-management-api-test",
        jwt_audience="task-management-api-test-client",
    )

    def override_get_db() -> Iterator[Session]:
        with test_session_factory() as db:
            yield db

    monkeypatch.setattr(main_module, "get_settings", lambda: test_settings)
    monkeypatch.setattr(main_module, "engine", test_engine)
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings

    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)
        test_engine.dispose()
        get_settings.cache_clear()
        get_database_settings.cache_clear()


@pytest.fixture
def task_user_tokens(client: TestClient) -> tuple[str, str]:
    settings = main_module.get_settings()
    with Session(main_module.engine) as db:
        user_a = create_user(
            db,
            "task-owner-a@example.com",
            "$synthetic-test-hash-user-a$",
        )
        user_b = create_user(
            db,
            "task-owner-b@example.com",
            "$synthetic-test-hash-user-b$",
        )
        return (
            create_access_token(user_a.id, settings),
            create_access_token(user_b.id, settings),
        )


@pytest.fixture
def authenticated_client(
    client: TestClient,
    task_user_tokens: tuple[str, str],
) -> TestClient:
    client.headers["Authorization"] = f"Bearer {task_user_tokens[0]}"
    return client