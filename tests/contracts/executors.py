"""ExecutorContract: the behavior every executor keeps on its backend."""

from collections.abc import Awaitable, Callable

import pytest

from swiftarena.components import build
from swiftarena.executors.base import Executor, Observation
from swiftarena.executors.records import TaskSpec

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

        assert build(executor.spec()).spec() == executor.spec()
