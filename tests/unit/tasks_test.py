import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import patch

import httpx
import pytest

from deploy.domain.model import Step
from deploy.tasks import DeploymentContext, DeployTask

pytestmark = pytest.mark.asyncio


class Response:
    def __init__(self, content):
        self.content = content

    def json(self):
        return self.content

    async def aiter_raw(self, chunk_size):
        if False:
            yield b""

    def raise_for_status(self):
        pass


class Client:
    def __init__(self):
        self.post_calls = []
        self.current_id = 0
        self.raise_connect_error = False

    @asynccontextmanager
    async def stream(self, method, url, **kwargs):
        yield await getattr(self, method)(url, **kwargs)

    async def put(self, url, json=None):
        return Response({})

    async def post(self, url, json=None):
        if self.raise_connect_error:
            raise httpx.HTTPStatusError(
                "connection error",
                response=httpx.Response(status_code=502),
                request=httpx.Request(method="post", url=url),
            )
        self.post_calls.append(json)
        content = dict(json)
        self.current_id += 1
        content["id"] = self.current_id
        return Response(content)


@pytest.fixture
def task_kwargs():
    task_attrs = ["deploy_script", "access_token", "steps_url", "deployment_finish_url"]
    kwargs = {attr: attr for attr in task_attrs}
    kwargs["path_for_deploy"] = "/tmp/deploy"
    kwargs["deployment_id"] = "1"
    return kwargs


@pytest.fixture
def task(task_kwargs):
    context = DeploymentContext(env={"env": {"foo": "bar"}})
    return DeployTask(**task_kwargs, context=context, client=Client())


class Subprocess:
    PIPE = None
    STDOUT = None


class DeployProc:
    PIPE = None
    STDOUT = None
    pid = 2**30  # outside the OS pid range: this fake never owns a real group

    def __init__(
        self,
        stdout_lines: list,
        returncode: int = 0,
        exit_after_line: int | None = None,
    ):
        self._stdout_lines = stdout_lines
        self._lines_read = 0
        self._exit_after_line = exit_after_line
        self.waited_for_connection = False
        self.returncode = returncode

    @property
    def subprocess(self):
        return self

    @property
    def stdout(self):
        return self

    async def create_subprocess_exec(self, *args, **kwargs):
        return self

    async def readline(self):
        if (line := self._stdout_lines.pop(0)) is None:
            return ""
        self._lines_read += 1
        # Simulate process exiting while buffered data remains
        if self._exit_after_line is not None and self._lines_read >= self._exit_after_line:
            self.returncode = 0
        if line == "decodeerror":
            return line.encode("utf8")
        return json.dumps(line).encode("utf8")

    async def readuntil(self, separator=b"\n"):
        return await self.readline()

    async def sleep(self, duration):
        self.waited_for_connection = True

    async def wait(self):
        """Mock wait method for process completion."""
        return self.returncode


@pytest.mark.parametrize(
    "stdout_lines, expected_steps",
    [
        # None is sentinel for last line
        ([None], []),  # no steps deployed -> no steps posted
        ([{"foo": "bar"}, None], []),  # step with no name -> not posted
        ([{"name": "foo", "state": "success"}, None], [{"name": "foo"}]),  # step with name -> posted
        (["decodeerror", None], []),  # return no json line -> no step posted
    ],
)
async def test_deploy_steps_post(stdout_lines, expected_steps, task):
    with patch("deploy.tasks.asyncio.create_subprocess_exec", new=DeployProc(stdout_lines).create_subprocess_exec):
        await task.deploy_steps()
    actual_steps = [{"name": step["name"]} for step in task.client.post_calls]
    assert actual_steps == expected_steps


@pytest.mark.parametrize(
    "predefined_steps, deploy_lines, steps_posted",
    [
        # None is sentinel for last line
        ([], [None], []),  # no steps collected, no steps deployed -> no steps posted or put
        ([{"foo": "bar"}], [{"foo": "bar"}, None], []),  # no steps with names -> no steps posted
        (
            [
                {"name": "bar", "id": 1},
                {"name": "foo", "id": 2},
            ],  # two steps because of current step is not None coverage
            # set state to make finish_step start next step
            [{"name": "bar", "state": "success"}, {"name": "foo", "state": "success"}, None],
            [{"id": None, "name": "bar"}, {"id": None, "name": "foo"}],
        ),  # happy path
    ],
)
async def test_task_run_deploy(predefined_steps, deploy_lines, steps_posted, task):
    # task.steps = [Step(**predefined) for predefined in predefined_steps if "name" in predefined]
    with patch("deploy.tasks.asyncio.create_subprocess_exec", new=DeployProc(deploy_lines).create_subprocess_exec):
        await task.run_deploy()
    post_calls = []
    for step in task.client.post_calls:
        base_step = {field: step[field] for field in ["id", "name"]}
        post_calls.append(base_step)
    assert post_calls == steps_posted


async def test_task_run_deploy_marks_failure_on_nonzero_exit(task):
    with (
        patch(
            "deploy.tasks.asyncio.create_subprocess_exec",
            new=DeployProc([None], returncode=126).create_subprocess_exec,
        ),
        pytest.raises(RuntimeError, match="deploy script exited with code 126"),
    ):
        await task.run_deploy()

    assert any(step["name"] == "failed step" for step in task.client.post_calls)


RUNNING_VERIFY = {"name": "verify", "state": "running"}
FINISHED = {"event": "finish", "status": "success"}


@pytest.mark.parametrize(
    "lines, unfinished",
    [
        ([{"name": "copy", "state": "success"}, RUNNING_VERIFY], "'verify'"),
        ([RUNNING_VERIFY, {"name": "other", "state": "success"}], "'verify'"),
        # started again after its result
        ([RUNNING_VERIFY, {"name": "verify", "state": "success"}, RUNNING_VERIFY], "'verify'"),
        ([{"name": "copy", "state": "running"}, RUNNING_VERIFY], "'copy', 'verify'"),
        # only a successful finish, and only for the steps started before it
        ([RUNNING_VERIFY, {"event": "finish", "status": "failure"}], "'verify'"),
        ([FINISHED, RUNNING_VERIFY], "'verify'"),
    ],
)
async def test_started_step_without_result_fails_the_deployment(task, lines, unfinished):
    with (
        patch("deploy.tasks.asyncio.create_subprocess_exec", new=DeployProc([*lines, None]).create_subprocess_exec),
        pytest.raises(RuntimeError, match=f"started steps without a result: {unfinished}$"),
    ):
        await task.run_deploy()

    failed_step = task.client.post_calls[-1]
    assert (failed_step["name"], failed_step["state"]) == ("failed step", "failure")
    assert failed_step["message"].endswith(f"started steps without a result: {unfinished}")


@pytest.mark.parametrize(
    "lines",
    [
        [RUNNING_VERIFY, RUNNING_VERIFY, {"name": "verify", "state": "success"}],
        [RUNNING_VERIFY, {"name": "verify", "state": "failure"}],
        # the runner states its success itself, whatever progress it left open
        [RUNNING_VERIFY, {"name": "result", "state": "success"}, FINISHED],
    ],
)
async def test_completed_steps_or_a_successful_finish_add_no_failure(task, lines):
    with patch("deploy.tasks.asyncio.create_subprocess_exec", new=DeployProc([*lines, None]).create_subprocess_exec):
        await task.run_deploy()

    reported = [line["name"] for line in lines if "name" in line]
    assert [step["name"] for step in task.client.post_calls] == reported


async def test_deploy_steps_drains_stdout_after_process_exits(task):
    """
    Regression test: ensure all buffered stdout is processed even when
    the subprocess exits quickly.

    This tests the fix for a race condition where the loop checked
    proc.returncode after readline() but before processing the data,
    causing output to be discarded when the process exited while
    buffered data remained in stdout.
    """
    stdout_lines = [
        {"name": "step1", "state": "success"},
        {"name": "step2", "state": "success"},
        {"name": "step3", "state": "success"},
        {"name": "step4", "state": "success"},
        None,  # EOF sentinel
    ]
    # Process exits after reading line 1, but lines 2-4 are still buffered
    mock_proc = DeployProc(stdout_lines, exit_after_line=1)

    with patch("deploy.tasks.asyncio.create_subprocess_exec", new=mock_proc.create_subprocess_exec):
        await task.deploy_steps()

    # All 4 steps should be posted, not just the first one
    posted_names = [step["name"] for step in task.client.post_calls]
    assert posted_names == ["step1", "step2", "step3", "step4"]


class FlakyClient(Client):
    """Fails the first post/put calls with the given errors, then succeeds."""

    def __init__(self, post_errors=(), put_errors=()):
        super().__init__()
        self.post_errors = list(post_errors)
        self.put_errors = list(put_errors)
        self.post_attempts = 0
        self.put_attempts = 0

    async def post(self, url, json=None):
        self.post_attempts += 1
        if self.post_errors:
            raise self.post_errors.pop(0)
        return await super().post(url, json=json)

    async def put(self, url, json=None):
        self.put_attempts += 1
        if self.put_errors:
            raise self.put_errors.pop(0)
        return await super().put(url, json=json)


def connect_error():
    return httpx.ConnectError("connection refused", request=httpx.Request("POST", "http://api/steps/"))


def status_error(status_code):
    request = httpx.Request("POST", "http://api/steps/")
    return httpx.HTTPStatusError(
        "status error", request=request, response=httpx.Response(status_code=status_code, request=request)
    )


@pytest.fixture
def no_sleep():
    sleeps = []

    async def fake_sleep(duration):
        sleeps.append(duration)

    with patch("deploy.tasks.asyncio.sleep", new=fake_sleep):
        yield sleeps


def make_task(task_kwargs, client):
    return DeployTask(**task_kwargs, context=DeploymentContext(), client=client)


async def test_send_step_retries_transport_errors_with_backoff(task_kwargs, no_sleep):
    client = FlakyClient(post_errors=[connect_error(), connect_error()])
    task = make_task(task_kwargs, client)

    await task.finish_step({"name": "foo", "state": "success"})

    assert client.post_attempts == 3
    assert [step["name"] for step in client.post_calls] == ["foo"]
    assert no_sleep == [task.sleep_on_fail, task.sleep_on_fail * 2]


async def test_send_step_retries_server_errors(task_kwargs, no_sleep):
    client = FlakyClient(post_errors=[status_error(502)])
    task = make_task(task_kwargs, client)

    await task.finish_step({"name": "foo", "state": "success"})

    assert [step["name"] for step in client.post_calls] == ["foo"]


async def test_send_step_does_not_retry_client_errors(task_kwargs, no_sleep, capsys):
    client = FlakyClient(post_errors=[status_error(422)])
    task = make_task(task_kwargs, client)

    await task.finish_step({"name": "foo", "state": "success"})

    assert client.post_attempts == 1
    assert client.post_calls == []
    assert "dropped step 'foo'" in capsys.readouterr().err


async def test_send_step_logs_dropped_step_after_last_attempt(task_kwargs, no_sleep, capsys):
    client = FlakyClient(post_errors=[connect_error() for _ in range(10)])
    task = make_task(task_kwargs, client)

    assert await task.send_step(task.steps_url, Step(name="foo")) is False

    assert client.post_attempts == task.attempts
    err = capsys.readouterr().err
    assert "dropped step 'foo'" in err
    assert "access_token" not in err


async def test_deploy_steps_keeps_draining_stdout_after_failed_post(task_kwargs, no_sleep):
    client = FlakyClient(post_errors=[connect_error() for _ in range(4)])
    task = make_task(task_kwargs, client)
    stdout_lines = [
        {"name": "step1", "state": "success"},
        {"name": "step2", "state": "success"},
        {"name": "step3", "state": "success"},
        None,
    ]
    proc = DeployProc(stdout_lines)

    with (
        patch("deploy.tasks.asyncio.create_subprocess_exec", new=proc.create_subprocess_exec),
        pytest.raises(RuntimeError, match="unacknowledged step reports"),
    ):
        await task.deploy_steps()

    assert proc._lines_read == 3
    assert [step["name"] for step in client.post_calls] == ["step2", "step3"]


async def test_deploy_steps_logs_nameless_result_bounded_without_values(task, capsys):
    secret = "s3cr3t-value"
    nameless = {"token": secret, "k" * 500: secret} | {f"key{i}": secret for i in range(50)}
    with patch("deploy.tasks.asyncio.create_subprocess_exec", new=DeployProc([nameless, None]).create_subprocess_exec):
        await task.deploy_steps()

    assert task.client.post_calls == []
    captured = capsys.readouterr()
    assert captured.out == ""
    [line] = captured.err.splitlines()
    assert line.startswith("fastdeploy deploy task: step result not posted: no name in JSON object of ")
    assert f"of {len(json.dumps(nameless).encode())} bytes" in line
    assert "'token'" in line
    assert "... 42 more" in line
    assert secret not in line
    assert "k" * 41 not in line
    assert len(line) < 1000


@pytest.mark.parametrize(
    "finish",
    [
        # Exact records printed by finish_stdout() of the ops-deploy Echoport runners.
        {"event": "finish", "status": "success"},
        {"event": "finish", "status": "success", "message": "Backup completed: backups/x/2026-11-26.tar.gz"},
        {"event": "finish", "status": "failure", "message": "Backup failed: boom"},
    ],
)
async def test_deploy_steps_accepts_echoport_finish_event_silently(task, capsys, finish):
    stdout_lines = [
        {"name": "init", "state": "success", "message": "Configuration validated"},
        {"name": "result", "state": "success", "message": 'ECHOPORT_RESULT:{"success": true}'},
        finish,
        None,
    ]
    with patch("deploy.tasks.asyncio.create_subprocess_exec", new=DeployProc(stdout_lines).create_subprocess_exec):
        await task.deploy_steps()

    assert [step["name"] for step in task.client.post_calls] == ["init", "result"]
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "record",
    [
        {"event": "finish", "status": "done"},
        {"event": "start", "status": "success"},
        {"event": "finish", "status": "success", "extra": "x"},
        {"event": "finish", "status": "success", "message": ["x"]},
    ],
)
async def test_deploy_steps_still_logs_unknown_event_records(task, capsys, record):
    with patch("deploy.tasks.asyncio.create_subprocess_exec", new=DeployProc([record, None]).create_subprocess_exec):
        await task.deploy_steps()

    assert task.client.post_calls == []
    assert "step result not posted: no name in JSON object" in capsys.readouterr().err


async def test_deploy_steps_keeps_draining_stdout_after_invalid_step(task, capsys):
    stdout_lines = [{"name": "step1", "state": "success"}, {"name": "step2", "state": "success"}, None]
    proc = DeployProc(stdout_lines)

    with (
        patch("deploy.tasks.asyncio.create_subprocess_exec", new=proc.create_subprocess_exec),
        patch.object(DeployTask, "finish_step", side_effect=[ValueError("boom"), True]) as finish_step,
        pytest.raises(RuntimeError, match="unacknowledged step reports"),
    ):
        await task.deploy_steps()

    assert finish_step.call_count == 2
    assert "could not report step 'step1'" in capsys.readouterr().err


async def test_run_deploy_finishes_after_step_post_failures(task_kwargs, no_sleep):
    # all attempts for step1 fail, the failed step is reported
    client = FlakyClient(post_errors=[connect_error() for _ in range(4)])
    task = make_task(task_kwargs, client)
    proc = DeployProc([{"name": "step1", "state": "success"}, None], returncode=1)

    with (
        patch("deploy.tasks.asyncio.create_subprocess_exec", new=proc.create_subprocess_exec),
        pytest.raises(RuntimeError, match="exited with code 1"),
    ):
        await task.run_deploy()

    assert [step["name"] for step in client.post_calls] == ["failed step"]
    assert client.put_attempts == 1


class UnformattableError(RuntimeError):
    def __str__(self) -> str:
        raise ValueError("cannot format error")


async def test_run_deploy_reports_type_when_primary_error_cannot_be_formatted(task):
    primary_error = UnformattableError()
    with (
        patch.object(DeployTask, "deploy_steps", side_effect=primary_error),
        pytest.raises(UnformattableError) as error,
    ):
        await task.run_deploy()

    assert error.value is primary_error
    [failed_step] = task.client.post_calls
    assert failed_step["name"] == "failed step"
    assert failed_step["state"] == "failure"
    assert failed_step["message"] == "deployment failed: UnformattableError"


async def test_run_deploy_preserves_primary_error_when_report_error_cannot_be_formatted(task, capsys):
    primary_error = RuntimeError("script failed")
    with (
        patch.object(DeployTask, "deploy_steps", side_effect=primary_error),
        patch.object(DeployTask, "finish_step", side_effect=UnformattableError()),
        patch.object(DeployTask, "finish_deployment") as finish,
        pytest.raises(RuntimeError) as error,
    ):
        await task.run_deploy()

    assert error.value is primary_error
    finish.assert_not_awaited()
    assert "could not report failed step: UnformattableError" in capsys.readouterr().err


async def test_finish_deployment_is_retried(task_kwargs, no_sleep):
    client = FlakyClient(put_errors=[connect_error(), status_error(503)])
    task = make_task(task_kwargs, client)
    proc = DeployProc([None])

    with patch("deploy.tasks.asyncio.create_subprocess_exec", new=proc.create_subprocess_exec):
        await task.run_deploy()

    assert client.put_attempts == 3


async def test_finish_deployment_failure_does_not_replace_original_error(task_kwargs, no_sleep, capsys):
    client = FlakyClient(put_errors=[connect_error() for _ in range(100)])
    task = make_task(task_kwargs, client)
    proc = DeployProc([None], returncode=2)

    with (
        patch("deploy.tasks.asyncio.create_subprocess_exec", new=proc.create_subprocess_exec),
        pytest.raises(RuntimeError, match="exited with code 2"),
    ):
        await task.run_deploy()

    assert client.put_attempts == task.finish_attempts
    assert [step["name"] for step in client.post_calls] == ["failed step"]
    assert "could not finish deployment" in capsys.readouterr().err


@pytest.mark.parametrize("primary_error", [RuntimeError("script failed"), None], ids=["failed", "successful"])
async def test_cancellation_during_finish_deployment(task, capsys, primary_error):
    requests = []
    finishing = asyncio.Event()

    async def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "PUT":
            finishing.set()
            await asyncio.Event().wait()
        return httpx.Response(200, stream=httpx.ByteStream(b""))

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        task.client = client
        task.steps_url = "http://test/steps"
        task.deployment_finish_url = "http://test/finish"
        with patch.object(DeployTask, "deploy_steps", side_effect=primary_error):
            running = asyncio.create_task(task.run_deploy())
            await asyncio.wait_for(finishing.wait(), timeout=1)
            running.cancel("finish interrupted")
            expected_type = type(primary_error) if primary_error is not None else asyncio.CancelledError
            with pytest.raises(expected_type) as error:
                await running

    if primary_error is None:
        assert error.value.args == ("finish interrupted",)
        assert [request.method for request in requests] == ["PUT"]
    else:
        assert error.value is primary_error
        assert [request.method for request in requests] == ["POST", "PUT"]
        failed_step = json.loads(requests[0].content)
        assert failed_step["name"] == "failed step"
        assert failed_step["state"] == "failure"
        assert failed_step["message"] == "deployment failed: script failed"
        assert "deployment finalization was cancelled" in capsys.readouterr().err


async def test_failed_step_report_gets_finish_attempts(task_kwargs, no_sleep):
    client = FlakyClient(post_errors=[connect_error() for _ in range(5)])
    task = make_task(task_kwargs, client)
    proc = DeployProc([None], returncode=2)

    with (
        patch("deploy.tasks.asyncio.create_subprocess_exec", new=proc.create_subprocess_exec),
        pytest.raises(RuntimeError, match="exited with code 2"),
    ):
        await task.run_deploy()

    assert [step["name"] for step in client.post_calls] == ["failed step"]
    assert client.put_attempts == 1


async def test_deployment_not_finished_when_failure_cannot_be_reported(task_kwargs, no_sleep, capsys):
    """Finishing would remove the open steps and make the failed deployment look successful."""
    client = FlakyClient(post_errors=[connect_error() for _ in range(100)])
    task = make_task(task_kwargs, client)
    proc = DeployProc([None], returncode=2)

    with (
        patch("deploy.tasks.asyncio.create_subprocess_exec", new=proc.create_subprocess_exec),
        pytest.raises(RuntimeError, match="exited with code 2"),
    ):
        await task.run_deploy()

    assert client.put_attempts == 0
    assert "not finishing the deployment" in capsys.readouterr().err


async def test_cancelled_deployment_reports_failure_before_finishing(task):
    with (
        patch.object(DeployTask, "deploy_steps", side_effect=asyncio.CancelledError()),
        pytest.raises(asyncio.CancelledError),
    ):
        await task.run_deploy()

    [failed_step] = task.client.post_calls
    assert failed_step["name"] == "failed step"
    assert failed_step["message"] == "deployment failed: CancelledError"


@pytest.mark.parametrize("primary_error", [RuntimeError("script failed"), asyncio.CancelledError("script cancelled")])
async def test_cancelled_failure_report_preserves_original_error(task, capsys, primary_error):
    requests = []
    reporting = asyncio.Event()

    async def handle(request):
        requests.append(request)
        reporting.set()
        await asyncio.Event().wait()

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        task.client = client
        task.steps_url = "http://test/steps"
        task.deployment_finish_url = "http://test/finish"
        with patch.object(DeployTask, "deploy_steps", side_effect=primary_error):
            running = asyncio.create_task(task.run_deploy())
            await asyncio.wait_for(reporting.wait(), timeout=1)
            running.cancel("failure reporting interrupted")
            with pytest.raises(type(primary_error)) as error:
                await running

    assert error.value is primary_error
    assert [request.method for request in requests] == ["POST"]
    stderr = capsys.readouterr().err
    assert "failed step reporting was cancelled" in stderr
    assert "not finishing the deployment" in stderr


async def test_deploy_steps_skips_json_that_is_not_an_object(task):
    proc = DeployProc([[], "a string", 42, {"name": "step1", "state": "success"}, None])

    with patch("deploy.tasks.asyncio.create_subprocess_exec", new=proc.create_subprocess_exec):
        await task.deploy_steps()

    assert [step["name"] for step in task.client.post_calls] == ["step1"]


async def test_finish_deployment_failure_is_raised_without_original_error(task_kwargs, no_sleep):
    client = FlakyClient(put_errors=[connect_error() for _ in range(100)])
    task = make_task(task_kwargs, client)
    proc = DeployProc([None])

    with (
        patch("deploy.tasks.asyncio.create_subprocess_exec", new=proc.create_subprocess_exec),
        pytest.raises(httpx.ConnectError),
    ):
        await task.run_deploy()


@pytest.mark.parametrize(
    "error_message, expected",
    [
        (["first", "second"], '["first", "second"]'),
        ({"msg": "failed"}, '{"msg": "failed"}'),
        (42, "42"),
        (None, ""),
        ("", ""),
        ("plain", "plain"),
    ],
)
async def test_finish_step_coerces_error_message_to_text(error_message, expected, task):
    await task.finish_step({"name": "foo", "state": "failure", "error_message": error_message})

    assert task.client.post_calls[0]["message"] == expected


@pytest.mark.parametrize("field", ["message", "error_message"])
@pytest.mark.parametrize(
    "text, expected",
    [
        ("output with \x00 in it", "output with \ufffd in it"),
        (b"caf\xe9".decode("utf-8", "surrogateescape"), "caf\ufffd"),
        ("umlaut \u00e4 and \U0001f600", "umlaut \u00e4 and \U0001f600"),
    ],
)
async def test_finish_step_replaces_characters_the_api_cannot_store(field, text, expected, task):
    assert await task.finish_step({"name": "foo", "state": "success", field: text})

    assert task.client.post_calls[0]["message"] == expected


class RawDeployProc(DeployProc):
    async def readline(self):
        return self._stdout_lines.pop(0)


@pytest.mark.parametrize(
    "invalid",
    [
        b'{"name":"hidden failure","state":"failure","state":"success"}',
        b'{"name":"hidden failure","name":"other","state":"success"}',
        b'{"name":"bad","misc":{"secret":1,"secret":2}}',
        b'{"name":"bad","misc":' + b"[" * 20000 + b"0" + b"]" * 20000 + b"}",
        b'{"name":"bad","misc":' + b"9" * 10000 + b"}",
        b'{"name":"bad","misc":NaN}',
        b'{"name":"bad","misc":1e9999}',
        b'{"name":"bad",',
        b'  { "name": "bad", "state": ',
    ],
    ids=["state", "name", "nested-duplicate", "depth", "integer", "nan", "float-overflow", "syntax", "spaced-syntax"],
)
@pytest.mark.parametrize("returncode", [0, 3])
async def test_invalid_protocol_drains_later_steps_but_prevents_green_completion(task, invalid, capsys, returncode):
    proc = RawDeployProc([invalid, b'{"name":"after","state":"success"}', b""], returncode=returncode)
    with (
        patch("deploy.tasks.asyncio.create_subprocess_exec", new=proc.create_subprocess_exec),
        patch.object(DeployTask, "finish_deployment") as finish,
        pytest.raises(RuntimeError, match="exited with code 3" if returncode else "invalid runner protocol"),
    ):
        await task.run_deploy()

    assert [step["name"] for step in task.client.post_calls] == ["after", "failed step"]
    assert task.client.post_calls[-1]["state"] == "failure"
    if returncode:
        assert "exited with code 3" in task.client.post_calls[-1]["message"]
    finish.assert_awaited_once()
    assert "invalid runner protocol" in capsys.readouterr().err


@pytest.mark.parametrize("failure_accepted", [True, False])
async def test_lost_report_with_exit_zero_requires_accepted_failure(task_kwargs, failure_accepted):
    requests = []

    def respond(request):
        requests.append(request)
        if request.method == "POST":
            report = json.loads(request.content)
            if report["name"] == "lost" or (report["name"] == "failed step" and not failure_accepted):
                return httpx.Response(503)
        return httpx.Response(200, stream=httpx.ByteStream(b""))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        task = make_task(
            task_kwargs
            | {
                "sleep_on_fail": 0,
                "steps_url": "http://test/steps",
                "deployment_finish_url": "http://test/finish",
            },
            client,
        )
        proc = DeployProc([{"name": "lost", "state": "failure"}, {"name": "after", "state": "success"}, None])
        with (
            patch("deploy.tasks.asyncio.create_subprocess_exec", new=proc.create_subprocess_exec),
            pytest.raises(RuntimeError, match="unacknowledged step reports"),
        ):
            await task.run_deploy()

    posts = [json.loads(r.content) for r in requests if r.method == "POST"]
    assert [p["name"] for p in posts[: task.attempts]] == ["lost"] * task.attempts
    assert posts[task.attempts]["name"] == "after"
    assert posts[-1]["name"] == "failed step"
    assert posts[-1]["state"] == "failure"
    assert sum(r.method == "PUT" for r in requests) == int(failure_accepted)
    # Every retry retains the same identity for the API's existing replay guard.
    assert all(p == posts[0] for p in posts[: task.attempts])


@pytest.mark.parametrize(
    "console",
    [
        b"[WARNING]: Platform linux on host web is using the discovered Python interpreter",
        b"[DEPRECATION WARNING]: something is deprecated",
        b"[2026-11-14 10:00] [INFO] starting",
        b"{",
        b"[",
        b"{not json",
        b"[1, 2,",
    ],
    ids=["ansible-warning", "deprecation", "log-prefix", "bare-brace", "bare-bracket", "brace-text", "array"],
)
async def test_bracket_prefixed_console_output_keeps_exit_zero_run_green(task, console, capsys):
    proc = RawDeployProc([console, b'{"name":"after","state":"success"}', b""], returncode=0)
    with (
        patch("deploy.tasks.asyncio.create_subprocess_exec", new=proc.create_subprocess_exec),
        patch.object(DeployTask, "finish_deployment") as finish,
    ):
        await task.run_deploy()

    assert [step["name"] for step in task.client.post_calls] == ["after"]
    finish.assert_awaited_once()
    assert "invalid runner protocol" not in capsys.readouterr().err
