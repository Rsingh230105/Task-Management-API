from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import FastAPI, Request
from fastapi.exception_handlers import (
    request_validation_exception_handler as default_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.core.config import PROJECT_ROOT, get_settings
from app.database import engine
from app.routers.auth import initialize_dummy_password_hash
from app.routers.auth import router as auth_router
from app.routers.tasks import router as tasks_router


def _verify_schema_revision() -> None:
    if engine.dialect.name == "sqlite":
        database = engine.url.database
        if database and database != ":memory:" and not database.startswith("file:"):
            if not Path(database).is_file():
                raise RuntimeError(
                    "Database file is missing; initialize it with Alembic before startup."
                )

    alembic_config = Config(str(PROJECT_ROOT / "alembic.ini"))
    expected_heads = set(ScriptDirectory.from_config(alembic_config).get_heads())
    with engine.connect() as connection:
        current_heads = set(MigrationContext.configure(connection).get_current_heads())

    if current_heads != expected_heads:
        raise RuntimeError(
            "Database schema revision does not match this application; "
            "run `python -m alembic upgrade head` before startup."
        )


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    get_settings()
    _verify_schema_revision()
    initialize_dummy_password_hash()
    yield


_AUTH_VALIDATION_PATHS = frozenset(
    {"/auth/register", "/auth/login", "/auth/me"}
)
_AUTH_LOCATION_ROOTS = frozenset({"body", "query", "path", "header", "cookie"})
_AUTH_LOCATION_FIELDS = frozenset(
    {"email", "password", "username", "grant_type", "scope", "client_id"}
)
_SAFE_VALIDATION_ERRORS = {
    "missing": ("required", "A required field is missing."),
    "extra_forbidden": ("unexpected_field", "Unexpected field."),
    "email": ("invalid_email", "Invalid email address."),
    "value_error": ("invalid_value", "Invalid value."),
    "string_type": ("invalid_type", "Invalid value."),
    "string_too_short": ("invalid_value", "Invalid value."),
    "string_too_long": ("invalid_value", "Invalid value."),
}


def _safe_auth_location(location: object) -> list[str]:
    if not isinstance(location, (tuple, list)):
        return ["request"]

    safe_location: list[str] = []
    for index, part in enumerate(location[:4]):
        if (
            index == 0
            and isinstance(part, str)
            and part in _AUTH_LOCATION_ROOTS
        ):
            safe_location.append(part)
        elif isinstance(part, str) and part in _AUTH_LOCATION_FIELDS:
            safe_location.append(part)
        else:
            safe_location.append("<unknown>")
            break
    return safe_location or ["request"]


async def _request_validation_exception_handler(
    request: Request,
    exception: RequestValidationError,
) -> JSONResponse:
    route = request.scope.get("route")
    route_path = getattr(route, "path", None)
    if route_path not in _AUTH_VALIDATION_PATHS:
        return await default_validation_exception_handler(request, exception)

    safe_errors = []
    for error in exception.errors():
        error_type = error.get("type")
        safe_code, safe_message = _SAFE_VALIDATION_ERRORS.get(
            error_type,
            ("invalid", "Invalid value."),
        )
        safe_errors.append(
            {
                "loc": _safe_auth_location(error.get("loc")),
                "code": safe_code,
                "message": safe_message,
            }
        )
    return JSONResponse(
        status_code=422,
        content={"detail": safe_errors},
    )


# Create FastAPI application
app = FastAPI(
    title="Task Management API",
    description="REST API for creating and managing tasks",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_exception_handler(
    RequestValidationError,
    _request_validation_exception_handler,
)
app.include_router(tasks_router)
app.include_router(auth_router)


@app.get("/health", tags=["Health"])
def health_check() -> dict[str, str]:
    return {"status": "healthy"}