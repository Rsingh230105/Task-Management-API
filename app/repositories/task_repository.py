from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.task import Task, TaskPriority, TaskStatus
from app.schemas.task import TaskCreate, TaskUpdate


def create_task(db: Session, data: TaskCreate, user_id: int) -> Task:
    task = Task(**data.model_dump(), user_id=user_id)

    try:
        db.add(task)
        db.commit()
        db.refresh(task)
    except SQLAlchemyError:
        db.rollback()
        raise

    return task


def get_tasks(
    db: Session,
    user_id: int,
    status: TaskStatus | None = None,
    priority: TaskPriority | None = None,
    skip: int = 0,
    limit: int = 10,
) -> list[Task]:
    statement = select(Task).where(Task.user_id == user_id)

    if status is not None:
        statement = statement.where(Task.status == status)
    if priority is not None:
        statement = statement.where(Task.priority == priority)

    statement = statement.order_by(Task.id).offset(skip).limit(limit)
    return list(db.scalars(statement).all())


def _get_owned_task(db: Session, task_id: int, user_id: int) -> Task | None:
    statement = select(Task).where(
        Task.id == task_id,
        Task.user_id == user_id,
    )
    return db.scalar(statement)


def get_task_by_id(db: Session, task_id: int, user_id: int) -> Task | None:
    return _get_owned_task(db, task_id, user_id)


def update_task(
    db: Session, task_id: int, user_id: int, data: TaskUpdate
) -> Task | None:
    task = _get_owned_task(db, task_id, user_id)
    if task is None:
        return None

    try:
        for field, value in data.model_dump().items():
            setattr(task, field, value)
        db.commit()
        db.refresh(task)
    except SQLAlchemyError:
        db.rollback()
        raise

    return task


def delete_task(db: Session, task_id: int, user_id: int) -> bool:
    task = _get_owned_task(db, task_id, user_id)
    if task is None:
        return False

    try:
        db.delete(task)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise

    return True