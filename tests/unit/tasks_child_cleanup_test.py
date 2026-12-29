"""
The deploy task owns the lifetime of the deploy script it starts.

These tests run small synthetic child processes (never sudo, never a real
deploy script) through ``DeployTask.deploy_steps`` and check that no child
or descendant survives when reading its output stops early.
"""

import asyncio
import contextlib
import os
import signal
import sys
import textwrap
import time
from contextlib import asynccontextmanager
from unittest.mock import patch

import pytest

from deploy import tasks
from deploy.tasks import DeploymentContext, DeployTask

pytestmark = pytest.mark.asyncio

real_create_subprocess_exec = asyncio.create_subprocess_exec


class RecordingClient:
    def __init__(self):
        self.posted = []

    @asynccontextmanager
    async def stream(self, method, url, json=None):
        self.posted.append(json)

        class Response:
            async def aiter_raw(self, chunk_size):
                if False:
                    yield b""

            def raise_for_status(self):
                pass

        yield Response()


@pytest.fixture
def task():
    task = DeployTask(
        deployment_id="1",
        deploy_script="/never-executed/deploy.sh",
        access_token="token",
        steps_url="http://test/steps",
        deployment_finish_url="http://test/finish",
        context=DeploymentContext(),
        path_for_deploy=os.environ.get("PATH", "/usr/bin:/bin"),
        attempts=1,
        client=RecordingClient(),
    )
    return task


@pytest.fixture
def run_child(tmp_path, monkeypatch):
    """
    Make deploy_steps run the given Python source instead of "sudo ... deploy
    script", passing everything else (pipes, limit, process group) through.
    Returns the kwargs deploy_steps used and the cleaned up config paths.
    """
    seen = {"kwargs": None, "cleanups": []}

    def install(source: str):
        script = tmp_path / "child.py"
        script.write_text(textwrap.dedent(source))

        async def create(*command, **kwargs):
            seen["kwargs"] = kwargs
            return await real_create_subprocess_exec(sys.executable, str(script), str(tmp_path), **kwargs)

        monkeypatch.setattr(tasks.asyncio, "create_subprocess_exec", create)
        original_cleanup = tasks.SecureConfig.cleanup_config

        def cleanup(config_path):
            seen["cleanups"].append(config_path)
            return original_cleanup(config_path)

        monkeypatch.setattr(tasks.SecureConfig, "cleanup_config", staticmethod(cleanup))
        return seen

    return install


@pytest.fixture
def short_term_grace(monkeypatch):
    """
    SIGKILL follows 0.1 seconds after an ignored SIGTERM. What comes after it
    keeps the normal time: a busy machine needs it to end and reap processes.
    """
    group_gone = DeployTask.process_group_gone
    after_term = True

    async def process_group_gone(pgid, timeout):
        nonlocal after_term
        if timeout and after_term:
            assert timeout == tasks.DEPLOY_STOP_TIMEOUT
            after_term = False
            timeout = 0.1
        return await group_gone(pgid, timeout)

    monkeypatch.setattr(DeployTask, "process_group_gone", staticmethod(process_group_gone))


# A descendant that ignores SIGTERM and creates the file named by its argument once it does.
STUBBORN_DESCENDANT = """
import pathlib, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path(sys.argv[1]).touch()
time.sleep(300)
"""

# Child: starts a descendant, gets ready, records both pids, and waits.
WAITING_CHILD = """
    import os, subprocess, sys, time
    out = sys.argv[1]
    grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    %s
    with open(os.path.join(out, "pids.tmp"), "w") as f:
        f.write(f"{os.getpid()} {grandchild.pid}")
    os.rename(os.path.join(out, "pids.tmp"), os.path.join(out, "pids"))
    time.sleep(300)
"""


def read_pids(tmp_path, timeout=10.0) -> list[int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (tmp_path / "pids").exists():
            return [int(pid) for pid in (tmp_path / "pids").read_text().split()]
        time.sleep(0.02)
    raise AssertionError("child did not start")


def is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A killed orphan can linger as a zombie for a moment until init reaps it.
    try:
        import psutil
    except ImportError:  # pragma: no cover
        return True
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def assert_all_gone(pids, timeout=10.0):
    deadline = time.monotonic() + timeout
    alive = pids
    while time.monotonic() < deadline:
        alive = [pid for pid in pids if is_alive(pid)]
        if not alive:
            return
        time.sleep(0.05)
    for pid in alive:  # do not leak synthetic children from a failing test
        with contextlib.suppress(OSError):
            os.kill(pid, 9)
    raise AssertionError(f"processes still alive: {alive}")


async def wait_for_pids(tmp_path):
    return await asyncio.to_thread(read_pids, tmp_path)


async def test_invalid_utf8_record_drains_but_fails_the_run(task, run_child, capsys):
    seen = run_child(
        """
        import json, sys
        sys.stdout.buffer.write(b"\\xff\\xfe not utf-8\\n")
        sys.stdout.buffer.write(b'{"name": "broken \\xff", "state": "success"}\\n')
        print(json.dumps({"name": "after", "state": "success"}), flush=True)
        """
    )

    with pytest.raises(RuntimeError, match="invalid runner protocol"):
        await task.run_deploy()

    assert [step["name"] for step in task.client.posted if step is not None] == ["after", "failed step"]
    diagnostic = capsys.readouterr().err
    assert "invalid runner protocol: invalid UTF-8 record" in diagnostic
    assert "broken" not in diagnostic
    assert seen["kwargs"]["start_new_session"] is True
    assert len(seen["cleanups"]) == 1


async def test_over_limit_line_is_skipped_and_the_script_is_reaped(task, run_child, monkeypatch, capsys):
    monkeypatch.setattr(tasks, "MAX_ASYNCIO_STDOUT_SIZE", 1024)
    seen = run_child(
        """
        import json, sys
        print("x" * 100_000, flush=True)
        print(json.dumps({"name": "after", "state": "success"}), flush=True)
        sys.exit(3)
        """
    )

    with pytest.raises(RuntimeError, match="exited with code 3"):
        await task.deploy_steps()

    assert [step["name"] for step in task.client.posted] == ["after"]
    assert capsys.readouterr().err.count("skipped a deploy output line") == 1
    assert len(seen["cleanups"]) == 1


async def test_the_end_of_an_over_limit_line_is_not_taken_for_a_step(task, run_child, tmp_path, monkeypatch):
    """
    The line arrives in pieces: an over-limit prefix first, and later a suffix
    that on its own would be a valid step result. All of it is one line.
    """
    monkeypatch.setattr(tasks, "MAX_ASYNCIO_STDOUT_SIZE", 1024)
    limit_hit = tmp_path / "limit-hit"
    run_child(
        """
        import json, os, sys, time
        out = sys.stdout
        out.write("x" * 5000)
        out.flush()
        # the reader hits the limit before the newline exists
        deadline = time.monotonic() + 30
        while not os.path.exists(os.path.join(sys.argv[1], "limit-hit")):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        out.write("\\r" + json.dumps({"name": "smuggled", "state": "success"}) + "\\n")
        out.flush()
        # an over-limit line which reaches the reader together with its newline
        out.write("y" * 3000 + "\\n" + json.dumps({"name": "after", "state": "success"}) + "\\n")
        out.flush()
        out.write(json.dumps({"name": "last without newline", "state": "success"}))
        out.flush()
        """
    )

    create = tasks.asyncio.create_subprocess_exec

    async def create_with_observed_reader(*command, **kwargs):
        proc = await create(*command, **kwargs)
        original_readuntil = proc.stdout.readuntil

        async def readuntil(separator=b"\n"):
            try:
                return await original_readuntil(separator)
            except asyncio.LimitOverrunError:
                limit_hit.touch()
                raise

        proc.stdout.readuntil = readuntil
        return proc

    monkeypatch.setattr(tasks.asyncio, "create_subprocess_exec", create_with_observed_reader)

    await task.deploy_steps()

    assert limit_hit.exists()
    assert [step["name"] for step in task.client.posted] == ["after", "last without newline"]


async def test_an_over_limit_line_without_end_does_not_hang(task, run_child, monkeypatch):
    monkeypatch.setattr(tasks, "MAX_ASYNCIO_STDOUT_SIZE", 1024)
    run_child(
        """
        import sys
        sys.stdout.write("x" * 5000)
        """
    )

    await asyncio.wait_for(task.deploy_steps(), timeout=10)

    assert task.client.posted == []


async def test_cancellation_stops_child_and_descendants(task, run_child, tmp_path):
    seen = run_child(WAITING_CHILD % 'print("started", flush=True)')

    running = asyncio.create_task(task.deploy_steps())
    pids = await wait_for_pids(tmp_path)
    assert all(is_alive(pid) for pid in pids)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running

    assert_all_gone(pids)
    assert len(seen["cleanups"]) == 1


async def test_read_error_stops_child_and_descendants(task, run_child, tmp_path):
    seen = run_child(WAITING_CHILD % 'print("started", flush=True)')

    async def create_with_failing_reader(*command, **kwargs):
        proc = await create(*command, **kwargs)
        original_readuntil = proc.stdout.readuntil

        async def readuntil(separator=b"\n"):
            await original_readuntil(separator)
            await wait_for_pids(tmp_path)
            raise OSError("pipe broke")

        proc.stdout.readuntil = readuntil
        return proc

    create = tasks.asyncio.create_subprocess_exec
    with (
        patch.object(tasks.asyncio, "create_subprocess_exec", create_with_failing_reader),
        pytest.raises(OSError, match="pipe broke"),
    ):
        await task.deploy_steps()

    assert_all_gone(read_pids(tmp_path))
    assert len(seen["cleanups"]) == 1


async def test_child_ignoring_sigterm_is_killed(task, run_child, tmp_path, short_term_grace):
    run_child(
        WAITING_CHILD % 'import signal; signal.signal(signal.SIGTERM, signal.SIG_IGN); print("started", flush=True)'
    )

    running = asyncio.create_task(task.deploy_steps())
    pids = await wait_for_pids(tmp_path)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running

    assert_all_gone(pids)


async def test_descendant_outliving_the_script_is_killed(task, run_child, tmp_path, short_term_grace):
    """
    The script itself exits on SIGTERM, but its descendant ignores SIGTERM and
    holds no pipe of the task. The group is only gone after SIGKILL.
    """
    run_child(
        f"""
        import os, subprocess, sys, time
        out = sys.argv[1]
        ready = os.path.join(out, "descendant-ready")
        grandchild = subprocess.Popen(
            [sys.executable, "-c", {STUBBORN_DESCENDANT!r}, ready],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        while not os.path.exists(ready):
            time.sleep(0.01)
        with open(os.path.join(out, "pids.tmp"), "w") as f:
            f.write(f"{{os.getpid()}} {{grandchild.pid}}")
        os.rename(os.path.join(out, "pids.tmp"), os.path.join(out, "pids"))
        print("started", flush=True)
        time.sleep(300)
        """
    )

    running = asyncio.create_task(task.deploy_steps())
    pids = await wait_for_pids(tmp_path)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running

    # no grace period here: the cleanup itself has to have finished the group
    assert [pid for pid in pids if is_alive(pid)] == []


async def test_run_deploy_reports_failure_after_stopping_the_child(task, run_child, tmp_path):
    """The record is only finished as failed once the script is really gone."""
    run_child(WAITING_CHILD % 'print("started", flush=True)')
    finished = []

    async def finish_deployment(self):
        finished.append([is_alive(pid) for pid in read_pids(tmp_path)])

    with patch.object(DeployTask, "finish_deployment", finish_deployment):
        running = asyncio.create_task(task.run_deploy())
        pids = await wait_for_pids(tmp_path)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    assert_all_gone(pids)
    assert [step["name"] for step in task.client.posted] == ["failed step"]
    assert finished == [[False, False]]


async def test_normal_exit_does_not_signal_the_process_group(task, run_child):
    run_child(
        """
        import json
        print(json.dumps({"name": "only", "state": "success"}), flush=True)
        """
    )

    with patch.object(tasks.os, "killpg", side_effect=ProcessLookupError) as killpg:
        await task.deploy_steps()

    assert all(call.args[1] == 0 for call in killpg.call_args_list)
    assert [step["name"] for step in task.client.posted] == ["only"]


async def test_successful_leader_drains_owned_descendant_before_finish(task, run_child, tmp_path, short_term_grace):
    run_child(
        f"""
        import os, subprocess, sys, time
        out = sys.argv[1]
        ready = os.path.join(out, "descendant-ready")
        child = subprocess.Popen(
            [sys.executable, "-c", {STUBBORN_DESCENDANT!r}, ready],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        while not os.path.exists(ready):
            time.sleep(0.01)
        with open(os.path.join(out, "pids"), "w") as f:
            f.write(f"{{os.getpid()}} {{child.pid}}")
        """
    )
    canary = await real_create_subprocess_exec(
        sys.executable, "-c", "import time; time.sleep(300)", start_new_session=True
    )
    pids = []
    at_finish = []

    async def finish(self):
        at_finish.append([is_alive(pid) for pid in read_pids(tmp_path)])

    try:
        with patch.object(DeployTask, "finish_deployment", finish):
            await asyncio.wait_for(task.run_deploy(), 5)
        pids = read_pids(tmp_path)
        assert at_finish == [[False, False]]
        assert is_alive(canary.pid)
    finally:
        if not pids and (tmp_path / "pids").exists():
            pids = read_pids(tmp_path)
        for pid in pids:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        canary.kill()
        await canary.wait()


async def test_repeated_cancel_keeps_one_cleanup_owner_until_reap(
    task, run_child, tmp_path, monkeypatch, short_term_grace
):
    seen = run_child(
        WAITING_CHILD
        % """import signal
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    print("started", flush=True)"""
    )
    term_sent = asyncio.Event()
    real_killpg = os.killpg
    signals = []
    cleanup_liveness = []
    original_cleanup = tasks.SecureConfig.cleanup_config

    def killpg(pgid, sig):
        if sig:
            signals.append(sig)
        real_killpg(pgid, sig)
        if sig == signal.SIGTERM:
            term_sent.set()

    def cleanup(config_path):
        cleanup_liveness.append([is_alive(pid) for pid in pids])
        return original_cleanup(config_path)

    monkeypatch.setattr(tasks.os, "killpg", killpg)
    monkeypatch.setattr(tasks.SecureConfig, "cleanup_config", staticmethod(cleanup))
    running = asyncio.create_task(task.deploy_steps())
    pids = await wait_for_pids(tmp_path)
    try:
        running.cancel("first cancellation")
        await asyncio.wait_for(term_sent.wait(), 2)
        running.cancel("second cancellation")
        await asyncio.sleep(0)
        running.cancel("third cancellation")
        with pytest.raises(asyncio.CancelledError, match="first cancellation"):
            await running
        assert [pid for pid in pids if is_alive(pid)] == []
        assert cleanup_liveness == [[False, False]]
        assert signals == [signal.SIGTERM, signal.SIGKILL]
        assert len(seen["cleanups"]) == 1
    finally:
        for pid in pids:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        if not running.done():
            running.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await running


async def test_unconfirmed_group_cleanup_cannot_finish_successfully(task, run_child):
    run_child("pass")
    with (
        patch.object(DeployTask, "stop_deploy_process", return_value=False),
        patch.object(DeployTask, "finish_deployment") as finish,
        pytest.raises(RuntimeError, match="cleanup could not be confirmed"),
    ):
        await task.run_deploy()

    assert [step["state"] for step in task.client.posted] == ["failure"]
    finish.assert_awaited_once()


@pytest.mark.parametrize("cancel", [None, "script", "finish"])
async def test_script_that_cannot_be_stopped_keeps_a_reader_after_the_runtime_limit(
    task, run_child, tmp_path, monkeypatch, cancel
):
    """
    sudo runs the script as another user, so it cannot be signalled. It must not
    die from a broken pipe in the middle of its work when the task gives up.
    """
    monkeypatch.setattr(tasks, "DEPLOY_STOP_TIMEOUT", 0.05)
    # must not expire before the cancellation, nor run out on a busy machine
    task.deployment_max_runtime_seconds = 60 if cancel == "script" else 0.3
    may_end = tmp_path / "may-end"
    run_child(
        """
        import json, os, sys, time
        out = sys.argv[1]

        def report(i):
            print(json.dumps({"name": f"s{i}", "state": "running"}), "x" * 100_000, flush=True)

        try:
            deadline = time.monotonic() + 30
            i = 0
            while not os.path.exists(os.path.join(out, "may-end")) and time.monotonic() < deadline:
                report(i)
                if i == 0:
                    open(os.path.join(out, "pids"), "w").close()
                i += 1
                time.sleep(0.02)
            for i in range(10):  # more than a pipe holds
                report(i)
            result = "completed"
        except BaseException as error:
            result = type(error).__name__
        with open(os.path.join(out, "result"), "w") as f:
            f.write(result)
        """
    )
    at_finish = []

    async def finish(self):
        at_finish.append((tmp_path / "result").exists())
        if cancel is None:
            may_end.touch()  # only now: the report must not wait for the script
        if cancel == "finish":
            running.cancel()
            await asyncio.sleep(0)

    with (
        patch.object(tasks.os, "killpg", side_effect=PermissionError("not permitted")),
        patch.object(DeployTask, "finish_deployment", finish),
    ):
        running = asyncio.create_task(task.run_deploy())
        if cancel == "script":
            await wait_for_pids(tmp_path)  # it has started to report
            running.cancel()
        expected = asyncio.CancelledError if cancel == "script" else RuntimeError
        with pytest.raises(expected):
            await asyncio.wait_for(running, timeout=20)
        completed = (tmp_path / "result").exists()
    may_end.touch()

    # the failure is reported at once, not only when the script has ended
    assert at_finish == [False]
    failure = task.client.posted[-1]
    assert failure["name"] == "failed step"
    assert failure["message"].endswith("; the script could not be stopped and may still be running")
    # a cancelled task does not wait for the script
    assert completed is (cancel is None)
    if completed:
        assert (tmp_path / "result").read_text() == "completed"


# --- the deploy command is an argument list, not a shell command line ---


@pytest.fixture
def fake_sudo(tmp_path, install_script):
    """A directory to put on PATH whose "sudo -u USER CMD ARGS" just runs CMD ARGS and records its arguments."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    install_script(
        bin_dir / "sudo",
        textwrap.dedent(
            f"""\
            import json, os, sys
            with open({str(tmp_path / "sudo_args.json")!r}, "w") as f:
                json.dump(sys.argv[1:], f)
            assert sys.argv[1] == "-u"
            os.execv(sys.argv[3], sys.argv[3:])
            """
        ),
        "python",
    )
    return bin_dir


@pytest.fixture
def write_deploy_script(tmp_path, install_script):
    def write(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        source = textwrap.dedent(
            f"""\
            import json, sys
            with open({str(tmp_path / "script_args.json")!r}, "w") as f:
                json.dump(sys.argv[1:], f)
            print(json.dumps({{"name": "ran", "state": "success"}}), flush=True)
            """
        )
        install_script(path, source, "python")

    return write


async def run_deploy_steps_with(task, fake_sudo, deploy_script, monkeypatch, sudo_user="deploy"):
    monkeypatch.setattr(tasks.settings, "sudo_user", sudo_user)
    task.deploy_script = deploy_script
    task.path_for_deploy = f"{fake_sudo}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}"
    # sudo itself is looked up on the PATH of the deploy task
    monkeypatch.setenv("PATH", task.path_for_deploy)
    await asyncio.wait_for(task.deploy_steps(), timeout=30)


async def test_deploy_command_runs_the_script_with_the_config_argument(
    task, fake_sudo, write_deploy_script, tmp_path, monkeypatch
):
    """The invocation existing services rely on: sudo -u USER SCRIPT --config PATH."""
    import json

    script = tmp_path / "services" / "dummy" / "deploy.sh"
    write_deploy_script(script)

    await run_deploy_steps_with(task, fake_sudo, str(script), monkeypatch)

    sudo_args = json.loads((tmp_path / "sudo_args.json").read_text())
    assert sudo_args[:3] == ["-u", "deploy", str(script)]
    assert sudo_args[3] == "--config"
    assert len(sudo_args) == 5
    assert json.loads((tmp_path / "script_args.json").read_text()) == sudo_args[3:]
    assert [step["name"] for step in task.client.posted] == ["ran"]


async def test_relative_deploy_script_is_resolved_below_the_services_root(
    task, fake_sudo, write_deploy_script, tmp_path, monkeypatch
):
    import json

    monkeypatch.setattr(tasks.settings, "services_dir_name", "services")
    monkeypatch.setattr(tasks.settings, "project_root", tmp_path)
    write_deploy_script(tmp_path / "services" / "dummy" / "deploy.sh")

    await run_deploy_steps_with(task, fake_sudo, "dummy/deploy.sh", monkeypatch)

    sudo_args = json.loads((tmp_path / "sudo_args.json").read_text())
    assert sudo_args[2] == str(tmp_path / "services" / "dummy" / "deploy.sh")
    assert [step["name"] for step in task.client.posted] == ["ran"]


async def test_shell_syntax_in_the_deploy_script_is_not_interpreted(
    task, fake_sudo, write_deploy_script, tmp_path, monkeypatch
):
    """A script path with shell metacharacters is one argument: nothing else runs."""
    injected = tmp_path / "injected"
    script = tmp_path / "services" / f"deploy.sh; touch {injected} #"
    write_deploy_script(script)

    await run_deploy_steps_with(task, fake_sudo, str(script), monkeypatch)

    assert not injected.exists()
    assert [step["name"] for step in task.client.posted] == ["ran"]


async def test_shell_syntax_in_the_sudo_user_is_not_interpreted(
    task, fake_sudo, write_deploy_script, tmp_path, monkeypatch
):
    import json

    injected = tmp_path / "injected"
    script = tmp_path / "services" / "deploy.sh"
    write_deploy_script(script)
    sudo_user = f"deploy true; touch {injected};"

    await run_deploy_steps_with(task, fake_sudo, str(script), monkeypatch, sudo_user=sudo_user)

    assert not injected.exists()
    assert json.loads((tmp_path / "sudo_args.json").read_text())[:3] == ["-u", sudo_user, str(script)]


async def test_binary_console_output_and_valid_unicode_identity_stay_compatible(task, run_child):
    run_child(
        r"""
        import json, sys
        sys.stdout.buffer.write(b"\xff\xfe not utf-8\n")
        print(json.dumps({"name": "valid \ufffd \u00e4", "state": "success"}), flush=True)
        """
    )
    await task.deploy_steps()
    assert [step["name"] for step in task.client.posted] == ["valid � ä"]


@pytest.mark.parametrize(
    "record",
    [
        {"name": None, "state": "success"},
        {"name": True, "state": "success"},
        {"name": 42, "state": "success"},
        {"name": ["private-marker"], "state": "success"},
        {"name": {"private-marker": 1}, "state": "success"},
        {"name": "ä" * 256, "state": "success"},
        {"name": "private-marker" * 40000, "state": "success"},
        {"name": "private-marker\ud800", "state": "success"},
        {"name": "private-marker\x00", "state": "success"},
        {"name": "private-marker"},
        {"name": "private-marker", "state": "pending"},
        {"name": "private-marker", "state": None},
        {"name": "private-marker", "state": ["success"]},
        {"name": "private-marker", "state": "private-state-marker" * 40000},
    ],
    ids=[
        "null",
        "bool",
        "number",
        "list",
        "object",
        "256-chars",
        "large-name",
        "lone-surrogate",
        "nul",
        "missing-state",
        "pending",
        "null-state",
        "list-state",
        "large-state",
    ],
)
async def test_invalid_step_identity_never_reaches_reporter_or_logs(task, run_child, record, capsys):
    seen = run_child(
        f"""
        import json
        print(json.dumps({record!r}), flush=True)
        print(json.dumps({{"name": "after", "state": "success"}}), flush=True)
        """
    )
    with pytest.raises(RuntimeError, match="invalid runner protocol"):
        await task.run_deploy()

    assert [step["name"] for step in task.client.posted if step is not None] == ["after", "failed step"]
    assert task.client.posted[-1] is None  # finish only after the accepted failure
    assert task.client.posted[-2]["state"] == "failure"
    diagnostic = capsys.readouterr().err
    assert diagnostic == "fastdeploy deploy task: invalid runner protocol: invalid step identity\n"
    assert len(seen["cleanups"]) == 1
    assert not seen["cleanups"][0].exists()


async def test_step_identity_exact_limit_matches_api_schema(task, run_child):
    from deploy.entrypoints.helper_models import StepResult

    run_child(
        """
        import json
        steps = [("ä" * 255, "running"), ("ä" * 255, "success"), ("", "success"), ("failed", "failure")]
        for name, state in steps:
            print(json.dumps({"name": name, "state": state}), flush=True)
        """
    )
    await task.deploy_steps()
    assert [step["name"] for step in task.client.posted] == ["ä" * 255, "ä" * 255, "", "failed"]
    for step in task.client.posted:
        StepResult.model_validate(step)
