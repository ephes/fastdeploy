import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def recipes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    if shutil.which("just") is None:
        pytest.skip("just is required to exercise the development recipes")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("COMMAND_LOG", str(tmp_path / "commands"))
    return tmp_path


Stub = Callable[[Path, str, str], None]


@pytest.fixture
def stub(install_script: Callable[[Path, str, str], None]) -> Stub:
    def create(directory: Path, name: str, script: str) -> None:
        source = f'set -eu\nprintf "%s\\n" "{name} $*" >> "$COMMAND_LOG"\n{script}'
        install_script(directory / name, source, "sh")

    return create


def run_recipe(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["just", *args], cwd=ROOT, capture_output=True, text=True, check=False)


@pytest.mark.parametrize("existing", [False, True])
def test_install_keeps_an_existing_virtual_environment(recipes: Path, stub: Stub, existing: bool) -> None:
    stub(recipes, "uv", "exit 0")
    if existing:
        (recipes / ".venv").mkdir()
    result = run_recipe("--justfile", str(ROOT / "justfile"), "--working-directory", str(recipes), "install")
    assert result.returncode == 0, result.stderr
    commands = (recipes / "commands").read_text().splitlines()
    assert commands == ([] if existing else ["uv venv -p python3.12"]) + ["uv sync"]


@pytest.mark.parametrize("dump_fails", [False, True])
def test_db_create_passes_only_a_complete_schema_dump_to_an_atomic_restore(
    recipes: Path, stub: Stub, dump_fails: bool
) -> None:
    stub(recipes, "createdb", "exit 0")
    stub(recipes, "createuser", "exit 0")
    stub(
        recipes,
        "pg_dump",
        "printf 'CREATE TABLE first (id integer);\\nINVALID SQL;\\n'\n"
        'case " $* " in *" --schema-only "*) ;; *) echo "INSERT INTO first VALUES (123);";; esac\n'
        f"exit {1 if dump_fails else 0}",
    )
    stub(
        recipes,
        "psql",
        'case " $* " in *" --command="*) exit 0;; esac\n'
        '[ "$1" = "-X" ] && [ "$2" = "--set=ON_ERROR_STOP=1" ] && [ "$3" = "--single-transaction" ] || exit 9\n'
        '[ "$4" = "--dbname=deploy_test" ] && [ "$5" = "--file" ] || exit 9\n'
        'grep -q "^CREATE TABLE" "$6" && grep -q "^INVALID SQL" "$6" && ! grep -q "^INSERT" "$6" || exit 9\n'
        'echo "simulated SQL refusal" >&2\nexit 3',
    )
    result = run_recipe("db-create")
    commands = (recipes / "commands").read_text().splitlines()
    assert "pg_dump --schema-only deploy" in commands
    restores = [line for line in commands if line.startswith("psql ") and " --command=" not in line]
    assert result.returncode != 0
    if dump_fails:
        assert restores == []
    else:
        assert len(restores) == 1
        assert "simulated SQL refusal" in result.stderr


@pytest.mark.parametrize("failure", ["none", "catalog", "create_role"])
def test_db_create_skips_existing_objects_and_stops_on_unexpected_errors(
    recipes: Path, stub: Stub, failure: str
) -> None:
    stub(recipes, "createdb", "exit 12")
    stub(recipes, "createuser", f"exit {7 if failure == 'create_role' else 0}")
    stub(recipes, "pg_dump", "exit 0")
    stub(
        recipes,
        "psql",
        f'case "$*" in\n  *pg_database*) echo 1; exit {5 if failure == "catalog" else 0};;\n  *pg_roles*) ;;\nesac',
    )
    result = run_recipe("db-create")
    commands = (recipes / "commands").read_text().splitlines()
    assert not any(line.startswith("createdb ") for line in commands)
    assert ("createuser deploy" in commands) == (failure != "catalog")
    assert ("pg_dump --schema-only deploy" in commands) == (failure == "none")
    assert (result.returncode == 0) == (failure == "none")


@pytest.mark.parametrize("listener", [False, True])
def test_check_ports_disregards_client_connections_and_reports_listener_pid(
    recipes: Path, stub: Stub, listener: bool
) -> None:
    stub(
        recipes,
        "lsof",
        'case "$*" in\n'
        f'  "-nP -a -tiTCP:8000 -sTCP:LISTEN") {"echo 1234" if listener else "exit 1"};;\n'
        "  *:8000*) echo 9876;;\n"
        "  *) exit 1;;\n"
        "esac",
    )
    result = run_recipe("check-ports")
    assert (result.returncode != 0) == listener
    assert ("1234" in result.stdout) == listener
    assert "9876" not in result.stdout


@pytest.mark.parametrize("recipe,frontend", [("dev", " mkdocs vue"), ("dev-backend", "")])
@pytest.mark.parametrize("running", [False, True])
def test_dev_launch_owns_postgres_only_when_the_configured_port_is_free(
    recipes: Path, stub: Stub, monkeypatch: pytest.MonkeyPatch, recipe: str, frontend: str, running: bool
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://localhost:55438/deploy")
    stub(
        recipes,
        "honcho",
        'if [ "$1" = run ]; then shift 2; exec "$@"; fi\n'
        'echo "postgres port=${FASTDEPLOY_DEV_POSTGRES_PORT:-}" >> "$COMMAND_LOG"',
    )
    stub(recipes, "lsof", "exit 1")
    stub(recipes, "pg_isready", f"exit {0 if running else 2}")
    result = run_recipe(recipe)
    commands = (recipes / "commands").read_text().splitlines()
    assert result.returncode == 0, result.stderr
    assert "pg_isready -q -t 2 -p 55438 -h localhost" in commands
    assert f"honcho start {'' if running else 'postgres '}uvicorn{frontend}" in commands
    assert f"postgres port={'' if running else '55438'}" in commands


def test_dev_postgres_treats_missing_lsof_as_a_free_port(tmp_path: Path, stub: Stub) -> None:
    stub(tmp_path, "pg_isready", "exit 2")
    env = {
        "PATH": str(tmp_path),
        "COMMAND_LOG": str(tmp_path / "commands"),
        "DATABASE_URL": "postgresql+asyncpg://localhost:55439/deploy",
        "PYTHONPATH": str(ROOT / "src"),
        "SECRET_KEY": "test-secret-key-with-at-least-32-bytes",
        "PATH_FOR_DEPLOY": str(tmp_path),
    }
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "dev_postgres.py")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "55439"


@pytest.mark.parametrize(
    "tool,script",
    [
        ("pg_isready", None),
        ("pg_isready", "not executable"),
        ("lsof", "missing interpreter"),
        ("lsof", "dangling symlink"),
        ("lsof", "echo >&2; exit 1"),
        ("lsof", "exit 2"),
        ("lsof", "echo 'probe failed' >&2; exit 1"),
        ("lsof", "echo 1234"),
    ],
)
def test_dev_backend_stops_before_supervision_on_probe_failure(
    recipes: Path, stub: Stub, monkeypatch: pytest.MonkeyPatch, tool: str, script: str | None
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://localhost:55438/deploy")
    probe_bin = recipes / "probe-bin"
    probe_bin.mkdir()
    monkeypatch.setenv("PROBE_BIN", str(probe_bin))
    monkeypatch.setenv("PROBE_PYTHON", sys.executable)
    stub(probe_bin, "python", 'exec "$PROBE_PYTHON" "$@"')
    stub(recipes, "lsof", "exit 1")  # Web port preflight
    stub(recipes, "honcho", 'if [ "$1" = run ]; then shift 2; PATH="$PROBE_BIN" exec "$@" > "$PROBE_BIN/stdout"; fi')
    if tool == "lsof":
        stub(probe_bin, "pg_isready", "exit 2")
    if script == "not executable":
        (probe_bin / tool).touch(mode=0o644)
    elif script == "missing interpreter":
        (probe_bin / tool).write_text(f"#!{probe_bin}/absent\n")
        (probe_bin / tool).chmod(0o755)
    elif script == "dangling symlink":
        (probe_bin / tool).symlink_to(probe_bin / "absent")
    elif script is not None:
        stub(probe_bin, tool, script)

    result = run_recipe("dev-backend")
    assert result.returncode != 0
    assert (probe_bin / "stdout").read_text() == ""
    assert "honcho start" not in (recipes / "commands").read_text()
    assert "Traceback" not in result.stderr
    if tool == "pg_isready":
        assert "pg_isready" in result.stderr and "PATH" in result.stderr
    elif script == "echo 1234":
        assert "PID: 1234" in result.stderr
    else:
        assert "lsof" in result.stderr and "55438" in result.stderr
