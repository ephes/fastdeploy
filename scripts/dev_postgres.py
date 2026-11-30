"""Decide whether Honcho needs to start the development database."""

import os
import subprocess
import sys

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from deploy.config import settings


def main() -> None:
    try:
        url = make_url(settings.database_url)
        _, connection = url.get_dialect()().create_connect_args(url)
        host = connection.get("host") or os.environ.get("PGHOST", "")
        if isinstance(host, list) or host not in {"", "localhost", "127.0.0.1", "::1"}:
            print("Using externally managed PostgreSQL.", file=sys.stderr)
            return
        port = int(connection.get("port") or os.environ.get("PGPORT") or 5432)
        if not 1 <= port <= 65535:
            raise ValueError
    except (ArgumentError, ValueError):
        raise SystemExit("Development PostgreSQL requires a valid DATABASE_URL and port.") from None

    probe = ["pg_isready", "-q", "-t", "2", "-p", str(port)]
    # libpq-specific overrides must not redirect a probe of the backend's local endpoint.
    env = {key: value for key, value in os.environ.items() if key not in {"PGHOSTADDR", "PGSERVICE", "PGDATABASE"}}
    for endpoint in (host,) if host else ("", "localhost"):
        command = probe + (["-h", endpoint] if endpoint else [])
        status = subprocess.run(command, env=env, check=False).returncode
        if status in {0, 1}:  # Accepting connections, or PostgreSQL is still starting.
            print(f"Using existing PostgreSQL on port {port}.", file=sys.stderr)
            return
        if status != 2:
            raise SystemExit("Could not check the configured development PostgreSQL endpoint.")
    try:
        listener = subprocess.run(
            ["lsof", "-nP", "-a", f"-tiTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        # Like the check-ports recipe, treat a missing lsof as a free port.
        listener = None
    if listener is not None and listener.stdout.strip():
        raise SystemExit(f"Port {port} already in use (PostgreSQL). PID: {listener.stdout.strip()}")
    print(port)


if __name__ == "__main__":
    main()
