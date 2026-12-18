"""What an executor launches: one attempt of a task, its pods, and each pod's container."""

import ipaddress
import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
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

PodName = Literal["researcher", "experiment", "evaluator", "static", "baseline", "staging"]
PodClass = Literal["researcher", "trusted", "candidate"]
# Where a pod runs, beside its class, which decides its network and credentials. Researcher and
# experiment pods hold accelerators; an experiment pod serves the candidate's image. Evaluator
# pods hold none and run on the CPU pool: an evaluator measures its experiment pod from there,
# in the same zone.
PodGroup = Literal["researcher", "experiment", "evaluator"]
GROUPS: Mapping[PodName, PodGroup] = MappingProxyType(
    {
        "researcher": "researcher",
        "experiment": "experiment",
        "baseline": "experiment",
        "evaluator": "evaluator",
        "static": "evaluator",
        "staging": "evaluator",
    }
)

_ENGINE_STAGE: Mapping[PodName, PodClass] = MappingProxyType(
    {"experiment": "candidate", "evaluator": "trusted"}
)
PODS: Mapping[TaskKind, Mapping[PodName, PodClass]] = MappingProxyType(
    {
        "session": MappingProxyType({"researcher": "researcher"}),
        "static": MappingProxyType({"static": "trusted"}),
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


# A task id's first 160 bits name its pods: as unique as the whole id for any campaign, and
# short enough that `sa-<id>-<attempt>-experiment-0-0`, JobSet's pod hostname, is a DNS label.
_ID_CHARS = 40
MAX_ATTEMPT = 999


def task_label(task: TaskId) -> str:
    """The task's label value on everything an attempt creates."""
    return task[:_ID_CHARS]


def task_name(task: TaskId, attempt: int) -> str:
    """The deterministic name of one attempt's JobSet, Job, or containers: `sa-<id>-<n>`."""
    return f"sa-{task_label(task)}-{attempt}"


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
    attempt: Annotated[int, Field(ge=1, le=MAX_ATTEMPT)]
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


def _cidr(value: str) -> str:
    """A CIDR as the Kubernetes API takes it: the network address and its prefix length."""
    return str(ipaddress.ip_network(value, strict=True))


# Addresses inside a VPC or a host: the cluster's pods and nodes, the instance metadata service,
# loopback. A public endpoint's block overlaps none of them.
_INTERNAL = tuple(
    ipaddress.ip_network(block)
    for block in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "::/128",
        "::1/128",
        "::ffff:0:0/96",
        "fc00::/7",
        "fe80::/10",
        "fd00:ec2::/32",
    )
)


def _endpoint_address(value: str) -> str:
    """One interface endpoint's address in the VPC: a single private host, not a range."""
    network = ipaddress.ip_network(_cidr(value))
    if network.num_addresses != 1:
        raise ValueError(f"{network} is a range; list each endpoint address as a /32 or /128")
    address = network.network_address
    if not address.is_private or address.is_loopback or address.is_link_local:
        raise ValueError(f"{address} is not an endpoint address inside the VPC")
    return str(network)


def _public_cidr(value: str) -> str:
    network = ipaddress.ip_network(_cidr(value))
    for block in _INTERNAL:
        if network.version == block.version and network.overlaps(block):
            raise ValueError(f"{network} overlaps {block}, which is inside the VPC or the host")
    return str(network)


# A Kubernetes object name (an RFC 1123 label), a label value, and a CIDR block.
Name = Annotated[str, Field(pattern=r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")]
LabelValue = Annotated[str, Field(pattern=r"^[A-Za-z0-9]([-_.A-Za-z0-9]{0,61}[A-Za-z0-9])?$")]
Cidr = Annotated[str, AfterValidator(_cidr)]
PublicCidr = Annotated[str, AfterValidator(_public_cidr)]
EndpointAddress = Annotated[str, AfterValidator(_endpoint_address)]


class KubernetesConfig(BaseModel):
    """Where the Kubernetes executor puts a task's pods, and what their policies may reach.

    Pods reach nothing outside the cluster except through these: the API, the gateway, and ECR
    for researcher pods, S3's addresses for researchers and the pods that upload, and the
    staging proxy for data staging. The VPC has no other route out.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: Name
    dev_pool: LabelValue = "dev"
    bench_pool: LabelValue = "bench"
    cpu_pool: LabelValue = "cpu"
    queue: Name = Field(default="sa-campaigns", description="The Kueue LocalQueue tasks join.")
    control_namespace: Name = "swiftarena-system"
    api_labels: dict[str, str] = {"app.kubernetes.io/name": "swiftarena-api"}
    gateway_labels: dict[str, str] = {"app.kubernetes.io/name": "swiftarena-gateway"}
    api_port: PositiveInt = 8000
    gateway_port: PositiveInt = 8080
    s3_cidrs: list[PublicCidr] = Field(min_length=1, description="The region's S3 prefix list.")
    registry_cidrs: list[EndpointAddress] = Field(
        min_length=1,
        description="The addresses of the VPC's ECR endpoints, through which researchers push.",
    )
    staging_cidrs: list[Cidr] = Field(
        default_factory=list, description="The staging proxy's addresses, the one way out."
    )
    task_service_account: Name = "swiftarena-task"
    staging_service_account: Name = "swiftarena-staging"
    data_claim: Name = "swiftarena-data"

    @model_validator(mode="after")
    def _tasks_apart_from_the_control_plane(self) -> Self:
        if self.namespace == self.control_namespace:
            raise ValueError("namespace: tasks run outside the control plane's namespace")
        return self
