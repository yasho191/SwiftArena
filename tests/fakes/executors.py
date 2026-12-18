"""ScriptedExecutor, which creates nothing: it records launches and replays observations."""

import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import asdict, dataclass, field

from swiftarena.components import ComponentSpec, spec_of
from swiftarena.executors.base import Executor, Observation, PodFacts
from swiftarena.executors.records import PODS, PodName, TaskSpec


def well_behaved(task: TaskSpec, pod: PodName) -> PodFacts:
    """The facts a correct connector renders for `pod`: the strictest its class allows."""
    pod_class = PODS[task.kind][pod]
    return PodFacts(
        image=task.pods[pod].image,
        user="65534:65534",
        privileged=False,
        capabilities_dropped=True,
        no_new_privileges=True,
        seccomp="RuntimeDefault",
        read_only_root=pod_class != "researcher",
        network=True,
        egress=pod == "staging",
        peers=frozenset({"experiment": {"evaluator"}, "evaluator": {"experiment"}}.get(pod, set())),
        api=pod_class != "candidate",
        kubernetes_token=False,
        aws_role=pod in {"staging", "researcher"},
        devices=task.pods[pod].devices,
    )


@dataclass
class ScriptedWorld:
    """What every `ScriptedExecutor` on one world shares, as processes share a cluster."""

    created: dict[str, Mapping[str, str]] = field(default_factory=dict)
    observations: dict[str, list[Observation]] = field(default_factory=dict)
    logs: dict[tuple[str, str], bytes] = field(default_factory=dict)
    creates: int = 0


_WORLDS: dict[str, ScriptedWorld] = {}


class ScriptedExecutor(Executor):
    """An executor that creates nothing: it records launches and replays scripted observations.

    Executors built with the same `world` share what was created, so a test can launch with
    one and observe or delete with another, as a restarted process would.
    """

    def __init__(self, world: str = "default") -> None:
        self.world_name = world
        self.world = _WORLDS.setdefault(world, ScriptedWorld())

    def spec(self) -> ComponentSpec:
        return spec_of(self, world=self.world_name)

    def script(
        self, name: str, *observations: Observation, logs: Mapping[str, bytes] | None = None
    ) -> None:
        """Queue what `observe` returns for the attempt `name`, and its containers' logs."""
        self.world.observations.setdefault(name, []).extend(observations)
        self.world.logs.update({(name, pod): log for pod, log in (logs or {}).items()})

    def _render(self, task: TaskSpec) -> Mapping[str, str]:
        facts = {pod: asdict(well_behaved(task, pod)) for pod in task.pods}
        for value in facts.values():
            value["peers"] = sorted(value["peers"])
        return {"pods.json": json.dumps(facts, sort_keys=True, indent=2) + "\n"}

    def _pods(self, task: TaskSpec, manifests: Mapping[str, str]) -> Mapping[str, PodFacts]:
        pods = json.loads(manifests["pods.json"])
        return {
            pod: PodFacts(**{**fields, "peers": frozenset(fields["peers"])})
            for pod, fields in pods.items()
        }

    async def _create(self, task: TaskSpec, manifests: Mapping[str, str]) -> None:
        if task.name not in self.world.created:
            self.world.created[task.name] = manifests
            self.world.creates += 1

    async def _status(self, name: str) -> Observation:
        if name not in self.world.created:
            return Observation(phase="absent")
        queued = self.world.observations.get(name, [])
        if not queued:
            return Observation(phase="pending")
        return queued.pop(0) if len(queued) > 1 else queued[0]

    async def _read_log(self, name: str, container: str, follow: bool) -> AsyncIterator[bytes]:
        yield self.world.logs.get((name, container), b"")

    async def _delete(self, name: str) -> None:
        self.world.created.pop(name, None)
        self.world.observations.pop(name, None)
