# AGENTS.md - Agent Instructions for fastDeploy

## Project Overview

fastDeploy is a deployment automation platform: technical and non-technical users deploy web
applications via API or web interface, with real-time progress over WebSockets for registered
service scripts (including Ansible or pyinfra jobs).

- **Backend**: FastAPI with async PostgreSQL (asyncpg/SQLAlchemy), src layout (`src/deploy/`);
  imports stay `from deploy... import ...` (not `src.deploy`)
- **Frontend**: Vue.js 3 with Vite in `frontend/`
- **Docs**: MkDocs with Material theme (`docs/`, `mkdocs.yml`)
- **Tests**: pytest (Python), Vitest and a Playwright browser check (frontend)
- **Build backend**: `uv_build`
- **CLI**: `commands.py` (Typer) keeps the administrative commands (`createuser`, `syncservices`,
  service tokens, password checks, `upgrade-history-indexes`); the justfile is the entry point
  for everything else
- **Installing fastDeploy itself**: run `just deploy-one fastdeploy` from ops-control (pyinfra
  service in ops-deploy). See the [deployment guide](docs/deployment.md#installing-fastdeploy).

## Setup

- Python 3.11.5+ (fully compatible with Python 3.15; production runs 3.15.3), `uv` for packages
- PostgreSQL with a separate test database (`deploy_test`)
- Node.js with npm for the frontend
- First time: `just install`, `just db-init`, then `just db-start` (separate terminal), then `just db-create`

## Commands

```bash
just test                       # Python (pytest, needs PostgreSQL) and frontend (Vitest)
just test-python                # Python only; pass pytest arguments, e.g. just test-python tests/unit
just test-js                    # Vitest only
just lint                       # ruff check + format --check (src/deploy tests)
just lint-fix
just typecheck                  # PYTHONPATH=src uv run mypy src/deploy
just dev                        # honcho runs the Procfile: PostgreSQL, uvicorn, Vite, MkDocs
just dev-backend                # without Vite and MkDocs
just cleanup                    # kill leftover dev processes
```

Individual processes (see `Procfile`):

```bash
postgres -D databases/postgres
PYTHONPATH=src uvicorn deploy.entrypoints.fastapi_app:app --reload
cd frontend && npm run dev
mkdocs serve -a 127.0.0.1:8001
```

The Vite development server serves the interface at `/`; the production build is served by
fastDeploy below `/static/` (see `frontend/README.md`, "Addresses, reloads and bookmarks").

CI (`.github/workflows/ci.yml`, manual `workflow_dispatch` only) runs `just lint`,
`just typecheck`, `just test-python`, the frontend tests/build/browser check and dependency
audits. It never deploys.

## Code Style

- `ruff` for linting and formatting (`ruff.toml`), line length 119; the justfile pins ruff
  (`uvx ruff@0.14.0`), keep it in sync with `.pre-commit-config.yaml`
- Type hints for all new code; async patterns throughout (FastAPI, SQLAlchemy, asyncpg)
- Pydantic v2 patterns (`ConfigDict`, `model_dump`, ...)
- pre-commit hooks (`.pre-commit-config.yaml`): standard hooks, ruff, and a local mypy hook that
  runs `just typecheck` (needs `just` and `uv` on `PATH`). Install with `just pre-commit-install`.

## Testing

- `asyncio_mode = "strict"`: mark async tests with `@pytest.mark.asyncio`; use pytest-asyncio
  fixtures with explicit `loop_scope`
- Do not wait with fixed sleeps or short real timeouts; use the fixtures described in
  `docs/cli.md` ("Running Tests")
- Database tests use rollback fixtures for isolation, on tables created once per run and emptied
  for each test (`changes_schema` marks tests that alter them); pytest-env sets a default
  `DATABASE_URL` (`postgresql+asyncpg:///deploy_test`)
- Layout: `tests/unit/`, `tests/integration/`, `tests/e2e/` (API), `frontend/tests/` (Vitest),
  `frontend/browser-tests/` (Playwright)

## Code Map

- Routers: `src/deploy/entrypoints/routers/`; app: `src/deploy/entrypoints/fastapi_app.py`
- Domain models: `src/deploy/domain/model.py`; commands/events: `src/deploy/domain/commands.py`,
  `src/deploy/domain/events.py`
- Handlers and message bus: `src/deploy/service_layer/handlers.py`, `messagebus.py`; Unit of Work
  for database sessions; OAuth2 dependencies for authentication
- WebSocket connection manager: `src/deploy/adapters/websocket.py` (authentication required)
- Database schema: no migration framework. Tables come from the SQLAlchemy metadata in
  `src/deploy/adapters/orm.py`; changes to existing databases need an explicit step
  (e.g. `commands.py upgrade-history-indexes`, see `docs/cli.md`).

### Adding a New Service

A service is a directory below the services root (setting `SERVICES_ROOT`, default `services`)
with a `config.json` (name, description, `deploy_script`, optional `steps`) and its deploy
script, which prints one JSON status line per step. `services_development/` holds examples for
local development (`dummy`, `dummy_failure`, ...); point `SERVICES_ROOT` at it and run
`commands.py syncservices`. Production services are runners that ops-control installs and
registers (`just register-one <name>`), not files in this repository. See
[Service Registration](docs/deployment.md#service-registration).

## Security

- JWT tokens for API authentication (OAuth2 password flow for users), service tokens for
  automated deployments, deployment tokens for deployment operations
- Everything requires authentication except login (`POST /token`), the liveness probe
  (`/livez`), `/frontend-config`, the API docs (`/docs`, `/openapi.json`) and the static frontend
- fastDeploy stores no SSH keys and passes no SSH agent to deploy scripts; they use the SSH
  configuration of `SUDO_USER`. Never expose or log SSH keys, tokens or other credentials.

## Troubleshooting

1. Test failures: is the PostgreSQL test database running?
2. WebSocket issues: check authentication tokens
3. Deployment failures: review the deploy script's step output
4. API docs at `/docs`; `ipdb` is in the dev dependencies

## Working Rules

- Trunk-based development on `main`: commit to `main` or merge short-lived branches created
  from `main` back quickly.
- Write descriptive commit messages; include issue numbers when applicable. Run the pre-commit
  hooks before pushing.
- Follow existing patterns; write tests for new functionality; update documentation for API
  changes; handle errors with proper logging.
- Reviews: check security implications, tests, async correctness, error handling.
- **Before committing**, only commit when:
  1. All tests pass (`just test` or `just test-python`) - always run the tests before committing
  2. mypy shows no errors (`just typecheck`)
  3. ruff passes (`just lint`)
- If there are pre-existing issues, fix them before adding new code.
- For questions about the deployment infrastructure or architecture decisions, consult the
  project maintainer.
