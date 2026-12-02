"""add task ownership

Revision ID: 59c8b7ab2150
Revises: 28441fa71fff
Create Date: 2026-12-02

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import context, op


revision: str = "59c8b7ab2150"
down_revision: Union[str, Sequence[str], None] = "28441fa71fff"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _task_count() -> int:
    return int(
        op.get_bind()
        .execute(sa.text("SELECT COUNT(*) FROM tasks"))
        .scalar_one()
    )


def _positive_id(value: str) -> int | None:
    if not value.isascii() or not value.isdecimal():
        return None
    identifier = int(value)
    if identifier <= 0 or str(identifier) != value:
        return None
    return identifier


def _approved_owner_mapping(task_ids: list[int]) -> dict[int, int]:
    raw_mapping = context.get_x_argument(as_dictionary=True).get(
        "task_owner_map",
        "",
    )
    owner_mapping: dict[int, int] = {}

    if raw_mapping:
        for pair in raw_mapping.split(","):
            if pair.count(":") != 1:
                raise RuntimeError(
                    "Invalid task_owner_map. Expected comma-separated task_id:user_id pairs."
                )
            raw_task_id, raw_user_id = pair.split(":", maxsplit=1)
            task_id = _positive_id(raw_task_id)
            user_id = _positive_id(raw_user_id)
            if task_id is None or user_id is None or task_id in owner_mapping:
                raise RuntimeError(
                    "Invalid task_owner_map. IDs must be unique positive integers."
                )
            owner_mapping[task_id] = user_id

    missing_task_ids = sorted(set(task_ids) - owner_mapping.keys())
    unknown_task_ids = sorted(owner_mapping.keys() - set(task_ids))
    if missing_task_ids or unknown_task_ids:
        raise RuntimeError(
            "task_owner_map must explicitly map every existing task exactly once; "
            f"missing task IDs: {missing_task_ids}; unknown task IDs: {unknown_task_ids}."
        )

    if owner_mapping:
        bind = op.get_bind()
        existing_user_ids = set(
            bind.execute(sa.text("SELECT id FROM users")).scalars()
        )
        invalid_user_ids = sorted(
            set(owner_mapping.values()) - existing_user_ids
        )
        if invalid_user_ids:
            raise RuntimeError(
                f"task_owner_map contains unknown user IDs: {invalid_user_ids}."
            )

    return owner_mapping


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError(
            "Task ownership migration requires an online check for ownerless tasks."
        )

    bind = op.get_bind()
    task_ids = list(
        bind.execute(sa.text("SELECT id FROM tasks ORDER BY id")).scalars()
    )
    owner_mapping = _approved_owner_mapping(task_ids)

    with op.batch_alter_table("tasks", recreate="always") as batch_op:
        batch_op.add_column(sa.Column("user_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            "fk_tasks_user_id_users",
            "users",
            ["user_id"],
            ["id"],
            ondelete="RESTRICT",
        )

    for task_id, user_id in owner_mapping.items():
        bind.execute(
            sa.text("UPDATE tasks SET user_id = :user_id WHERE id = :task_id"),
            {"task_id": task_id, "user_id": user_id},
        )

    if bind.execute(
        sa.text("SELECT COUNT(*) FROM tasks WHERE user_id IS NULL")
    ).scalar_one():
        raise RuntimeError("Task ownership backfill left ownerless tasks.")
    if bind.exec_driver_sql("PRAGMA foreign_key_check(tasks)").all():
        raise RuntimeError("Task ownership backfill violated a foreign key.")

    with op.batch_alter_table("tasks", recreate="always") as batch_op:
        batch_op.alter_column(
            "user_id",
            existing_type=sa.Integer(),
            nullable=False,
        )

    op.create_index(
        "ix_tasks_user_id_id",
        "tasks",
        ["user_id", "id"],
        unique=False,
    )


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError(
            "Task ownership downgrade requires an online check for task records."
        )
    if _task_count():
        raise RuntimeError(
            "Cannot remove task ownership while task records still exist."
        )

    op.drop_index("ix_tasks_user_id_id", table_name="tasks")
    with op.batch_alter_table("tasks", recreate="always") as batch_op:
        batch_op.drop_constraint("fk_tasks_user_id_users", type_="foreignkey")
        batch_op.drop_column("user_id")
