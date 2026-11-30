import os
import shutil
import subprocess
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


def stub(directory: Path, name: str, script: str) -> None:
    path = directory / name
    path.write_text(f'#!/bin/sh\nset -eu\nprintf "%s\\n" "{name} $*" >> "$COMMAND_LOG"\n{script}')
    path.chmod(0o755)


def run_recipe(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["just", *args], cwd=ROOT, capture_output=True, text=True, check=False)


@pytest.mark.parametrize("dump_fails", [False, True])
def test_db_create_passes_only_a_complete_schema_dump_to_an_atomic_restore(recipes: Path, dump_fails: bool) -> None:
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
def test_db_create_skips_existing_objects_and_stops_on_unexpected_errors(recipes: Path, failure: str) -> None:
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
