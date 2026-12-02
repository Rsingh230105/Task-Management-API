import logging
import secrets
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import (
    create_access_token,
    hash_password,
    verify_password,
)
from app.database import get_db
from app.dependencies.auth import CurrentUser
from app.models.user import User
from app.repositories.user_repository import (
    DuplicateEmailError,
    create_user,
    get_user_by_email,
)
from app.schemas.auth import TokenResponse
from app.schemas.user import UserCreate, UserResponse

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["Authentication"])

DatabaseSession = Annotated[Session, Depends(get_db)]
CurrentSettings = Annotated[Settings, Depends(get_settings)]

_dummy_password_hash: str | None = None
_dummy_password_hash_lock = Lock()


def initialize_dummy_password_hash() -> None:
    global _dummy_password_hash

    if _dummy_password_hash is not None:
        return

    with _dummy_password_hash_lock:
        if _dummy_password_hash is None:
            _dummy_password_hash = hash_password(secrets.token_urlsafe(32))


def _get_dummy_password_hash() -> str:
    initialize_dummy_password_hash()
    if _dummy_password_hash is None:
        raise RuntimeError("Dummy password hash initialization failed.")
    return _dummy_password_hash


def _raise_database_failure(operation: str, error: SQLAlchemyError) -> None:
    logger.error(
        "Authentication database failure during %s (%s)",
        operation,
        type(error).__name__,
    )
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Internal server error",
    ) from None


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid email or password",
        headers={"WWW-Authenticate": "Bearer"},
    )


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
def register_user(data: UserCreate, db: DatabaseSession) -> User:
    try:
        existing_user = get_user_by_email(db, data.email)
    except SQLAlchemyError as error:
        _raise_database_failure("checking registration email", error)

    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )

    try:
        hashed_password = hash_password(data.password.get_secret_value())
    except RuntimeError:
        logger.error("Password hashing failed during registration")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from None

    try:
        return create_user(db, data.email, hashed_password)
    except DuplicateEmailError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        ) from None
    except SQLAlchemyError as error:
        _raise_database_failure("creating a user", error)


@router.post("/login", response_model=TokenResponse)
def login(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: DatabaseSession,
    settings: CurrentSettings,
) -> TokenResponse:
    try:
        user = get_user_by_email(db, form_data.username)
    except ValueError:
        user = None
    except SQLAlchemyError as error:
        _raise_database_failure("looking up a login account", error)

    if user is None:
        try:
            verify_password(form_data.password, _get_dummy_password_hash())
        except RuntimeError:
            logger.error("Dummy password verification failed during login")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Internal server error",
            ) from None
        raise _invalid_credentials()

    try:
        password_matches = verify_password(
            form_data.password, user.hashed_password
        )
    except RuntimeError:
        logger.error("Password verification failed during login")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from None

    if not password_matches or not user.is_active:
        raise _invalid_credentials()

    try:
        access_token = create_access_token(user.id, settings)
    except RuntimeError:
        logger.error("Access token creation failed during login")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from None

    return TokenResponse(access_token=access_token)


@router.get("/me", response_model=UserResponse)
def read_current_user(current_user: CurrentUser) -> User:
    return current_user
