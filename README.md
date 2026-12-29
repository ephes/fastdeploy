# fastDeploy

A deployment automation platform that enables both technical and non-technical users to deploy web applications via API or web interface. Registered services can run scripts or Ansible playbooks and report progress over WebSockets.

To install or update FastDeploy itself, run `just deploy-one fastdeploy` from the ops-control checkout. It applies the pyinfra service defined in ops-deploy. See the [FastDeploy deployment guide](docs/deployment.md#installing-fastdeploy).

## 📚 Full Documentation

**[Read the full documentation on Read the Docs](https://fastdeploy-ephes.readthedocs.io/en/latest/)**

## Requirements

- Python 3.11.5+ (fully compatible with Python 3.15; production runs 3.15.3)
- PostgreSQL
- Node.js and npm (for the web interface)
- uv (for Python package management)
- just (task runner; the mypy pre-commit hook runs `just typecheck`, so `just` and `uv` must be on `PATH`)

## Quick Start

fastDeploy is not published on PyPI. The package called `fastdeploy` there is a different project, so
work with a checkout of this repository.

The PostgreSQL programs `initdb`, `postgres`, `psql` and `pg_dump` must be on `PATH`. Homebrew's versioned
packages and Debian keep them elsewhere; with Homebrew, for example, run
`export PATH="$(brew --prefix postgresql@17)/bin:$PATH"` in every terminal you use.

The commands are for bash and zsh; fish users can start `bash` first. In zsh, the macOS default, run
`setopt interactivecomments` in every new terminal: without it, pasted `# comments` become arguments and
commands fail.

```shell
git clone https://github.com/ephes/fastdeploy.git
cd fastdeploy
just install
source .venv/bin/activate
(cd frontend && npm ci && npm run build)
```

Write the settings for local development with the example services and create the database directory:

```shell
cat >> .env <<EOF
SECRET_KEY=$(openssl rand -hex 32)
PATH_FOR_DEPLOY="$PATH"
ORIGINS='["http://localhost:5173"]'
SERVICES_ROOT=services_development
SERVICE_TOKEN_ADMIN_USERS='["$USER"]'
SUDO_USER=$USER
EOF
just db-init
```

Start PostgreSQL in a second terminal and leave it running:

```shell
cd fastdeploy
just db-start
```

Back in the first terminal, create the databases and your user. Accept the suggested user
name: `.env` makes it an administrator, and only administrators can start deployments in the
web interface.

```shell
just db-create
just createuser
```

Then load the example services, generate the API description for the documentation and start everything:

```shell
just syncservices
just docs-openapi
just dev
```

Open <http://localhost:5173>, log in, choose **Services** and deploy `dummy`: its steps appear
one after the other. <http://localhost:8000> shows the interface built above, as an installed
fastDeploy does, and <http://localhost:8001> the documentation.

`SUDO_USER=$USER` runs the deploy scripts as yourself; your account must be allowed to use `sudo`,
which then asks for no password. If a deployment fails with `deploy script exited with code 1`,
see [Troubleshooting](docs/deployment.md#troubleshooting).

### Without just

`just install` and the `db-*` recipes run these commands. Create `.env` as above before
`commands.py`; it needs the settings. Any Python from 3.11 works, and `commands.py createuser` also
creates the tables.

```shell
uv venv -p python3.15
source .venv/bin/activate
uv sync
initdb databases/postgres
postgres -D databases/postgres
```

PostgreSQL keeps running, so continue in a second terminal:

```shell
cd fastdeploy
source .venv/bin/activate
createdb deploy
createuser deploy
python commands.py createuser
```

Create a test database and copy the schema over:

```shell
createdb deploy_test
(
  set -e
  schema=$(mktemp)
  trap 'rm -f "$schema"' EXIT
  pg_dump --schema-only deploy > "$schema"
  psql -X --set=ON_ERROR_STOP=1 --single-transaction --dbname=deploy_test --file "$schema"
)
```

`just db-create` checks the PostgreSQL catalogs before creating databases or the
`deploy` role. A catalog or creation error stops setup. It restores only the
development schema into `deploy_test` in a single transaction. Existing test
objects and rows are preserved. If the dump conflicts with an existing object,
the schema restore fails and rolls back. Use an empty test database for a fresh
schema copy.

## Configuration

### Environment Variables

fastDeploy reads its settings from environment variables and from the file `.env` in the project root.
Only `SECRET_KEY` and `PATH_FOR_DEPLOY` are required; the other lines are examples, most of them showing the default:

```shell
# Required, at least 32 bytes: set the output of `openssl rand -hex 32`
SECRET_KEY=
# Required: PATH variable for deploy scripts; must include the directory of `sudo`
PATH_FOR_DEPLOY=/usr/local/bin:/usr/bin:/bin
DATABASE_URL=postgresql+asyncpg:///deploy
SERVICES_ROOT=services  # Directory with the services

# Deployment configuration
DEPLOYMENT_MAX_RUNTIME_SECONDS=1800  # Deploy output/reporting and process exit; finite >0, <=86400 seconds
SUDO_USER=deploy  # User to run deployment scripts as (default: deploy); set it explicitly
DEPLOYMENT_ORPHAN_RECONCILE_DELAY_SECONDS=300  # Ignore very new deployments during orphan reconciliation

# Service tokens
SERVICE_TOKEN_ADMIN_USERS='["operator"]'  # Existing users allowed to issue/revoke tokens, delete and sync services via API (default [])
RESTORE_POLICIES='{"echoport-backup":{"bucket":"backups","prefixes":["archive/","work_app/"]}}'  # Default {} denies restores
SERVICE_TOKEN_MAX_EXPIRE_DAYS=90  # Longest lifetime a service token can be issued with
# LEGACY_SERVICE_TOKENS_ACCEPTED_UNTIL=2026-11-01T00:00:00+00:00  # Accept tokens without jti until then
SERVICE_TOKEN_RETENTION_DAYS=30  # Delete expired/revoked token records older than this

# Failed login limit on POST /token (429 at the limit; LOGIN_FAILURE_LIMIT=0 turns it off)
LOGIN_FAILURE_LIMIT=10  # failed attempts per user name and client address (IPv6: /64) inside the window
LOGIN_ADDRESS_FAILURE_LIMIT=50  # failed attempts per client address for any user names
LOGIN_FAILURE_WINDOW_SECONDS=900
LOGIN_MAX_CONCURRENT=4  # process-wide authentication work limit, 1–64; saturation returns 429
PASSWORD_HASH_ROUNDS=12  # bcrypt cost for new password hashes, 4–31

# Request limits
WEBSOCKET_AUTH_TIMEOUT_SECONDS=10  # close a websocket connection that has not authenticated by then
WEBSOCKET_MAX_CONNECTIONS=256  # websocket connections per process; further handshakes are rejected (HTTP 403)
WEBSOCKET_MAX_UNAUTHENTICATED_CONNECTIONS=32  # of those, connections not authenticated yet
WEBSOCKET_MAX_UNAUTHENTICATED_PER_ADDRESS=4  # unauthenticated connections per client address
DEPLOYMENT_CONTEXT_MAX_BYTES=65536  # largest JSON encoded context of POST /deployments/ (413 above)

# API configuration
API_URL=http://localhost:8000

# Browser origins besides FastDeploy's own that may call the API (CORS, default none)
# ORIGINS='["http://localhost:5173"]'  # needed for the Vite development server, see Development
```

`ORIGINS` is a JSON list of exact browser origins (`http(s)://host[:port]`, lower case,
no trailing slash, path or wildcard). The default is empty: the web interface served by
FastDeploy itself (`/static/`) talks to its own origin and needs no CORS. Only a
frontend hosted on a different origin needs its origin listed here.

`API_URL` must be an absolute HTTP(S) URL without credentials, a query or a fragment.
FastDeploy preserves a reverse-proxy prefix such as `https://deploy.example.test/team/deploy/`
and removes trailing slashes from the base before adding the runner and service sync routes.
Invalid settings stop startup with an error that names the field but does not echo its value.

`DEPLOYMENT_ORPHAN_RECONCILE_DELAY_SECONDS` adds a safety window before unfinished deployments are considered orphaned by reconciliation on read endpoints and before starting a new deployment. It counts from the latest activity of the deployment (its start or the last reported step). Orphaned deployments are finished as failed with a `deployment orphaned` failure step that records the reason, see [docs/endpoints.md](docs/endpoints.md#orphaned-deployments). Increase the delay if step creation is delayed in your environment.

Deploy tasks stop their owned process group when the runtime budget expires and clean up
temporary config files before reporting failure. A script that runs as another user usually cannot be stopped:
it may continue after its deployment finished and released the service, so check the host before starting again. Each API report/finish response is
limited to 4096 wire bytes and 10 seconds per attempt. Task retry counts must be
1–8 and initial backoff 0–10 finite seconds (defaults 4/6 attempts, 3 seconds); see [runner limits](docs/deployment.md).
Unacknowledged reports (including rejected or invalid named JSON lines) or malformed JSON protocol records
prevent successful completion even when the script exits zero. So does a step reported as `running` without a later
`success` or `failure`, unless the runner ends with a successful finish record. Other console output, such as Ansible's
`[WARNING]:` lines, is ignored. Runner JSON requires strict UTF-8, unique members, finite numbers and at most 64 nested containers.
Named records require a UTF-8-encodable string name of at most 255 characters and state `running`, `success` or `failure`;
invalid identities are rejected before HTTP and logged only as a fixed protocol category.
The runner also drains its owned process group after a successful script exit; services must detach
through their service manager. Repeated cancellation cannot interrupt bounded process cleanup or retire
the private config early. Unconfirmed cleanup is a failure; see [runner lifetime and recovery](docs/deployment.md).

Only one deployment per service runs at a time: `POST /deployments/` returns `409 Conflict` (naming the running deployment id) while the service has an active deployment. Start admission also returns `409 Conflict` when it finds more than 50 orphan candidates. Read deployment history to reconcile the backlog in batches before retrying. See [docs/endpoints.md](docs/endpoints.md#post-deployments).

Service tokens are issued by configured administrators via `POST /service-token` or `python commands.py issueservicetoken --service S --user U --days N`, and can be revoked by those administrators via `DELETE /service-token/{jti}` or `python commands.py revokeservicetoken <jti>`. Tokens issued before revocation support (without `jti`) are rejected unless `LEGACY_SERVICE_TOKENS_ACCEPTED_UNTIL` is set; see the October 2026 cutover in [docs/auth.md](docs/auth.md#service-token). Records of tokens expired or revoked more than `SERVICE_TOKEN_RETENTION_DAYS` days ago are deleted on token issue or with `python commands.py purgeservicetokens`. See [docs/auth.md](docs/auth.md#service-token).

Secret-bearing responses from `POST /token`, `POST /service-token` and `GET /services/` carry `Cache-Control: private, no-store` and `Vary: Authorization`
(preserving CORS variation). Clients must fetch again with a valid credential instead of
retaining these responses in an HTTP cache. See [authentication docs](docs/auth.md).

Lifecycle settings are validated at startup (defaults are unchanged):

| Setting | Inclusive range |
| --- | --- |
| `ACCESS_TOKEN_EXPIRE_MINUTES`, `DEPLOYMENT_ACCESS_TOKEN_EXPIRE_MINUTES`, `DEFAULT_EXPIRE_MINUTES` | 1–525600 minutes (one year) |
| `SERVICE_TOKEN_MAX_EXPIRE_DAYS`, `SERVICE_TOKEN_RETENTION_DAYS` | 1–3650 days (ten years) |
| `DEPLOYMENT_ORPHAN_RECONCILE_DELAY_SECONDS` | 0–31536000 seconds (one year); zero disables the safety window |
| `WEBSOCKET_AUTH_TIMEOUT_SECONDS` | finite, greater than 0 and at most 86400 seconds (one day) |
| `WEBSOCKET_MAX_CONNECTIONS`, `WEBSOCKET_MAX_UNAUTHENTICATED_CONNECTIONS`, `WEBSOCKET_MAX_UNAUTHENTICATED_PER_ADDRESS` | 1–65536 connections |

`DEPLOYMENT_ACCESS_TOKEN_EXPIRE_MINUTES * 60` must be at least
`DEPLOYMENT_MAX_RUNTIME_SECONDS + 2731`: 30 seconds for process teardown,
2,700 seconds for the largest supported failure/finish retry sequences, and
one second for JWT expiry rounding. With the default 1,800-second runtime,
the minimum token lifetime is 76 minutes (default remains 480). An open-step
deployment keeps the service single-flight guard throughout this interval and
loses it afterwards. The
allowance does not include launch latency (API launch, interpreter start, sudo), so
leave some headroom above the minimum. The API passes the token lifetime to the
runner process, which checks the same rule when it starts.

Invalid or oversized values stop startup instead of overflowing date arithmetic or
silently disabling the websocket authentication deadline.

### Service Configuration

Services can use either relative or absolute paths for their deployment scripts:

```json
{
  "name": "myservice",
  "deploy_script": "deploy.sh"  // Relative path (default)
}

{
  "name": "myservice",
  "deploy_script": "/home/deploy/runners/myservice/deploy.py"  // Absolute path (supported)
}
```

When using absolute paths, ensure the `SUDO_USER` has appropriate permissions and sudoers rules are configured correctly.

`deploy_script` is the path of one executable, not a command line: fastDeploy runs
`sudo -u <SUDO_USER> <script> --config <file>` as an argument list without a shell, so the value is never
split into words and shell syntax in it has no effect.

## Development

### Running the development server

```shell
# Start FastAPI, the frontend, docs, and PostgreSQL if needed
just dev

# Or start individual services
just postgres      # PostgreSQL database
just fastapi       # FastAPI backend
just frontend      # Vue.js frontend
just docs-serve    # MkDocs documentation

# Or use honcho directly
honcho start
```

The Vite development server (`just frontend`, part of `just dev`) serves the
frontend from `http://localhost:5173` and calls the API on `http://localhost:8000`,
a different origin. Allow it explicitly in your local `.env` before starting the
backend:

```shell
ORIGINS='["http://localhost:5173"]'
```

Without this entry the browser blocks the frontend's API requests (no CORS headers).

`just dev` and `just dev-backend` check for local TCP listeners on the web
ports they use. They read the same database configuration as the Honcho backend
and reuse an existing local PostgreSQL server at that endpoint. When the local
port is free, Honcho starts the checkout's database on that port. Remote,
multi-host, and explicit socket-directory endpoints are externally managed.
For a local endpoint, install the PostgreSQL client tools and ensure
`pg_isready` is executable on `PATH`. If PostgreSQL does not respond,
the recipes use `lsof` when available to check for another listener.
A failed probe stops startup. Without `lsof`, the recipes skip the
listener check and let Honcho start PostgreSQL.

### Running tests

```shell
# Run all tests (Python + JavaScript)
just test

# Run specific test suites
just test-python           # Python tests only
just test-js              # JavaScript tests (using Vitest)
just coverage             # Run tests with coverage report

# Or run directly
uv run pytest             # Python tests
cd frontend && npm test   # Frontend tests (Vitest)
```

The Python tests use synthetic records and per-test temporary deployment configuration
files; they never require host `/var/tmp` access. They need the `deploy_test` PostgreSQL database (see above). They do not need a
frontend build: the test setup creates the empty, git-ignored `frontend/dist` directory the app
mounts, so a clean checkout can run `just test-python` directly.

The database defaults to `postgresql+asyncpg:///deploy_test` (local socket). To use another
database, set `DATABASE_URL` in the environment; the pytest configuration only provides the
default, for example:

```shell
DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost/deploy_test just test-python
```

History reads reconcile at most 50 oldest eligible orphaned deployments per request,
using a bulk activity query and locked rechecks. Repeated reads drain the backlog.
Service cards share an index of retained runs. Cards without active runs show the
latest known completion by finish time, with the larger deployment ID breaking ties.
Deployment history uses bounded pages: the UI shows the newest 50 deployments and
loads older pages with **Load more**. **Retry history** repeats the failed page
and keeps previously loaded pages when retrying **Load more**. API consumers use `limit` (default 50, maximum
200), `before_id` and optional `service_id`; see [the paging contract](docs/endpoints.md#get-deployments).

Step inventories also use bounded descending id pages (25 rows, `before_id`);
the frontend traverses at most 1,000 rows / 8 MiB within 30 seconds before marking an inventory complete and preserves
intervening WebSocket updates/deletions. An open deployment detail fetches a fresh
step inventory when the run finishes so it can verify the final outcome. See [step pagination](docs/endpoints.md#get-steps).

The frontend HTTP client caps success and error bodies at 1 MiB before JSON decoding,
including chunked bodies and incorrect Content-Length headers. It limits each
request to 30 seconds and forwards caller cancellation. It never retries automatically; refresh deployment
or service state before retrying a timed-out mutation. Websocket activity stays lit
for one second after the latest message, using one timer cancelled on store/session
reset. See [frontend transport lifetime](docs/architecture.md#frontend-transport-lifetime).

Deployment, step and service REST refreshes validate the complete response before changing
cached rows. Invalid rows, duplicate/unsupported ids or steps owned by another
deployment retain the last good snapshot. Available service names must be a list
of unique strings. Errors use the existing request-local retry feedback; concurrent
websocket changes and session/generation ownership remain authoritative. See
[REST snapshot admission](docs/architecture.md#rest-snapshot-admission).

### Continuous integration

`.github/workflows/ci.yml` is an on-demand workflow. It runs
`just lint`, `just typecheck` and `just test-python` against a `postgres:17` service container,
and in `frontend/` `npm ci`, `npm test` (Vitest) and `npm run build` (vue-tsc and Vite). Playwright checks the login flow in Chromium.
To deploy the application, run `just deploy-one fastdeploy` in ops-control as described in the [FastDeploy deployment guide](docs/deployment.md#installing-fastdeploy).

### Dependency advisory checks

Run `python scripts/audit_python.py` with a current Python 3.11 patch release (at least 3.11.5) and 3.14,
and in `frontend/` run `npm audit --package-lock-only`. The Python
command first exports all groups and extras from the frozen lock, then runs pip-audit 2.10.1
for that interpreter. An export or audit failure is fatal; temporary files are removed. The on-demand workflow runs both audits.
No advisories are ignored. See [dependency security](docs/dependency-security.md).

### Code quality

```shell
# Type checking
just typecheck            # or: PYTHONPATH=src uv run mypy src/deploy

# Linting and formatting (using the pinned ruff version via uvx)
just lint                 # Check code style
just lint-fix            # Fix code style issues

# Pre-commit hooks
just pre-commit-install  # Install git hooks
just pre-commit          # Run hooks on all files
```

## Documentation

This project uses [mkdocs.org](https://www.mkdocs.org) with [material theme](https://squidfunk.github.io/mkdocs-material/) for documentation.

### Building and serving documentation

```shell
# Serve documentation locally; the start page shows the generated OpenAPI schema
just docs-openapi
just docs-serve           # Available at http://localhost:8001

# Build documentation from a fresh checkout with local test settings.
# OpenAPI generation imports the app, which mounts frontend/dist.
mkdir -p frontend/dist
SECRET_KEY=docs-only-key-with-at-least-32-bytes PATH_FOR_DEPLOY="$PWD/services" uv run just docs-build  # Output in site/

# Update OpenAPI schema (needs .env and frontend/dist)
just docs-openapi        # or: python commands.py docs --openapi
```

Layout:

    mkdocs.yml        # The configuration file
    docs/
        index.md      # The documentation home
        openapi.json  # Generated from FastAPI. Use with `!!swagger openapi.json!!`
        ...           # Other markdown pages, images and other files

## Project Structure

```
fastdeploy/
├── src/
│   └── deploy/         # Backend Python code (src layout)
│       ├── domain/     # Domain models and business logic
│       ├── adapters/   # Database and external adapters
│       ├── entrypoints/# FastAPI routes and endpoints
│       └── service_layer/# Services and message bus
├── frontend/           # Vue.js 3 frontend application
│   ├── src/           # Vue components and logic
│   └── tests/         # Frontend tests (Vitest)
├── tests/             # Python backend tests
│   ├── unit/          # Unit tests
│   ├── integration/   # Integration tests
│   └── e2e/           # End-to-end API tests
├── services/          # Local service inventory
├── services_development/ # Local examples for step reporting, failures and large output
├── docs/              # MkDocs documentation
└── ansible/           # JSON progress callback for Ansible service jobs
```

## Testing

### Backend (Python)
- Test framework: pytest with pytest-asyncio
- Run with: `just test-python` or `uv run pytest`
- Coverage: `just coverage`

### Frontend (TypeScript/Vue)
- Test framework: Vitest (migrated from Jest)
- Run with: `just test-js` or `cd frontend && npm test`
- Interactive UI: `cd frontend && npm run test:ui`

## Available Commands

The project uses `just` for task automation. Run `just --list` to see all available commands.

Common commands:
- `just dev` - Start all development services
- `just test` - Run all tests
- `just lint` - Check code style
- `just typecheck` - Run type checking
- `just status` - Check service status
- `just cleanup` - Kill leftover processes

For help: `just help`

## Technologies

- **Backend**: FastAPI with async PostgreSQL (asyncpg/SQLAlchemy)
- **Frontend**: Vue.js 3 with Vite and TypeScript
- **Testing**: pytest (Python), Vitest (JavaScript/TypeScript)
- **Documentation**: MkDocs with Material theme
- **Code Quality**: ruff (linting/formatting), mypy (type checking), pre-commit hooks
- **FastDeploy installation**: ops-control runs the pyinfra service defined in ops-deploy
- **Real-time**: WebSockets for deployment monitoring

Service sync reads UTF-8 JSON configs and YAML playbooks only from regular files,
with a 1 MiB file limit, depth 32 and 50,000 structural nodes/events. Playbooks must
be nonempty lists of play objects; tasks must be lists of objects with string names
when named. JSON numbers must be finite, including nested application settings;
NaN, Infinity and overflowed exponents are refused. YAML merge materialization has
a separate 50,000-pair work ceiling checked before expansion. JSON and YAML mapping
keys must be unique, including nested mappings; a YAML mapping may hold at most one `<<` merge key. Merges follow YAML merge rules (explicit
keys override merged ones), and ordinary aliases remain supported within the same budgets.
When supplied, `deploy_script` must be a nonempty executable path without NULs;
`steps` must be a list of objects with nonblank string `name` values of at most 255 characters without NULs.
Omitting these fields keeps the default script and placeholder step behavior.
Unknown configuration and step extension fields are preserved.
Configured steps may only supply planning names and extensions: runtime fields
`id`, `deployment_id`, `state`, `started`, `finished` and `message` are refused, even
when a playbook replaces explicit steps. Plans use only step names and start with
fresh IDs, empty result text and no execution association. Replanning successful
history leaves old rows intact; the prepare boundary attaches the new deployment.
Invalid sources refuse the entire sync before database changes (HTTP
422 or CLI exit 1). `--force` only overrides deletion-count safety.

Each complete sync admits at most 1,000 services and scans at most 4,096 root
entries (including non-service files), reading at most 16 MiB total UTF-8 source
bytes and doing at most 500,000 structural work units. Each config and each shared
playbook is read and decoded once per inventory. Work includes visited values,
YAML parse events and materialized mapping/merge pairs. Limits refuse the entire sync,
including force mode; inventories are never clipped into deletion candidates.
Discovery and parsing use the framework's bounded thread pool. Cancellation waits
for source work to retire before releasing the sync transaction or worker capacity;
its result is discarded, without writes. Database work stays on the async context.

Config directories/leaves and playbooks may not use symlinks below their configured
roots; parent traversal is refused. Relative playbooks are relative to `PROJECT_ROOT`.
Absolute playbooks must be below `PROJECT_ROOT`, the configured services root, or
an administrator-approved root in `SERVICE_PLAYBOOK_ROOTS='["/path/to/playbooks"]'`
(default `[]`). Move external playbooks under these roots or explicitly approve
their directory before syncing. File descriptors pin admitted files during reads;
device/inode, mode, size, mtime and ctime must remain stable through each read. Sync captures service directories,
configs and referenced playbooks, then revalidates their generations before any
database changes. Changed files, service additions/removals or path replacements
refuse the whole sync; retry once the tree is stable. Atomic replacements completed
before reading remain supported.

Repositories track pending events by Python object identity, retaining each object
once through flush, id assignment and timestamp changes. Equivalent ORM instances
keep their own event queues. Step and Deployment compare persisted ids, treat
unsaved instances as distinct, and are unhashable because their identity can change.


API lifespan owns one database engine; each request/websocket owns its session.
Normal serving performs no schema creation. Run the explicit setup CLI before
first startup; see [resource ownership](docs/architecture.md#bootstrap-resource-ownership).
Launch admission rechecks service credentials under database locks; changed
revocation, expiry or issuer authority during a wait returns 401 without a runner.
JWT identities are checked before storage access; see [authentication](docs/auth.md).
Step reports require timezone-aware starts within five minutes of server time in
the future; accepted starts normalize to UTC and finishes remain server-owned.
Pending login checks retain their pair/address reservations until verification
settles, even beyond the failure window. Message-bus failure logs contain only
categories and IDs, without exception messages or tracebacks.

Authenticated deployment and step routes (including detail, history, and errors)
carry `Cache-Control: private, no-store` and `Vary: Authorization`. Public static
assets keep their normal cache policy.

The browser retains at most 200 displayed history rows plus 100 inactive histories;
use **Older runs** at the limit to continue with the same filter. **Latest runs** returns to live history. Active deployments
and the open detail are pinned. Evicted step histories reload from REST when a detail
is revisited; an evicted deployment record reappears after selecting its service or
refreshing history.
See [browser retention](docs/architecture.md) for step/tombstone budgets.

HTTP mutation bodies are admitted before framework parsing: at most 1 MiB actual
bytes within one 10-second receive deadline (413/408 on refusal). This includes
JSON and login forms and is independent of Content-Length. Deployment-token
step/finish authority is rechecked after acquiring the mutation row lock; expiry
during the wait returns 401 without changes. See [API limits](docs/endpoints.md)
and [authentication](docs/auth.md).
