import itertools

import pytest
from records import engine_task, kernel_task

from swiftarena.harness.executors import Executor, Observation, TaskSpec
from swiftarena.harness.frame import frame_report
from swiftarena.harness.testing import ScriptedExecutor
from swiftarena.harness.testing.contracts import ExecutorContract
from swiftarena.harness.testing.contracts.executor import RUNNER_REPORT, Attempts, MakeExecutor, Run

WORLDS = itertools.count()


class TestScriptedExecutor(ExecutorContract):
    @pytest.fixture
    def world(self) -> str:
        return f"contract-{next(WORLDS)}"

    @pytest.fixture
    def connector(self, world: str) -> MakeExecutor:
        return lambda: ScriptedExecutor(world)

    @pytest.fixture
    def engine_task(self) -> TaskSpec:
        return engine_task()

    @pytest.fixture
    def kernel_task(self) -> TaskSpec:
        return kernel_task()

    @pytest.fixture
    def run(self) -> Run:
        async def run(executor: Executor, task: TaskSpec) -> Observation:
            assert isinstance(executor, ScriptedExecutor)
            await executor.launch(task)
            pod = "evaluator" if "evaluator" in task.pods else "kernel"
            executor.script(
                task.name,
                Observation(phase="succeeded", exit_codes={f"{pod}/{pod}": 0}),
                logs={"kernel": b"warming up\n" + frame_report(RUNNER_REPORT)},
            )
            return await executor.observe(task.key.task, task.attempt)

        return run

    @pytest.fixture
    def attempts(self, world: str) -> Attempts:
        async def attempts(task: TaskSpec) -> int:
            return int(task.name in ScriptedExecutor(world).world.created)

        return attempts


async def test_observations_replay_in_order_and_the_last_one_stays() -> None:
    executor = ScriptedExecutor("replay")
    task = engine_task()
    await executor.launch(task)
    executor.script(task.name, Observation(phase="running"), Observation(phase="succeeded"))

    phases = [(await executor.observe(task.key.task, 1)).phase for _ in range(3)]

    assert phases == ["running", "succeeded", "succeeded"]
    assert executor.world.creates == 1
