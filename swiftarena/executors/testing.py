"""ScriptedExecutor, which creates nothing, and ExecutorContract, which every executor passes."""

import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field

import pytest

from swiftarena.components import ComponentSpec, build, spec_of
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
        network=pod != "kernel",
        egress=pod == "staging",
        peers=frozenset({"engine": {"evaluator"}, "evaluator": {"engine"}}.get(pod, set())),
        api=pod_class != "candidate",
        kubernetes_token=False,
        aws_role=pod == "staging",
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

    def _pods(self, manifests: Mapping[str, str]) -> Mapping[str, PodFacts]:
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


MakeExecutor = Callable[[], Executor]
Run = Callable[[Executor, TaskSpec], Awaitable[Observation]]
Attempts = Callable[[TaskSpec], Awaitable[int]]

RUNNER_REPORT = b'{"verdict": "pass", "rule": null}'


class ExecutorContract:
    """Behavior every `Executor` keeps on its backend; subclass it and override the fixtures.

    `kernel_task` must print `frame_report(RUNNER_REPORT)` from its kernel pod and exit 0, and
    `engine_task`'s evaluator must exit 0. Mark a subclass on a real backend `live`.
    """

    @pytest.fixture
    def connector(self) -> MakeExecutor:
        """A function that returns a new executor on the backend under test."""
        raise NotImplementedError("override `connector` in the integration's test class")

    @pytest.fixture
    def engine_task(self) -> TaskSpec:
        raise NotImplementedError("override `engine_task` in the integration's test class")

    @pytest.fixture
    def kernel_task(self) -> TaskSpec:
        raise NotImplementedError("override `kernel_task` in the integration's test class")

    @pytest.fixture
    def run(self) -> Run:
        """A function that launches a task and returns its observation once its pods end."""
        raise NotImplementedError("override `run` in the integration's test class")

    @pytest.fixture
    def attempts(self) -> Attempts:
        """A function that counts the backend's objects for a task's attempt."""
        raise NotImplementedError("override `attempts` in the integration's test class")

    async def test_a_second_launch_leaves_one_attempt(
        self, connector: MakeExecutor, engine_task: TaskSpec, attempts: Attempts
    ) -> None:
        executor = connector()
        try:
            await executor.launch(engine_task)
            await executor.launch(engine_task)

            assert await attempts(engine_task) == 1
        finally:
            await executor.delete(engine_task.key.task, engine_task.attempt)

    async def test_a_new_executor_finds_and_deletes_an_earlier_ones_attempt(
        self, connector: MakeExecutor, engine_task: TaskSpec, attempts: Attempts
    ) -> None:
        task, attempt = engine_task.key.task, engine_task.attempt
        await connector().launch(engine_task)
        later = connector()

        assert (await later.observe(task, attempt)).phase != "absent"
        await later.delete(task, attempt)

        assert (await later.observe(task, attempt)).phase == "absent"
        assert await attempts(engine_task) == 0

    async def test_an_engine_stage_ends_with_its_evaluator(
        self, connector: MakeExecutor, engine_task: TaskSpec, run: Run
    ) -> None:
        executor = connector()
        try:
            observation = await run(executor, engine_task)

            assert observation.phase == "succeeded"
            assert observation.exit_codes["evaluator/evaluator"] == 0
        finally:
            await executor.delete(engine_task.key.task, engine_task.attempt)

    async def test_a_runner_line_is_readable_after_the_kernel_pod_ends(
        self, connector: MakeExecutor, kernel_task: TaskSpec, run: Run
    ) -> None:
        executor = connector()
        try:
            await run(executor, kernel_task)

            assert await connector().runner_report(kernel_task.key.task, kernel_task.attempt) == (
                RUNNER_REPORT
            )
        finally:
            await executor.delete(kernel_task.key.task, kernel_task.attempt)

    async def test_deleting_an_absent_attempt_is_success(
        self, connector: MakeExecutor, engine_task: TaskSpec
    ) -> None:
        await connector().delete(engine_task.key.task, engine_task.attempt + 100)

    def test_the_spec_rebuilds_the_executor(self, connector: MakeExecutor) -> None:
        executor = connector()

        assert build(executor.spec(), registry_only=True).spec() == executor.spec()
