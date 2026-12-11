# CLAUDE.md - AI Assistant Instructions for fastDeploy

## Project Overview

fastDeploy is a deployment automation platform that enables both technical and non-technical users to deploy web applications via API or web interface. It provides real-time deployment monitoring through WebSockets for registered service scripts, including Ansible jobs.

### Architecture
- **Backend**: FastAPI with async PostgreSQL (asyncpg/SQLAlchemy) - uses src layout (src/deploy/)
- **Frontend**: Vue.js 3 with Vite - at root level (frontend/)
- **Documentation**: MkDocs with Material theme
- **Testing**: pytest (Python), Vitest (TypeScript/Vue)
- **Build Backend**: UV build backend for modern Python packaging
- **Process Management**: `just dev` starts the Procfile processes through honcho
- **Application installation**: Run `just deploy-one fastdeploy` from ops-control. See the [deployment guide](docs/deployment.md#installing-fastdeploy).

## Development Workflow

### Setup
1. **Python**: Project requires Python 3.11.5+ (fully compatible with Python 3.15; production runs 3.15.3)
2. **Database**: PostgreSQL with separate test database
3. **Virtual Environment**: Using `uv` for package management
4. **Frontend**: Node.js with npm for Vue.js development

### Running Tests
```bash
just test         # Python (pytest, needs PostgreSQL) and frontend (Vitest)
just test-python  # Python only; pass pytest arguments, e.g. just test-python tests/unit
just test-js      # Vitest only
```

### Starting Development Server
```bash
just dev          # honcho runs the Procfile: PostgreSQL, uvicorn, Vite, MkDocs
just dev-backend  # without Vite and MkDocs

# Individual processes
postgres -D databases/postgres
PYTHONPATH=src uvicorn deploy.entrypoints.fastapi_app:app --reload
cd frontend && npm run dev
mkdocs serve
```

The Vite development server serves the interface at `/`; the production build is served
by FastDeploy below `/static/` (see `frontend/README.md`, "Addresses, reloads and bookmarks").

## Code Style and Conventions

### Python Code Style
- **Formatter/Linter**: Using `ruff` for both linting and formatting
- **Line Length**: 119 characters
- **Import Order**: Managed by ruff (future, stdlib, third-party, first-party, local)
- **Type Hints**: Use type hints for all new code
- **Async/Await**: Use async patterns throughout (FastAPI, SQLAlchemy, asyncpg)

### Pre-commit Hooks
The project uses pre-commit hooks configured in `.pre-commit-config.yaml`:
- ruff (linting and formatting)
- mypy runs `just typecheck` in the project environment (`PYTHONPATH=src uv run mypy src/deploy`).
- Standard hooks (trailing whitespace, YAML/JSON/TOML validation)

Run `pre-commit install` to set up hooks locally; the mypy hook needs `just` and `uv` on `PATH`.

### Testing Guidelines
- **Fixtures**: Use pytest-asyncio fixtures with explicit `loop_scope`
- **Database Tests**: Use rollback fixtures to ensure test isolation
- **Async Tests**: Mark with `@pytest.mark.asyncio`
- **Test Organization**:
  - `tests/unit/` - Unit tests
  - `tests/integration/` - Integration tests
  - `tests/e2e/` - End-to-end API tests
  - `frontend/tests/` - Frontend TypeScript tests

## Common Tasks

### Adding a New Service
A service is a directory below the services root (setting `SERVICES_ROOT`, default `services`)
with a `config.json` (name, description, `deploy_script`, optional `steps`) and its deploy
script, which prints one JSON status line per step. `services_development/` holds examples
for local development (`dummy`, `dummy_failure`, ...); point `SERVICES_ROOT` at it and run
`commands.py syncservices`. Production services are runners
that ops-control installs and registers (`just register-one <name>`), not files in this
repository. See [Service Registration](docs/deployment.md#service-registration).

### Database Migrations
Currently manual - use SQLAlchemy models in `src/deploy/adapters/orm.py`

### API Development
- Routers in `src/deploy/entrypoints/routers/`
- Domain models in `src/deploy/domain/model.py`
- Use Pydantic v2 patterns (ConfigDict, model_dump, etc.)
- Package imports remain as `from deploy.domain import ...` (not src.deploy)

## Important Patterns

### Dependency Injection
FastAPI's dependency injection is used extensively:
- Database sessions via Unit of Work pattern
- Authentication via OAuth2 dependencies
- Message bus for command/event handling

### Event-Driven Architecture
- Commands in `deploy/domain/commands.py`
- Events in `deploy/domain/events.py`
- Handlers in `deploy/service_layer/handlers.py`
- Message bus in `deploy/service_layer/messagebus.py`

### WebSocket Communication
Real-time updates during deployments via WebSocket connections:
- Connection manager in `deploy/adapters/websocket.py`
- Authentication required for WebSocket connections

## Security Considerations

### Authentication
- JWT tokens for API authentication
- Service tokens for inter-service communication
- Deployment tokens for deployment operations

### SSH Key Management
- fastDeploy manages root SSH keys for target systems
- Never expose or log SSH keys
- Use secure storage for credentials

### API Security
- All endpoints require authentication except health checks
- Use OAuth2 password flow for user authentication
- Service accounts for automated deployments

## Deployment Process

### Target Environments
- **Staging**: Test deployments before production
- **Production**: Live customer deployments

### Deployment Flow
1. User initiates deployment via API or web UI
2. fastDeploy creates deployment record
3. The service's deploy script runs (a runner may call Ansible or pyinfra)
4. Real-time status updates via WebSocket
5. Deployment marked complete/failed

## Troubleshooting

### Common Issues
1. **Test Failures**: Check PostgreSQL test database is running
2. **Import Errors**: Ensure virtual environment is activated
3. **WebSocket Issues**: Check authentication tokens
4. **Deployment Failures**: Review the deploy script's step output

### Debugging Tools
- `ipdb` for Python debugging
- Vue DevTools for frontend
- PostgreSQL query logging
- FastAPI automatic API documentation at `/docs`

## Migration Notes

### Current State
1. **Task runner**: The justfile is the entry point; `commands.py` (Typer) keeps the
   administrative commands (`createuser`, `syncservices`, service tokens, password checks).
2. **Process management**: honcho stays; `just dev` wraps it.

### Completed
1. **Python 3.13/3.14 Support**: Full compatibility achieved
2. **Frontend tests**: Jest is removed; Vitest runs the unit tests, Playwright the browser check
3. **Ruff Migration**: Replaced black, isort, flake8 with ruff
4. **Pydantic v2**: Updated all models and configurations
5. **httpx 0.28+**: Updated test suite for latest httpx
6. **pytest-asyncio 1.1+**: Updated fixtures for latest version

## Best Practices

### When Writing Code
1. Follow existing patterns in the codebase
2. Add type hints to all new functions
3. Write tests for new functionality
4. Update documentation for API changes
5. Use async/await consistently
6. Handle errors gracefully with proper logging

### When Reviewing Code
1. Check for security implications
2. Ensure tests are included
3. Verify async patterns are used correctly
4. Check for proper error handling
5. Ensure code follows project conventions

### Git Workflow
1. Create feature branches from main
2. Write descriptive commit messages
3. Include issue numbers in commits when applicable
4. Ensure all tests pass before committing
5. Run pre-commit hooks before pushing

## Future Improvements

The project follows trunk-based development practices - changes are committed directly to the main branch rather than using feature branches.

## Code Quality Requirements

### Before Committing
**IMPORTANT**: Only commit code when:
1. All tests pass (`just test` or `just test-python`)
2. Mypy shows no errors (`just typecheck`)
3. Ruff linting passes (`just lint`)

If there are pre-existing issues, fix them before adding new code.

## Contact

For questions about the deployment infrastructure or architecture decisions, consult the project maintainer.
- always run the tests before committing
