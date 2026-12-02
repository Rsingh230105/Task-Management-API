import ast
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory


PROJECT_ROOT = Path(__file__).resolve().parents[1]
VERSIONS_DIR = PROJECT_ROOT / "alembic" / "versions"
ALEMBIC_INI = PROJECT_ROOT / "alembic.ini"
BASELINE_REVISION = "75b4fe1b7638"
USERS_REVISION = "28441fa71fff"
TASK_OWNERSHIP_REVISION = "59c8b7ab2150"

_MIGRATION_WORKER = r'''
import argparse
import io
import json
import os
import re
import sys
from pathlib import Path
import tempfile

import app.core.config as core_config
from alembic import command
from alembic.config import Config

expected_path = Path(os.environ["MIGRATION_TEST_DB"]).resolve()
test_root = Path(os.environ["MIGRATION_TEST_ROOT"]).resolve()
system_temp = Path(tempfile.gettempdir()).resolve()
if test_root not in expected_path.parents:
    raise RuntimeError("Migration target is outside the designated temporary root")
if system_temp not in expected_path.parents:
    raise RuntimeError("Migration target is outside the operating-system temp directory")
controlled_settings = core_config.DatabaseSettings(
    _env_file=None,
    database_url=os.environ["DATABASE_URL"],
)
resolved_url = core_config.resolve_database_url(controlled_settings.database_url)
if resolved_url.get_backend_name() != "sqlite":
    raise RuntimeError("Migration test target must use SQLite")
if Path(resolved_url.database).resolve() != expected_path:
    raise RuntimeError("Resolved migration URL does not match the designated target")

# Prevent Alembic's env.py and app.database from constructing settings from dotenv.
core_config.get_database_settings = lambda: controlled_settings

output_buffer = io.StringIO()
config = Config(
    os.environ["ALEMBIC_INI"],
    output_buffer=output_buffer,
)
x_argument = os.environ.get("MIGRATION_TEST_X_ARGUMENT")
if x_argument:
    config.cmd_opts = argparse.Namespace(x=[x_argument])
operation = os.environ["MIGRATION_TEST_OPERATION"]
revision = os.environ["MIGRATION_TEST_REVISION"]
schema_drift = None
migration_error = None

try:
    if operation == "upgrade":
        command.upgrade(config, revision)
    elif operation == "upgrade_expect_abort":
        try:
            command.upgrade(config, revision)
        except RuntimeError as error:
            migration_error = str(error)
        else:
            raise RuntimeError("Expected ownerless-task migration to be refused")
    elif operation == "downgrade":
        command.downgrade(config, revision)
    elif operation == "stamp":
        command.stamp(config, revision)
    elif operation == "offline_sql":
        command.upgrade(config, revision, sql=True)
    elif operation == "schema_drift":
        from sqlalchemy import create_engine, inspect
        from sqlalchemy.pool import NullPool
        from sqlalchemy.schema import CheckConstraint, UniqueConstraint

        from app.models.task import Task
        from app.models.user import User

        inspection_engine = create_engine(
            resolved_url,
            poolclass=NullPool,
            hide_parameters=True,
        )
        drift = []

        def normalize_default(value):
            if value is None:
                return None
            normalized = str(value).strip().casefold()
            while normalized.startswith("(") and normalized.endswith(")"):
                normalized = normalized[1:-1].strip()
            return normalized

        def normalize_sql(value):
            unqualified = re.sub(
                r"\b(?:tasks|users)\.",
                "",
                str(value).casefold(),
            )
            return " ".join(unqualified.split()).strip("() ")

        try:
            inspector = inspect(inspection_engine)
            for model in (Task, User):
                table = model.__table__
                table_name = table.name
                database_columns = {
                    column["name"]: column
                    for column in inspector.get_columns(table_name)
                }
                model_columns = {column.name: column for column in table.columns}
                if set(database_columns) != set(model_columns):
                    drift.append(f"{table_name}: column names differ")
                    continue

                for name, model_column in model_columns.items():
                    database_column = database_columns[name]
                    expected_type = str(
                        model_column.type.compile(dialect=inspection_engine.dialect)
                    ).casefold()
                    actual_type = str(
                        database_column["type"].compile(
                            dialect=inspection_engine.dialect
                        )
                    ).casefold()
                    if expected_type != actual_type:
                        drift.append(f"{table_name}.{name}: type differs")
                    if model_column.nullable != database_column["nullable"]:
                        drift.append(f"{table_name}.{name}: nullability differs")

                    expected_default = None
                    if model_column.server_default is not None:
                        expected_default = model_column.server_default.arg.compile(
                            dialect=inspection_engine.dialect,
                            compile_kwargs={"literal_binds": True},
                        )
                    if normalize_default(expected_default) != normalize_default(
                        database_column["default"]
                    ):
                        drift.append(f"{table_name}.{name}: server default differs")

                expected_primary_key = tuple(
                    column.name for column in table.primary_key.columns
                )
                actual_primary_key = tuple(
                    inspector.get_pk_constraint(table_name).get(
                        "constrained_columns", ()
                    )
                    or ()
                )
                if expected_primary_key != actual_primary_key:
                    drift.append(f"{table_name}: primary key differs")

                expected_unique = {
                    constraint.name: tuple(constraint.columns.keys())
                    for constraint in table.constraints
                    if isinstance(constraint, UniqueConstraint)
                }
                actual_unique = {
                    constraint["name"]: tuple(constraint["column_names"])
                    for constraint in inspector.get_unique_constraints(table_name)
                }
                if expected_unique != actual_unique:
                    drift.append(f"{table_name}: unique constraints differ")

                expected_checks = {
                    constraint.name: normalize_sql(
                        constraint.sqltext.compile(
                            dialect=inspection_engine.dialect,
                            compile_kwargs={"literal_binds": True},
                        )
                    )
                    for constraint in table.constraints
                    if isinstance(constraint, CheckConstraint)
                }
                actual_checks = {
                    constraint["name"]: normalize_sql(constraint["sqltext"])
                    for constraint in inspector.get_check_constraints(table_name)
                }
                if expected_checks != actual_checks:
                    drift.append(f"{table_name}: check constraints differ")

                expected_foreign_keys = {
                    (
                        foreign_key.parent.name,
                        foreign_key.column.table.name,
                        foreign_key.column.name,
                    )
                    for foreign_key in table.foreign_keys
                }
                actual_foreign_keys = {
                    (
                        local_column,
                        foreign_key["referred_table"],
                        remote_column,
                    )
                    for foreign_key in inspector.get_foreign_keys(table_name)
                    for local_column, remote_column in zip(
                        foreign_key["constrained_columns"] or (),
                        foreign_key["referred_columns"] or (),
                    )
                }
                if expected_foreign_keys != actual_foreign_keys:
                    drift.append(f"{table_name}: foreign keys differ")

                expected_indexes = {
                    index.name for index in table.indexes if index.name is not None
                }
                actual_indexes = {
                    index["name"]
                    for index in inspector.get_indexes(table_name)
                    if index["name"]
                    and not index["name"].startswith("sqlite_autoindex")
                }
                if expected_indexes != actual_indexes:
                    drift.append(f"{table_name}: indexes differ")

                expected_autoincrement = bool(
                    table.dialect_options["sqlite"].get("autoincrement")
                )
                with inspection_engine.connect() as connection:
                    table_sql = connection.exec_driver_sql(
                        "SELECT sql FROM sqlite_master "
                        "WHERE type='table' AND name=?",
                        (table_name,),
                    ).scalar_one()
                if ("AUTOINCREMENT" in table_sql.upper()) != expected_autoincrement:
                    drift.append(f"{table_name}: SQLite AUTOINCREMENT differs")
        finally:
            inspection_engine.dispose()

        schema_drift = drift
    else:
        raise RuntimeError("Unknown migration test operation")

    result = {
        "target": str(expected_path),
        "offline_sql": output_buffer.getvalue() if operation == "offline_sql" else None,
        "schema_drift": schema_drift,
        "migration_error": migration_error,
    }
    print(json.dumps(result))
finally:
    database_module = sys.modules.get("app.database")
    if database_module is not None:
        database_module.engine.dispose()
'''

_EXPECTED_COLUMNS = [
    ("id", "INTEGER", 1, None, 1),
    ("title", "VARCHAR(255)", 1, None, 0),
    ("description", "TEXT", 0, None, 0),
    ("status", "VARCHAR(11)", 1, None, 0),
    ("priority", "VARCHAR(6)", 1, None, 0),
    ("due_date", "DATETIME", 0, None, 0),
    ("created_at", "DATETIME", 1, None, 0),
    ("updated_at", "DATETIME", 1, None, 0),
]
_EXPECTED_CHECKS = {
    "ck_tasks_title_not_blank",
    "ck_tasks_title_max_length",
    "task_status",
    "task_priority",
}
_EXPECTED_USER_CHECKS = {
    "ck_users_email_length",
    "ck_users_hashed_password_length",
}
_INSERT_SQL = """
INSERT INTO tasks (
    title, description, status, priority, due_date, created_at, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?)
"""
_OWNED_TASK_INSERT_SQL = """
INSERT INTO tasks (
    title, description, status, priority, due_date, created_at, updated_at, user_id
) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""
_USER_INSERT_SQL = """
INSERT INTO users (
    email, hashed_password, is_active, created_at, updated_at
) VALUES (?, ?, ?, ?, ?)
"""
_USER_INSERT_WITH_DEFAULT_SQL = """
INSERT INTO users (email, hashed_password, created_at, updated_at)
VALUES (?, ?, ?, ?)
"""
_TEST_HASH = "$test-only$not-a-real-password-hash$"
_VALID_VALUES = (
    "migration-test valid task",
    None,
    "pending",
    "medium",
    None,
    "2026-01-02 03:04:05",
    "2026-01-02 03:04:05",
)

_LEGACY_TASK_SCHEMA = """
CREATE TABLE tasks (
    id INTEGER NOT NULL,
    title VARCHAR(255) NOT NULL,
    description TEXT,
    status VARCHAR(11) NOT NULL,
    priority VARCHAR(6) NOT NULL,
    due_date DATETIME,
    created_at DATETIME NOT NULL,
    updated_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT ck_tasks_title_not_blank CHECK (length(trim(title)) > 0),
    CONSTRAINT ck_tasks_title_max_length CHECK (length(title) <= 255),
    CONSTRAINT task_status CHECK (status IN ('pending', 'in_progress', 'completed')),
    CONSTRAINT task_priority CHECK (priority IN ('low', 'medium', 'high'))
)
"""


def _assert_disposable_target(
    database_path: Path,
    temporary_root: Path,
) -> Path:
    resolved_path = database_path.resolve()
    resolved_root = temporary_root.resolve()
    system_temp = Path(tempfile.gettempdir()).resolve()
    assert system_temp in resolved_path.parents
    assert resolved_root in resolved_path.parents
    return resolved_path


def _migration_worker(
    operation: str,
    database_path: Path,
    temporary_root: Path,
    revision: str = BASELINE_REVISION,
    x_argument: str | None = None,
) -> dict[str, object]:
    database_path = _assert_disposable_target(database_path, temporary_root)
    temporary_root = temporary_root.resolve()
    assert temporary_root in database_path.parents

    database_url = "sqlite:///" + database_path.as_posix()
    worker_environment = os.environ.copy()
    for key in tuple(worker_environment):
        lowered_key = key.casefold()
        if any(secret_part in lowered_key for secret_part in ("secret", "password", "token")):
            worker_environment.pop(key, None)

    worker_environment.update(
        {
            "DATABASE_URL": database_url,
            "MIGRATION_TEST_DB": str(database_path),
            "MIGRATION_TEST_ROOT": str(temporary_root),
            "ALEMBIC_INI": str(ALEMBIC_INI),
            "MIGRATION_TEST_REVISION": revision,
            "MIGRATION_TEST_OPERATION": operation,
            "PYTHONPATH": str(PROJECT_ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    if x_argument is not None:
        worker_environment["MIGRATION_TEST_X_ARGUMENT"] = x_argument

    completed = subprocess.run(
        [sys.executable, "-c", _MIGRATION_WORKER],
        cwd=PROJECT_ROOT,
        env=worker_environment,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, (
        f"Isolated Alembic worker failed with exit code {completed.returncode}.\n"
        f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
    )
    output_lines = [line for line in completed.stdout.splitlines() if line.strip()]
    assert output_lines, "Isolated Alembic worker returned no result"
    return json.loads(output_lines[-1])


@contextmanager
def _sqlite_read_only(database_path: Path) -> Iterator[sqlite3.Connection]:
    uri = "file:" + quote(database_path.resolve().as_posix(), safe="/:") + "?mode=ro"
    connection = sqlite3.connect(uri, uri=True)
    try:
        yield connection
    finally:
        connection.close()


@contextmanager
def _sqlite_write(
    database_path: Path,
    temporary_root: Path,
) -> Iterator[sqlite3.Connection]:
    _assert_disposable_target(database_path, temporary_root)
    connection = sqlite3.connect(database_path)
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _task_schema(database_path: Path) -> dict[str, object]:
    with _sqlite_read_only(database_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert "tasks" in tables
        create_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='tasks'"
        ).fetchone()[0]
        columns = [
            (row[1], row[2], row[3], row[4], row[5])
            for row in connection.execute("PRAGMA table_info(tasks)")
        ]
        check_names = set(
            re.findall(
                r"\bCONSTRAINT\s+([A-Za-z_][A-Za-z0-9_]*)\s+CHECK\s*\(",
                create_sql,
                flags=re.IGNORECASE,
            )
        )
        indexes = connection.execute("PRAGMA index_list(tasks)").fetchall()
        foreign_keys = connection.execute("PRAGMA foreign_key_list(tasks)").fetchall()

    return {
        "columns": columns,
        "checks": check_names,
        "indexes": indexes,
        "foreign_keys": foreign_keys,
        "uses_autoincrement": "autoincrement" in create_sql.casefold(),
        "create_sql": " ".join(create_sql.split()),
    }


def _assert_expected_task_schema(database_path: Path) -> dict[str, object]:
    schema = _task_schema(database_path)
    assert schema["columns"] == _EXPECTED_COLUMNS
    assert schema["checks"] == _EXPECTED_CHECKS
    assert schema["indexes"] == []
    assert schema["foreign_keys"] == []
    assert schema["uses_autoincrement"] is False
    assert all(column[3] is None for column in schema["columns"])

    normalized_sql = str(schema["create_sql"]).casefold()
    assert "status in ('pending', 'in_progress', 'completed')" in normalized_sql
    assert "priority in ('low', 'medium', 'high')" in normalized_sql
    return schema


def _assert_expected_owned_task_schema(database_path: Path) -> dict[str, object]:
    schema = _task_schema(database_path)
    columns = {column[0]: column for column in schema["columns"]}
    assert set(columns) == {
        "id",
        "title",
        "description",
        "status",
        "priority",
        "due_date",
        "created_at",
        "updated_at",
        "user_id",
    }
    assert columns["user_id"] == ("user_id", "INTEGER", 1, None, 0)
    assert schema["checks"] == _EXPECTED_CHECKS
    assert len(schema["indexes"]) == 1
    assert schema["indexes"][0][1:4] == ("ix_tasks_user_id_id", 0, "c")
    with _sqlite_read_only(database_path) as connection:
        index_columns = [
            row[2]
            for row in connection.execute(
                "PRAGMA index_info('ix_tasks_user_id_id')"
            )
        ]
    assert index_columns == ["user_id", "id"]
    assert len(schema["foreign_keys"]) == 1
    foreign_key = schema["foreign_keys"][0]
    assert foreign_key[2:7] == (
        "users",
        "user_id",
        "id",
        "NO ACTION",
        "RESTRICT",
    )
    assert schema["uses_autoincrement"] is False
    return schema


def _user_schema(database_path: Path) -> dict[str, object]:
    with _sqlite_read_only(database_path) as connection:
        create_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'"
        ).fetchone()[0]
        columns = [
            (row[1], row[2], row[3], row[4], row[5])
            for row in connection.execute("PRAGMA table_info(users)")
        ]
        check_names = set(
            re.findall(
                r"\bCONSTRAINT\s+([A-Za-z_][A-Za-z0-9_]*)\s+CHECK\s*\(",
                create_sql,
                flags=re.IGNORECASE,
            )
        )
        unique_names = set(
            re.findall(
                r"\bCONSTRAINT\s+([A-Za-z_][A-Za-z0-9_]*)\s+UNIQUE\b",
                create_sql,
                flags=re.IGNORECASE,
            )
        )
        indexes = connection.execute("PRAGMA index_list(users)").fetchall()
        foreign_keys = connection.execute("PRAGMA foreign_key_list(users)").fetchall()

    return {
        "columns": columns,
        "checks": check_names,
        "unique_constraints": unique_names,
        "indexes": indexes,
        "foreign_keys": foreign_keys,
        "uses_autoincrement": "autoincrement" in create_sql.casefold(),
        "create_sql": " ".join(create_sql.split()),
    }


def _assert_expected_user_schema(database_path: Path) -> dict[str, object]:
    schema = _user_schema(database_path)
    assert schema["columns"] == [
        ("id", "INTEGER", 1, None, 1),
        ("email", "VARCHAR(254)", 1, None, 0),
        ("hashed_password", "VARCHAR(255)", 1, None, 0),
        ("is_active", "BOOLEAN", 1, "1", 0),
        ("created_at", "DATETIME", 1, None, 0),
        ("updated_at", "DATETIME", 1, None, 0),
    ]
    assert schema["checks"] == _EXPECTED_USER_CHECKS
    assert schema["unique_constraints"] == {"uq_users_email"}
    assert schema["foreign_keys"] == []
    assert schema["uses_autoincrement"] is True
    assert len(schema["indexes"]) == 1
    assert schema["indexes"][0][2:4] == (1, "u")
    normalized_sql = str(schema["create_sql"]).casefold()
    assert "length(trim(email)) > 0 and length(email) <= 254" in normalized_sql
    assert "length(hashed_password) > 0 and length(hashed_password) <= 255" in normalized_sql
    assert all(
        column[3] is None
        for column in schema["columns"]
        if column[0] != "is_active"
    )
    return schema


def _insert_task(
    connection: sqlite3.Connection,
    database_path: Path,
    temporary_root: Path,
    values: tuple[object, ...] = _VALID_VALUES,
) -> int:
    _assert_disposable_target(database_path, temporary_root)
    cursor = connection.execute(_INSERT_SQL, values)
    return int(cursor.lastrowid)


def _assert_insert_rejected(
    database_path: Path,
    temporary_root: Path,
    values: tuple[object, ...],
) -> None:
    with _sqlite_write(database_path, temporary_root) as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(_INSERT_SQL, values)


def _insert_user(
    connection: sqlite3.Connection,
    database_path: Path,
    temporary_root: Path,
    *,
    email: str = "migration-test@example.invalid",
    hashed_password: str = _TEST_HASH,
    is_active: bool = True,
) -> int:
    _assert_disposable_target(database_path, temporary_root)
    cursor = connection.execute(
        _USER_INSERT_SQL,
        (
            email,
            hashed_password,
            int(is_active),
            "2026-01-02 03:04:05",
            "2026-01-02 03:04:05",
        ),
    )
    return int(cursor.lastrowid)


def _assert_user_insert_rejected(
    database_path: Path,
    temporary_root: Path,
    values: tuple[object, ...],
    *,
    sql: str = _USER_INSERT_SQL,
) -> None:
    with _sqlite_write(database_path, temporary_root) as connection:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(sql, values)


@pytest.fixture
def upgraded_database(tmp_path: Path) -> Path:
    database_path = tmp_path / "baseline.sqlite3"
    _migration_worker("upgrade", database_path, tmp_path)
    return database_path


@pytest.fixture
def users_database(tmp_path: Path) -> Path:
    database_path = tmp_path / "users.sqlite3"
    _migration_worker("upgrade", database_path, tmp_path, USERS_REVISION)
    return database_path


@pytest.fixture
def ownership_database(tmp_path: Path) -> Path:
    database_path = tmp_path / "ownership.sqlite3"
    _migration_worker("upgrade", database_path, tmp_path, TASK_OWNERSHIP_REVISION)
    return database_path


def test_baseline_revision_graph() -> None:
    config = Config(str(ALEMBIC_INI))
    scripts = ScriptDirectory.from_config(config)
    revision_files = [
        path
        for path in VERSIONS_DIR.glob("*.py")
        if path.name != "__init__.py"
    ]
    assert {path.name for path in revision_files} == {
        "75b4fe1b7638_baseline_task_schema.py",
        "28441fa71fff_create_users_table.py",
        "59c8b7ab2150_add_task_ownership.py",
    }

    revision = scripts.get_revision(BASELINE_REVISION)
    assert revision is not None
    assert revision.revision == BASELINE_REVISION
    assert revision.down_revision is None
    assert revision.branch_labels == set()
    assert revision.dependencies is None
    users_revision = scripts.get_revision(USERS_REVISION)
    assert users_revision is not None
    assert users_revision.down_revision == BASELINE_REVISION
    assert len(scripts.get_revisions("heads")) == 1
    ownership_revision = scripts.get_revision(TASK_OWNERSHIP_REVISION)
    assert ownership_revision is not None
    assert ownership_revision.down_revision == USERS_REVISION
    assert scripts.get_current_head() == TASK_OWNERSHIP_REVISION

    migration_tree = ast.parse(
        (VERSIONS_DIR / "75b4fe1b7638_baseline_task_schema.py").read_text(
            encoding="utf-8"
        )
    )
    declared_metadata = {
        node.target.id: ast.literal_eval(node.value)
        for node in migration_tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id
        in {"revision", "down_revision", "branch_labels", "depends_on"}
    }
    assert declared_metadata == {
        "revision": BASELINE_REVISION,
        "down_revision": None,
        "branch_labels": None,
        "depends_on": None,
    }

    users_tree = ast.parse(
        (VERSIONS_DIR / "28441fa71fff_create_users_table.py").read_text(
            encoding="utf-8"
        )
    )
    users_metadata = {
        node.target.id: ast.literal_eval(node.value)
        for node in users_tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id
        in {"revision", "down_revision", "branch_labels", "depends_on"}
    }
    assert users_metadata == {
        "revision": USERS_REVISION,
        "down_revision": BASELINE_REVISION,
        "branch_labels": None,
        "depends_on": None,
    }


def test_offline_sql_contains_only_original_tasks_schema(tmp_path: Path) -> None:
    database_path = tmp_path / "offline.sqlite3"
    assert not database_path.exists()

    result = _migration_worker("offline_sql", database_path, tmp_path)

    assert result["target"] == str(database_path.resolve())
    assert not database_path.exists()
    sql = str(result["offline_sql"]).casefold()
    assert "create table tasks" in sql
    assert "create table users" not in sql
    for constraint_name in _EXPECTED_CHECKS:
        assert constraint_name in sql
    assert "status in ('pending', 'in_progress', 'completed')" in sql
    assert "priority in ('low', 'medium', 'high')" in sql


def test_baseline_upgrade_matches_independent_legacy_schema_and_records_revision(
    upgraded_database: Path,
    tmp_path: Path,
) -> None:
    schema = _assert_expected_task_schema(upgraded_database)
    legacy_database = tmp_path / "legacy-schema.sqlite3"
    with _sqlite_write(legacy_database, tmp_path) as connection:
        connection.execute(_LEGACY_TASK_SCHEMA)
    assert schema == _assert_expected_task_schema(legacy_database)

    with _sqlite_read_only(upgraded_database) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "tasks" in tables
        assert "alembic_version" in tables
        assert "users" not in tables
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall() == [(BASELINE_REVISION,)]


def test_task_constraints_and_nullable_columns_are_enforced(
    upgraded_database: Path,
    tmp_path: Path,
) -> None:
    with _sqlite_write(upgraded_database, tmp_path) as connection:
        generated_id = _insert_task(connection, upgraded_database, tmp_path)
        assert generated_id == 1
        assert connection.execute(
            "SELECT description, due_date FROM tasks WHERE id=?",
            (generated_id,),
        ).fetchone() == (None, None)

    _assert_insert_rejected(
        upgraded_database, tmp_path, ("",) + _VALID_VALUES[1:]
    )
    _assert_insert_rejected(
        upgraded_database,
        tmp_path,
        (" ",) + _VALID_VALUES[1:],
    )
    _assert_insert_rejected(
        upgraded_database,
        tmp_path,
        ("x" * 256,) + _VALID_VALUES[1:],
    )
    _assert_insert_rejected(
        upgraded_database,
        tmp_path,
        _VALID_VALUES[:2] + ("invalid-status",) + _VALID_VALUES[3:],
    )
    _assert_insert_rejected(
        upgraded_database,
        tmp_path,
        _VALID_VALUES[:3] + ("invalid-priority",) + _VALID_VALUES[4:],
    )

    for required_position in (0, 2, 3, 5, 6):
        invalid_values = list(_VALID_VALUES)
        invalid_values[required_position] = None
        _assert_insert_rejected(
            upgraded_database, tmp_path, tuple(invalid_values)
        )


def test_task_integer_primary_key_keeps_original_reuse_behavior(
    upgraded_database: Path,
    tmp_path: Path,
) -> None:
    with _sqlite_write(upgraded_database, tmp_path) as connection:
        first_id = _insert_task(connection, upgraded_database, tmp_path)
        second_id = _insert_task(connection, upgraded_database, tmp_path)
        assert (first_id, second_id) == (1, 2)

        connection.execute("DELETE FROM tasks WHERE id=?", (second_id,))
        reused_id = _insert_task(connection, upgraded_database, tmp_path)
        assert reused_id == second_id
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
        ).fetchone() is None


def test_users_upgrade_creates_approved_schema_without_task_changes(
    users_database: Path,
) -> None:
    _assert_expected_task_schema(users_database)
    _assert_expected_user_schema(users_database)

    with _sqlite_read_only(users_database) as connection:
        table_names = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"tasks", "users", "alembic_version"} <= table_names
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall() == [(USERS_REVISION,)]


def test_fresh_database_migrates_with_non_nullable_task_ownership(
    ownership_database: Path,
) -> None:
    _assert_expected_owned_task_schema(ownership_database)

    with _sqlite_read_only(ownership_database) as connection:
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall() == [(TASK_OWNERSHIP_REVISION,)]


def test_empty_existing_database_upgrades_to_task_ownership(
    users_database: Path,
    tmp_path: Path,
) -> None:
    _migration_worker(
        "upgrade",
        users_database,
        tmp_path,
        TASK_OWNERSHIP_REVISION,
    )

    _assert_expected_owned_task_schema(users_database)
    with _sqlite_read_only(users_database) as connection:
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall() == [(TASK_OWNERSHIP_REVISION,)]


def test_ownerless_existing_tasks_are_preserved_and_block_migration(
    users_database: Path,
    tmp_path: Path,
) -> None:
    with _sqlite_write(users_database, tmp_path) as connection:
        _insert_user(connection, users_database, tmp_path)
        task_id = _insert_task(connection, users_database, tmp_path)

    result = _migration_worker(
        "upgrade_expect_abort",
        users_database,
        tmp_path,
        TASK_OWNERSHIP_REVISION,
    )

    assert "missing task IDs: [1]" in str(result["migration_error"])
    with _sqlite_read_only(users_database) as connection:
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall() == [(USERS_REVISION,)]
        assert connection.execute(
            "SELECT id, title FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone() == (task_id, "migration-test valid task")
        assert "user_id" not in {
            row[1] for row in connection.execute("PRAGMA table_info(tasks)")
        }


def test_explicit_owner_mapping_backfills_existing_task(
    users_database: Path,
    tmp_path: Path,
) -> None:
    with _sqlite_write(users_database, tmp_path) as connection:
        user_id = _insert_user(connection, users_database, tmp_path)
        task_id = _insert_task(connection, users_database, tmp_path)

    result = _migration_worker(
        "upgrade",
        users_database,
        tmp_path,
        TASK_OWNERSHIP_REVISION,
        x_argument=f"task_owner_map={task_id}:{user_id}",
    )

    assert result["migration_error"] is None
    _assert_expected_owned_task_schema(users_database)
    with _sqlite_read_only(users_database) as connection:
        assert connection.execute(
            "SELECT user_id FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone() == (user_id,)
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone() == (TASK_OWNERSHIP_REVISION,)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_unknown_owner_id_refuses_migration_without_schema_changes(
    users_database: Path,
    tmp_path: Path,
) -> None:
    with _sqlite_write(users_database, tmp_path) as connection:
        _insert_user(connection, users_database, tmp_path)
        task_id = _insert_task(connection, users_database, tmp_path)

    result = _migration_worker(
        "upgrade_expect_abort",
        users_database,
        tmp_path,
        TASK_OWNERSHIP_REVISION,
        x_argument=f"task_owner_map={task_id}:999",
    )

    assert "unknown user IDs: [999]" in str(result["migration_error"])
    with _sqlite_read_only(users_database) as connection:
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone() == (USERS_REVISION,)
        assert connection.execute(
            "SELECT id, title FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone() == (task_id, "migration-test valid task")
        assert "user_id" not in {
            row[1] for row in connection.execute("PRAGMA table_info(tasks)")
        }


def test_owned_task_foreign_key_is_required_and_restricts_user_deletion(
    ownership_database: Path,
    tmp_path: Path,
) -> None:
    with _sqlite_write(ownership_database, tmp_path) as connection:
        owner_id = _insert_user(connection, ownership_database, tmp_path)
        task_values = _VALID_VALUES + (owner_id,)
        task_id = connection.execute(
            _OWNED_TASK_INSERT_SQL,
            task_values,
        ).lastrowid

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                _OWNED_TASK_INSERT_SQL,
                _VALID_VALUES + (None,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                _OWNED_TASK_INSERT_SQL,
                _VALID_VALUES + (owner_id + 1000,),
            )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "DELETE FROM users WHERE id=?",
                (owner_id,),
            )

        assert connection.execute(
            "SELECT user_id FROM tasks WHERE id=?",
            (task_id,),
        ).fetchone() == (owner_id,)


def test_users_revision_preserves_existing_task_on_incremental_upgrade(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "incremental.sqlite3"
    _migration_worker("upgrade", database_path, tmp_path, BASELINE_REVISION)
    with _sqlite_write(database_path, tmp_path) as connection:
        task_id = _insert_task(connection, database_path, tmp_path)

    _migration_worker("upgrade", database_path, tmp_path, USERS_REVISION)

    with _sqlite_read_only(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM tasks WHERE id=?", (task_id,)
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall() == [(USERS_REVISION,)]
        assert connection.execute(
            "SELECT COUNT(*) FROM users"
        ).fetchone()[0] == 0


def test_users_constraints_required_columns_and_server_default_are_enforced(
    users_database: Path,
    tmp_path: Path,
) -> None:
    with _sqlite_write(users_database, tmp_path) as connection:
        connection.execute(
            _USER_INSERT_WITH_DEFAULT_SQL,
            (
                "default-active@example.invalid",
                _TEST_HASH,
                "2026-01-02 03:04:05",
                "2026-01-02 03:04:05",
            ),
        )
        assert connection.execute(
            "SELECT is_active FROM users WHERE email=?",
            ("default-active@example.invalid",),
        ).fetchone() == (1,)

    valid_values = (
        "constraint-test@example.invalid",
        _TEST_HASH,
        1,
        "2026-01-02 03:04:05",
        "2026-01-02 03:04:05",
    )
    for invalid_values in (
        ("",) + valid_values[1:],
        ("x" * 255,) + valid_values[1:],
        valid_values[:1] + ("",) + valid_values[2:],
        valid_values[:1] + ("x" * 256,) + valid_values[2:],
    ):
        _assert_user_insert_rejected(
            users_database, tmp_path, invalid_values
        )

    for required_position in range(len(valid_values)):
        invalid_values = list(valid_values)
        invalid_values[required_position] = None
        _assert_user_insert_rejected(
            users_database, tmp_path, tuple(invalid_values)
        )

    with _sqlite_write(users_database, tmp_path) as connection:
        _insert_user(connection, users_database, tmp_path)
    duplicate = list(valid_values)
    duplicate[0] = "migration-test@example.invalid"
    _assert_user_insert_rejected(users_database, tmp_path, tuple(duplicate))


def test_users_primary_key_uses_autoincrement_without_reusing_deleted_id(
    users_database: Path,
    tmp_path: Path,
) -> None:
    with _sqlite_write(users_database, tmp_path) as connection:
        first_id = _insert_user(connection, users_database, tmp_path)
        second_id = _insert_user(
            connection,
            users_database,
            tmp_path,
            email="second-migration-test@example.invalid",
        )
        assert (first_id, second_id) == (1, 2)
        connection.execute("DELETE FROM users WHERE id=?", (second_id,))
        next_id = _insert_user(
            connection,
            users_database,
            tmp_path,
            email="third-migration-test@example.invalid",
        )
        assert next_id == 3


def test_users_offline_sql_contains_both_revisions_without_database_file(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "offline-users.sqlite3"
    assert not database_path.exists()

    result = _migration_worker(
        "offline_sql", database_path, tmp_path, USERS_REVISION
    )

    assert not database_path.exists()
    sql = str(result["offline_sql"]).casefold()
    assert "create table tasks" in sql
    assert "create table users" in sql
    assert "uq_users_email" in sql
    for constraint_name in _EXPECTED_CHECKS | _EXPECTED_USER_CHECKS:
        assert constraint_name in sql


def test_users_downgrade_and_reupgrade_preserve_tasks(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "users-downgrade.sqlite3"
    _migration_worker("upgrade", database_path, tmp_path, USERS_REVISION)
    with _sqlite_write(database_path, tmp_path) as connection:
        task_id = _insert_task(connection, database_path, tmp_path)
        _insert_user(connection, database_path, tmp_path)

    _migration_worker("downgrade", database_path, tmp_path, BASELINE_REVISION)
    with _sqlite_read_only(database_path) as connection:
        table_names = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "users" not in table_names
        assert "tasks" in table_names
        assert connection.execute(
            "SELECT COUNT(*) FROM tasks WHERE id=?", (task_id,)
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall() == [(BASELINE_REVISION,)]

    _migration_worker("upgrade", database_path, tmp_path, USERS_REVISION)
    _assert_expected_user_schema(database_path)


def test_stamp_preserves_synthetic_legacy_task_after_schema_verification(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "legacy-stamp.sqlite3"
    with _sqlite_write(database_path, tmp_path) as connection:
        connection.execute(_LEGACY_TASK_SCHEMA)
        connection.execute(
            _INSERT_SQL,
            (
                "migration-test legacy task",
                "synthetic fixture",
                "pending",
                "medium",
                None,
                "2026-01-02 03:04:05",
                "2026-01-02 03:04:05",
            ),
        )

    legacy_schema = _assert_expected_task_schema(database_path)
    comparison_database = tmp_path / "comparison-baseline.sqlite3"
    _migration_worker(
        "upgrade", comparison_database, tmp_path, BASELINE_REVISION
    )
    assert legacy_schema == _assert_expected_task_schema(comparison_database)

    _migration_worker("stamp", database_path, tmp_path, BASELINE_REVISION)

    with _sqlite_read_only(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
        assert connection.execute(
            "SELECT id, title FROM tasks"
        ).fetchone() == (1, "migration-test legacy task")
        assert connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall() == [(BASELINE_REVISION,)]
        table_names = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "users" not in table_names

    assert _task_schema(database_path) == legacy_schema


def test_migrated_schema_matches_registered_orm_metadata(
    ownership_database: Path,
    tmp_path: Path,
) -> None:
    result = _migration_worker(
        "schema_drift",
        ownership_database,
        tmp_path,
        TASK_OWNERSHIP_REVISION,
    )
    assert result["schema_drift"] == []
