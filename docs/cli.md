# Command Line Interface

The project uses `just` for task automation, providing a comprehensive set of commands for development, testing, and deployment. The legacy `commands.py` is still available but `just` is now the recommended approach.

# Usage

```shell
# Show all available commands
just --list

# Get help
just help
```

## Quick Start Commands

```shell
just install        # Install dependencies
source .venv/bin/activate  # just dev needs it
just db-init        # Initialize database (first time only)
just db-start       # Start PostgreSQL (in a separate terminal)
just db-create      # Create databases
just dev            # Start all services
```

## Development Commands

### Environment Setup
- `just install` - Create virtual environment and install dependencies
- `just update` - Update all dependencies (Python and JavaScript)

### Database Management
- `just db-init` - Initialize PostgreSQL database
- `just db-start` - Start PostgreSQL database
- `just db-create` - Create missing development and test databases and the deployment role. Restore the development schema in a single transaction without copying rows. Catalog, creation and restore errors stop the recipe. Existing test objects are preserved and a name conflict rolls back the restore.
- `just createuser` - Create initial user (interactive or via environment variables)
- `just syncservices` - Sync services from filesystem to database

### Development Server
- `just dev` - Start FastAPI, the frontend and docs, and start local PostgreSQL only if needed
- `just dev-backend` - Start FastAPI and start local PostgreSQL only if needed
- `just postgres` - Start PostgreSQL only
- `just fastapi` - Start FastAPI server only
- `just frontend` - Start Vue.js frontend only
- `just docs-serve` - Start documentation server only

### Testing
- `just test` - Run all tests (Python + JavaScript)
- `just test-python [ARGS]` - Run Python tests with optional arguments
- `just test-js` - Run JavaScript tests (using Vitest)
- `just coverage` - Run tests with coverage report
- `just typecheck` - Run mypy type checker

### Code Quality
- `just lint` - Check code style with ruff (pinned version run via `uvx`, matching pre-commit)
- `just lint-fix` - Fix code style issues
- `just pre-commit` - Run pre-commit hooks on all files
- `just pre-commit-install` - Install pre-commit hooks

### Documentation
- `just docs-build` - Build documentation
- `just docs-openapi` - Generate OpenAPI schema
- `just docs-clean` - Clean documentation build

### Deployment
Run `just deploy-one fastdeploy` in the ops-control checkout to install or update the application. See the [FastDeploy deployment guide](deployment.md#installing-fastdeploy).

### Utilities
- `just status` - Show project and service status
- `just check-ports` - Check for TCP listeners on the FastAPI, Vite and MkDocs ports
- `just cleanup` - Kill leftover processes
- `just python-version` - Show current Python version
- `just notebook` - Start Jupyter notebook
- `just jupyterlab` - Start JupyterLab

## Legacy commands.py

The original `commands.py` is still available for compatibility:

```shell
python commands.py [COMMAND] [OPTIONS]
```

Available commands include createuser, syncservices, test, docs, and others. Run `python commands.py --help` for the full list.

# Commands In Detail

## syncservices

This command syncs the services from the filesystem with the services in the
database. If a service is in the filesystem but not in the database, it will be
added to the database and if it's in the database but not in the filesystem, it
will be removed together with all of its deployments and steps.

If the source inventory contains duplicate service names, the command reports
the duplicate name on stderr and exits with status 1 before making changes.
This validation also applies with `--force`.

To protect the deployment history, the command refuses to delete anything and
exits with status 1 when the services directory is empty while the database has
services, or when more than half of the services would be deleted. Check the
services directory first; if the deletion is intended, rerun with `--force`.
Services with a running deployment are never deleted (not even with `--force`);
they are reported as skipped and removed by a later sync.

The command prints the updated (or added), deleted and skipped services.

```shell
# Using just (recommended)
just syncservices

# Or using commands.py
python commands.py syncservices
python commands.py syncservices --force  # allow deleting all or most services
```

## issueservicetoken

Issues a recorded, revocable service token and prints it once. `--service` and
`--user` must exist, `--days` must be between 1 and `SERVICE_TOKEN_MAX_EXPIRE_DAYS`
(default 90), and `--origin` (default `cli`) is recorded with the token. Only the
token is written to stdout, so a script can capture it; the token id (`jti`) and
expiry go to stderr. If issuance is refused, the reason goes to stderr and
the command exits with status 1. Run it with the deployed `.env` (on a host:
`cd /home/fastdeploy/site && sudo -u fastdeploy .venv/bin/python commands.py ...`).

```shell
python commands.py issueservicetoken --service echoport --user admin --days 90 --origin ops-control
```

The token cannot be shown again; issue a new one (and revoke the old one) if it
is lost.

## listservicetokens / revokeservicetoken

`listservicetokens` lists the issued service tokens with their id (`jti`),
service, user, origin, expiry and revocation state. It shows active tokens with their remaining days (rounded up),
expired tokens with their expiry time, and revoked tokens with their revocation time.
Revocation takes precedence over expiry. Use `--service NAME` for an exact match and
`--active` to omit expired and revoked records. Add `--json` for an array of metadata
including `state`, `expires_at` and nullable `revoked_at`. An empty result prints
nothing in text mode or `[]` in JSON. Neither format contains the JWT. Text mode
escapes control characters in the stored metadata (for example `\r` in an origin).

For a rotation check, `--expiring-within DAYS` lists active tokens expiring within
the next DAYS (inclusive) and exits with status 1 if any match, 0 otherwise.
The service filter also applies.

`revokeservicetoken <jti>` revokes a token and reports its JTI, service, user
and revocation time. The command exits with status 1 for an unknown JTI.
Omitting the required JTI is a usage error (status 2).

Listing, issuing, revoking and purging tokens report database failures on stderr
and exit with status 2.

```shell
python commands.py listservicetokens
python commands.py revokeservicetoken <jti>
```

## purgeservicetokens

Deletes the records of service tokens that expired or were revoked more than
`--older-than-days` days ago (default: `SERVICE_TOKEN_RETENTION_DAYS`, 30).
Such tokens are rejected anyway. The same cleanup also runs whenever a new
service token is issued. An explicit `--older-than-days` must be positive;
zero or negative values exit with status 2 before purging. Success prints the
deleted record count and the effective retention period.

```shell
python commands.py purgeservicetokens
python commands.py purgeservicetokens --older-than-days 7
```

## upgrade-history-indexes

Installs the cursor indexes `step (deployment_id, id)` and
`deployment (service_id, id)` on an existing database. Fresh databases get them
from the schema; `create_all` does not add indexes to tables that already exist,
and the serving process never runs this upgrade. Run it once after upgrading an
existing installation, with the target `DATABASE_URL` and a role that may create
indexes on these tables. It is safe to run again. Building an index can block
writes to its table, so schedule it in a maintenance window.

```shell
uv run python commands.py upgrade-history-indexes
```

## createuser

Creates a FastDeploy user interactively or from environment variables.

Set both `INITIAL_USER_NAME` and `INITIAL_PASSWORD_HASH` to supply an existing
bcrypt hash without prompting. For a new account an unusable hash exits with status 1 before creation.
Otherwise enter a username and type the same password twice at the terminal with echo
disabled. Empty passwords, NUL characters and passwords longer than 4096 characters
are refused. Database failures report only the exception class.
Successful creation exits with status 0. Failed creation prints a diagnostic
and exits with status 1 so automation can detect the failure.
If the username already exists, the command reports that and exits with status 0
and preserves the stored password. During deployment, the ops-deploy pyinfra
service checks which users exist. With `create_initial_user` enabled (the default),
it invokes `commands.py createuser` for a missing initial user, supplying the
configured username and password hash through standard input to a wrapper that
sets the two environment variables.

```shell
# Using just (recommended)
just createuser

# Or using commands.py
python commands.py createuser
```

## checkpasswordhashes / setpassword

`checkpasswordhashes` checks the form of every stored password hash with
FastDeploy's own hash check, reading the database named by the settings directly
(it never creates tables). It prints only the ids of users whose hash
FastDeploy cannot use (they cannot log in) and exits with status 1 if there are
any, otherwise it says that all hashes are usable and exits with status 0. Usable
are bcrypt hashes `$2a$`, `$2b$` or `$2y$` with a cost from 04 to 31; padding bits
set by other bcrypt implementations are ignored, as passlib did.

`setpassword --user-id <id>` gives an existing user a new password. It asks for
the password twice on the terminal without echoing it and stores only its bcrypt
hash; the entries are taken exactly as typed. Without a terminal that can hide
the input it reads nothing. It prints only the outcome; differing or empty entries,
a refused password or an unknown id change nothing and exit with status 1. A
database failure is reported without details and exits with status 2 in both
commands; for `setpassword` the outcome is then unknown, so run it again.

```shell
python commands.py checkpasswordhashes
python commands.py setpassword --user-id 2
```

## Running Tests

The project uses pytest for Python tests and Vitest for JavaScript/TypeScript tests.

```shell
# Run all tests
just test

# Run Python tests only
just test-python
just test-python tests/unit  # Run specific test directory

# Run JavaScript tests only
just test-js

# Run with coverage
just coverage
```

Tests must not depend on how busy the machine is. Instead of fixed sleeps and short real
timeouts, use these fixtures:

- `virtual_time`: timers of the event loop expire at once and in order. Only for tests without a
  database, threads or child processes.
- `waits_for_lock` and `meeting_point` (`tests/integration`): ask PostgreSQL whether a concurrent
  command is held up by a lock.
- `install_script`: creates executable test scripts. macOS checks every new executable file on its
  first start, which takes more than 100 ms; these scripts share one launcher.
- `database`: the tables are created once per test run and emptied for each test. Mark a test that
  alters tables, indexes or triggers with `changes_schema`, so the next one gets new tables.

A child process reports that it is ready by creating a file the test waits for.

The account/token CLI contract tests run without PostgreSQL:

```shell
just test-python tests/unit/commands_cli_test.py
```

They use synthetic records and fake async collaborators to check inventory
fields, revocation dispatch and refusals, purge retention and argument validation,
bootstrap credentials and exit status, and token-helper unit-of-work cleanup
on success and failure. The full Python suite still requires isolated PostgreSQL
and also verifies that repeated bootstrap preserves the stored user and password.
