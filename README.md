# Task Management API

A REST API for managing personal tasks. Users register and sign in, then create, list, filter, update, and delete only their own tasks.

## Features

- Task CRUD with status, priority, optional description, and due date.
- Status and priority filters, stable ordering, and bounded pagination.
- Registration and login with Argon2id password hashing.
- HS256 JWT authentication and user-specific task ownership.
- SQLAlchemy ORM, SQLite foreign keys, and Alembic migrations.
- Pydantic request/response validation and automated tests using isolated databases.

## Technology

| Technology | Purpose |
|---|---|
| Python | Application language |
| FastAPI and Uvicorn | HTTP API, dependency injection, OpenAPI and local server |
| Pydantic | Request validation and response serialization |
| SQLAlchemy | Typed ORM, database engine, sessions and repository operations |
| SQLite | Local relational database for this assessment |
| Alembic | Versioned database schema changes |
| PyJWT | HS256 token creation and validation |
| pwdlib with Argon2 | Password hashing and verification |
| Pytest and HTTPX | Isolated automated API and regression tests |

Dependency versions are pinned in `requirements.txt`. Use Python 3.11 or newer for the current pinned stack; the project has been verified with Python 3.12.10.

## Architecture

```mermaid
flowchart LR
    Client -->|HTTP / Bearer token| FastAPI
    FastAPI --> Schemas[Pydantic schemas]
    FastAPI --> Auth[Authentication dependency]
    Auth --> Security[JWT and password security]
    FastAPI --> Repositories[Repositories]
    Repositories --> ORM[SQLAlchemy ORM]
    ORM --> SQLite[(SQLite)]
    Alembic --> SQLite
```

### Project structure

```text
task-management-api/
├── alembic/                 # Migration environment and versioned migrations
├── app/
│   ├── core/                # Settings, email normalization, and security
│   ├── dependencies/        # Authentication and database dependencies
│   ├── models/              # SQLAlchemy User and Task models
│   ├── repositories/        # Database operations and ownership-scoped queries
│   ├── routers/             # Authentication and task endpoints
│   ├── schemas/             # Pydantic request and response models
│   ├── database.py          # Engine, SessionLocal, Base, and get_db
│   └── main.py              # FastAPI app, health route, and startup checks
├── tests/                   # Auth, task, migration, and regression tests
├── .env.example             # Safe configuration template
├── alembic.ini
├── requirements.txt
└── README.md
```

## Data model

```mermaid
erDiagram
    USER ||--o{ TASK : owns
    USER {
        int id PK
        string email UK
        string hashed_password
        bool is_active
        datetime created_at
        datetime updated_at
    }
    TASK {
        int id PK
        int user_id FK
        string title
        text description
        string status
        string priority
        datetime due_date
        datetime created_at
        datetime updated_at
    }
```

Each user can own multiple tasks. `tasks.user_id` is non-null and references `users.id`; the database uses `ON DELETE RESTRICT` so a user with tasks cannot be deleted accidentally. Task reads and writes are scoped to the authenticated user in repository queries.

| Task field | Storage | Rules |
|---|---|---|
| `id` | Integer | Auto-generated primary key |
| `title` | `VARCHAR(255)` | Required, trimmed, nonblank, maximum 255 characters |
| `description` | Text | Optional |
| `status` | Enum-like string | `pending`, `in_progress`, or `completed`; defaults to `pending` |
| `priority` | Enum-like string | `low`, `medium`, or `high`; defaults to `medium` |
| `due_date` | Datetime | Optional |
| `created_at` | Datetime | UTC creation timestamp |
| `updated_at` | Datetime | UTC timestamp updated on ORM changes |
| `user_id` | Integer foreign key | Required owner; not accepted from task request bodies |

SQLite does not have a native Enum or enforce a `VARCHAR` length by itself. Enum and title rules are additionally represented as database CHECK constraints. SQLite also does not retain timezone metadata in a datetime column: the application stores naive UTC values, normalizes aware inputs to UTC, and serializes API timestamps with UTC (`Z`) semantics.

## Setup on Windows PowerShell

Run commands from the `task-management-api` project root.

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

If activating the environment is unavailable, use its interpreter directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### Environment configuration

Create a local environment file and generate a unique 32-byte (64 hexadecimal character) HS256 key:

```powershell
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
```

Edit `.env` and replace `JWT_SECRET_KEY` with the generated value. Keep `.env` private and do not commit or share the key. The template contains:

```dotenv
DATABASE_URL=sqlite:///./tasks.db
JWT_SECRET_KEY=REPLACE_WITH_GENERATED_SECRET
JWT_ALGORITHM=HS256
JWT_ACCESS_TOKEN_EXPIRE_MINUTES=30
JWT_ISSUER=task-management-api
JWT_AUDIENCE=task-management-api-client
```

The application rejects the placeholder key. The default database path resolves to `tasks.db` under the project root. The configured token lifetime is 30 minutes by default.

## Database migrations and startup

The application does not create or alter tables with `create_all()` at startup. Startup checks that the database is already at the Alembic head revision.

For a **fresh database**, first configure `.env`, then run:

```powershell
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic current
.\.venv\Scripts\python.exe -m alembic heads
```

For an **existing database with ownerless tasks**, do not apply the ownership migration without an explicit mapping for every existing task. The migration rejects missing, unknown, duplicate, or invalid task/user IDs and does not choose an owner automatically. Back up the database, determine and approve the intended mapping, then pass it at migration time:

```powershell
.\.venv\Scripts\python.exe -m alembic -x "task_owner_map=<task_id>:<user_id>,<task_id>:<user_id>" upgrade head
```

Replace the placeholders with the approved mappings for that database. Do not copy this example literally. Fresh databases with no tasks need no mapping. The migration requires an online database check.

Start the API after migrations:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

- Swagger UI: <http://127.0.0.1:8000/docs>
- OpenAPI JSON: <http://127.0.0.1:8000/openapi.json>
- Public health check: <http://127.0.0.1:8000/health>

## API reference

All task endpoints require a valid Bearer access token. `/health` is public.

| Method | Path | Success | Purpose |
|---|---|---:|---|
| GET | `/health` | 200 | Liveness response |
| POST | `/auth/register` | 201 | Register a user |
| POST | `/auth/login` | 200 | Obtain an access token; form `username` is the email |
| GET | `/auth/me` | 200 | Return the authenticated user's public profile |
| POST | `/tasks` | 201 | Create a task for the authenticated user |
| GET | `/tasks` | 200 | List only the authenticated user's tasks |
| GET | `/tasks/{task_id}` | 200 | Get an owned task |
| PUT | `/tasks/{task_id}` | 200 | Fully replace editable fields of an owned task |
| DELETE | `/tasks/{task_id}` | 204 | Delete an owned task; empty response |

Common errors: `401` missing/invalid authentication or credentials, `404` missing or non-owned task, `409` duplicate registration email, `422` invalid request, and `500` unexpected internal/database failure. Cross-user task access returns `404` to avoid disclosing another user's records. Authentication validation errors use sanitized field locations, allowlisted codes, and static messages.

### Register and log in

Registration requires a valid email and a non-whitespace password of 12–128 characters. Replace the example password with a unique value; do not use a real password in shared documentation or source control.

```powershell
$securePassword = Read-Host -Prompt "Enter a unique password (at least 12 characters)" -AsSecureString
$credential = New-Object System.Management.Automation.PSCredential `
    -ArgumentList 'unused', $securePassword
$password = $credential.GetNetworkCredential().Password
$registration = @{
    email = "you@example.com"
    password = $password
} | ConvertTo-Json
Invoke-RestMethod -Method Post `
    -Uri "http://127.0.0.1:8000/auth/register" `
    -ContentType "application/json" -Body $registration
```

Login uses OAuth2 form fields. The `username` value is the email address:

```powershell
$login = Invoke-RestMethod -Method Post `
    -Uri "http://127.0.0.1:8000/auth/login" `
    -ContentType "application/x-www-form-urlencoded" `
    -Body @{ username = "you@example.com"; password = $password }
$token = $login.access_token
$headers = @{ Authorization = "Bearer $token" }
Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:8000/auth/me" -Headers $headers
```

Passwords are stored as Argon2id hashes and are never included in public user responses. Login returns a short-lived HS256 token containing a string user ID and validated expiration, issued-at, issuer, and audience claims. Send it as `Authorization: Bearer <access-token>`.

### Task CRUD, filtering, and pagination

Create a task; status and priority default to `pending` and `medium`:

```powershell
$task = @{
    title = "Prepare weekly report"
    description = "Summarize project progress"
    priority = "high"
    due_date = "2027-01-15T10:00:00Z"
} | ConvertTo-Json
$created = Invoke-RestMethod -Method Post `
    -Uri "http://127.0.0.1:8000/tasks" `
    -Headers $headers -ContentType "application/json" -Body $task
$taskId = $created.id
```

List/filter/paginate and retrieve:

```powershell
Invoke-RestMethod -Method Get `
    -Uri "http://127.0.0.1:8000/tasks?status=pending&priority=high&skip=0&limit=10" `
    -Headers $headers
Invoke-RestMethod -Method Get `
    -Uri "http://127.0.0.1:8000/tasks/$taskId" -Headers $headers
```

`skip` defaults to `0` and must be nonnegative. `limit` defaults to `10` and must be between `1` and `100`. Ownership filtering is applied before pagination. No matching tasks returns an empty list.

PUT is a full replacement: provide the required `title`, `status`, and `priority`. Omitted optional fields are cleared to `null`.

```powershell
$replacement = @{
    title = "Prepare final weekly report"
    description = $null
    status = "in_progress"
    priority = "high"
    due_date = $null
} | ConvertTo-Json
Invoke-RestMethod -Method Put `
    -Uri "http://127.0.0.1:8000/tasks/$taskId" `
    -Headers $headers -ContentType "application/json" -Body $replacement
```

DELETE returns an empty `204`; a subsequent GET by the same owner returns `404`. The ID and creation timestamp are not client-editable. Extra fields such as `user_id` are rejected.

### Two-user authorization check

1. Register two distinct users and obtain a token for each.
2. With User A's token, create a task and note its returned ID.
3. Use User B's token to list tasks; User A's task must not appear.
4. With User B's token, GET, PUT, and DELETE User A's task ID; each must return `404`.
5. With User A's token, GET the task successfully, then delete it and verify a later GET returns `404`.

## Datetimes and validation

Incoming timezone-aware datetimes are converted to UTC. Naive datetimes are interpreted as UTC. SQLite stores naive UTC values because it does not preserve timezone metadata; API responses represent timestamps in UTC. `created_at` is set once and preserved; `updated_at` is refreshed by ORM updates.

Task request schemas reject extra fields, trim titles, enforce title length and nonblank content, and validate status/priority values. Database constraints provide additional protection for supported task invariants. Authentication validation responses are sanitized so they do not echo raw values or password input. SQLAlchemy engine parameters are hidden in logs.

## Automated tests and verification

Run the suite and dependency consistency check from the project root:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check
```

Tests use isolated temporary SQLite databases and synthetic credentials; task/authentication tests do not use the development database. The suite covers registration, login, JWT validation, sanitized errors, CRUD, ownership isolation, and fresh/legacy migration behavior.

Final review verification on Python 3.12.10: **201 passed, 0 failed** in 39.88 seconds. `pip check` reported `No broken requirements found.` Pytest emitted one non-blocking `StarletteDeprecationWarning`: Starlette's TestClient integration currently uses HTTPX and recommends `httpx2`; the warning was not suppressed and dependencies were not changed.

## Assessment coverage

The core assessment scope—Task ORM model, validation, CRUD, filtering, pagination, status codes, UTC handling, API documentation, and automated tests—is implemented. Authentication, user-specific ownership, and Alembic migrations are also implemented as additional capabilities. Docker packaging and public deployment are not included.

## Known limitations and security notes

- This assessment application is not claimed to be production-ready. Deploy behind HTTPS/TLS and apply deployment-specific hardening.
- There is no login/registration rate limiting, request-size limit, refresh-token flow, or token revocation. A valid access token remains usable until expiry or the user becomes unavailable/inactive.
- Plan JWT secret rotation and secure secret delivery for deployments; do not put production secrets in source control.
- SQLite is suitable for local assessment use, not high-concurrency deployment. Choose and test a production database before scaling.
- SQLite's built-in `lower()`/`NOCASE` behavior is not full Unicode case-folding. The API normalizes emails consistently, but the database CHECK/unique constraint does not independently enforce that normalization for direct SQL writes. Use the repository/API for writes; a future database design can enforce canonical email identity more strongly.
- SQLite `VARCHAR` lengths and timezone-aware datetime semantics differ from databases with native enforcement/types; validation and explicit UTC conversion are used here.
- Test output may include a non-blocking Starlette deprecation warning about the TestClient/HTTPX integration. Do not suppress it or bypass organizational security controls to resolve environment-specific package restrictions.

For a local assessment, keep `.env`, virtual environments, SQLite files/sidecars, and database backups out of version control; `.gitignore` includes these patterns.
