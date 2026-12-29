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
- Node.js and npm (for frontend development)
- uv (for Python package management)

### Installation

For local development, run the following in the FastDeploy checkout.

```shell
# Install dependencies
just install
source .venv/bin/activate  # `just dev` needs it; fish: .venv/bin/activate.fish

# Build the web interface once; the backend serves frontend/dist
(cd frontend && npm ci && npm run build)

# Required settings
cat >> .env <<EOF
SECRET_KEY=$(openssl rand -hex 32)
PATH_FOR_DEPLOY=$PATH
EOF

# Setup database
just db-init
just db-start    # keeps running: use a separate terminal
just db-create
just createuser

# Allow the Vite development server (http://localhost:5173) to call the API
echo "ORIGINS='[\"http://localhost:5173\"]'" >> .env

# Start development server
just dev
```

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
