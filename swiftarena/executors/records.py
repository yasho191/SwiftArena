"""What an executor launches: one attempt of a task, its pods, and each pod's container."""

import re
from collections.abc import Mapping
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

from swiftarena.artifacts.records import ReportKey
from swiftarena.records import TaskId, TaskKind

PodName = Literal["researcher", "engine", "evaluator", "kernel", "static", "baseline", "staging"]
PodClass = Literal["researcher", "trusted", "candidate"]
# Where a pod runs, beside its class, which decides its network and credentials. Researcher and
# experiment pods hold accelerators. Evaluator pods hold none: an evaluator that measures an
# engine runs on its engine's node, on cores the engine doesn't use, and the rest on the CPU pool.
PodGroup = Literal["researcher", "experiment", "evaluator"]
GROUPS: Mapping[PodName, PodGroup] = MappingProxyType(
    {
        "researcher": "researcher",
        "engine": "experiment",
        "kernel": "experiment",
        "baseline": "experiment",
        "evaluator": "evaluator",
        "static": "evaluator",
        "staging": "evaluator",
    }
)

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
PINNED_IMAGE = re.compile(r"(?:[^@\s]+@)?sha256:[0-9a-f]{64}")
_MOUNT_PATH = re.compile(r"/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*")


def task_name(task: TaskId, attempt: int) -> str:
    """The deterministic name of one attempt's JobSet, Job, or containers: `sa-<id[:12]>-<n>`."""
    return f"sa-{task[:12]}-{attempt}"


class Container(BaseModel):
    """One pod's container: a pinned image, its command, devices, limits, and read-only data."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    image: Annotated[str, Field(pattern=PINNED_IMAGE.pattern)]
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
        for pod, container in self.pods.items():
            group = GROUPS[pod]
            if group == "evaluator" and container.devices:
                raise ValueError(
                    f"pods.{pod}.devices: {pod} runs on the CPU pool, with no accelerator"
                )
            if group != "evaluator" and not container.devices:
                raise ValueError(
                    f"pods.{pod}.devices: {pod} runs on a GPU node and needs an accelerator"
                )
        return self
