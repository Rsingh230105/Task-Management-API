import sqlite3

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.email import normalize_email
from app.models.user import User


class DuplicateEmailError(Exception):
    """Raised when a user email conflicts with the unique email constraint."""


def _is_duplicate_email_error(error: IntegrityError) -> bool:
    original = error.orig
    return (
        isinstance(original, sqlite3.IntegrityError)
        and getattr(original, "sqlite_errorname", None) == "SQLITE_CONSTRAINT_UNIQUE"
        and str(original) == "UNIQUE constraint failed: users.email"
    )


def get_user_by_email(db: Session, email: str) -> User | None:
    normalized_email = normalize_email(email)
    statement = select(User).where(User.email == normalized_email)
    return db.scalar(statement)


def get_user_by_id(db: Session, user_id: int) -> User | None:
    return db.get(User, user_id)


def create_user(db: Session, email: str, hashed_password: str) -> User:
    user = User(email=normalize_email(email), hashed_password=hashed_password)

    try:
        db.add(user)
        db.commit()
        db.refresh(user)
    except IntegrityError as error:
        db.rollback()
        if _is_duplicate_email_error(error):
            raise DuplicateEmailError from None
        raise
    except SQLAlchemyError:
        db.rollback()
        raise

    return user
