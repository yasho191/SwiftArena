import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    model_validator,
)

from swiftarena.artifacts.keys import ReportKey
from swiftarena.components import ComponentSpec
from swiftarena.errors import ManifestError
from swiftarena.executors.frame import read_frame
from swiftarena.records import TaskId, TaskKind

PodName = Literal["researcher", "engine", "evaluator", "kernel", "static", "baseline", "staging"]
PodClass = Literal["researcher", "trusted", "candidate"]
Phase = Literal["absent", "suspended", "pending", "running", "succeeded", "failed"]

_ENGINE_STAGE: Mapping[PodName, PodClass] = MappingProxyType(
    {"engine": "candidate", "evaluator": "trusted"}
)
PODS: Mapping[TaskKind, Mapping[PodName, PodClass]] = MappingProxyType(
    {
        "session": MappingProxyType({"researcher": "researcher"}),
        "static": MappingProxyType({"static": "trusted"}),
        "kernel": MappingProxyType({"kernel": "candidate"}),
        "integration": _ENGINE_STAGE,
        "e2e": _ENGINE_STAGE,
        "confirm": _ENGINE_STAGE,
        "aa": _ENGINE_STAGE,
        "baseline": MappingProxyType({"baseline": "trusted"}),
        "stage-data": MappingProxyType({"staging": "trusted"}),
    }
)
ENGINE_PORT = 8000
API_SOCKET = "/run/swiftarena/api.sock"
SOCKET_NAME = "api.sock"
TASK_FILE = "/task/task.json"
_PINNED_IMAGE = re.compile(r"(?:[^@\s]+@)?sha256:[0-9a-f]{64}")
_MOUNT_PATH = re.compile(r"/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")


def socket_directory(run_dir: Path, task: "TaskSpec", pod: str) -> Path:
    """The host directory that holds one pod's task socket and is mounted into that pod alone."""
    return run_dir / task.name / pod


def task_name(task: TaskId, attempt: int) -> str:
    """The deterministic name of one attempt's JobSet, Job, or containers: `sa-<id[:12]>-<n>`."""
    return f"sa-{task[:12]}-{attempt}"


class Container(BaseModel):
    """One pod's container: a pinned image, its command, devices, limits, and read-only data."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    image: Annotated[str, Field(pattern=_PINNED_IMAGE.pattern)]
    command: list[str] = Field(min_length=1)
    env: dict[str, str] = {}
    devices: NonNegativeInt = 0
    cpus: PositiveFloat = 1.0
    memory_mb: PositiveInt = 4096
    shm_mb: PositiveInt = 64
    data: dict[Annotated[str, Field(pattern=_MOUNT_PATH.pattern)], str] = {}


class TaskSpec(BaseModel):
    """What an executor launches for one attempt of a task; each pod's class follows its kind."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: ReportKey
    kind: TaskKind
    attempt: PositiveInt
    pods: dict[PodName, Container]
    deadline_s: PositiveInt
    secret: dict[str, JsonValue] = {}

    @property
    def name(self) -> str:
        return task_name(self.key.task, self.attempt)

    @model_validator(mode="after")
    def _pods_fit_the_kind(self) -> Self:
        expected = sorted(PODS[self.kind])
        if sorted(self.pods) != expected:
            raise ValueError(f"pods: a {self.kind} task has the pods {', '.join(expected)}")
        if self.key.epoch < 1:
            raise ValueError("key.epoch: a launched attempt has a lease epoch of 1 or more")
        return self


@dataclass(frozen=True)
class PodFacts:
    """What a rendered manifest gives one pod, read back from the manifest itself."""

    image: str
    user: str | None
    privileged: bool
    capabilities_dropped: bool
    no_new_privileges: bool
    seccomp: str
    read_only_root: bool
    network: bool
    egress: bool
    peers: frozenset[str]
    api: bool
    kubernetes_token: bool
    aws_role: bool
    devices: int


@dataclass(frozen=True)
class Observation:
    """What an executor sees of one attempt; `exit_codes` are by pod and container."""

    phase: Phase
    evicted: bool = False
    exit_codes: Mapping[str, int | None] = field(default_factory=dict)
    reason: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class Executor(ABC):
    """Launches a task's pods and finds them again by name, from any process.

    The public methods are a fixed template. `render` checks every pod's rendered manifest
    against its class's rules before anything is created, so a connector that renders an
    unsafe pod fails with `ManifestError` instead of running it.
    """

    async def launch(self, task: TaskSpec) -> None:
        """Render, check, and create the attempt; one that already exists is success."""
        await self._create(task, self.render(task))

    def render(self, task: TaskSpec) -> Mapping[str, str]:
        """The attempt's manifests by path, checked against the pod-class rules."""
        manifests = self._render(task)
        facts = self._pods(manifests)
        check_pods(task, facts)
        return manifests

    async def observe(self, task: TaskId, attempt: int) -> Observation:
        return await self._status(task_name(task, attempt))

    async def runner_report(self, task: TaskId, attempt: int) -> bytes:
        """A kernel pod's report, from the one framed line in its log, checked."""
        log = b"".join(
            [chunk async for chunk in self._read_log(task_name(task, attempt), "kernel", False)]
        )
        return read_frame(log)

    def logs(
        self, task: TaskId, attempt: int, container: str, *, follow: bool
    ) -> AsyncIterator[bytes]:
        return self._read_log(task_name(task, attempt), container, follow)

    async def delete(self, task: TaskId, attempt: int) -> None:
        """Remove the attempt and everything it created; an absent attempt is success."""
        await self._delete(task_name(task, attempt))

    @abstractmethod
    def spec(self) -> ComponentSpec: ...

    @abstractmethod
    def _render(self, task: TaskSpec) -> Mapping[str, str]: ...

    @abstractmethod
    def _pods(self, manifests: Mapping[str, str]) -> Mapping[str, PodFacts]:
        """Read each pod's facts back from the rendered manifests."""

    @abstractmethod
    async def _create(self, task: TaskSpec, manifests: Mapping[str, str]) -> None:
        """Create the attempt; raise nothing when it already exists."""

    @abstractmethod
    async def _status(self, name: str) -> Observation: ...

    @abstractmethod
    def _read_log(self, name: str, container: str, follow: bool) -> AsyncIterator[bytes]: ...

    @abstractmethod
    async def _delete(self, name: str) -> None: ...


def check_pods(task: TaskSpec, facts: Mapping[str, PodFacts]) -> None:
    """Raise `ManifestError` naming every pod-class rule a rendered manifest breaks."""
    problems: list[str] = []
    if sorted(facts) != sorted(task.pods):
        problems.append(f"the manifests render pods {sorted(facts)}, not {sorted(task.pods)}")
    for pod, pod_class in PODS[task.kind].items():
        if pod in facts:
            problems += [
                f"{pod}: {problem}" for problem in _broken(task, pod, pod_class, facts[pod])
            ]
    if problems:
        raise ManifestError(f"{task.name}: " + "; ".join(problems))


def _broken(task: TaskSpec, pod: PodName, pod_class: PodClass, facts: PodFacts) -> list[str]:
    problems = []
    if not _PINNED_IMAGE.fullmatch(facts.image):
        problems.append(f"image {facts.image!r} is not pinned by digest")
    if facts.user is None or facts.user.split(":")[0] in {"0", "root"}:
        problems.append("runs as root")
    if facts.privileged:
        problems.append("is privileged")
    if not facts.capabilities_dropped:
        problems.append("keeps Linux capabilities")
    if not facts.no_new_privileges:
        problems.append("may gain privileges")
    if facts.seccomp.lower() == "unconfined":
        problems.append("runs without a seccomp profile")
    if facts.kubernetes_token:
        problems.append("holds a Kubernetes API token")
    if facts.aws_role and pod != "staging":
        problems.append("has an AWS role")
    if facts.devices != task.pods[pod].devices:
        problems.append(f"gets {facts.devices} devices, not {task.pods[pod].devices}")
    if pod_class != "researcher" and not facts.read_only_root:
        problems.append("has a writable root filesystem")
    if facts.egress and pod != "staging":
        problems.append("has egress")
    if pod_class == "candidate" and facts.api:
        problems.append("reaches the API")
    if pod == "kernel" and facts.network:
        problems.append("has a network")
    expected_peers = {"engine": {"evaluator"}, "evaluator": {"engine"}}.get(pod, set())
    if facts.peers != expected_peers:
        problems.append(f"reaches the pods {sorted(facts.peers)}, not {sorted(expected_peers)}")
    return problems
