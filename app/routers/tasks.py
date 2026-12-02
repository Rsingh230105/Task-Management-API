import logging
from typing import Annotated, NoReturn

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Path,
    Query,
    Response,
    status as http_status,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import CurrentUser
from app.models.task import Task, TaskPriority, TaskStatus
from app.repositories.task_repository import (
    create_task as repository_create_task,
    delete_task as repository_delete_task,
    get_task_by_id as repository_get_task_by_id,
    get_tasks as repository_get_tasks,
    update_task as repository_update_task,
)
from app.schemas.task import TaskCreate, TaskResponse, TaskUpdate

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/tasks", tags=["Tasks"])
DatabaseSession = Annotated[Session, Depends(get_db)]


def _raise_database_error(operation: str) -> NoReturn:
    logger.exception("Database error while %s", operation)
    raise HTTPException(
        status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Internal server error",
    ) from None


@router.post("", response_model=TaskResponse, status_code=http_status.HTTP_201_CREATED)
def create_task(
    data: TaskCreate,
    db: DatabaseSession,
    current_user: CurrentUser,
) -> Task:
    try:
        return repository_create_task(db, data, current_user.id)
    except SQLAlchemyError:
        _raise_database_error("creating a task")


@router.get("", response_model=list[TaskResponse], status_code=http_status.HTTP_200_OK)
def list_tasks(
    db: DatabaseSession,
    current_user: CurrentUser,
    status: Annotated[TaskStatus | None, Query()] = None,
    priority: Annotated[TaskPriority | None, Query()] = None,
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 10,
) -> list[Task]:
    try:
        return repository_get_tasks(
            db,
            current_user.id,
            status,
            priority,
            skip,
            limit,
        )
    except SQLAlchemyError:
        _raise_database_error("listing tasks")


@router.get("/{task_id}", response_model=TaskResponse, status_code=http_status.HTTP_200_OK)
def get_task(
    task_id: Annotated[int, Path(gt=0)],
    db: DatabaseSession,
    current_user: CurrentUser,
) -> Task:
    try:
        task = repository_get_task_by_id(db, task_id, current_user.id)
    except SQLAlchemyError:
        _raise_database_error("retrieving a task")

    if task is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail="Task not found",
        )
    return task


@router.put("/{task_id}", response_model=TaskResponse, status_code=http_status.HTTP_200_OK)
def put_task(
    task_id: Annotated[int, Path(gt=0)],
    data: TaskUpdate,
    db: DatabaseSession,
    current_user: CurrentUser,
) -> Task:
    try:
        task = repository_update_task(db, task_id, current_user.id, data)
    except SQLAlchemyError:
        _raise_database_error("updating a task")

    if task is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail="Task not found",
        )
    return task


@router.delete(
    "/{task_id}",
    status_code=http_status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def remove_task(
    task_id: Annotated[int, Path(gt=0)],
    db: DatabaseSession,
    current_user: CurrentUser,
) -> Response:
    try:
        deleted = repository_delete_task(db, task_id, current_user.id)
    except SQLAlchemyError:
        _raise_database_error("deleting a task")

    if not deleted:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail="Task not found",
        )
    return Response(status_code=http_status.HTTP_204_NO_CONTENT)