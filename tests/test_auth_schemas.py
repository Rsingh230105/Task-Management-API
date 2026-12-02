import pytest
from pydantic import ValidationError

from app.schemas.auth import TokenResponse


def test_token_response_has_expected_public_shape() -> None:
    access_token = "synthetic-access-token"
    response = TokenResponse(access_token=access_token)

    assert response.access_token == access_token
    assert isinstance(response.access_token, str)
    assert response.token_type == "bearer"
    assert response.model_dump() == {
        "access_token": access_token,
        "token_type": "bearer",
    }


def test_token_response_accepts_only_bearer_type() -> None:
    with pytest.raises(ValidationError):
        TokenResponse(access_token="synthetic-access-token", token_type="basic")


def test_token_response_rejects_unrequested_refresh_token_field() -> None:
    with pytest.raises(ValidationError):
        TokenResponse(
            access_token="synthetic-access-token",
            refresh_token="synthetic-refresh-token",
        )
