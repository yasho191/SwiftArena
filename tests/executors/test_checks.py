import dataclasses
from collections.abc import Mapping
from typing import Any, get_args

import pytest
from fakes.executors import ScriptedExecutor, well_behaved
from pydantic import ValidationError
from records import engine_task

from swiftarena.errors import ManifestError
from swiftarena.executors import GROUPS, PodFacts, PodName, TaskSpec, check_pods


def facts(task: TaskSpec, pod: str = "", **broken: Any) -> dict[str, PodFacts]:
    rendered: dict[str, PodFacts] = {name: well_behaved(task, name) for name in task.pods}
    if pod:
        rendered[pod] = dataclasses.replace(rendered[pod], **broken)
    return rendered


def test_well_behaved_pods_pass() -> None:
    for task in (engine_task(),):
        check_pods(task, facts(task))


@pytest.mark.parametrize(
    ("pod", "broken", "rule"),
    [
        ("experiment", {"egress": True}, "experiment: has egress"),
        ("experiment", {"api": True}, "experiment: reaches the API"),
        ("experiment", {"kubernetes_token": True}, "experiment: holds a Kubernetes API token"),
        ("evaluator", {"kubernetes_token": True}, "evaluator: holds a Kubernetes API token"),
        ("experiment", {"user": "0:0"}, "experiment: runs as root"),
        ("evaluator", {"user": None}, "evaluator: runs as root"),
        ("experiment", {"aws_role": True}, "experiment: has an AWS role"),
        ("evaluator", {"aws_role": True}, "evaluator: has an AWS role"),
        ("experiment", {"image": "vllm/vllm-openai:latest"}, "is not pinned by digest"),
        ("experiment", {"privileged": True}, "experiment: is privileged"),
        ("experiment", {"capabilities_dropped": False}, "experiment: keeps Linux capabilities"),
        ("experiment", {"no_new_privileges": False}, "experiment: may gain privileges"),
        (
            "experiment",
            {"seccomp": "Localhost"},
            "experiment: runs under the Localhost seccomp profile",
        ),
        ("experiment", {"read_only_root": False}, "experiment: has a writable root filesystem"),
        ("experiment", {"devices": 2}, "experiment: gets 2 devices, not 1"),
        (
            "experiment",
            {"peers": frozenset({"evaluator", "researcher"})},
            "experiment: reaches the pods",
        ),
        ("evaluator", {"peers": frozenset()}, "evaluator: reaches the pods [], not ['experiment']"),
    ],
    ids=lambda value: value if isinstance(value, str) and ":" not in value else None,
)
def test_a_broken_engine_stage_pod_is_refused_by_rule(
    pod: str, broken: dict[str, Any], rule: str
) -> None:
    task = engine_task()

    with pytest.raises(ManifestError, match=rule.replace("[", r"\[").replace("]", r"\]")):
        check_pods(task, facts(task, pod, **broken))


def test_missing_or_extra_rendered_pods_are_refused() -> None:
    task = engine_task()
    rendered = facts(task)
    del rendered["evaluator"]

    with pytest.raises(ManifestError, match="render pods"):
        check_pods(task, rendered)


class LeakyExecutor(ScriptedExecutor):
    def _pods(self, task: TaskSpec, manifests: Mapping[str, str]) -> Mapping[str, PodFacts]:
        pods = dict(super()._pods(task, manifests))
        pods["experiment"] = dataclasses.replace(pods["experiment"], egress=True)
        return pods


async def test_a_launch_that_fails_its_checks_creates_nothing() -> None:
    executor = LeakyExecutor("leaky")

    with pytest.raises(ManifestError):
        await executor.launch(engine_task())

    assert executor.world.created == {}


def test_every_pod_has_a_group() -> None:
    assert set(GROUPS) == set(get_args(PodName))


@pytest.mark.parametrize(
    ("pod", "devices", "error"),
    [
        ("evaluator", 1, "evaluator runs on the CPU pool, with no accelerator"),
        ("experiment", 0, "experiment runs on a GPU node and needs an accelerator"),
    ],
    ids=["evaluator-with-gpu", "experiment-without-gpu"],
)
def test_a_pod_holds_accelerators_only_in_a_gpu_group(pod: str, devices: int, error: str) -> None:
    task = engine_task()
    pods: dict[str, dict[str, Any]] = {n: c.model_dump() for n, c in task.pods.items()}
    pods[pod]["devices"] = devices

    with pytest.raises(ValidationError, match=f"pods.{pod}.devices: {error}"):
        TaskSpec.model_validate({**task.model_dump(), "pods": pods})
