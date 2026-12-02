import os
from pathlib import Path

import pytest
from sqlalchemy import (
    Column,
    ForeignKey,
    Integer,
    MetaData,
    Table,
    create_engine,
    event,
)
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

import app.database as database_module
from app.core.config import PROJECT_ROOT, resolve_database_url
from app.database import configure_sqlite_foreign_keys


def test_relative_sqlite_path_resolves_against_project_root() -> None:
    resolved = resolve_database_url("sqlite:///./data/tasks.db")

    assert Path(resolved.database) == (PROJECT_ROOT / "data" / "tasks.db").resolve()


def test_relative_sqlite_path_is_independent_of_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = resolve_database_url("sqlite:///./tasks.db")

    monkeypatch.chdir(tmp_path)

    assert resolve_database_url("sqlite:///./tasks.db") == expected


def test_absolute_sqlite_path_is_preserved(tmp_path: Path) -> None:
    absolute_path = tmp_path / "existing.db"
    resolved = resolve_database_url(f"sqlite:///{absolute_path.as_posix()}")

    assert Path(resolved.database) == absolute_path


@pytest.mark.skipif(os.name != "nt", reason="Windows drive-relative path")
def test_windows_drive_relative_sqlite_path_is_rejected() -> None:
    with pytest.raises(ValueError, match="Drive-relative"):
        resolve_database_url("sqlite:///C:relative.db")


def test_in_memory_sqlite_url_is_preserved() -> None:
    assert resolve_database_url("sqlite:///:memory:").database == ":memory:"


def test_sqlite_query_parameters_are_preserved() -> None:
    resolved = resolve_database_url("sqlite:///./tasks.db?mode=ro&uri=true")

    assert resolved.query == {"mode": "ro", "uri": "true"}


def test_non_sqlite_url_is_unchanged() -> None:
    source = "postgresql://localhost/appdb?sslmode=require"

    assert resolve_database_url(source) == make_url(source)


def test_relative_sqlite_file_uri_is_passed_through_without_anchoring() -> None:
    """Relative file: URI paths remain CWD-relative and are not project-root anchored."""
    source = "sqlite:///file:relative.db?uri=true"

    assert resolve_database_url(source) == make_url(source)


def test_repeated_foreign_key_listener_registration_is_idempotent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_engine("sqlite:///:memory:")
    original_listen = event.listen
    listen_calls = 0

    def track_listen(*args: object, **kwargs: object) -> None:
        nonlocal listen_calls
        listen_calls += 1
        original_listen(*args, **kwargs)

    monkeypatch.setattr(database_module.event, "listen", track_listen)
    try:
        configure_sqlite_foreign_keys(engine)
        configure_sqlite_foreign_keys(engine)
    finally:
        engine.dispose()

    assert listen_calls == 1


def test_sqlite_foreign_keys_reject_invalid_inserts(tmp_path: Path) -> None:
    database_url = f"sqlite:///{(tmp_path / 'foreign-keys.db').as_posix()}"
    engine = create_engine(database_url)
    configure_sqlite_foreign_keys(engine)
    metadata = MetaData()
    parent = Table(
        "parent",
        metadata,
        Column("id", Integer, primary_key=True),
    )
    child = Table(
        "child",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("parent_id", Integer, ForeignKey(parent.c.id), nullable=False),
    )

    try:
        metadata.create_all(engine)
        with engine.connect() as connection:
            assert connection.exec_driver_sql(
                "PRAGMA foreign_keys"
            ).scalar_one() == 1

        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(child.insert().values(id=1, parent_id=999))
    finally:
        engine.dispose()
