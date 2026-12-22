"""A restart of the API leaves the deploy task running (KillMode=process), but no config file behind."""

import json
import os
import signal
import subprocess
import sys
import textwrap
import time

import pytest

SYNTHETIC_ENV = {
    "SECRET_KEY": "synthetic-secret-key-with-at-least-32-bytes",
    "PATH_FOR_DEPLOY": "/usr/bin:/bin",
    "SUDO_USER": "synthetic",
    # nothing listens there: every report fails at once and is not repeated
    "ATTEMPTS": "1",
    "FINISH_ATTEMPTS": "1",
}
CLOSED_URL = "http://127.0.0.1:9/"

# Both processes write their configs below the test directory instead of /var/tmp.
PRELUDE = f"""\
import os, sys
from pathlib import Path
os.environ.update({SYNTHETIC_ENV!r})
from deploy.secure_config import SecureConfig
root = Path(sys.argv[1])
original_init = SecureConfig.__init__
SecureConfig.__init__ = lambda self, config_dir=None: original_init(self, config_dir or root / "configs")
"""

# Stands in for "python -m deploy.tasks"
TASK = (
    PRELUDE
    + """\
import asyncio
from deploy import tasks
asyncio.run(tasks.run_deploy_task())
"""
)

# uvicorn, as in production, because how it ends on SIGTERM decides what is cleaned up.
API = (
    PRELUDE
    + f"""\
import json, subprocess
import uvicorn
from deploy import tasks

real_popen = subprocess.Popen

def spawn(command, **kwargs):
    assert command[1:] == ["-m", "deploy.tasks"]
    process = real_popen([sys.executable, "-c", {TASK!r}, str(root)], **kwargs)
    (root / "task.pid").write_text(str(process.pid))
    return process

tasks.subprocess.Popen = spawn

async def app(scope, receive, send):
    assert (await receive())["type"] == "lifespan.startup"
    tasks.run_deploy({{
        "DEPLOYMENT_ID": "1",
        "ACCESS_TOKEN": "synthetic-token",
        "DEPLOY_SCRIPT": str(root / "script"),
        "STEPS_URL": {CLOSED_URL!r},
        "DEPLOYMENT_FINISH_URL": {CLOSED_URL!r},
        "PATH_FOR_DEPLOY": str(root / "bin") + os.pathsep + os.environ["PATH"],
    }})
    await send({{"type": "lifespan.startup.complete"}})
    await receive()
    await send({{"type": "lifespan.shutdown.complete"}})

uvicorn.run(app, host="127.0.0.1", port=0, lifespan="on")
"""
)


def wait_until(condition, what):
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, f"timeout: {what}"
        time.sleep(0.02)


def group_gone(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass  # macOS: only zombies are left, init reaps them
    return False


@pytest.fixture
def root(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "configs").mkdir()
    sudo = tmp_path / "bin" / "sudo"
    sudo.write_text(f"#!{sys.executable}\nimport os, sys\nos.execv(sys.argv[3], sys.argv[3:])\n")
    sudo.chmod(0o755)
    script = tmp_path / "script"
    # Reads its config only after the restart, like a script that reports late.
    script.write_text(
        textwrap.dedent(
            f"""\
            #!{sys.executable}
            import json, pathlib, sys, time
            root = pathlib.Path({str(tmp_path)!r})
            (root / "script-started").touch()
            deadline = time.monotonic() + 60
            while not (root / "release").exists() and time.monotonic() < deadline:
                time.sleep(.02)
            config = json.loads(pathlib.Path(sys.argv[2]).read_text())
            (root / "script-config").write_text(json.dumps(config))
            """
        )
    )
    script.chmod(0o755)
    return tmp_path


def test_api_restart_during_a_deployment_leaves_no_config_behind(root):
    configs = root / "configs"
    api = subprocess.Popen([sys.executable, "-c", API, str(root)], start_new_session=True)
    task_group = None
    try:
        wait_until(lambda: (root / "script-started").exists() or api.poll() is not None, "script start")
        assert api.poll() is None
        task_group = int((root / "task.pid").read_text())

        api.send_signal(signal.SIGTERM)  # KillMode=process: only the API gets the signal
        api.wait(timeout=30)
        assert not group_gone(task_group)

        # The running script keeps its config; the token is in no other file.
        assert len(list(configs.iterdir())) == 1
        (root / "release").touch()
        wait_until(lambda: group_gone(task_group), "task end")
        assert json.loads((root / "script-config").read_text())["access_token"] == "synthetic-token"
        assert list(configs.iterdir()) == []
    finally:
        (root / "release").touch()
        if api.poll() is None:
            api.kill()
            api.wait(timeout=5)
        if task_group is not None and not group_gone(task_group):
            os.killpg(task_group, signal.SIGKILL)
