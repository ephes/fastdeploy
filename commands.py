import asyncio
import getpass
import json
import os
import platform
import subprocess
import sys
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Never


def bootstrap():
    """
    Called when first non-standard lib import fails.
    """
    if not (Path.cwd() / ".venv").exists():
        print("No .venv found, creating one using uv...")
        subprocess.run(["uv", "venv", ".venv"], check=True)
        print("Please activate the virtual environment and run the script again.")
        sys.exit(1)

    print("Sync requirements via uv...")
    subprocess.run(["uv", "sync"], check=True)


try:
    import typer
except ImportError:
    bootstrap()
    import typer

sys.path.insert(0, "src")

import uvicorn  # noqa

from rich import print as rprint  # noqa
from rich.prompt import Prompt  # noqa

# sql_update: this module defines an `update` command of its own.
from sqlalchemy import select  # noqa
from sqlalchemy import update as sql_update  # noqa
from sqlalchemy.exc import NoResultFound  # noqa
from sqlalchemy.ext.asyncio import create_async_engine  # noqa

from deploy.adapters.filesystem import ServiceConfigError, working_directory  # noqa
from deploy.adapters.orm import upgrade_history_indexes as create_history_indexes  # noqa
from deploy.adapters.orm import users  # noqa
from deploy.auth import (  # noqa
    ServiceTokenIssueRefused,
    get_password_hash,
    issue_service_token_for_existing,
    password_hash_usable,
)
from deploy.bootstrap import get_bus_for_cli  # noqa
from deploy.config import settings  # noqa
from deploy.domain import commands, events  # noqa
from deploy.entrypoints.helper_models import POSTGRES_INTEGER_MAX  # noqa
from deploy.domain.model import DuplicateServiceName, ServiceSyncRefused, ServiceTokenNotFound  # noqa


CWD = str(Path(__file__).parent.resolve())
# Tracebacks must not show local variables: they can hold passwords, hashes or tokens.
cli = typer.Typer(pretty_exceptions_show_locals=False)


class UnusablePasswordHash(ValueError):
    pass


async def createuser_async(username, password_hash) -> events.UserCreated | None:
    bus = await get_bus_for_cli()

    class UserCreatedHandler:
        user_event: events.UserCreated

        async def __call__(self, event: events.UserCreated):
            self.user_event = event

    try:
        async with bus.uow as uow:
            try:
                await uow.users.get(username)
            except NoResultFound:
                pass
            else:
                return None

        if not password_hash_usable(password_hash):
            raise UnusablePasswordHash
        handle_user_created = UserCreatedHandler()
        bus.event_handlers[events.UserCreated].append(handle_user_created)
        cmd = commands.CreateUser(username=username, password_hash=password_hash)
        await bus.handle(cmd)
        return handle_user_created.user_event
    finally:
        await bus.uow.close()


def _prompt_password_hash() -> str:
    try:
        with warnings.catch_warnings():
            # Without a terminal getpass would read the password with echo.
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Enter new password: ")
            repeated = getpass.getpass("Repeat new password: ")
    except (getpass.GetPassWarning, EOFError):
        typer.echo("no terminal to read the password without echo, nothing changed", err=True)
        sys.exit(1)
    if not password:
        typer.echo("empty password refused, nothing changed", err=True)
        sys.exit(1)
    if password != repeated:
        typer.echo("passwords differ, nothing changed", err=True)
        sys.exit(1)
    try:
        return get_password_hash(password)
    except ValueError:
        typer.echo("password refused (NUL character or longer than 4096 characters)", err=True)
        sys.exit(1)


@cli.command()
def createuser():
    """
    Create a new user. Username and password are either set via
    environment variables, to create an initial user via ansible for example,
    or interactively via the command line.
    """
    try:
        username = os.environ["INITIAL_USER_NAME"]
        password_hash = os.environ["INITIAL_PASSWORD_HASH"]
    except KeyError:
        username = Prompt.ask("Enter username", default=os.environ.get("USER", "fastdeploy"))
        password_hash = _prompt_password_hash()
    typer.echo(f"creating user {username}")
    try:
        user_created = asyncio.run(createuser_async(username, password_hash))
    except UnusablePasswordHash:
        typer.echo("unusable INITIAL_PASSWORD_HASH", err=True)
        sys.exit(1)
    except Exception as exc:
        typer.echo(f"failed to create user ({type(exc).__name__})", err=True)
        sys.exit(1)
    if user_created is None:
        typer.echo(f"user {username} already exists")
    else:
        typer.echo(f"created: {user_created}")


async def _password_rows() -> list[tuple[int, object]]:
    # A plain connection: unlike the CLI bus it never creates missing tables.
    engine = create_async_engine(settings.database_url, hide_parameters=True)
    try:
        async with engine.connect() as connection:
            result = await connection.execute(select(users.c.id, users.c.password).order_by(users.c.id))
            return [(row.id, row.password) for row in result]
    finally:
        await engine.dispose()


@cli.command()
def checkpasswordhashes():
    """
    List the ids of users whose stored password hash FastDeploy cannot use, so they
    cannot log in (exit status 1 if there are any). Prints no names or hashes.
    """
    try:
        rows = asyncio.run(_password_rows())
    except Exception:
        typer.echo("could not read the users from the database (check DATABASE_URL)", err=True)
        sys.exit(2)
    ids = [user_id for user_id, password in rows if not password_hash_usable(password)]
    if not ids:
        typer.echo("all stored password hashes are usable")
        return
    typer.echo("user ids without a usable password hash: " + " ".join(str(user_id) for user_id in ids))
    sys.exit(1)


async def _store_password_hash(user_id: int, password_hash: str) -> bool:
    engine = create_async_engine(settings.database_url, hide_parameters=True)
    try:
        async with engine.begin() as connection:
            result = await connection.execute(
                sql_update(users).where(users.c.id == user_id).values(password=password_hash)
            )
            return result.rowcount == 1
    finally:
        await engine.dispose()


@cli.command()
def setpassword(
    user_id: int = typer.Option(..., "--user-id", help="Id of the user, as checkpasswordhashes lists it."),
):
    """
    Give an existing user a new password. It is asked for twice on the terminal
    (not echoed, taken exactly as typed) and only its bcrypt hash is stored;
    nothing but the outcome is printed.
    """
    # Any id the INTEGER column can hold: imported rows may carry zero or negative ids.
    if not -POSTGRES_INTEGER_MAX - 1 <= user_id <= POSTGRES_INTEGER_MAX:
        typer.echo(f"no user with id {user_id}", err=True)
        sys.exit(1)
    password_hash = _prompt_password_hash()
    try:
        stored = asyncio.run(_store_password_hash(user_id, password_hash))
    except Exception:
        typer.echo(
            "could not confirm that the new password was stored (check DATABASE_URL); run the command again",
            err=True,
        )
        sys.exit(2)
    if not stored:
        typer.echo(f"no user with id {user_id}", err=True)
        sys.exit(1)
    typer.echo(f"password of user {user_id} set")


async def _upgrade_history_indexes() -> None:
    engine = create_async_engine(settings.database_url, hide_parameters=True)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(create_history_indexes)
    finally:
        await engine.dispose()


@cli.command()
def upgrade_history_indexes():
    """Install cursor indexes on an existing fastDeploy database."""
    asyncio.run(_upgrade_history_indexes())


async def _syncservices(force: bool):
    bus = await get_bus_for_cli()
    try:
        return await bus.handle(commands.SyncServices(force=force))
    finally:
        await bus.uow.close()


@cli.command()
def syncservices(
    force: bool = typer.Option(
        False, "--force", help="Delete services even if all or more than half of them would be removed."
    ),
):
    """
    Sync services from filesystem with services in database.

    Refuses (exit code 1) to delete all or more than half of the services
    unless --force is given. Services with a running deployment are kept.
    """
    rprint("syncing services")
    try:
        result = asyncio.run(_syncservices(force))
    except (ServiceConfigError, DuplicateServiceName) as e:
        typer.echo(f"sync refused: {e}", err=True)
        sys.exit(1)
    except ServiceSyncRefused as e:
        rprint(f"[red]sync refused:[/red] {e.reason}")
        rprint(f"would delete: {', '.join(e.would_delete)}")
        rprint("check the services directory or rerun with --force")
        sys.exit(1)
    rprint(f"updated: {', '.join(result.updated) or '-'}")
    rprint(f"deleted: {', '.join(result.deleted) or '-'}")
    for skipped in result.skipped:
        rprint(f"skipped: {skipped.name} ({skipped.reason})")
    rprint("services synced")


async def _listservicetokens():
    bus = await get_bus_for_cli()
    try:
        async with bus.uow as uow:
            return await uow.service_tokens.list()
    finally:
        await bus.uow.close()


def _printable(value: str) -> str:
    """Escape control characters so stored token metadata cannot rewrite the terminal line."""
    return "".join(ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii") for ch in value)


def _token_operation_error(exc: Exception) -> Never:
    typer.echo(f"service token operation failed ({type(exc).__name__})", err=True)
    sys.exit(2)


@cli.command()
def listservicetokens(
    service: str | None = typer.Option(None, "--service", help="Only list tokens for this service."),
    active: bool = typer.Option(False, "--active", help="Only list active tokens."),
    as_json: bool = typer.Option(False, "--json", help="Print a JSON array of token metadata."),
    expiring_within: int | None = typer.Option(
        None, "--expiring-within", min=0, help="List active tokens expiring within this many days and exit 1 if any."
    ),
):
    """List issued service tokens and their current status."""
    try:
        tokens = asyncio.run(_listservicetokens())
    except Exception as exc:
        _token_operation_error(exc)
    now = datetime.now(timezone.utc)
    matched = False
    rows = []
    for token in tokens:
        if service is not None and token.service != service:
            continue
        remaining = token.expires_at - now
        days = remaining.days + bool(remaining.seconds or remaining.microseconds)
        if token.revoked_at is not None:
            state = "revoked"
            detail = token.revoked_at.isoformat()
        elif token.expires_at <= now:
            state = "expired"
            detail = token.expires_at.isoformat()
        else:
            state = "active"
            detail = f"(expires in {days} days)"
        if (active or expiring_within is not None) and state != "active":
            continue
        if expiring_within is not None and days > expiring_within:
            continue
        matched = True
        if as_json:
            rows.append(
                {
                    "jti": token.jti,
                    "service": token.service,
                    "user": token.user,
                    "origin": token.origin,
                    "expires_at": token.expires_at.isoformat(),
                    "revoked_at": token.revoked_at.isoformat() if token.revoked_at else None,
                    "state": state,
                }
            )
        else:
            typer.echo(
                f"{_printable(token.jti)}  service={_printable(token.service)} user={_printable(token.user)} "
                f"origin={_printable(token.origin)} expires={token.expires_at.isoformat()} {state} {detail}"
            )
    if as_json:
        typer.echo(json.dumps(rows))
    if expiring_within is not None and matched:
        sys.exit(1)


async def _issueservicetoken(service: str, origin: str, user: str, days: int):
    bus = await get_bus_for_cli()
    try:
        return await issue_service_token_for_existing(
            service=service, origin=origin, user=user, days=days, uow=bus.uow
        )
    finally:
        await bus.uow.close()


@cli.command()
def issueservicetoken(
    service: str = typer.Option(..., "--service", help="Name of the service the token may deploy."),
    user: str = typer.Option(..., "--user", help="Existing fastdeploy user the token is issued for."),
    days: int = typer.Option(..., "--days", help="Lifetime in days (at most SERVICE_TOKEN_MAX_EXPIRE_DAYS)."),
    origin: str = typer.Option("cli", "--origin", help="Free-form origin recorded with the token."),
):
    """
    Issue a recorded, revocable service token and print it once.

    Only the token is written to stdout (so scripts can capture it); its id
    (jti) and expiry go to stderr. Revoke it with "revokeservicetoken <jti>".
    Exits with code 1 if the user or service does not exist or --days is
    outside 1..SERVICE_TOKEN_MAX_EXPIRE_DAYS. Database failures exit with code 2.
    """
    try:
        token, record = asyncio.run(_issueservicetoken(service, origin, user, days))
    except ServiceTokenIssueRefused as e:
        typer.echo(f"service token not issued: {e}", err=True)
        sys.exit(1)
    except Exception as exc:
        _token_operation_error(exc)
    typer.echo(
        f"issued service token {record.jti} (service {record.service}, user {record.user}, "
        f"origin {record.origin}) expiring {record.expires_at.isoformat()}",
        err=True,
    )
    typer.echo(token)


async def _revokeservicetoken(jti: str):
    bus = await get_bus_for_cli()
    try:
        return await bus.handle(commands.RevokeServiceToken(jti=jti))
    finally:
        await bus.uow.close()


@cli.command()
def revokeservicetoken(jti: str):
    """
    Revoke a service token by its id (jti). Deployments can no longer be started with it.
    """
    try:
        token = asyncio.run(_revokeservicetoken(jti))
    except ServiceTokenNotFound:
        rprint(f"[red]service token {jti} not found[/red]")
        sys.exit(1)
    except Exception as exc:
        _token_operation_error(exc)
    rprint(f"revoked service token {jti} (service {token.service}, user {token.user}) at {token.revoked_at}")


async def _purgeservicetokens(retention_days: int):
    bus = await get_bus_for_cli()
    try:
        return await bus.handle(commands.PurgeServiceTokens(retention_days=retention_days))
    finally:
        await bus.uow.close()


@cli.command()
def purgeservicetokens(
    older_than_days: int | None = typer.Option(
        None,
        "--older-than-days",
        min=1,
        help="Retention in days (default: SERVICE_TOKEN_RETENTION_DAYS).",
        show_default=False,
    ),
):
    """
    Delete records of service tokens that expired or were revoked more than
    --older-than-days days ago. Such tokens are rejected anyway.
    """
    retention_days = older_than_days if older_than_days is not None else settings.service_token_retention_days
    try:
        deleted = asyncio.run(_purgeservicetokens(retention_days))
    except Exception as exc:
        _token_operation_error(exc)
    rprint(f"deleted {deleted} service token record(s) expired or revoked more than {retention_days} days ago")


@cli.command()
def update(upgrade: bool = typer.Option(True, "--upgrade/--no-upgrade")):
    """
    Update the backend requirements using uv.
    Update the frontend requirements using npm.
    """
    print("Updating requirements via uv...")
    subprocess.call(["uv", "lock", "--upgrade"])
    with working_directory(settings.project_root / "frontend"):
        subprocess.call(["npm", "update"])


@cli.command()
def notebook():
    """
    Start the notebook server.
    """
    env = os.environ.copy()
    env["PYTHONPATH"] = CWD
    rprint("added pythonpath: ", env["PYTHONPATH"])
    subprocess.call(["jupyter", "notebook", "--notebook-dir", "notebooks"], env=env)


@cli.command()
def jupyterlab():
    """
    Start a jupyterlab server.
    """
    env = os.environ.copy()
    env["PYTHONPATH"] = CWD
    rprint("added pythonpath: ", env["PYTHONPATH"])
    subprocess.call(["jupyter-lab"], env=env)


@cli.command()
def test():
    """
    Run the tests:
    - run backend tests via pytest
    - run frontend tests via vitest
    """
    subprocess.call([sys.executable, "-m", "pytest"])
    with working_directory(settings.project_root / "frontend"):
        npm = "npm" if not platform.system() == "Windows" else "npm.cmd"
        subprocess.call([npm, "run", "test"])


@cli.command()
def coverage():
    """
    Run and show coverage.
    """
    subprocess.call(["coverage", "run"])
    subprocess.call(["coverage", "html"])
    subprocess.call(["open", "htmlcov/index.html"])


# ---------- DOCUMENTATION mkdocs ---------------------------------------------
@cli.command()
def docs(
    serve: bool = True,
    build: bool = False,
    clean: bool = False,
    openapi: bool = False,
    doc_path: Path = Path(CWD) / "docs",
    site_path: Path = Path(CWD) / "site",
):
    """
    default: mkdocs serve
    --build: clean, openapi and `mkdocs build`
    --clean: delete the site-folder
    --openapi: generate a fresh openapi.json
    """
    if openapi:
        docs_openapi(doc_path=doc_path)
    elif build:
        docs_build(site_path=site_path)
    elif clean:
        docs_clean(site_path=site_path)
    elif serve:
        if not (doc_path / "openapi.json").exists():
            docs_openapi(doc_path=doc_path)
        docs_serve()


@cli.command()
def docs_build(site_path: Path = Path(CWD) / "site"):
    """
    build mkdocs

    cleans old docs in doc_path
    gets a new openapi-spec
    builds new docs to ./site
    """
    docs_clean(site_path=site_path)
    docs_openapi()
    command = "mkdocs build"
    subprocess.run(command.split(), cwd=CWD, env=None, shell=False)


@cli.command()
def docs_openapi(doc_path: Path = Path(CWD) / "docs"):
    """load new openapi.json into mkdocs"""
    from deploy.entrypoints.fastapi_app import app as fastapi_app

    open_api_schema = fastapi_app.openapi()
    with open(doc_path / "openapi.json", "w") as file:
        json.dump(open_api_schema, file, indent=4)
    rprint(f"Updated {doc_path / 'openapi.json'}.")


@cli.command()
def docs_serve():
    """serve mkdocs"""
    command = "mkdocs serve"
    subprocess.run(command.split(), cwd=CWD, env=None, shell=False)


@cli.command()
def docs_clean(site_path: Path = Path(CWD) / "site"):
    """Delete the site_path directory recursively."""

    def rm_tree(path: Path):
        """Recursively delete the directory tree."""
        for child in path.iterdir():
            if child.is_file():
                child.unlink(missing_ok=True)
            elif child.is_dir():
                rm_tree(child)
        path.rmdir()

    rprint("Deletes .site/")
    if site_path.exists():
        rm_tree(site_path)


# ---------- MANAGE THE SERVER ------------------------------------------------
@cli.command()
def up(port: int = 8000, host: str = "127.0.0.1", log_level: str = "info", reload: bool = True, docs: bool = False):
    """= run (start the devserver)"""
    run(port=port, host=host, log_level=log_level, reload=reload, docs=docs)


@cli.command()
def serve(port: int = 8000, host: str = "127.0.0.1", log_level: str = "info", reload: bool = True, docs: bool = False):
    """= run (start the devserver)"""
    run(port=port, host=host, log_level=log_level, reload=reload, docs=docs)


@cli.command()
def run(
    port: int = 8000,
    host: str = "127.0.0.1",
    log_level: str = "info",
    reload: bool = True,
    docs: bool = False,
):  # pragma: no cover
    """
    Run the API server.
    if --docs: run the mkdocs server instead.

    You may run uvicorn over gunicorn to allow multiple workers.
    (on windows fcntl is not available, -> ModuleNotFoundError: No module named 'fcntl')
    https://www.uvicorn.org/#running-with-gunicorn

    gunicorn deploy.entrypoints.fastapi_app:app --workers 4 --worker-class uvicorn.workers.UvicornWorker
    """
    if docs:
        docs_serve()
        return

    uvicorn.run(
        "deploy.entrypoints.fastapi_app:app",
        host=host,
        port=port,
        log_level=log_level,
        reload=reload,
    )


if __name__ == "__main__":
    cli()
