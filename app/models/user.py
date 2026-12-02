from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Integer,
    String,
    UniqueConstraint,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from app.core.email import normalize_email as normalize_email_address
from app.database import Base
from app.models.timestamps import utc_now

if TYPE_CHECKING:
    from app.models.task import Task


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        CheckConstraint(
            "length(trim(email)) > 0 AND length(email) <= 254",
            name="ck_users_email_length",
        ),
        CheckConstraint(
            "length(hashed_password) > 0 AND length(hashed_password) <= 255",
            name="ck_users_hashed_password_length",
        ),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=False), default=utc_now, onupdate=utc_now, nullable=False
    )
    tasks: Mapped[list[Task]] = relationship(
        back_populates="user",
        passive_deletes="all",
    )

    @validates("email")
    def normalize_email(self, _key: str, value: str) -> str:
        return normalize_email_address(value)

    def __repr__(self) -> str:
        return f"User(id={self.id!r})"
