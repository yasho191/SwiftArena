import asyncio
import base64
import binascii
import gzip
import io
import json
import math
import re
import shlex
import tarfile
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, ParamSpec, TypeVar

from swiftarena.components import ComponentSpec, spec_of
from swiftarena.connectors import DEFAULT_RETRY, RetryPolicy
from swiftarena.errors import SandboxError, TransientSandboxError
from swiftarena.sandboxes.base import WORKSPACE, Limits, OutputCapture, Sandbox

if TYPE_CHECKING:
    from boto3.session import Session as Boto3Session
    from types_boto3_cloudformation.client import CloudFormationClient
    from types_boto3_ecs.client import ECSClient
    from types_boto3_ecs.type_defs import ContainerTypeDef, TaskOverrideTypeDef, TaskTypeDef
    from types_boto3_logs.client import CloudWatchLogsClient
    from types_boto3_logs.type_defs import GetLogEventsRequestTypeDef

P = ParamSpec("P")
R = TypeVar("R")

STACK = "swiftarena-sandbox"
STACK_TEMPLATE = "infra/aws/fargate-sandbox.yaml"
RELAY, JOB = "relay", "job"
JOB_USER = "65534:65534"
SCRATCH = "/tmp"
IO = "/swiftarena"
LOG_PREFIX = "task"
RELAY_MEMORY_MB = 64
PIDS_LIMIT = 256
OVERRIDES_LIMIT = 8192
# The network analysis in the docs holds for this platform version: every byte the task sends,
# including image pulls and log delivery, leaves through the task's own network interface.
PLATFORM_VERSION = "1.4.0"
# Fargate can add only SYS_PTRACE, so the relay keeps CAP_CHOWN by dropping every other one.
RELAY_DROPPED_CAPABILITIES = (
    *("AUDIT_CONTROL", "AUDIT_WRITE", "BLOCK_SUSPEND", "DAC_OVERRIDE", "DAC_READ_SEARCH"),
    *("FOWNER", "FSETID", "IPC_LOCK", "IPC_OWNER", "KILL", "LEASE", "LINUX_IMMUTABLE"),
    *("MAC_ADMIN", "MAC_OVERRIDE", "MKNOD", "NET_ADMIN", "NET_BIND_SERVICE", "NET_BROADCAST"),
    *("NET_RAW", "SETFCAP", "SETGID", "SETPCAP", "SETUID", "SYS_ADMIN", "SYS_BOOT"),
    *("SYS_CHROOT", "SYS_MODULE", "SYS_NICE", "SYS_PACCT", "SYS_PTRACE", "SYS_RAWIO"),
    *("SYS_RESOURCE", "SYS_TIME", "SYS_TTY_CONFIG", "SYSLOG", "WAKE_ALARM"),
)
_VOLUMES = (("workspace", WORKSPACE), ("scratch", SCRATCH), ("io", IO))
# Valid task sizes: CPU units, then the memory sizes in MiB that each allows.
_TASK_SIZES: tuple[tuple[int, Sequence[int]], ...] = (
    (256, (512, 1024, 2048)),
    (512, range(1024, 4097, 1024)),
    (1024, range(2048, 8193, 1024)),
    (2048, range(4096, 16385, 1024)),
    (4096, range(8192, 30721, 1024)),
    (8192, range(16384, 61441, 4096)),
    (16384, range(32768, 122881, 8192)),
)
_STACK_NAME = re.compile(r"[A-Za-z][-A-Za-z0-9]{0,127}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_OUTPUTS = ("Cluster", "TaskDefinition", "Subnet", "SecurityGroup", "LogGroup")
_STARTING = ("PROVISIONING", "PENDING", "ACTIVATING")
_TRANSIENT_CODES = frozenset(
    {
        "InternalFailure",
        "RequestLimitExceeded",
        "RequestTimeout",
        "RequestTimeoutException",
        "ServerException",
        "ServiceUnavailable",
        "ServiceUnavailableException",
        "Throttling",
        "ThrottlingException",
        "TooManyRequestsException",
    }
)
_TRANSIENT_REASONS = ("capacity", "resource:", "throttl", "rate exceeded", "service unavailable")


def relay_script(
    workspace: str = WORKSPACE, scratch: str = SCRATCH, io: str = IO, owner: str = JOB_USER
) -> str:
    """The relay container's shell script: set the job up, then frame its output on stdout."""
    workspace, scratch, io, owner = map(shlex.quote, (workspace, scratch, io, owner))
    return f"""\
set -eu
: "${{SWIFTARENA_OUTPUT_BYTES:?}}" "${{SWIFTARENA_DEADLINE_S:?}}"
trap '' TERM
trap 'echo "swiftarena: the task passed its deadline" >&2; exit 124' USR1
( sleep "$SWIFTARENA_DEADLINE_S"; kill -USR1 $$ ) < /dev/null > /dev/null 2>&1 &
deadline=$!
cd {workspace}
if [ -n "${{SWIFTARENA_FILES:-}}" ]; then
  printf %s "$SWIFTARENA_FILES" | base64 -d | tar -xzf -
fi
chown -R {owner} .
chmod 1777 {scratch}
printf %s "${{SWIFTARENA_STDIN:-}}" | base64 -d > {io}/stdin
mkfifo -m 622 {io}/stdout {io}/stderr
set +e
relay() {{
  {{ head -c "$SWIFTARENA_OUTPUT_BYTES"; cat > /dev/null; }} < {io}/"$1" | base64 | {{
    n=0
    while IFS= read -r line || [ -n "$line" ]; do
      [ -n "$line" ] || continue
      n=$((n + 1))
      printf '%s %s %s\\n' "$1" "$n" "$line"
    done
    printf '%s %s\\n' "$1" "$n"
  }}
}}
relay stdout & stdout=$!
relay stderr & stderr=$!
: > {io}/ready
wait "$stdout"
wait "$stderr"
kill -KILL "$deadline" 2> /dev/null
printf 'end\\n'
"""


def job_script(io: str = IO) -> str:
    """The job container's shell script: wait for the relay, then run the command as `$@`."""
    io = shlex.quote(io)
    return (
        f"until [ -e {io}/ready ]; do sleep 0.1 2> /dev/null || sleep 1; done\n"
        f'exec "$@" < {io}/stdin > {io}/stdout 2> {io}/stderr\n'
    )


def container_definitions(image: object, log_group: object, region: object) -> list[dict[str, Any]]:
    """The task's two containers, as ECS describes them; the stack template renders these."""

    def mounts(io_read_only: bool) -> list[dict[str, Any]]:
        return [
            {"sourceVolume": name, "containerPath": path, "readOnly": io_read_only and path == IO}
            for name, path in _VOLUMES
        ]

    relay = {
        "name": RELAY,
        "image": image,
        "essential": True,
        "user": "0",
        "readonlyRootFilesystem": True,
        "entryPoint": ["sh", "-c", relay_script()],
        "memory": RELAY_MEMORY_MB,
        "stopTimeout": 30,
        "mountPoints": mounts(io_read_only=False),
        "linuxParameters": {"capabilities": {"drop": list(RELAY_DROPPED_CAPABILITIES)}},
        "logConfiguration": {
            "logDriver": "awslogs",
            "options": {
                "awslogs-group": log_group,
                "awslogs-region": region,
                "awslogs-stream-prefix": LOG_PREFIX,
            },
        },
    }
    job = {
        "name": JOB,
        "image": image,
        "essential": False,
        "user": JOB_USER,
        "readonlyRootFilesystem": True,
        "entryPoint": ["sh", "-c", job_script(), "swiftarena"],
        "command": ["true"],
        "workingDirectory": WORKSPACE,
        "environment": [{"name": "HOME", "value": SCRATCH}],
        "memory": 512 - RELAY_MEMORY_MB,
        "stopTimeout": 2,
        "mountPoints": mounts(io_read_only=True),
        "linuxParameters": {"capabilities": {"drop": ["ALL"]}, "initProcessEnabled": True},
        "ulimits": [{"name": "nproc", "softLimit": PIDS_LIMIT, "hardLimit": PIDS_LIMIT}],
    }
    return [relay, job]


class FargateSandbox(Sandbox):
    """Jobs on AWS ECS Fargate, one task and one command per session, on the stack's network."""

    timeout_grace_s = 60.0
    single_command = True

    poll_s: ClassVar[float] = 1.0
    """Seconds between checks on a task."""

    log_wait_s: ClassVar[float] = 30.0
    """Seconds to wait for a stopped job's output to reach CloudWatch Logs."""

    def __init__(
        self,
        stack: str = STACK,
        *,
        region: str | None = None,
        start_timeout_s: float = 600.0,
        session: "Boto3Session | None" = None,
        max_sessions: int = 4,
        retry: RetryPolicy = DEFAULT_RETRY,
    ) -> None:
        super().__init__(max_sessions=max_sessions, retry=retry)
        if not _STACK_NAME.fullmatch(stack):
            raise ValueError(f"{stack!r} is not a CloudFormation stack name")
        if start_timeout_s <= 0:
            raise ValueError("start_timeout_s must be positive")
        self.stack = stack
        self.region = region
        self.start_timeout_s = start_timeout_s
        self._session = session
        self._clients: _Clients | None = None
        self._resources: _Stack | None = None
        self._tasks: dict[str, _Task] = {}

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            runtime={
                "stack": self.stack,
                "region": self.region,
                "start_timeout_s": float(self.start_timeout_s),
                "max_sessions": self.max_sessions,
                "retry": self.retry,
            },
        )

    async def _create(self, image: str, limits: Limits) -> str:
        stack = await self._stack()
        digest = image.rpartition("@")[2]
        if digest != stack.digest:
            raise SandboxError(
                f"stack {self.stack} runs only the image {stack.digest}, not {digest}; deploy "
                f"{STACK_TEMPLATE} with ImageDigest={digest} and copy the image into its repository"
            )
        session = f"swiftarena-{uuid.uuid4().hex}"
        self._tasks[session] = _Task(limits, *_task_size(limits))
        return session

    async def _write(self, session: str, files: Mapping[str, bytes]) -> None:
        self._tasks[session].files.update(files)

    async def _launch(self, session: str, command: Sequence[str], stdin: bytes) -> None:
        task = self._tasks[session]
        overrides = self._overrides(task, command, stdin)
        size = len(json.dumps(overrides, separators=(",", ":")))
        if size > OVERRIDES_LIMIT:
            raise SandboxError(
                f"the job's command, files, and stdin take {size} characters once encoded, and "
                f"ECS allows {OVERRIDES_LIMIT} for a task's overrides"
            )
        # Shielded, so a session cancelled during the call still learns which task to stop.
        task.started = asyncio.ensure_future(self._run_task(session, overrides))
        task.arn = await asyncio.shield(task.started)
        await self._wait_until_started(task)

    async def _exec(
        self,
        session: str,
        command: Sequence[str],
        stdin: bytes,
        stdout: OutputCapture,
        stderr: OutputCapture,
    ) -> int | None:
        task = self._tasks[session]
        deadline = time.monotonic() + task.limits.timeout_s
        timed_out = False
        while not _finished(await self._described(task)):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                await self._stop(task.arn, "the command passed its timeout")
                timed_out = True
                break
            await asyncio.sleep(min(self.poll_s, remaining))
        described = await self._collect(task)
        stdout.write(task.output.stream("stdout"))
        stderr.write(task.output.stream("stderr"))
        if timed_out:
            return None
        if task.output.complete:
            code = _container(described, JOB).get("exitCode")
            if code is None:
                raise TransientSandboxError(f"task {task.id} has no exit code for its job")
            return code
        raise _lost(task, described)

    async def _destroy(self, session: str) -> None:
        task = self._tasks.pop(session, None)
        if task is None or task.started is None:
            return
        try:
            arns = [await asyncio.shield(task.started)]
        except SandboxError:
            # RunTask failed, or its response was lost after ECS started the task.
            stack = await self._stack()
            listed = await self._call(
                "listing the session's tasks",
                self._aws().ecs.list_tasks,
                cluster=stack.cluster,
                startedBy=session,
            )
            arns = listed.get("taskArns", [])
        for arn in arns:
            await self._stop(arn, "the session ended")

    def _overrides(
        self, task: "_Task", command: Sequence[str], stdin: bytes
    ) -> "TaskOverrideTypeDef":
        deadline = math.ceil(task.limits.timeout_s + 2 * self.timeout_grace_s)
        environment = {
            "SWIFTARENA_OUTPUT_BYTES": str(task.limits.output_bytes),
            "SWIFTARENA_DEADLINE_S": str(deadline),
        }
        if task.files:
            environment["SWIFTARENA_FILES"] = _base64(gzip.compress(_tar(task.files), mtime=0))
        if stdin:
            environment["SWIFTARENA_STDIN"] = _base64(stdin)
        return {
            "cpu": str(task.cpu),
            "memory": str(task.memory),
            "containerOverrides": [
                {
                    "name": RELAY,
                    "environment": [{"name": k, "value": v} for k, v in environment.items()],
                },
                {"name": JOB, "command": list(command), "memory": task.limits.memory_mb},
            ],
        }

    async def _run_task(self, session: str, overrides: "TaskOverrideTypeDef") -> str:
        stack = await self._stack()
        started = await self._call(
            "starting a task",
            self._aws().ecs.run_task,
            cluster=stack.cluster,
            taskDefinition=stack.task_definition,
            launchType="FARGATE",
            platformVersion=PLATFORM_VERSION,
            networkConfiguration={
                "awsvpcConfiguration": {
                    "subnets": [stack.subnet],
                    "securityGroups": [stack.security_group],
                    "assignPublicIp": "DISABLED",
                }
            },
            enableExecuteCommand=False,
            overrides=overrides,
            startedBy=session,
            clientToken=session,
        )
        if started.get("tasks"):
            return started["tasks"][0]["taskArn"]
        reasons = "; ".join(
            f"{failure.get('reason')} {failure.get('detail', '')}".strip()
            for failure in started.get("failures", [])
        )
        raise _classified(f"ECS started no task: {reasons}", reasons)

    async def _wait_until_started(self, task: "_Task") -> None:
        deadline = time.monotonic() + self.start_timeout_s
        while True:
            described = await self._described(task, missing_ok=True)
            if described:
                if described.get("stopCode") == "TaskFailedToStart":
                    reasons = " ".join(
                        [described.get("stoppedReason", "")]
                        + [c.get("reason", "") for c in described.get("containers", [])]
                    ).strip()
                    raise _classified(f"task {task.id} failed to start: {reasons}", reasons)
                if described.get("lastStatus") not in _STARTING:
                    return
            if time.monotonic() > deadline:
                raise TransientSandboxError(
                    f"task {task.id} did not start within {self.start_timeout_s:g} s"
                )
            await asyncio.sleep(self.poll_s)

    async def _collect(self, task: "_Task") -> "TaskTypeDef":
        """Read the relay's output and the job's exit code, or wait until neither can come."""
        give_up = time.monotonic() + self.log_wait_s
        while True:
            await self._read_output(task)
            described = await self._described(task)
            exited = _container(described, JOB).get("exitCode") is not None
            if (task.output.complete and exited) or time.monotonic() > give_up:
                return described
            relay_code = _container(described, RELAY).get("exitCode")
            if relay_code not in (None, 0) and task.output.diagnostics:
                return described
            await asyncio.sleep(self.poll_s)

    async def _read_output(self, task: "_Task") -> None:
        stack = await self._stack()
        request: GetLogEventsRequestTypeDef = {
            "logGroupName": stack.log_group,
            "logStreamName": f"{LOG_PREFIX}/{RELAY}/{task.id}",
            "startFromHead": True,
        }
        for _ in range(1000):
            if task.token is not None:
                request["nextToken"] = task.token
            try:
                page = await self._call(
                    f"reading the output of task {task.id}",
                    self._aws().logs.get_log_events,
                    **request,
                )
            except SandboxError as error:
                if _aws_code(error) == "ResourceNotFoundException":
                    return  # The relay hasn't started its log stream yet.
                raise
            for event in page.get("events", []):
                task.output.add(event.get("message", ""))
            token = page.get("nextForwardToken")
            if token is None or token == task.token:
                return
            task.token = token

    async def _described(self, task: "_Task", *, missing_ok: bool = False) -> "TaskTypeDef":
        stack = await self._stack()
        described = await self._call(
            f"checking task {task.id}",
            self._aws().ecs.describe_tasks,
            cluster=stack.cluster,
            tasks=[task.arn],
        )
        if described.get("tasks"):
            return described["tasks"][0]
        if missing_ok:
            # A task can be missing from DescribeTasks just after RunTask returns it.
            return {}
        raise TransientSandboxError(f"task {task.id} is gone from cluster {stack.cluster}")

    async def _stop(self, arn: str, reason: str) -> None:
        stack = await self._stack()
        try:
            await self._call(
                f"stopping task {arn}",
                self._aws().ecs.stop_task,
                cluster=stack.cluster,
                task=arn,
                reason=reason,
            )
        except SandboxError as error:
            if _aws_code(error) != "InvalidParameterException" or "not found" not in str(error):
                raise type(error)(
                    f"{error}; stop it with `aws ecs stop-task --cluster {stack.cluster} "
                    f"--task {arn}`"
                ) from error

    async def _stack(self) -> "_Stack":
        if self._resources is None:
            aws = self._aws()
            described = await self._call(
                f"reading stack {self.stack}, which {STACK_TEMPLATE} deploys",
                aws.cloudformation.describe_stacks,
                StackName=self.stack,
            )
            outputs = {
                output.get("OutputKey", ""): output.get("OutputValue", "")
                for output in described["Stacks"][0].get("Outputs", [])
            }
            missing = [key for key in _OUTPUTS if not outputs.get(key)]
            if missing:
                raise SandboxError(
                    f"stack {self.stack} has no outputs {', '.join(missing)}; is it deployed "
                    f"from {STACK_TEMPLATE}?"
                )
            definition = await self._call(
                f"reading task definition {outputs['TaskDefinition']}",
                aws.ecs.describe_task_definition,
                taskDefinition=outputs["TaskDefinition"],
            )
            self._resources = _Stack(
                cluster=outputs["Cluster"],
                task_definition=outputs["TaskDefinition"],
                subnet=outputs["Subnet"],
                security_group=outputs["SecurityGroup"],
                log_group=outputs["LogGroup"],
                digest=_checked_digest(dict(definition["taskDefinition"]), self.stack),
            )
        return self._resources

    def _aws(self) -> "_Clients":
        if self._clients is None:
            try:
                import boto3
                from botocore.config import Config
            except ImportError as error:
                raise SandboxError(
                    "FargateSandbox needs boto3; install it with `pip install 'swiftarena[aws]'`"
                ) from error
            session = self._session or boto3.session.Session()
            config = Config(
                retries={"mode": "standard", "max_attempts": 3},
                connect_timeout=10,
                read_timeout=30,
                max_pool_connections=max(10, 2 * self.max_sessions),
            )
            with _translated("connecting to AWS"):
                self._clients = _Clients(
                    cloudformation=session.client(
                        "cloudformation", region_name=self.region, config=config
                    ),
                    ecs=session.client("ecs", region_name=self.region, config=config),
                    logs=session.client("logs", region_name=self.region, config=config),
                )
        return self._clients

    async def _call(
        self, doing: str, call: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
    ) -> R:
        with _translated(doing):
            return await asyncio.to_thread(call, *args, **kwargs)


@dataclass(frozen=True)
class _Clients:
    cloudformation: "CloudFormationClient"
    ecs: "ECSClient"
    logs: "CloudWatchLogsClient"


@dataclass(frozen=True)
class _Stack:
    cluster: str
    task_definition: str
    subnet: str
    security_group: str
    log_group: str
    digest: str


class _RelayOutput:
    """The relay's log lines: numbered base64 frames per stream, a count per stream, an end line."""

    STREAMS = ("stdout", "stderr")
    _FRAME = re.compile(r"(stdout|stderr) ([1-9][0-9]*) ([A-Za-z0-9+/=]+)")
    _COUNT = re.compile(r"(stdout|stderr) (0|[1-9][0-9]*)")

    def __init__(self) -> None:
        self.frames: dict[str, dict[int, str]] = {stream: {} for stream in self.STREAMS}
        self.counts: dict[str, int] = {}
        self.ended = False
        self.diagnostics: list[str] = []

    def add(self, line: str) -> None:
        if frame := self._FRAME.fullmatch(line):
            self.frames[frame[1]][int(frame[2])] = frame[3]
        elif count := self._COUNT.fullmatch(line):
            self.counts[count[1]] = int(count[2])
        elif line == "end":
            self.ended = True
        else:
            self.diagnostics = [*self.diagnostics[-9:], line]

    @property
    def complete(self) -> bool:
        return self.ended and all(
            stream in self.counts
            and self.frames[stream].keys() == set(range(1, self.counts[stream] + 1))
            for stream in self.STREAMS
        )

    def stream(self, name: str) -> bytes:
        """The stream's bytes, up to the first frame that hasn't arrived."""
        frames = self.frames[name]
        kept = 0
        while kept + 1 in frames:
            kept += 1
        text = "".join(frames[n] for n in range(1, kept + 1))
        try:
            return base64.b64decode(text[: len(text) // 4 * 4], validate=True)
        except binascii.Error as error:
            raise TransientSandboxError(
                f"the relay's {name} frames don't decode: {error}"
            ) from error


@dataclass
class _Task:
    limits: Limits
    cpu: int
    memory: int
    files: dict[str, bytes] = field(default_factory=dict)
    started: "asyncio.Future[str] | None" = None
    arn: str = ""
    token: str | None = None
    output: _RelayOutput = field(default_factory=_RelayOutput)

    @property
    def id(self) -> str:
        return self.arn.rpartition("/")[2] or "(not started)"


def _task_size(limits: Limits) -> tuple[int, int]:
    cpu_needed = math.ceil(limits.cpus * 1024)
    memory_needed = limits.memory_mb + RELAY_MEMORY_MB
    for cpu, memories in _TASK_SIZES:
        if cpu >= cpu_needed:
            for memory in memories:
                if memory >= memory_needed:
                    return cpu, memory
    raise SandboxError(
        f"no Fargate task size fits {limits} plus {RELAY_MEMORY_MB} MiB for the relay"
    )


def _checked_digest(definition: Mapping[str, Any], stack: str) -> str:
    """The image digest of the stack's task definition, once it matches this module's."""
    problems = []
    if definition.get("taskRoleArn"):
        problems.append("it has a task role, whose credentials a job could read")
    live = {c.get("name"): c for c in definition.get("containerDefinitions", [])}
    expected = {c["name"]: c for c in container_definitions(image="", log_group="", region="")}
    if live.keys() != expected.keys():
        problems.append(f"its containers are {sorted(map(str, live))}, not {sorted(expected)}")
    else:
        problems += [
            f"its {name} container is set up differently"
            for name in expected
            if _isolation(live[name]) != _isolation(expected[name])
        ]
    digests = {str(c.get("image", "")).rpartition("@")[2] for c in live.values()}
    digest = digests.pop() if len(digests) == 1 else ""
    if not _DIGEST.fullmatch(digest):
        problems.append("its containers don't share one image pinned by digest")
    if problems:
        raise SandboxError(
            f"task definition {definition.get('taskDefinitionArn')} of stack {stack} doesn't "
            f"match this FargateSandbox: {'; '.join(problems)}; redeploy {STACK_TEMPLATE} from "
            "this version"
        )
    return digest


def _isolation(container: Mapping[str, Any]) -> dict[str, object]:
    """The settings of a container that the sandbox's guarantees rest on."""
    linux = container.get("linuxParameters") or {}
    capabilities = linux.get("capabilities") or {}
    return {
        "entryPoint": container.get("entryPoint"),
        "user": container.get("user"),
        "workingDirectory": container.get("workingDirectory"),
        "essential": container.get("essential", True),
        "readonlyRootFilesystem": container.get("readonlyRootFilesystem", False),
        "environment": sorted((e["name"], e["value"]) for e in container.get("environment", [])),
        "mountPoints": sorted(
            (m["sourceVolume"], m["containerPath"], m.get("readOnly", False))
            for m in container.get("mountPoints", [])
        ),
        "add": sorted(capabilities.get("add", [])),
        "drop": sorted(capabilities.get("drop", [])),
        "initProcessEnabled": linux.get("initProcessEnabled", False),
        "ulimits": sorted(
            (u["name"], u["softLimit"], u["hardLimit"]) for u in container.get("ulimits", [])
        ),
        "logDriver": (container.get("logConfiguration") or {}).get("logDriver"),
    }


def _finished(described: "TaskTypeDef") -> bool:
    return (
        described.get("lastStatus") == "STOPPED"
        or described.get("desiredStatus") == "STOPPED"
        or _container(described, JOB).get("lastStatus") == "STOPPED"
    )


def _container(described: "TaskTypeDef", name: str) -> "ContainerTypeDef":
    for container in described.get("containers", []):
        if container.get("name") == name:
            return container
    return {}


def _lost(task: _Task, described: "TaskTypeDef") -> SandboxError:
    relay, job = _container(described, RELAY), _container(described, JOB)
    relay_code = relay.get("exitCode")
    diagnostics = " | ".join(task.output.diagnostics) or "no diagnostics"
    if relay_code is not None and 0 < relay_code < 128 and relay_code != 124:
        return SandboxError(
            f"setting up the job failed in task {task.id}: the relay exited {relay_code} "
            f"({diagnostics}); the image needs sh, base64, tar, gzip, head, cat, mkfifo, chown, "
            "and chmod"
        )
    if job.get("lastStatus") == "STOPPED" and job.get("exitCode") is None:
        return SandboxError(f"the job container of task {task.id} didn't run: {job.get('reason')}")
    stopped = f"{described.get('stopCode', '')} {described.get('stoppedReason', '')}".strip()
    return TransientSandboxError(
        f"task {task.id} stopped before its output arrived ({stopped or 'no reason given'}; "
        f"{diagnostics})"
    )


def _classified(message: str, reasons: str) -> SandboxError:
    transient = any(marker in reasons.lower() for marker in _TRANSIENT_REASONS)
    return (TransientSandboxError if transient else SandboxError)(message)


@contextmanager
def _translated(doing: str) -> Iterator[None]:
    """Raise AWS SDK errors as `SandboxError`, or `TransientSandboxError` when a retry may help."""
    from botocore import exceptions

    try:
        yield
    except exceptions.ClientError as error:
        code = error.response.get("Error", {}).get("Code", "")
        status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        transient = code in _TRANSIENT_CODES or status >= 500
        raise (TransientSandboxError if transient else SandboxError)(f"{doing}: {error}") from error
    except (exceptions.NoCredentialsError, exceptions.PartialCredentialsError) as error:
        raise SandboxError(
            f"{doing}: {error}; FargateSandbox finds credentials the way boto3 does"
        ) from error
    except exceptions.NoRegionError as error:
        raise SandboxError(f"{doing}: no AWS region; pass region= or set AWS_REGION") from error
    except (exceptions.ConnectionError, exceptions.HTTPClientError) as error:
        raise TransientSandboxError(f"{doing}: {error}") from error
    except exceptions.BotoCoreError as error:
        raise SandboxError(f"{doing}: {error}") from error


def _aws_code(error: BaseException) -> str:
    response = getattr(error.__cause__, "response", None)
    return str(response.get("Error", {}).get("Code", "")) if isinstance(response, dict) else ""


def _tar(files: Mapping[str, bytes]) -> bytes:
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        for path, data in files.items():
            member = tarfile.TarInfo(path)
            member.size, member.mode, member.mtime = len(data), 0o644, int(time.time())
            tar.addfile(member, io.BytesIO(data))
    return archive.getvalue()


def _base64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")
