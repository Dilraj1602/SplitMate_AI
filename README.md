# SplitMate AI

See [AI integrations](docs/AI_INTEGRATIONS.md) for LangGraph, Langfuse, MCP and A2A configuration and current capabilities.

SplitMate AI helps a group record shared expenses, split costs, track who owes whom, and record settlements. It includes email based account verification and an optional AI assistant for expense workflows.

## What is in the project?

- **Frontend:** React, TypeScript, and Vite. It provides account, group, expense, balance, settlement, notification, profile, and AI screens.
- **API:** FastAPI and SQLAlchemy. The API enforces authentication, group membership, expense rules, and settlement permissions.
- **Database:** PostgreSQL. SQLAlchemy models describe the application data; Alembic migrations create and update the database schema.
- **Background work:** the API process polls for recurring expense reminders and occurrences.

The main features are account registration and email OTP verification, groups and invitations, expense splits, balances, settlement proposals, recurring autopays, activity and notifications, profile settings, and the optional AI assistant. The assistant routes greetings, documentation questions, group and financial tasks, and out-of-scope questions to agents with separate personas. Persona instructions are stored in [backend/app/agents/personas.yaml](backend/app/agents/personas.yaml) and validated at startup; routing and executable capabilities remain code-owned. It can create groups, prepares financial changes for confirmation, uses recent conversation context, and supports a user-controlled preferred group. Product help uses cached BM25 retrieval over project documentation.

## Repository map

```text
backend/app/       FastAPI routes, models, schemas, and business services
backend/migrations Alembic schema history
backend/tests/     Backend API and service tests
frontend/src/      React application and API client
frontend/tests/llm Playwright smoke test for the live LLM API
compose.yaml       Local PostgreSQL, migration, API, and frontend services
docs/              Project notes and API regression checklist
```

## Run the full project with Docker

### Requirements

- Docker Desktop on Windows or macOS, or Docker Engine with the Compose plugin on Linux
- Docker must be running before you use Compose

From the repository root, start the whole application with:

```powershell
docker compose up
```

Compose builds the API and frontend images, waits for PostgreSQL to become healthy, applies Alembic migrations, and then starts the API and frontend. The first run downloads the base images and dependencies, so it can take several minutes. Keep this terminal open to see startup logs.

Open these local addresses after the services start:

| Service | Address |
|---|---|
| Web application | <http://localhost:5173> |
| API documentation | <http://localhost:8000/docs> |
| API liveness | <http://localhost:8000/health> |
| API database readiness | <http://localhost:8000/ready> |
| PostgreSQL for host database tools | `localhost:5433` |

The frontend development server proxies `/api` requests to the API container. PostgreSQL listens on port `5432` inside Docker and is published on host port `5433` by default. This avoids the common Windows port `5432` conflict while keeping the container's standard PostgreSQL port unchanged. The database files persist in the `splitmate_postgres_data` Docker volume.

To run the stack in the background, add `-d`:

```powershell
docker compose up -d
```

View service status and logs with:

```powershell
docker compose ps
docker compose logs -f api frontend postgres migrate
```

Stop the services and preserve the database with `docker compose down`. To delete the local database and all its stored data, use `docker compose down -v` only when you intend to reset it.

### Docker troubleshooting

**Docker API pipe or daemon not found:** start Docker Desktop, wait until its engine reports that it is running, then retry `docker compose up`.

**A port is already in use:** the defaults are web `5173`, API `8000`, and PostgreSQL `5433`. Change the relevant host port in `.env` using `FRONTEND_HOST_PORT`, `API_HOST_PORT`, or `POSTGRES_HOST_PORT`, then rerun Compose. For example, set `POSTGRES_HOST_PORT=5434` if host port `5433` is also unavailable. The API-to-database connection uses Docker's internal network and remains on PostgreSQL port `5432`.

**You changed Python or npm dependencies:** rebuild the images and restart:

```powershell
docker compose up --build
```

Source code is mounted into the development containers, so ordinary backend and frontend code edits reload without rebuilding.

## Run locally with `uv sync`

This option runs PostgreSQL in Docker and runs the API and frontend directly on your computer. It is useful when developing with local Python and Node tools.

### Requirements

- Python 3.13 or newer
- [`uv`](https://docs.astral.sh/uv/)
- Node.js and npm
- Docker running for PostgreSQL

From the repository root, install the Python dependencies:

```powershell
uv sync
```

Create `.env` from the example if you do not already have one:

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

For the local Python API, set this value in `.env` (especially if you already had an older `.env` using port `5432`):

```dotenv
DATABASE_URL=postgresql+psycopg://splitmate_app:splitmate_local_dev@localhost:5433/splitmate_ai
```

Start the database and apply its schema:

```powershell
docker compose up -d postgres
uv run alembic -c backend/alembic.ini upgrade head
```

Start the API in one terminal:

```powershell
uv run uvicorn backend.app.main:app --reload
```

Install frontend packages once and start Vite in another terminal:

```powershell
cd frontend
npm ci
npm run dev
```

Vite prints the frontend URL. The default local API base URL is `http://127.0.0.1:8000`.

## Environment settings

The full Docker stack starts with development defaults; a root `.env` file is optional for starting the containers. Create one from `.env.example` when you want to customize settings. Compose uses `DATABASE_URL_DOCKER` for the API container, where the database hostname is `postgres`; local `uv` development uses `DATABASE_URL`, where the database hostname is `localhost`.

For real registration and password recovery emails, configure `BREVO_API_KEY` and a verified `BREVO_SENDER_EMAIL`. Never put provider credentials in frontend environment variables. The AI assistant requires a separately running Ollama service and an available model; by default, Docker tries to reach Ollama on the host at `host.docker.internal:11434`. The rest of the application can run when email or Ollama is not configured, but those integrations will be unavailable.

The Docker-specific Ollama address is configured with `OLLAMA_BASE_URL_DOCKER`. This avoids a common mistake where `OLLAMA_BASE_URL=http://localhost:11434` from a host `.env` makes the API container look for Ollama inside itself. For local `uv` development, continue to use `OLLAMA_BASE_URL=http://localhost:11434`.

AI memory is deliberately user-controlled. `GET /api/v1/ai/memory` reads the saved preferred group, `PATCH` sets it (send `preferred_group_id: null` to clear it), and `DELETE` clears it. The API verifies that the group is active and that the user is an active member. The assistant also uses the most recent eight conversation turns as short-term context. See [AI help and retrieval details](docs/AI_HELP.md).

Use a random `SECRET_KEY` of at least 32 characters for local development and a separately managed secret for production. Do not commit `.env` or use the example development credentials outside a local environment.

## Database and migrations

Alembic is the source of truth for schema changes. On Docker startup, the `migrate` service applies `alembic upgrade head` before the API starts. In local development, run that command after starting PostgreSQL and whenever you pull a schema change.

To inspect migration state:

```powershell
uv run alembic -c backend/alembic.ini current
uv run alembic -c backend/alembic.ini heads
```

When adding a database feature, update the SQLAlchemy model and add a reviewed Alembic revision. Do not use `create_all()` to initialize the application database, edit `local_schema.sql` as a migration, or remove the database volume to apply a schema update.

## Tests and checks

Backend tests use isolated SQLite databases and mocked email delivery. They do not replace checks against Docker PostgreSQL. The manual endpoint-by-endpoint regression plan is in [docs/API_TEST_CASES.md](docs/API_TEST_CASES.md).

Run backend tests from the repository root:

```powershell
uv run pytest -q
```

Run frontend checks from `frontend/`:

```powershell
npm run build
npm run lint
npm run typecheck
npm run test
```

### Check the live LLM with Playwright

The Playwright smoke test calls the authenticated AI status and chat endpoints. It requires the API and PostgreSQL to be running, Ollama to be reachable with the configured model installed, and a **verified dedicated test account**. The chat check writes one conversation to that account's history. It does not require a browser download because it exercises the API directly.

From `frontend/`, set the test account credentials in the current PowerShell session and run:

```powershell
$env:LLM_API_BASE_URL = "http://127.0.0.1:8000"
$env:LLM_TEST_EMAIL = "your-verified-test-account@example.com"
$env:LLM_TEST_PASSWORD = "your-test-account-password"
npm run test:llm
```

The test fails if authentication, model availability, or an actual chat completion fails. If credentials are not set, Playwright reports the test as skipped. See [the LLM Playwright test](frontend/tests/llm/llm.spec.ts).

## License and project status

SplitMate AI is under active development. Confirmed behavior and remaining coverage gaps are recorded in the API regression checklist and project notes in `docs/`.
