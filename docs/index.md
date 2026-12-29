# Welcome to fastDeploy

fastDeploy is a privileged deployment automation platform that serves as a secure API-driven interface for infrastructure automation. It acts as a security boundary between unprivileged client applications and privileged system operations, enabling safe execution of infrastructure changes without granting direct root access to client systems.

## Core Purpose

fastDeploy provides controlled, auditable execution of privileged operations including:
- Deploying web applications, mail servers, and databases
- Managing system packages and updates
- Performing backup and restore operations
- Compiling software from source
- Running any automation script that produces JSON progress output

## Key Features

- **Security Boundary**: Deployment processes run as separate user with access to secrets that fastDeploy cannot read
- **Multi-layered Security**: Even if compromised, fastDeploy can only run pre-registered scripts, not access secrets
- **Real-time Monitoring**: WebSocket-based live deployment status updates
- **API-first Design**: Complete REST API for programmatic operations
- **Token-based Authentication**: Separate user, service and deployment tokens for different authorization scopes
- **Process Isolation**: Each deployment runs in separate process with different privileges

## Quick Start

### Prerequisites

- Python 3.11.5+ (fully compatible with Python 3.15; production runs 3.15.3)
- PostgreSQL
- Node.js and npm (for the web interface)
- uv (for Python package management)
- just (task runner)

The PostgreSQL programs `initdb`, `postgres`, `psql` and `pg_dump` must be on `PATH`. Homebrew's versioned
packages and Debian keep them elsewhere; with Homebrew, for example, run
`export PATH="$(brew --prefix postgresql@17)/bin:$PATH"` in every terminal you use.

### Installation

fastDeploy is not published on PyPI. The package called `fastdeploy` there is a different project, so
work with a checkout of this repository.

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
see [Troubleshooting](deployment.md#troubleshooting).

FastDeploy grants no cross-origin (CORS) access by default; the web interface it
serves under `/static/` uses its own origin. The development server runs on a
different origin and therefore needs the explicit `ORIGINS` entry.

## Architecture

- **Backend**: FastAPI with async PostgreSQL (asyncpg/SQLAlchemy)
- **Frontend**: Vue.js 3 with Vite and TypeScript
- **Testing**: pytest (Python), Vitest (JavaScript/TypeScript)
- **FastDeploy installation**: [Deploy with ops-control and pyinfra](deployment.md#installing-fastdeploy)
- **Service jobs**: Registered scripts can run Ansible playbooks and stream step results

## API Documentation

The complete API documentation is available below:

!!swagger openapi.json!!
