from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app.main as main_module
from app.core.security import decode_access_token
from app.models.task import Task
from app.models.user import User
from app.repositories.user_repository import get_user_by_email


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_task(
    client: TestClient,
    token: str,
    title: str,
    **fields: object,
) -> dict[str, Any]:
    response = client.post(
        "/tasks",
        headers=_headers(token),
        json={"title": title, **fields},
    )
    assert response.status_code == 201
    return response.json()


def test_owners_have_private_crud_and_foreign_access_is_not_found(
    client: TestClient,
    task_user_tokens: tuple[str, str],
) -> None:
    token_a, token_b = task_user_tokens
    task = _create_task(client, token_a, "User A task")
    task_id = task["id"]

    assert client.get(
        f"/tasks/{task_id}",
        headers=_headers(token_a),
    ).status_code == 200
    assert client.get(
        f"/tasks/{task_id}",
        headers=_headers(token_b),
    ).status_code == 404

    foreign_update = client.put(
        f"/tasks/{task_id}",
        headers=_headers(token_b),
        json={"title": "Attacker update", "status": "pending", "priority": "low"},
    )
    foreign_delete = client.delete(
        f"/tasks/{task_id}",
        headers=_headers(token_b),
    )
    assert foreign_update.status_code == 404
    assert foreign_delete.status_code == 404

    with Session(main_module.engine) as db:
        stored_task = db.get(Task, task_id)
        assert stored_task is not None
        assert stored_task.title == "User A task"

    owner_update = client.put(
        f"/tasks/{task_id}",
        headers=_headers(token_a),
        json={"title": "User A updated", "status": "in_progress", "priority": "high"},
    )
    assert owner_update.status_code == 200
    assert owner_update.json()["title"] == "User A updated"
    assert client.delete(
        f"/tasks/{task_id}",
        headers=_headers(token_a),
    ).status_code == 204
    assert client.get(
        f"/tasks/{task_id}",
        headers=_headers(token_a),
    ).status_code == 404


def test_lists_filters_and_pagination_are_scoped_before_paging(
    client: TestClient,
    task_user_tokens: tuple[str, str],
) -> None:
    token_a, token_b = task_user_tokens
    first_a = _create_task(
        client,
        token_a,
        "A pending high",
        status="pending",
        priority="high",
    )
    first_b = _create_task(
        client,
        token_b,
        "B pending high",
        status="pending",
        priority="high",
    )
    second_a = _create_task(
        client,
        token_a,
        "A pending low",
        status="pending",
        priority="low",
    )
    second_b = _create_task(
        client,
        token_b,
        "B completed",
        status="completed",
        priority="high",
    )
    third_a = _create_task(
        client,
        token_a,
        "A completed high",
        status="completed",
        priority="high",
    )

    all_a = client.get("/tasks", headers=_headers(token_a)).json()
    assert [task["id"] for task in all_a] == [
        first_a["id"],
        second_a["id"],
        third_a["id"],
    ]
    assert client.get(
        "/tasks",
        headers=_headers(token_a),
        params={"skip": 1, "limit": 1},
    ).json()[0]["id"] == second_a["id"]
    assert [
        task["id"]
        for task in client.get(
            "/tasks",
            headers=_headers(token_a),
            params={"status": "pending", "priority": "high"},
        ).json()
    ] == [first_a["id"]]
    all_b = client.get("/tasks", headers=_headers(token_b)).json()
    assert [task["id"] for task in all_b] == [first_b["id"], second_b["id"]]


def test_all_task_endpoints_require_valid_authentication(
    client: TestClient,
    task_user_tokens: tuple[str, str],
) -> None:
    task = _create_task(client, task_user_tokens[0], "Protected task")
    task_id = task["id"]
    request_cases = (
        ("post", "/tasks", {"json": {"title": "Unauthenticated"}}),
        ("get", "/tasks", {}),
        ("get", f"/tasks/{task_id}", {}),
        (
            "put",
            f"/tasks/{task_id}",
            {"json": {"title": "Unauthorized", "status": "pending", "priority": "low"}},
        ),
        ("delete", f"/tasks/{task_id}", {}),
    )

    for authorization in (None, "Bearer invalid-token"):
        headers = {} if authorization is None else {"Authorization": authorization}
        for method, path, kwargs in request_cases:
            response = getattr(client, method)(path, headers=headers, **kwargs)
            assert response.status_code == 401
            assert response.headers["www-authenticate"] == "Bearer"


def test_client_cannot_supply_or_change_task_owner(
    client: TestClient,
    task_user_tokens: tuple[str, str],
) -> None:
    token_a, token_b = task_user_tokens
    create_response = client.post(
        "/tasks",
        headers=_headers(token_a),
        json={"title": "Owner is server-selected", "user_id": 2},
    )
    assert create_response.status_code == 422

    task = _create_task(client, token_a, "Protected owner")
    update_response = client.put(
        f"/tasks/{task['id']}",
        headers=_headers(token_a),
        json={
            "title": "Attempt to reassign",
            "status": "pending",
            "priority": "low",
            "user_id": 2,
        },
    )
    assert update_response.status_code == 422

    assert client.get(
        f"/tasks/{task['id']}",
        headers=_headers(token_b),
    ).status_code == 404
    assert client.get(
        f"/tasks/{task['id']}",
        headers=_headers(token_a),
    ).json()["title"] == "Protected owner"


def test_user_deletion_cannot_cascade_to_owned_tasks(
    client: TestClient,
    task_user_tokens: tuple[str, str],
) -> None:
    token_a = task_user_tokens[0]
    task = _create_task(client, token_a, "Must survive user delete")
    user_id = decode_access_token(token_a, main_module.get_settings())

    with Session(main_module.engine) as db:
        user = db.get(User, user_id)
        assert user is not None
        db.delete(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
        else:
            raise AssertionError("Database allowed deleting a user with owned tasks")

        assert db.get(Task, task["id"]) is not None
        assert get_user_by_email(db, "task-owner-a@example.com") is not None


def test_sqlite_foreign_key_enforcement_is_enabled(
    client: TestClient,
) -> None:
    with main_module.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
