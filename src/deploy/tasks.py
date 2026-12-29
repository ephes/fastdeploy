#!/usr/bin/env python

import asyncio
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

import httpx
from pydantic import BaseModel, Field, PrivateAttr, TypeAdapter, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .auth import create_access_token
from .config import settings
from .domain.model import MAX_STEP_NAME_LENGTH, REPORTED_STEP_STATES, Deployment, Step
from .runner_limits import (
    DEPLOY_STOP_TIMEOUT,
    REPORT_RESPONSE_TIMEOUT_SECONDS,
    RETRY_MAX_ATTEMPTS,
    RETRY_MAX_BACKOFF_SECONDS,
)
from .secure_config import REMOVE_CONFIG_VARIABLE, SecureConfig, get_config_from_env, remove_config_from_env


def run_deploy(environment):  # pragma no cover
    """Run deployment in a subprocess with secure configuration."""
    # Create secure configuration file
    secure_config = SecureConfig()

    # Extract deployment ID from environment or generate one
    deployment_id = environment.get("DEPLOYMENT_ID", "deploy_" + str(datetime.now(timezone.utc).timestamp()))

    # Create secure config file with sensitive data
    config_path = secure_config.create_deployment_config(
        deployment_id=deployment_id,
        access_token=environment.get("ACCESS_TOKEN", ""),
        deploy_script=environment.get("DEPLOY_SCRIPT", ""),
        steps_url=environment.get("STEPS_URL", ""),
        deployment_finish_url=environment.get("DEPLOYMENT_FINISH_URL", ""),
        context=json.loads(environment.get("CONTEXT", "{}")),
        path_for_deploy=environment.get("PATH_FOR_DEPLOY", ""),
        ssh_auth_sock=environment.get("SSH_AUTH_SOCK"),
    )

    # Create minimal environment with only config file path
    clean_env = {
        "DEPLOY_CONFIG_FILE": str(config_path),
        REMOVE_CONFIG_VARIABLE: "1",
        "DEPLOYMENT_MAX_RUNTIME_SECONDS": str(settings.deployment_max_runtime_seconds),
        # The runner re-validates settings at import; pass the lifetime the runtime was admitted with.
        "DEPLOYMENT_ACCESS_TOKEN_EXPIRE_MINUTES": str(settings.deployment_access_token_expire_minutes),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": os.environ.get("LANG", "en_US.UTF-8"),
    }

    command = [sys.executable, "-m", "deploy.tasks"]  # make relative imports work
    try:
        process = subprocess.Popen(command, start_new_session=True, env=clean_env)
    except BaseException:
        secure_config.cleanup_config(config_path)
        raise

    def cleanup_after_exit():
        try:
            process.wait()
        finally:
            secure_config.cleanup_config(config_path)

    try:
        threading.Thread(target=cleanup_after_exit, daemon=True, name="deployment-config-cleanup").start()
    except BaseException as error:
        # Popen succeeded: we own its new process group even if supervision did not.
        try:
            stop_launch_process(process)
        finally:
            secure_config.cleanup_config(config_path)
        if isinstance(error, Exception):
            raise RuntimeError("Could not start deployment supervisor") from error
        raise


# Launcher supervision failure is synchronous on the API loop. Allow only
# 100 ms each for TERM, KILL and reaping (300 ms total), then report failure.
LAUNCH_STOP_TIMEOUT_SECONDS = 0.1


def stop_launch_process(process: subprocess.Popen) -> None:
    """Stop only the just-created session's group, then reap its leader."""
    try:
        gone = False
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
                gone = True
                break
            deadline = time.monotonic() + LAUNCH_STOP_TIMEOUT_SECONDS
            while True:
                process.poll()  # reap the leader even when descendants outlive it
                try:
                    os.killpg(process.pid, 0)
                except ProcessLookupError:
                    gone = True
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.05, remaining))
            if gone:
                break
        if not gone:
            DeployTask.log("launcher group exit not confirmed within cleanup budget")
    except Exception as error:
        DeployTask.log(f"launcher group cleanup failed: {type(error).__name__}")
    finally:
        try:
            process.wait(timeout=LAUNCH_STOP_TIMEOUT_SECONDS)
        except Exception as error:
            DeployTask.log(f"launcher reap failed: {type(error).__name__}")


class DeploymentContext(BaseModel):
    """
    Pass some context for a deployment. For example when deploying a new
    podcast, we need to pass the domain name and the port of the application
    server.
    """

    env: dict = {}


def get_deploy_environment(deployment: Deployment, deploy_script: str) -> dict:
    payload = {
        "type": "deployment",
        "deployment": deployment.id,
    }
    access_token = create_access_token(
        payload=payload,
        expires_delta=timedelta(minutes=settings.deployment_access_token_expire_minutes),
    )
    environment = {
        "DEPLOYMENT_ID": str(deployment.id),
        "ACCESS_TOKEN": access_token,
        "DEPLOY_SCRIPT": deploy_script,
        "STEPS_URL": settings.steps_url,
        "DEPLOYMENT_FINISH_URL": settings.deployment_finish_url,
        "CONTEXT": DeploymentContext(**deployment.context).model_dump_json(),
        "PATH_FOR_DEPLOY": settings.path_for_deploy,
    }
    if ssh_auth_sock := os.environ.get("SSH_AUTH_SOCK"):
        environment["SSH_AUTH_SOCK"] = ssh_auth_sock
    return environment


MAX_ASYNCIO_STDOUT_SIZE = 1024 * 1024 * 10  # 10 MiB, longer output lines are skipped as a whole
REPORT_RESPONSE_MAX_BYTES = 4096
MAX_STEP_MESSAGE_SIZE = 4096
# Characters a step message may contain in Python, but neither the report (lone
# surrogates are not encodable as UTF-8) nor PostgreSQL (NUL) can carry.
UNSTORABLE_CHARACTERS = re.compile("[\x00\ud800-\udfff]")
# A JSON object without a name is logged with at most this many keys, each shortened to this size
MAX_LOGGED_RESULT_KEYS = 10
MAX_LOGGED_RESULT_KEY_SIZE = 40
MAX_RESULT_DEPTH = 64
# A line that opens a JSON object with a member name looks like a runner
# record. Other bracket-prefixed console output, for example Ansible's
# "[WARNING]: ..." on the merged stderr or a bare "{" of pretty-printed JSON,
# stays ordinary output.
RUNNER_RECORD_PREFIX = re.compile(rb'\s*\{\s*"')
# Echoport backup runners end with {"event": "finish", "status": ..., "message": ...}.
# Their outcome is already reported as the named "result" step, so this record is
# accepted without a report or a log line. A successful one also covers steps the
# runner started without reporting their result.
RUNNER_FINISH_EVENT_KEYS = frozenset({"event", "status", "message"})
RUNNER_FINISH_EVENT_STATUSES = ("success", "failure")


def is_runner_finish_event(record: dict) -> bool:
    """Whether a JSON object is the terminal finish event of an Echoport runner."""
    return (
        record.get("event") == "finish"
        and record.get("status") in RUNNER_FINISH_EVENT_STATUSES
        and set(record) <= RUNNER_FINISH_EVENT_KEYS
        and isinstance(record.get("message", ""), str)
    )


def is_utf8_encodable(value: str) -> bool:
    """Whether a decoded JSON string can be sent as UTF-8.

    Strict UTF-8 wire decoding does not reject JSON escapes for lone
    surrogates (for example ``"\\ud800"``); such a string cannot be encoded
    for the report request and must be refused like any invalid identity.
    """
    try:
        value.encode("UTF-8")
    except UnicodeEncodeError:
        return False
    return True


def unique_result_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate runner result member")
        result[key] = value
    return result


def finite_result_number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nonfinite runner result number")
    return number


def validate_result_depth(value: Any, depth: int = 0) -> None:
    # Bound downstream serialization as well as decoding. Some Python versions
    # decode nested arrays iteratively, others raise RecursionError themselves.
    if not isinstance(value, (dict, list)):
        return
    if depth >= MAX_RESULT_DEPTH:
        raise ValueError("runner result nesting exceeds limit")
    for child in value.values() if isinstance(value, dict) else value:
        validate_result_depth(child, depth + 1)


RetryAttempts = Annotated[int, Field(ge=1, le=RETRY_MAX_ATTEMPTS)]
RetryBackoff = Annotated[float, Field(ge=0, le=RETRY_MAX_BACKOFF_SECONDS, allow_inf_nan=False)]
retry_attempts_adapter: TypeAdapter[int] = TypeAdapter(RetryAttempts)
retry_backoff_adapter: TypeAdapter[float] = TypeAdapter(RetryBackoff)


class DeployTask(BaseSettings):
    """
    Run a complete deployment for a service:
      - get deploy token and steps via environment variables
      - run deploy script in a new process reading json from stdout
      - post finished steps back to application server
    """

    model_config = SettingsConfigDict(env_file=None, validate_assignment=True)

    # passed on to the deploy script as ``deployment_id`` in its config file
    deployment_id: str
    deploy_script: str
    access_token: str
    steps_url: str
    deployment_finish_url: str
    context: DeploymentContext
    path_for_deploy: str
    deployment_max_runtime_seconds: float = Field(
        settings.deployment_max_runtime_seconds, gt=0, le=86400, allow_inf_nan=False
    )
    attempts: RetryAttempts = 4
    # Finishing the deployment gets more attempts: if it is lost, the deployment stays
    # active and blocks new deployments of the service until it becomes stale.
    finish_attempts: RetryAttempts = 6
    sleep_on_fail: RetryBackoff = 3.0
    client: Any = None
    # The deploy script's process, if it could not be stopped
    _unstopped: asyncio.subprocess.Process | None = PrivateAttr(None)

    @field_validator("attempts", "finish_attempts", "sleep_on_fail", mode="before")
    @classmethod
    def reject_boolean_retry_settings(cls, value):
        if isinstance(value, bool):
            raise ValueError("retry settings must be numeric, not boolean")
        return value

    @property
    def headers(self):
        return {"authorization": f"Bearer {self.access_token}"}

    @staticmethod
    def limit_message_size(step):
        if len(step.message) > MAX_STEP_MESSAGE_SIZE:
            step.message = step.message[:MAX_STEP_MESSAGE_SIZE]
        return step

    @staticmethod
    def log(message: str) -> None:
        """
        Report problems of the deploy task on stderr. The task runs detached from the
        API process, so stderr (for example the journal) is the only place left when
        reporting to the API fails. Never log tokens or step messages here.
        """
        print(f"fastdeploy deploy task: {message}", file=sys.stderr, flush=True)

    @staticmethod
    def describe_nameless_result(step_result: dict, size: int) -> str:
        """
        Bounded description of a JSON object without a name: its size and a limited
        number of shortened keys. Values are never included, they may hold secrets.
        """
        keys = []
        for key in list(step_result)[:MAX_LOGGED_RESULT_KEYS]:
            if len(key) > MAX_LOGGED_RESULT_KEY_SIZE:
                key = key[:MAX_LOGGED_RESULT_KEY_SIZE] + "..."
            keys.append(repr(key))
        if (more := len(step_result) - len(keys)) > 0:
            keys.append(f"... {more} more")
        return f"no name in JSON object of {size} bytes with keys [{', '.join(keys)}]"

    @staticmethod
    def is_retryable(error: Exception) -> bool:
        """Transport errors and server errors may go away (for example during an API restart), 4xx won't."""
        if isinstance(error, httpx.TransportError):
            return True
        if isinstance(error, httpx.HTTPStatusError):
            return error.response.status_code >= 500
        return False

    async def request_with_retries(self, method: str, url: str, *, attempts: int, **kwargs) -> None:
        """
        Send a request to the API, retrying transport errors and 5xx responses with
        exponential backoff. Raises the last error when all attempts failed or the
        error is not retryable.
        """
        attempts = retry_attempts_adapter.validate_python(attempts, strict=True)
        backoff = retry_backoff_adapter.validate_python(self.sleep_on_fail, strict=True)
        for attempt in range(attempts):
            try:
                await self.request_once(method, url, **kwargs)
                return
            except httpx.HTTPError as e:
                if not self.is_retryable(e) or attempt == attempts - 1:
                    raise
                await asyncio.sleep(backoff * 2**attempt)

    async def request_once(self, method: str, url: str, **kwargs) -> None:
        """Discard bounded wire data, without decoding or logging response bodies."""
        status_error = None
        acknowledged = False
        try:
            # Bound the whole exchange, including stream closure.
            async with (
                asyncio.timeout(REPORT_RESPONSE_TIMEOUT_SECONDS),
                self.client.stream(method, url, **kwargs) as response,
            ):
                # Status alone decides error retries; never read an error body.
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as error:
                    status_error = error
                else:
                    size = 0
                    try:
                        async for chunk in response.aiter_raw(chunk_size=1024):
                            size += len(chunk)
                            if size > REPORT_RESPONSE_MAX_BYTES:
                                raise httpx.ReadError("report response exceeds byte limit", request=response.request)
                    except (Exception, asyncio.CancelledError) as error:
                        # HTTPX marks the response closed before awaiting aclose(),
                        # which aiter_raw() calls only after yielding the whole body.
                        acknowledged = response.is_closed and not isinstance(error, httpx.StreamError)
                        raise
                    acknowledged = True
        except Exception as error:
            if status_error is not None or acknowledged:
                with suppress(Exception):
                    self.log("could not close report response")
            elif isinstance(error, TimeoutError):
                raise httpx.ReadTimeout("report response exceeded elapsed limit") from error
            else:
                raise

        if status_error is not None:
            raise status_error

    async def send_step(self, step_url, step, attempts: int | None = None) -> bool:
        """
        Post a step to the API. Never raises on HTTP problems, so a failed post does not
        abort reading the deploy script output. Returns whether the step was accepted.
        """
        step = self.limit_message_size(step)
        attempts = self.attempts if attempts is None else attempts
        try:
            await self.request_with_retries("post", step_url, attempts=attempts, json=json.loads(step.json()))
            return True
        except httpx.HTTPError as e:
            self.log(f"dropped step {step.name!r} ({step.state}): {type(e).__name__}: {e}")
            return False

    async def finish_deployment(self) -> None:
        await self.request_with_retries("put", self.deployment_finish_url, attempts=self.finish_attempts)

    @staticmethod
    def as_text(value: Any) -> str:
        """Step messages must be strings, but Ansible may report a list or dict as `msg`."""
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        try:
            return json.dumps(value, default=str)
        except (TypeError, ValueError):
            return str(value)

    async def finish_step(self, step_result, attempts: int | None = None) -> bool:
        step = Step(**step_result)
        step.finished = datetime.now(timezone.utc)
        step.message = self.as_text(step.message)
        error_message = self.as_text(step_result.get("error_message"))
        if len(error_message) > 0:
            step.message = error_message
        step.message = UNSTORABLE_CHARACTERS.sub("\N{REPLACEMENT CHARACTER}", step.message)
        return await self.send_step(self.steps_url, step, attempts=attempts)

    async def deploy_steps(self):
        """Run deployment steps with secure configuration."""
        # Handle absolute vs relative paths
        if self.deploy_script.startswith("/"):
            deploy_command = self.deploy_script
        else:
            deploy_command = str(settings.services_root / self.deploy_script)

        # Create secure config file for subprocess
        secure_config = SecureConfig()
        config_path = secure_config.create_deployment_config(
            deployment_id=self.deployment_id,
            access_token=self.access_token,
            deploy_script=self.deploy_script,
            steps_url=self.steps_url,
            deployment_finish_url=self.deployment_finish_url,
            context=self.context.model_dump(),
            path_for_deploy=self.path_for_deploy,
            ssh_auth_sock=os.environ.get("SSH_AUTH_SOCK"),
        )

        # An argument list, executed without a shell: the deploy script is one
        # argument (the path of the script, never a command line), so nothing
        # in the service config or the settings is interpreted by a shell.
        # The config file path is an argument instead of using --preserve-env.
        command = ["sudo", "-u", settings.sudo_user, deploy_command, "--config", str(config_path)]

        # Minimal environment without sensitive data
        env = {
            "PATH": self.path_for_deploy,
            "HOME": os.environ.get("HOME", "/tmp"),
            "LANG": os.environ.get("LANG", "en_US.UTF-8"),
            "DEPLOY_CONFIG_FILE": str(config_path),
        }

        proc = None
        primary_error = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                limit=MAX_ASYNCIO_STDOUT_SIZE,
                env=env,
                # Own process group, so the script and its descendants can be
                # stopped together when this task gives up on it.
                start_new_session=True,
            )

            async def subprocess_phase():
                invalid_protocol = False
                report_lost = False
                # Names of the steps the script started and has not completed yet.
                open_steps: dict[str, None] = {}
                # True while inside an output line longer than the stream limit
                # whose end has not been read yet.
                skipping = False
                while True:
                    started = datetime.now(timezone.utc)
                    try:
                        data = await proc.stdout.readuntil(b"\n")
                    except asyncio.IncompleteReadError as e:
                        # End of output: what is left is a last line without a
                        # newline, or nothing.
                        data = e.partial
                    except asyncio.LimitOverrunError as e:
                        # The line is longer than the stream limit and still in the
                        # buffer. Drop this part and keep dropping until its newline
                        # was read, instead of abandoning the script or mistaking
                        # the end of the line for a step result.
                        await proc.stdout.readexactly(e.consumed)
                        if not skipping:
                            self.log(f"skipped a deploy output line longer than {MAX_ASYNCIO_STDOUT_SIZE} bytes")
                        skipping = True
                        continue
                    if not data:
                        break
                    if skipping:
                        # the rest of the over-limit line, up to its newline
                        skipping = False
                        continue

                    # Do NOT check proc.returncode here. The process may have exited
                    # but still have buffered stdout data that must be processed.
                    # readuntil() reports the end only after all buffered output is read.

                    try:
                        # Protocol identities must retain their exact wire value.
                        decoded = data.decode("UTF-8")
                        step_result = json.loads(
                            decoded,
                            object_pairs_hook=unique_result_members,
                            parse_float=finite_result_number,
                            parse_constant=finite_result_number,
                        )
                        validate_result_depth(step_result)
                    except UnicodeDecodeError:
                        if RUNNER_RECORD_PREFIX.match(data):
                            invalid_protocol = True
                            self.log("invalid runner protocol: invalid UTF-8 record")
                        continue
                    except json.decoder.JSONDecodeError:
                        # Ordinary console output remains allowed, but a broken
                        # JSON record cannot silently erase terminal evidence.
                        if RUNNER_RECORD_PREFIX.match(data):
                            invalid_protocol = True
                            self.log("invalid runner protocol: malformed JSON record")
                        continue
                    except (ValueError, RecursionError, OverflowError, MemoryError):
                        invalid_protocol = True
                        # Do not expose member names, values or decoder input.
                        self.log("invalid runner protocol: ambiguous or resource-limited JSON record")
                        continue
                    if not isinstance(step_result, dict):
                        # valid JSON, but not a step result (for example a list) -> skip
                        continue
                    if "name" not in step_result:
                        if is_runner_finish_event(step_result):
                            if step_result["status"] == "success":
                                # The runner itself vouches for the progress it left open.
                                open_steps.clear()
                            continue
                        self.log(f"step result not posted: {self.describe_nameless_result(step_result, len(data))}")
                        continue
                    result_name = step_result["name"]
                    if (
                        not isinstance(result_name, str)
                        or len(result_name) > MAX_STEP_NAME_LENGTH
                        or not is_utf8_encodable(result_name)
                        or "\x00" in result_name
                        or step_result.get("state") not in REPORTED_STEP_STATES
                    ):
                        invalid_protocol = True
                        # Refuse before report construction or value-bearing logs.
                        self.log("invalid runner protocol: invalid step identity")
                        continue
                    if step_result["state"] == "running":
                        open_steps[result_name] = None
                    else:
                        open_steps.pop(result_name, None)
                    step_result["started"] = started
                    try:
                        if not await self.finish_step(step_result):
                            report_lost = True
                    except Exception as e:
                        report_lost = True
                        # Keep draining stdout, otherwise the deploy script blocks on a full pipe.
                        self.log(f"could not report step {result_name!r}: {type(e).__name__}: {e}")

                return_code = await proc.wait()
                if return_code != 0:
                    raise RuntimeError(f"deploy script exited with code {return_code}")
                if invalid_protocol:
                    raise RuntimeError("invalid runner protocol; deployment results are incomplete")
                if report_lost:
                    raise RuntimeError("unacknowledged step reports; deployment results are incomplete")
                if open_steps:
                    # Finishing would remove these steps and the others could look successful.
                    raise RuntimeError(f"started steps without a result: {', '.join(map(repr, open_steps))}")

            try:
                await asyncio.wait_for(subprocess_phase(), timeout=self.deployment_max_runtime_seconds)
            except asyncio.TimeoutError as error:
                raise RuntimeError(
                    f"deploy script exceeded the runtime limit of {self.deployment_max_runtime_seconds} seconds"
                ) from error
        except BaseException as error:
            primary_error = error
            raise
        finally:
            try:
                if proc is not None:
                    # Own one bounded teardown even after normal leader exit.
                    # Further cancellations must not cancel it or retire the
                    # config before group settlement and leader reaping.
                    cleanup = asyncio.create_task(self.stop_deploy_process(proc))
                    cancellation = None
                    while not cleanup.done():
                        try:
                            await asyncio.shield(cleanup)
                        except asyncio.CancelledError as error:
                            if cancellation is None:
                                cancellation = error
                    settled = cleanup.result()
                    if not settled:
                        self._unstopped = proc
                    if primary_error is None:
                        if cancellation is not None:
                            raise cancellation
                        if not settled:
                            raise RuntimeError("deploy process cleanup could not be confirmed")
            finally:
                # Cleanup config file after deployment
                secure_config.cleanup_config(config_path)

    async def stop_deploy_process(self, proc) -> bool:
        """
        Terminate and reap the deploy script's process group: SIGTERM first,
        SIGKILL when members are still alive ``DEPLOY_STOP_TIMEOUT`` seconds
        later. The group counts, not only the script itself: a descendant may
        outlive it. Never raises, so the error that stopped the deployment is
        preserved. Returns whether group exit and leader reaping were confirmed.
        """
        # start_new_session made the script the leader of its own group
        pgid = proc.pid
        stopped = await self.process_group_gone(pgid, 0)
        for sig in () if stopped else (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pgid, sig)
            except ProcessLookupError:
                stopped = True  # the whole group is gone already
                break
            except OSError as e:
                # For example EPERM: sudo runs the script as another user and no
                # member of the group may be signalled. Waiting would not help.
                self.log(f"could not send {sig.name} to deploy process group {pgid}: {e}")
                break
            if await self.process_group_gone(pgid, DEPLOY_STOP_TIMEOUT):
                stopped = True
                break
        if not stopped:
            self.log(f"deploy process group {pgid} exit could not be confirmed")
        try:
            await asyncio.wait_for(proc.wait(), timeout=DEPLOY_STOP_TIMEOUT)
            return stopped
        except asyncio.TimeoutError:
            self.log(f"deploy process {proc.pid} was not reaped")
        except Exception as e:
            self.log(f"could not wait for deploy process {proc.pid}: {type(e).__name__}: {e}")
        return False

    @staticmethod
    async def process_group_gone(pgid: int, timeout: float) -> bool:
        """
        Wait until the process group has no members left. The exited script is
        reaped by the event loop while this sleeps; until then it still counts.
        """
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                return True
            except OSError:
                pass  # members exist that may not be signalled
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(0.05)

    async def report_failure(self, error: BaseException) -> bool:
        """
        If the deployment fails, we need to finish it as failed and therefore have at
        least one failed step, which we create here. We also append the exception
        message to the step. Gets as many attempts as finishing the deployment. Never
        raises, so the original error is preserved. Returns whether the failed step was
        accepted by the API.
        """
        try:
            message = type(error).__name__
            with suppress(Exception):
                message = str(error) or message
            if self._unstopped is not None:
                message += "; the script could not be stopped and may still be running"
            step_result = {
                "name": "failed step",
                "error_message": f"deployment failed: {message}",
                "state": "failure",
                "started": datetime.now(timezone.utc),
            }
            return await self.finish_step(step_result, attempts=self.finish_attempts)
        except asyncio.CancelledError:
            with suppress(Exception):
                self.log("failed step reporting was cancelled")
        except Exception as e:
            with suppress(Exception):
                self.log(f"could not report failed step: {type(e).__name__}")
        return False

    async def discard_output(self, proc) -> None:
        """
        Read and drop the output of a script that could not be stopped until it
        ends. Without a reader its next output would fail (broken pipe), for
        example in the middle of a restore or of its rollback.
        """
        with suppress(Exception):
            self.log("the deploy script may still be running, discarding its output until it ends")
        with suppress(Exception):
            while await proc.stdout.read(65536):
                pass

    async def run_deploy(self):
        failed = False
        failure_reported = False
        try:
            await self.deploy_steps()
        except BaseException as e:
            failed = True
            failure_reported = await self.report_failure(e)
            raise
        finally:
            if failed and not failure_reported:
                # Finishing now would remove the open steps and make the failed
                # deployment look successful. Leave it unfinished instead: it stops
                # blocking new deployments once it is stale.
                with suppress(Exception):
                    self.log("not finishing the deployment, because its failure could not be reported")
            else:
                try:
                    await self.finish_deployment()
                except asyncio.CancelledError:
                    if not failed:
                        raise
                    with suppress(Exception):
                        self.log("deployment finalization was cancelled")
                except Exception as e:
                    with suppress(Exception):
                        self.log(f"could not finish deployment: {type(e).__name__}: {e}")
                    if not failed:
                        raise
            # A cancellation may have arrived in any phase, also while the failure was
            # reported or finished; the task still counts it.
            task = asyncio.current_task()
            if self._unstopped is not None and not (task and task.cancelling()):
                await self.discard_output(self._unstopped)


async def run_deploy_task():  # pragma: no cover
    """Run deployment task, reading config from secure file if available."""
    # Try to read configuration from secure file first
    config_data = get_config_from_env()

    if config_data:
        # Nobody else reads the launcher's file, and a restarted API would not remove it.
        remove_config_from_env()
        # Use configuration from secure file
        deploy_task = DeployTask(
            deployment_id=config_data.get("deployment_id", ""),
            deploy_script=config_data.get("deploy_script", ""),
            access_token=config_data.get("access_token", ""),
            steps_url=config_data.get("steps_url", ""),
            deployment_finish_url=config_data.get("deployment_finish_url", ""),
            context=DeploymentContext(**config_data.get("context", {})),
            path_for_deploy=config_data.get("path_for_deploy", ""),
        )
    else:
        # Fallback to environment variables (for backward compatibility)
        deploy_task = DeployTask()  # type: ignore

    async with httpx.AsyncClient(headers=deploy_task.headers) as client:
        deploy_task.client = client
        await deploy_task.run_deploy()


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(run_deploy_task())
