from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from time import sleep

import pytest
from sqlalchemy import create_engine, inspect, insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import Base, configure_sqlite_foreign_keys
from app.models.user import User


TEST_ONLY_HASH = "$test-only$not-a-real-password-hash$"


@pytest.fixture
def user_engine(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(f"sqlite:///{(tmp_path / 'users.db').as_posix()}")
    configure_sqlite_foreign_keys(engine)
    User.__table__.create(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def user_session(user_engine: Engine) -> Iterator[Session]:
    with Session(user_engine) as session:
        yield session


def test_user_table_is_registered_in_shared_metadata() -> None:
    assert User.__table__.metadata is Base.metadata
    assert "users" in Base.metadata.tables


def test_users_table_is_created_in_isolated_database(user_engine: Engine) -> None:
    assert inspect(user_engine).has_table("users")


def test_user_can_be_created_with_synthetic_hash(
    user_session: Session,
) -> None:
    user = User(email="learner@example.com", hashed_password=TEST_ONLY_HASH)
    user_session.add(user)
    user_session.commit()
    user_session.refresh(user)

    assert user.id is not None
    assert user.hashed_password == TEST_ONLY_HASH


def test_email_is_trimmed_and_casefolded(user_session: Session) -> None:
    user = User(
        email="  Learner@Example.COM  ",
        hashed_password=TEST_ONLY_HASH,
    )
    user_session.add(user)
    user_session.commit()

    assert user.email == "learner@example.com"


def test_blank_email_is_rejected() -> None:
    with pytest.raises(ValueError, match="email must not be blank"):
        User(email=" \t ", hashed_password=TEST_ONLY_HASH)


def test_duplicate_normalized_email_is_rejected(user_session: Session) -> None:
    user_session.add(
        User(email="learner@example.com", hashed_password=TEST_ONLY_HASH)
    )
    user_session.commit()
    user_session.add(
        User(email="  LEARNER@EXAMPLE.COM ", hashed_password=TEST_ONLY_HASH)
    )

    with pytest.raises(IntegrityError):
        user_session.commit()


def test_required_fields_and_length_checks_are_enforced(
    user_engine: Engine,
) -> None:
    email_column = User.__table__.c.email
    password_column = User.__table__.c.hashed_password
    assert not email_column.nullable
    assert not password_column.nullable

    invalid_rows = (
        {"hashed_password": TEST_ONLY_HASH},
        {"email": "learner@example.com"},
        {"email": "x" * 255, "hashed_password": TEST_ONLY_HASH},
        {"email": "learner@example.com", "hashed_password": "x" * 256},
        {"email": " ", "hashed_password": TEST_ONLY_HASH},
    )
    for values in invalid_rows:
        with pytest.raises(IntegrityError):
            with user_engine.begin() as connection:
                connection.execute(insert(User).values(**values))


def test_is_active_defaults_to_true(user_session: Session) -> None:
    user = User(email="active@example.com", hashed_password=TEST_ONLY_HASH)
    user_session.add(user)
    user_session.commit()
    user_session.refresh(user)

    assert user.is_active is True


def test_inactive_user_can_be_created(user_session: Session) -> None:
    user = User(
        email="inactive@example.com",
        hashed_password=TEST_ONLY_HASH,
        is_active=False,
    )
    user_session.add(user)
    user_session.commit()

    assert user.is_active is False


def test_timestamps_are_created_as_naive_utc(user_session: Session) -> None:
    before = datetime.now(timezone.utc).replace(tzinfo=None)
    user = User(email="time@example.com", hashed_password=TEST_ONLY_HASH)
    user_session.add(user)
    user_session.commit()
    after = datetime.now(timezone.utc).replace(tzinfo=None)

    assert before <= user.created_at <= after
    assert before <= user.updated_at <= after
    assert user.created_at.tzinfo is None
    assert user.updated_at.tzinfo is None


def test_updated_at_changes_after_actual_update(user_session: Session) -> None:
    user = User(email="update@example.com", hashed_password=TEST_ONLY_HASH)
    user_session.add(user)
    user_session.commit()
    original_created_at = user.created_at
    original_updated_at = user.updated_at
    sleep(0.01)

    user.is_active = False
    user_session.commit()
    user_session.refresh(user)

    assert user.created_at == original_created_at
    assert user.updated_at > original_updated_at


def test_committed_user_ids_are_not_reused_after_deletion(
    user_session: Session,
) -> None:
    first = User(email="first@example.com", hashed_password=TEST_ONLY_HASH)
    user_session.add(first)
    user_session.commit()
    assert first.id is not None
    first_id = first.id

    user_session.delete(first)
    user_session.commit()

    second = User(email="second@example.com", hashed_password=TEST_ONLY_HASH)
    user_session.add(second)
    user_session.commit()

    assert second.id is not None
    assert second.id > first_id


def test_user_representation_excludes_email_and_hash() -> None:
    user = User(
        id=1,
        email="private@example.com",
        hashed_password=TEST_ONLY_HASH,
    )
    representation = repr(user)

    if user.email in representation or user.hashed_password in representation:
        pytest.fail("User representation exposed sensitive fields")


def test_session_recovers_after_integrity_error(user_session: Session) -> None:
    user_session.add(
        User(email="recover@example.com", hashed_password=TEST_ONLY_HASH)
    )
    user_session.commit()
    user_session.add(
        User(email=" RECOVER@example.com ", hashed_password=TEST_ONLY_HASH)
    )

    with pytest.raises(IntegrityError):
        user_session.commit()

    user_session.rollback()
    recovered_user = User(
        email="recovered@example.com",
        hashed_password=TEST_ONLY_HASH,
    )
    user_session.add(recovered_user)
    user_session.commit()

    assert recovered_user.id is not None
