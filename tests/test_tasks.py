from datetime import datetime, timedelta
from time import sleep
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import app.routers.tasks as task_routes
from app.models.task import Task
from app.schemas.task import TaskCreate


def _create_task(client: TestClient, payload: dict[str, object]) -> dict[str, Any]:
    response = client.post("/tasks", json=payload)
    assert response.status_code == 201
    return response.json()


def _as_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@pytest.fixture(autouse=True)
def authenticate_task_api_client(authenticated_client: TestClient) -> None:
    return None


def test_health_endpoint_returns_200(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy"}


def test_empty_task_collection_returns_empty_list(client: TestClient) -> None:
    response = client.get("/tasks")
    assert response.status_code == 200
    assert response.json() == []


def test_create_task_returns_all_fields_defaults_and_utc(client: TestClient) -> None:
    response = client.post(
        "/tasks",
        json={
            "title": "  Assessment task  ",
            "due_date": "2026-12-10T10:00:00-05:00",
        },
    )
    assert response.status_code == 201
    task = response.json()
    assert set(task) == {
        "id",
        "title",
        "description",
        "status",
        "priority",
        "due_date",
        "created_at",
        "updated_at",
    }
    assert task["id"] > 0
    assert task["title"] == "Assessment task"
    assert task["status"] == "pending"
    assert task["priority"] == "medium"
    assert task["description"] is None
    assert task["due_date"] == "2026-12-10T15:00:00Z"
    assert _as_datetime(task["created_at"]).utcoffset() == timedelta(0)
    assert _as_datetime(task["updated_at"]).utcoffset() == timedelta(0)


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({}, id="missing-title"),
        pytest.param({"title": ""}, id="blank-title"),
        pytest.param({"title": "   \t "}, id="whitespace-title"),
        pytest.param({"title": "x" * 256}, id="title-too-long"),
        pytest.param({"title": "Task", "status": "blocked"}, id="invalid-status"),
        pytest.param({"title": "Task", "priority": "urgent"}, id="invalid-priority"),
        pytest.param(
            {"title": "Task", "due_date": "not-a-date"},
            id="invalid-datetime",
        ),
        pytest.param({"title": "Task", "id": 9}, id="client-id"),
        pytest.param(
            {"title": "Task", "created_at": "2026-01-01T00:00:00Z"},
            id="client-created-at",
        ),
        pytest.param(
            {"title": "Task", "updated_at": "2026-01-01T00:00:00Z"},
            id="client-updated-at",
        ),
    ],
)
def test_create_rejects_invalid_payloads(
    client: TestClient, payload: dict[str, object]
) -> None:
    response = client.post("/tasks", json=payload)
    assert response.status_code == 422


def test_task_filters_pagination_and_stable_order(client: TestClient) -> None:
    tasks = [
        _create_task(
            client, {"title": "Alpha", "status": "pending", "priority": "medium"}
        ),
        _create_task(
            client, {"title": "Beta", "status": "pending", "priority": "high"}
        ),
        _create_task(
            client, {"title": "Gamma", "status": "completed", "priority": "high"}
        ),
        _create_task(
            client, {"title": "Delta", "status": "pending", "priority": "low"}
        ),
    ]
    ids = [task["id"] for task in tasks]

    all_tasks = client.get("/tasks")
    assert all_tasks.status_code == 200
    assert [task["id"] for task in all_tasks.json()] == ids

    pending = client.get("/tasks", params={"status": "pending"})
    assert [task["id"] for task in pending.json()] == [ids[0], ids[1], ids[3]]

    high_priority = client.get("/tasks", params={"priority": "high"})
    assert [task["id"] for task in high_priority.json()] == [ids[1], ids[2]]

    combined = client.get(
        "/tasks", params={"status": "pending", "priority": "high"}
    )
    assert [task["id"] for task in combined.json()] == [ids[1]]

    page = client.get("/tasks", params={"skip": 1, "limit": 2})
    assert [task["id"] for task in page.json()] == ids[1:3]

    no_matches = client.get(
        "/tasks", params={"status": "completed", "priority": "low"}
    )
    assert no_matches.status_code == 200
    assert no_matches.json() == []


@pytest.mark.parametrize(
    "params",
    [
        pytest.param({"skip": -1}, id="negative-skip"),
        pytest.param({"limit": 0}, id="zero-limit"),
        pytest.param({"limit": 101}, id="limit-over-maximum"),
        pytest.param({"status": "blocked"}, id="invalid-status"),
        pytest.param({"priority": "urgent"}, id="invalid-priority"),
    ],
)
def test_list_rejects_invalid_query_parameters(
    client: TestClient, params: dict[str, object]
) -> None:
    response = client.get("/tasks", params=params)
    assert response.status_code == 422


def test_get_task_by_id_and_missing_task(client: TestClient) -> None:
    task = _create_task(client, {"title": "Find me"})

    existing = client.get(f"/tasks/{task['id']}")
    assert existing.status_code == 200
    assert existing.json()["id"] == task["id"]

    missing = client.get(f"/tasks/{task['id'] + 1000}")
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Task not found"}


@pytest.mark.parametrize("task_id", ["0", "-1", "not-an-integer"])
def test_get_task_rejects_invalid_path_ids(
    client: TestClient, task_id: str
) -> None:
    response = client.get(f"/tasks/{task_id}")
    assert response.status_code == 422


def test_put_updates_task_and_timestamps(client: TestClient) -> None:
    original = _create_task(
        client,
        {
            "title": "Before",
            "description": "Existing description",
            "due_date": "2026-12-10T10:00:00Z",
        },
    )
    assert original["description"] == "Existing description"
    assert original["due_date"] == "2026-12-10T10:00:00Z"
    sleep(0.02)

    response = client.put(
        f"/tasks/{original['id']}",
        json={
            "title": "After",
            "status": "in_progress",
            "priority": "high",
        },
    )
    assert response.status_code == 200
    updated = response.json()
    assert updated["title"] == "After"
    assert updated["status"] == "in_progress"
    assert updated["priority"] == "high"
    assert updated["description"] is None
    assert updated["due_date"] is None
    assert updated["created_at"] == original["created_at"]
    assert _as_datetime(updated["updated_at"]) > _as_datetime(
        original["updated_at"]
    )


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"title": "Title only"}, id="missing-status-priority"),
        pytest.param(
            {"status": "pending", "priority": "low"},
            id="missing-title",
        ),
        pytest.param(
            {"title": "Title", "status": "pending"},
            id="missing-priority",
        ),
        pytest.param(
            {"title": "Title", "priority": "low"},
            id="missing-status",
        ),
        pytest.param(
            {"title": "Task", "status": "blocked", "priority": "low"},
            id="invalid-status",
        ),
    ],
)
def test_put_rejects_invalid_payloads(
    client: TestClient, payload: dict[str, object]
) -> None:
    task = _create_task(client, {"title": "Existing"})
    response = client.put(f"/tasks/{task['id']}", json=payload)
    assert response.status_code == 422


def test_put_missing_task_returns_404(client: TestClient) -> None:
    response = client.put(
        "/tasks/9999",
        json={"title": "Missing", "status": "pending", "priority": "low"},
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "Task not found"}


def test_delete_returns_empty_204_and_missing_task_returns_404(
    client: TestClient,
) -> None:
    task = _create_task(client, {"title": "Delete me"})

    deleted = client.delete(f"/tasks/{task['id']}")
    assert deleted.status_code == 204
    assert deleted.content == b""
    assert client.get(f"/tasks/{task['id']}").status_code == 404
    assert client.delete(f"/tasks/{task['id']}").status_code == 404


def test_database_error_returns_generic_500(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    private_detail = "private database connection detail"

    def fail_create_task(db: Session, data: TaskCreate, user_id: int) -> Task:
        raise SQLAlchemyError(private_detail)

    monkeypatch.setattr(
        task_routes, "repository_create_task", fail_create_task
    )
    response = client.post("/tasks", json={"title": "Failure case"})

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert private_detail not in response.text