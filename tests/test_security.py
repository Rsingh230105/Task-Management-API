import base64
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from pwdlib.exceptions import HashGenerationError

from app.core import security

_TEST_PASSWORD = "Synthetic Correct Horse Battery 7!"


@pytest.fixture(scope="module")
def stored_hash() -> str:
    return security.hash_password(_TEST_PASSWORD)


def test_hash_is_argon2id_and_fits_database_column(stored_hash: str) -> None:
    assert stored_hash.startswith("$argon2id$")
    assert stored_hash != _TEST_PASSWORD
    assert len(stored_hash) <= 255


def test_verifies_correct_and_rejects_incorrect_or_case_changed_password(
    stored_hash: str,
) -> None:
    assert security.verify_password(_TEST_PASSWORD, stored_hash) is True
    assert (
        security.verify_password("Incorrect synthetic password", stored_hash)
        is False
    )
    assert security.verify_password(_TEST_PASSWORD.lower(), stored_hash) is False


def test_random_salts_produce_independent_valid_hashes() -> None:
    first_hash = security.hash_password(_TEST_PASSWORD)
    second_hash = security.hash_password(_TEST_PASSWORD)

    assert first_hash != second_hash
    assert security.verify_password(_TEST_PASSWORD, first_hash) is True
    assert security.verify_password(_TEST_PASSWORD, second_hash) is True


def test_unicode_and_surrounding_spaces_are_preserved() -> None:
    password = "  Pässphrase 🧩  "
    stored_hash = security.hash_password(password)

    assert security.verify_password(password, stored_hash) is True
    assert security.verify_password(password.strip(), stored_hash) is False


@pytest.mark.parametrize(
    "unknown_hash",
    [
        "",
        "not-an-argon2-hash",
        "$argon2id$not-a-valid-phc-string",
        "$scrypt$unsupported",
    ],
)
def test_empty_malformed_or_unsupported_hash_fails_closed(
    unknown_hash: str,
) -> None:
    assert security.verify_password(_TEST_PASSWORD, unknown_hash) is False


def test_argon2_hash_with_unsafe_parameters_fails_closed() -> None:
    malformed_hash = "$argon2id$v=19$m=8,t=1,p=1$c2FsdFNhbHQ$%%%"
    assert security.verify_password(_TEST_PASSWORD, malformed_hash) is False


def test_empty_password_is_not_hashable_but_can_be_verified(
    stored_hash: str,
) -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        security.hash_password("")
    assert security.verify_password("", stored_hash) is False


def test_oversized_password_is_rejected_before_hashing(stored_hash: str) -> None:
    oversized_password = "😀" * 257

    with pytest.raises(ValueError) as error:
        security.hash_password(oversized_password)
    assert oversized_password not in str(error.value)
    assert security.verify_password(oversized_password, stored_hash) is False


def test_oversized_stored_hash_fails_closed() -> None:
    assert security.verify_password(_TEST_PASSWORD, "x" * 256) is False


def test_excessive_stored_argon2_costs_are_rejected_before_verification() -> None:
    salt = base64.b64encode(b"synthetic-salt!!").decode("ascii").rstrip("=")
    digest = base64.b64encode(b"synthetic-digest-value-32-byte").decode(
        "ascii"
    ).rstrip("=")
    excessive_cost_hash = (
        f"$argon2id$v=19$m=1048576,t=999,p=1${salt}${digest}"
    )

    assert security.verify_password(_TEST_PASSWORD, excessive_cost_hash) is False


def test_invalid_input_types_raise_type_error(stored_hash: str) -> None:
    with pytest.raises(TypeError):
        security.hash_password(None)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        security.verify_password(None, stored_hash)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        security.verify_password(_TEST_PASSWORD, None)  # type: ignore[arg-type]


def test_hash_generation_failure_is_not_exposed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FailingHasher:
        def hash(self, _password: str) -> str:
            raise HashGenerationError()

    monkeypatch.setattr(security, "_PASSWORD_HASH", FailingHasher())
    with pytest.raises(RuntimeError) as error:
        security.hash_password(_TEST_PASSWORD)

    assert _TEST_PASSWORD not in str(error.value)


def test_unexpected_verification_error_is_not_suppressed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored_hash = security.hash_password(_TEST_PASSWORD)

    class FailingHasher:
        def verify(self, _password: str, _hashed_password: str) -> bool:
            raise RuntimeError("synthetic backend failure")

    monkeypatch.setattr(security, "_PASSWORD_HASH", FailingHasher())
    with pytest.raises(RuntimeError, match="synthetic backend failure"):
        security.verify_password(_TEST_PASSWORD, stored_hash)


def test_hashing_works_without_database_or_jwt_configuration() -> None:
    code = (
        "import sys; "
        "from app.core.security import hash_password, verify_password; "
        "assert 'app.database' not in sys.modules; "
        "assert 'app.core.config' not in sys.modules; "
        "password = 'isolated synthetic password'; "
        "hashed = hash_password(password); "
        "assert verify_password(password, hashed); "
        "print('ok')"
    )
    environment = os.environ.copy()
    environment["DATABASE_URL"] = "not-a-real-dialect://"
    environment["JWT_SECRET_KEY"] = "invalid"
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.stdout.strip() == "ok"
    assert result.stderr == ""


def test_passwords_and_hashes_are_not_logged(
    stored_hash: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    assert security.verify_password("Wrong synthetic password", stored_hash) is False

    assert _TEST_PASSWORD not in caplog.text
    assert stored_hash not in caplog.text
