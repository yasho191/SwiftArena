"""FargateSandbox against a local stand-in for AWS that can't reach it.

Each task runs the real relay and job scripts under `sh`, in temporary directories, and the
relay's stdout becomes its log stream. Every call and every reply is checked against botocore's
model of the service, so a request ECS would reject fails here too.
"""

import asyncio
import contextlib
import datetime
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import botocore.session
import pytest
from botocore import xform_name
from botocore.exceptions import ClientError, ReadTimeoutError
from botocore.validate import ParamValidator

from swiftarena.components import build
from swiftarena.connectors import RetryPolicy
from swiftarena.errors import SandboxError, TransientSandboxError
from swiftarena.sandboxes import FargateSandbox, Job, Limits
from swiftarena.sandboxes.fargate import container_definitions, job_script, relay_script

DIGEST = "sha256:" + "5b" * 32
IMAGE = f"python:3.12-slim@{DIGEST}"
REGION = "us-east-1"
ACCOUNT = "123456789012"
CLUSTER = f"arn:aws:ecs:{REGION}:{ACCOUNT}:cluster/swiftarena"
TASK_DEFINITION = f"arn:aws:ecs:{REGION}:{ACCOUNT}:task-definition/swiftarena-sandbox:1"
LOG_GROUP = "/swiftarena/swiftarena-sandbox"
OUTPUTS = {
    "Cluster": CLUSTER,
    "TaskDefinition": TASK_DEFINITION,
    "Subnet": "subnet-0123456789abcdef0",
    "SecurityGroup": "sg-0123456789abcdef0",
    "LogGroup": LOG_GROUP,
}
PYTHON = sys.executable
NO_RETRY = RetryPolicy(max_attempts=1)
MODELS = botocore.session.get_session()


@pytest.fixture(autouse=True)
def no_aws(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Clear this machine's AWS settings, so nothing here can find credentials or reach AWS."""
    for name in list(os.environ):
        if name.startswith("AWS_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-credentials"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://127.0.0.1:9")


@dataclass
class LocalTask:
    arn: str
    started_by: str
    root: Path
    relay: subprocess.Popen[bytes] | None
    job: subprocess.Popen[bytes] | None
    lines: list[tuple[float, str]] = field(default_factory=list)
    desired: str = "RUNNING"
    stop_code: str = ""
    stopped_reason: str = ""
    described: int = 0

    @property
    def id(self) -> str:
        return self.arn.rpartition("/")[2]


class LocalFargate:
    """ECS, CloudFormation, and CloudWatch Logs for one stack, with tasks as local processes."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.outputs = dict(OUTPUTS)
        self.containers = container_definitions(f"repo@{DIGEST}", LOG_GROUP, REGION)
        self.task_role = ""
        self.errors: dict[str, list[Exception]] = {}
        self.run_task_failures: list[dict[str, str]] = []
        self.start_failure = ""
        self.lost_run_task_responses = 0
        self.corrupt_files = False
        self.unlisted_describes = 0
        self.log_delay = 0.0
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.tasks: dict[str, LocalTask] = {}
        self._lock = threading.RLock()

    def called(self, operation: str) -> list[dict[str, Any]]:
        return [params for name, params in self.calls if name == operation]

    def running(self) -> list[LocalTask]:
        with self._lock:
            return [t for t in self.tasks.values() if t.desired == "RUNNING" and not _stopped(t)]

    def kill_relay(self, task: LocalTask) -> None:
        assert task.relay is not None
        _kill_group(task.relay)

    def describe_stacks(self, StackName: str) -> dict[str, Any]:
        outputs = [{"OutputKey": k, "OutputValue": v} for k, v in self.outputs.items()]
        stack = {
            "StackName": StackName,
            "CreationTime": datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
            "StackStatus": "CREATE_COMPLETE",
            "Outputs": outputs,
        }
        return {"Stacks": [stack]}

    def describe_task_definition(self, taskDefinition: str) -> dict[str, Any]:
        assert taskDefinition == TASK_DEFINITION
        definition: dict[str, Any] = {
            "taskDefinitionArn": TASK_DEFINITION,
            "family": "swiftarena-sandbox",
            "revision": 1,
            "status": "ACTIVE",
            "networkMode": "awsvpc",
            "requiresCompatibilities": ["FARGATE"],
            "cpu": "256",
            "memory": "512",
            "executionRoleArn": f"arn:aws:iam::{ACCOUNT}:role/execution",
            "volumes": [{"name": "workspace"}, {"name": "scratch"}, {"name": "io"}],
            "containerDefinitions": self.containers,
        }
        if self.task_role:
            definition["taskRoleArn"] = self.task_role
        return {"taskDefinition": definition}

    def run_task(self, **params: Any) -> dict[str, Any]:
        assert params["cluster"] == CLUSTER
        assert params["taskDefinition"] == TASK_DEFINITION
        if self.run_task_failures:
            return {"tasks": [], "failures": [self.run_task_failures.pop(0)]}
        arn = f"arn:aws:ecs:{REGION}:{ACCOUNT}:task/swiftarena/{uuid.uuid4().hex}"
        root = Path(tempfile.mkdtemp(dir=self.root))
        if self.start_failure:
            task = LocalTask(arn, params["startedBy"], root, None, None, desired="STOPPED")
            task.stop_code, task.stopped_reason = "TaskFailedToStart", self.start_failure
        else:
            task = self._start(arn, params, root)
        with self._lock:
            self.tasks[arn] = task
        if self.lost_run_task_responses:
            self.lost_run_task_responses -= 1
            raise ReadTimeoutError(endpoint_url=f"https://ecs.{REGION}.amazonaws.com")
        return {"tasks": [self._task(task)], "failures": []}

    def describe_tasks(self, cluster: str, tasks: list[str]) -> dict[str, Any]:
        assert cluster == CLUSTER
        if self.unlisted_describes:
            self.unlisted_describes -= 1
            return {"tasks": [], "failures": [{"arn": arn, "reason": "MISSING"} for arn in tasks]}
        with self._lock:
            found = [self.tasks[arn] for arn in tasks if arn in self.tasks]
        missing = [{"arn": arn, "reason": "MISSING"} for arn in tasks if arn not in self.tasks]
        return {"tasks": [self._task(task) for task in found], "failures": missing}

    def stop_task(self, cluster: str, task: str, reason: str) -> dict[str, Any]:
        assert cluster == CLUSTER
        with self._lock:
            local = self.tasks.get(task)
            if local is None:
                raise _client_error(
                    "InvalidParameterException", "The referenced task was not found.", "StopTask"
                )
            if local.desired == "RUNNING":
                local.desired, local.stop_code, local.stopped_reason = (
                    "STOPPED",
                    "UserInitiated",
                    reason,
                )
                for process, grace in ((local.job, 0.5), (local.relay, 3.0)):
                    if process is not None and process.poll() is None:
                        os.killpg(process.pid, signal.SIGTERM)
                        threading.Timer(grace, _kill_group, [process]).start()
        return {"task": self._task(local)}

    def list_tasks(self, cluster: str, startedBy: str = "", **_: Any) -> dict[str, Any]:
        assert cluster == CLUSTER
        arns = [t.arn for t in self.running() if not startedBy or t.started_by == startedBy]
        return {"taskArns": arns}

    def get_log_events(
        self, logGroupName: str, logStreamName: str, startFromHead: bool, nextToken: str = "f/0"
    ) -> dict[str, Any]:
        assert logGroupName == LOG_GROUP and startFromHead
        task = next((t for t in self.tasks.values() if logStreamName == f"task/relay/{t.id}"), None)
        if task is None:
            raise _client_error(
                "ResourceNotFoundException",
                "The specified log stream does not exist.",
                "GetLogEvents",
            )
        start = int(nextToken.removeprefix("f/"))
        visible = [line for at, line in task.lines if at <= time.monotonic() - self.log_delay]
        page = visible[start : start + 500]
        events = [{"timestamp": 0, "message": line, "ingestionTime": 0} for line in page]
        return {"events": events, "nextForwardToken": f"f/{start + len(page)}"}

    def _start(self, arn: str, params: dict[str, Any], root: Path) -> LocalTask:
        overrides = {c["name"]: c for c in params["overrides"]["containerOverrides"]}
        environment = {e["name"]: e["value"] for e in overrides["relay"].get("environment", [])}
        if self.corrupt_files:
            environment["SWIFTARENA_FILES"] = "not a tar archive"
        paths = {name: root / name for name in ("workspace", "scratch", "io")}
        for path in paths.values():
            path.mkdir()
        relay = relay_script(
            str(paths["workspace"]),
            str(paths["scratch"]),
            str(paths["io"]),
            owner=f"{os.getuid()}:{os.getgid()}",
        )
        base = {"PATH": os.environ["PATH"], "HOME": str(paths["scratch"])}
        task = LocalTask(
            arn,
            params["startedBy"],
            root,
            relay=_spawn(["sh", "-c", relay], {**base, **environment}, root, subprocess.PIPE),
            job=_spawn(
                [
                    "sh",
                    "-c",
                    job_script(str(paths["io"])),
                    "swiftarena",
                    *overrides["job"]["command"],
                ],
                base,
                paths["workspace"],
                subprocess.DEVNULL,
            ),
        )
        threading.Thread(target=self._ship_logs, args=[task], daemon=True).start()
        return task

    def _ship_logs(self, task: LocalTask) -> None:
        assert task.relay is not None and task.relay.stdout is not None
        with task.relay.stdout as stdout:
            for line in stdout:
                message = line.decode().rstrip("\n")
                if not message:
                    continue  # CloudWatch Logs holds no empty events, so awslogs never ships one.
                with self._lock:
                    task.lines.append((time.monotonic(), message))

    def _task(self, task: LocalTask) -> dict[str, Any]:
        with self._lock:
            task.described += 1
            relay = _exit_code(task.relay)
            if relay is not None and task.job is not None and task.job.poll() is None:
                _kill_group(task.job)  # The essential container exited, so ECS stops the task.
            job = _exit_code(task.job)
            stopped = task.relay is None or relay is not None
            status = "STOPPED" if stopped else "RUNNING" if task.described > 1 else "PROVISIONING"
            described: dict[str, Any] = {
                "taskArn": task.arn,
                "clusterArn": CLUSTER,
                "startedBy": task.started_by,
                "lastStatus": status,
                "desiredStatus": "STOPPED" if stopped else task.desired,
                "containers": [
                    _container("relay", relay, stopped),
                    _container("job", job, stopped),
                ],
            }
            if stopped and not task.stop_code:
                task.stop_code, task.stopped_reason = "EssentialContainerExited", "relay exited"
            if task.stop_code:
                described.update(stopCode=task.stop_code, stoppedReason=task.stopped_reason)
            return described


class ModelCheckedClient:
    """A client for one service whose calls go to `LocalFargate`, checked against the model."""

    def __init__(self, service: str, aws: LocalFargate) -> None:
        model = MODELS.get_service_model(service)
        self._operations = {
            xform_name(name): model.operation_model(name) for name in model.operation_names
        }
        self._aws = aws

    def __getattr__(self, name: str) -> Callable[..., dict[str, Any]]:
        operation = self._operations[name]

        def call(**params: Any) -> dict[str, Any]:
            _check(params, operation.input_shape, f"{operation.name} request")
            self._aws.calls.append((operation.name, params))
            if self._aws.errors.get(operation.name):
                raise self._aws.errors[operation.name].pop(0)
            reply: dict[str, Any] = getattr(self._aws, name)(**params)
            _check(reply, operation.output_shape, f"{operation.name} reply")
            return reply

        call.__name__ = name
        return call


@dataclass
class LocalSession:
    aws: LocalFargate
    regions: list[str | None] = field(default_factory=list)

    def client(self, service: str, region_name: str | None = None, config: object = None) -> Any:
        self.regions.append(region_name)
        return ModelCheckedClient(service, self.aws)


class LocalFargateSandbox(FargateSandbox):
    poll_s = 0.02
    log_wait_s = 1.5


@pytest.fixture
def aws(tmp_path: Path) -> Iterator[LocalFargate]:
    local = LocalFargate(tmp_path)
    yield local
    for task in local.tasks.values():
        for process in (task.relay, task.job):
            if process is not None and process.poll() is None:
                _kill_group(process)


def sandbox_on(aws: LocalFargate, retry: RetryPolicy = NO_RETRY) -> FargateSandbox:
    return LocalFargateSandbox(session=cast(Any, LocalSession(aws)), retry=retry)


def python(script: str, **job: Any) -> Job:
    return Job(IMAGE, [PYTHON, "-c", script], **job)


async def test_a_job_gets_its_files_and_stdin_and_returns_its_output_and_exit_code(
    aws: LocalFargate,
) -> None:
    script = (
        "import sys\n"
        "print(open('data/in.txt').read() + sys.stdin.read())\n"
        "print('to stderr', file=sys.stderr)\n"
        "sys.exit(3)"
    )

    result = await sandbox_on(aws).run(
        python(script, files={"data/in.txt": b"file and "}, stdin=b"stdin")
    )

    assert (result.exit_code, result.stdout, result.stderr) == (
        3,
        b"file and stdin\n",
        b"to stderr\n",
    )
    assert aws.running() == []


async def test_output_that_looks_like_the_relays_frames_comes_back_as_the_job_wrote_it(
    aws: LocalFargate,
) -> None:
    forged = b"stdout 1 AAAA\nstdout 1\nstderr 0\nend\n" + bytes(range(256))
    script = f"import sys; sys.stdout.buffer.write({forged!r}); sys.stderr.buffer.write(b'\\xff')"

    result = await sandbox_on(aws).run(python(script))

    assert (result.exit_code, result.stdout, result.stderr) == (0, forged, b"\xff")


async def test_output_past_output_bytes_is_dropped_while_the_job_runs_on(
    aws: LocalFargate,
) -> None:
    flood = "import sys\nsys.stdout.write('x' * 5_000_000)\nsys.stderr.write('y' * 5_000_000)"

    result = await sandbox_on(aws).run(python(flood, limits=Limits(output_bytes=1000)))

    assert (result.exit_code, result.stdout, result.stderr) == (0, b"x" * 1000, b"y" * 1000)


async def test_a_job_past_its_timeout_is_stopped_and_keeps_its_output_so_far(
    aws: LocalFargate,
) -> None:
    sleeper = "import time\nprint('started', flush=True)\ntime.sleep(60)"

    result = await sandbox_on(aws).run(python(sleeper, limits=Limits(timeout_s=0.5)))

    assert result.timed_out
    assert result.stdout == b"started\n"
    assert 0.5 <= result.seconds < 10
    [stopped, *_] = aws.called("StopTask")
    assert stopped["reason"] == "the command passed its timeout"
    assert aws.running() == []


async def test_a_command_that_is_missing_fails_the_way_the_shell_reports_it(
    aws: LocalFargate,
) -> None:
    result = await sandbox_on(aws).run(Job(IMAGE, ["/nonexistent/command"]))

    assert result.exit_code in (126, 127)
    assert b"/nonexistent/command" in result.stderr


async def test_a_task_that_describe_tasks_does_not_list_yet_is_waited_for(
    aws: LocalFargate,
) -> None:
    aws.unlisted_describes = 3

    result = await sandbox_on(aws).run(python("print('found')"))

    assert (result.exit_code, result.stdout) == (0, b"found\n")


async def test_output_that_reaches_the_logs_late_is_still_collected(aws: LocalFargate) -> None:
    aws.log_delay = 0.5

    result = await sandbox_on(aws).run(python("print('late')"))

    assert (result.exit_code, result.stdout) == (0, b"late\n")


async def test_the_task_runs_with_no_public_address_no_exec_and_no_added_role(
    aws: LocalFargate,
) -> None:
    await sandbox_on(aws).run(python("pass"))

    [started] = aws.called("RunTask")
    assert started["launchType"] == "FARGATE"
    assert started["platformVersion"] == "1.4.0"
    assert started["networkConfiguration"] == {
        "awsvpcConfiguration": {
            "subnets": [OUTPUTS["Subnet"]],
            "securityGroups": [OUTPUTS["SecurityGroup"]],
            "assignPublicIp": "DISABLED",
        }
    }
    assert started["enableExecuteCommand"] is False
    assert not {"taskRoleArn", "executionRoleArn"} & started["overrides"].keys()
    assert started["startedBy"] == started["clientToken"]


@pytest.mark.parametrize(
    ("limits", "size"),
    [
        (Limits(cpus=0.25, memory_mb=256), ("256", "512")),
        (Limits(cpus=1, memory_mb=2048), ("1024", "3072")),
        (Limits(cpus=0.5, memory_mb=2000), ("512", "3072")),
        (Limits(cpus=0.25, memory_mb=4000), ("512", "4096")),
        (Limits(cpus=3, memory_mb=4096), ("4096", "8192")),
        (Limits(cpus=16, memory_mb=120_000), ("16384", "122880")),
    ],
)
async def test_the_task_size_rounds_up_to_one_fargate_offers_with_room_for_the_relay(
    aws: LocalFargate, limits: Limits, size: tuple[str, str]
) -> None:
    await sandbox_on(aws).run(python("pass", limits=limits))

    [started] = aws.called("RunTask")
    overrides = started["overrides"]
    assert (overrides["cpu"], overrides["memory"]) == size
    job = next(c for c in overrides["containerOverrides"] if c["name"] == "job")
    assert job["memory"] == limits.memory_mb


async def test_a_job_no_task_size_fits_raises_before_any_task_starts(aws: LocalFargate) -> None:
    with pytest.raises(SandboxError, match="no Fargate task size"):
        await sandbox_on(aws).run(python("pass", limits=Limits(cpus=64)))

    assert aws.called("RunTask") == []


async def test_a_job_too_big_for_the_task_overrides_raises_before_any_task_starts(
    aws: LocalFargate,
) -> None:
    files = {"blob.bin": os.urandom(8000)}

    with pytest.raises(SandboxError, match="8192"):
        await sandbox_on(aws).run(python("pass", files=files))

    assert aws.called("RunTask") == []


async def test_a_job_on_an_image_the_stack_does_not_run_raises_before_any_task_starts(
    aws: LocalFargate,
) -> None:
    other = "python:3.12-slim@sha256:" + "0" * 64

    with pytest.raises(SandboxError, match="ImageDigest=sha256:0000"):
        await sandbox_on(aws).run(Job(other, ["python"]))

    assert aws.called("RunTask") == []


async def test_a_task_definition_with_a_task_role_is_refused(aws: LocalFargate) -> None:
    aws.task_role = f"arn:aws:iam::{ACCOUNT}:role/anything"

    with pytest.raises(SandboxError, match="task role"):
        await sandbox_on(aws).run(python("pass"))

    assert aws.called("RunTask") == []


async def test_a_task_definition_set_up_differently_is_refused(aws: LocalFargate) -> None:
    job = next(c for c in aws.containers if c["name"] == "job")
    job["user"] = "0"

    with pytest.raises(SandboxError, match="job container is set up differently"):
        await sandbox_on(aws).run(python("pass"))


async def test_a_stack_without_the_sandbox_outputs_is_refused(aws: LocalFargate) -> None:
    del aws.outputs["Subnet"]

    with pytest.raises(SandboxError, match="no outputs Subnet"):
        await sandbox_on(aws).run(python("pass"))


async def test_an_image_that_fails_to_pull_raises_without_a_rerun(aws: LocalFargate) -> None:
    aws.start_failure = "CannotPullContainerError: pull image manifest has been retried 5 time(s)"

    with pytest.raises(SandboxError, match="CannotPullContainerError") as raised:
        await sandbox_on(aws, RetryPolicy(max_attempts=3, base_delay=0)).run(python("pass"))

    assert not raised.value.retryable
    assert len(aws.called("RunTask")) == 1


async def test_no_capacity_reruns_the_job_in_a_new_session(aws: LocalFargate) -> None:
    aws.run_task_failures = [{"reason": "Capacity is unavailable at this time."}]

    result = await sandbox_on(aws, RetryPolicy(max_attempts=2, base_delay=0)).run(python("pass"))

    assert result.exit_code == 0
    first, second = aws.called("RunTask")
    assert first["clientToken"] != second["clientToken"]


@pytest.mark.parametrize(
    ("code", "attempts"), [("ThrottlingException", 2), ("AccessDeniedException", 1)]
)
async def test_a_throttled_call_reruns_the_job_and_a_denied_one_does_not(
    aws: LocalFargate, code: str, attempts: int
) -> None:
    aws.errors["RunTask"] = [_client_error(code, "no", "RunTask")]

    try:
        await sandbox_on(aws, RetryPolicy(max_attempts=2, base_delay=0)).run(python("pass"))
    except SandboxError as error:
        assert code in str(error)

    assert len(aws.called("RunTask")) == attempts


async def test_a_task_whose_start_was_lost_is_found_and_stopped(aws: LocalFargate) -> None:
    aws.lost_run_task_responses = 1

    result = await sandbox_on(aws, RetryPolicy(max_attempts=2, base_delay=0)).run(python("pass"))

    assert result.exit_code == 0
    [lost, _] = aws.tasks.values()
    assert lost.desired == "STOPPED"
    assert [call["startedBy"] for call in aws.called("ListTasks")] == [lost.started_by]


async def test_a_cancelled_job_stops_its_task(aws: LocalFargate) -> None:
    job = asyncio.create_task(sandbox_on(aws).run(python("import time; time.sleep(60)")))
    while not aws.running():
        await asyncio.sleep(0.02)
    [task] = aws.running()

    job.cancel()

    with pytest.raises(asyncio.CancelledError):
        await job
    assert task.desired == "STOPPED"
    assert aws.running() == []


async def test_a_relay_that_fails_to_set_up_the_job_raises_with_its_diagnostics(
    aws: LocalFargate,
) -> None:
    aws.corrupt_files = True

    with pytest.raises(SandboxError, match="setting up the job failed") as raised:
        await sandbox_on(aws).run(python("pass", files={"a.txt": b"a"}))

    assert not raised.value.retryable
    assert "the relay exited" in str(raised.value)


async def test_a_task_lost_while_the_job_ran_is_transient(aws: LocalFargate) -> None:
    job = asyncio.create_task(sandbox_on(aws).run(python("import time; time.sleep(60)")))
    while not aws.running():
        await asyncio.sleep(0.02)

    aws.kill_relay(aws.running()[0])

    with pytest.raises(TransientSandboxError, match="stopped before its output arrived"):
        await job


async def test_without_a_region_it_raises_a_sandbox_error_that_says_so() -> None:
    with pytest.raises(SandboxError, match="region"):
        await FargateSandbox(retry=NO_RETRY).run(python("pass"))


async def test_without_credentials_it_raises_a_sandbox_error_that_says_so() -> None:
    with pytest.raises(SandboxError, match="credentials"):
        await FargateSandbox(region=REGION, retry=NO_RETRY).run(python("pass"))


def test_its_settings_are_all_runtime_so_any_stack_labels_alike() -> None:
    sandbox = FargateSandbox("other-stack", region="eu-west-1", start_timeout_s=300, max_sessions=2)

    rebuilt = build(sandbox.spec())

    assert isinstance(rebuilt, FargateSandbox)
    assert rebuilt.spec() == sandbox.spec()
    assert (rebuilt.stack, rebuilt.region, rebuilt.start_timeout_s) == (
        "other-stack",
        "eu-west-1",
        300,
    )
    assert sandbox.spec().fingerprint() == FargateSandbox().spec().fingerprint()


def test_a_name_that_is_not_a_stack_name_raises() -> None:
    with pytest.raises(ValueError, match="stack name"):
        FargateSandbox("not a stack")


def _spawn(
    command: list[str], env: dict[str, str], cwd: Path, stdout: int
) -> subprocess.Popen[bytes]:
    # Each container is its own process group, so stopping it stops everything it started.
    return subprocess.Popen(
        command,
        env=env,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def _exit_code(process: subprocess.Popen[bytes] | None) -> int | None:
    code = None if process is None else process.poll()
    return code if code is None or code >= 0 else 128 - code


def _stopped(task: LocalTask) -> bool:
    return task.relay is None or task.relay.poll() is not None


def _container(name: str, exit_code: int | None, stopped: bool) -> dict[str, Any]:
    container: dict[str, Any] = {"name": name, "lastStatus": "STOPPED" if stopped else "RUNNING"}
    if exit_code is not None:
        container.update(lastStatus="STOPPED", exitCode=exit_code)
    return container


def _check(value: dict[str, Any], shape: Any, what: str) -> None:
    if shape is not None:
        report = ParamValidator().validate(value, shape)
        assert not report.has_errors(), f"{what}: {report.generate_report()}"


def _client_error(code: str, message: str, operation: str) -> ClientError:
    response: Any = {"Error": {"Code": code, "Message": message}, "ResponseMetadata": {}}
    response["ResponseMetadata"]["HTTPStatusCode"] = 400
    return ClientError(response, operation)
