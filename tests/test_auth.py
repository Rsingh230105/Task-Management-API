import json
import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import app.dependencies.auth as auth_dependencies
import app.main as main_module
import app.routers.auth as auth_routes
from app.core.security import verify_password
from app.database import engine as application_engine
from app.models.user import User
from app.repositories.user_repository import (
    DuplicateEmailError,
    create_user,
    get_user_by_email,
)

_EMAIL = "learner@example.com"
_PASSWORD = "Synthetic registration passphrase 123!"
_VALID_REGISTRATION = {"email": _EMAIL, "password": _PASSWORD}


def _login(client: TestClient, email: str, password: str):
    return client.post(
        "/auth/login",
        data={"username": email, "password": password},
    )


def test_registration_stores_only_password_hash_and_returns_public_user(
    client: TestClient,
) -> None:
    response = client.post("/auth/register", json=_VALID_REGISTRATION)

    assert response.status_code == 201
    public_user = response.json()
    assert set(public_user) == {
        "id",
        "email",
        "is_active",
        "created_at",
        "updated_at",
    }
    assert public_user["email"] == _EMAIL
    assert "hashed_password" not in public_user
    assert "password" not in public_user

    with Session(main_module.engine) as db:
        user = get_user_by_email(db, _EMAIL)
        assert user is not None
        assert user.hashed_password != _PASSWORD
        assert user.hashed_password.startswith("$argon2id$")
        assert verify_password(_PASSWORD, user.hashed_password)


def test_duplicate_registration_is_casefolded_and_returns_conflict(
    client: TestClient,
) -> None:
    assert client.post("/auth/register", json=_VALID_REGISTRATION).status_code == 201

    duplicate = client.post(
        "/auth/register",
        json={"email": "  LEARNER@EXAMPLE.COM ", "password": _PASSWORD},
    )

    assert duplicate.status_code == 409
    assert duplicate.json()["detail"] == "Email already registered"


def test_concurrent_duplicate_race_is_translated_to_conflict(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(auth_routes, "get_user_by_email", lambda _db, _email: None)

    first = client.post("/auth/register", json=_VALID_REGISTRATION)
    second = client.post("/auth/register", json=_VALID_REGISTRATION)

    assert first.status_code == 201
    assert second.status_code == 409


def test_repository_classifies_only_email_unique_violation(client: TestClient) -> None:
    with Session(main_module.engine) as db:
        create_user(db, _EMAIL, "synthetic-valid-hash")
        with pytest.raises(DuplicateEmailError):
            create_user(db, _EMAIL, "synthetic-other-hash")

        with pytest.raises(SQLAlchemyError) as error:
            create_user(db, "another@example.com", "")

    assert not isinstance(error.value, DuplicateEmailError)


def test_invalid_auth_input_returns_sanitized_validation_error(
    client: TestClient,
) -> None:
    sentinel = "SYNTHETIC_RAW_INPUT_MUST_NOT_LEAK"
    response = client.post(
        "/auth/register",
        json={
            "email": "not-an-email",
            "password": "short",
            sentinel: sentinel,
        },
    )

    assert response.status_code == 422
    assert sentinel not in response.text
    assert '"input"' not in response.text
    assert '"ctx"' not in response.text
    assert all(
        set(error) == {"loc", "code", "message"}
        for error in response.json()["detail"]
    )


def test_malformed_unicode_returns_safe_validation_response(
    client: TestClient,
) -> None:
    body = json.dumps(
        {"email": _EMAIL, "password": "Synthetic password \ud800"},
        ensure_ascii=True,
    ).encode("ascii")
    response = client.post(
        "/auth/register",
        content=body,
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    assert "\ud800" not in response.text
    assert '"input"' not in response.text


def test_login_success_and_authenticated_me(client: TestClient) -> None:
    registration = client.post("/auth/register", json=_VALID_REGISTRATION)
    assert registration.status_code == 201

    login_response = _login(client, _EMAIL.upper(), _PASSWORD)

    assert login_response.status_code == 200
    token_body = login_response.json()
    assert set(token_body) == {"access_token", "token_type"}
    assert token_body["token_type"] == "bearer"

    me_response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token_body['access_token']}"},
    )
    assert me_response.status_code == 200
    assert me_response.json()["email"] == _EMAIL
    assert "hashed_password" not in me_response.json()


def test_unknown_inactive_and_incorrect_login_share_401_response(
    client: TestClient,
) -> None:
    registration = client.post("/auth/register", json=_VALID_REGISTRATION)
    assert registration.status_code == 201

    incorrect = _login(client, _EMAIL, "Synthetic incorrect password!")
    unknown = _login(client, "unknown@example.com", _PASSWORD)
    with Session(main_module.engine) as db:
        user = get_user_by_email(db, _EMAIL)
        assert user is not None
        user.is_active = False
        db.commit()
    inactive = _login(client, _EMAIL, _PASSWORD)

    assert incorrect.status_code == unknown.status_code == inactive.status_code == 401
    assert incorrect.json() == unknown.json() == inactive.json()
    assert incorrect.headers["www-authenticate"] == "Bearer"
    assert unknown.headers["www-authenticate"] == "Bearer"
    assert inactive.headers["www-authenticate"] == "Bearer"


def test_me_requires_valid_token(client: TestClient) -> None:
    missing = client.get("/auth/me")
    invalid = client.get(
        "/auth/me",
        headers={"Authorization": "Bearer synthetic-invalid-token"},
    )

    assert missing.status_code == 401
    assert invalid.status_code == 401
    assert missing.headers["www-authenticate"] == "Bearer"
    assert invalid.headers["www-authenticate"] == "Bearer"


def test_database_failure_does_not_expose_exception_details(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sentinel = "SYNTHETIC_DATABASE_PARAMETER_MUST_NOT_LEAK"

    def fail_lookup(_db: Session, _email: str) -> User | None:
        raise SQLAlchemyError(sentinel)

    monkeypatch.setattr(auth_routes, "get_user_by_email", fail_lookup)
    caplog.set_level(logging.ERROR)
    response = client.post("/auth/register", json=_VALID_REGISTRATION)

    assert response.status_code == 500
    assert sentinel not in response.text
    assert sentinel not in caplog.text


def test_current_user_database_failure_is_handled_separately(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert client.post("/auth/register", json=_VALID_REGISTRATION).status_code == 201
    login_response = _login(client, _EMAIL, _PASSWORD)
    token = login_response.json()["access_token"]

    def fail_lookup(_db: Session, _user_id: int) -> User | None:
        raise SQLAlchemyError("SYNTHETIC_AUTH_LOOKUP_FAILURE")

    monkeypatch.setattr(auth_dependencies, "get_user_by_id", fail_lookup)
    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 500
    assert response.json()["detail"] == "Internal server error"


def test_task_validation_keeps_fastapi_default_error_shape(
    authenticated_client: TestClient,
) -> None:
    response = authenticated_client.post(
        "/tasks",
        json={"unexpected": "synthetic"},
    )

    assert response.status_code == 422
    assert "input" in response.json()["detail"][0]


def test_application_engines_hide_sql_parameters(
    client: TestClient,
) -> None:
    assert application_engine.hide_parameters is True
    assert main_module.engine.hide_parameters is True


def test_health_endpoint_remains_public(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}
