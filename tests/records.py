from datetime import UTC, datetime
from pathlib import Path

from swiftarena.artifacts import ArtifactRef, Audience, ReportKey
from swiftarena.executors import Container, TaskSpec
from swiftarena.experiments import ConfigCandidate, ConfigChange
from swiftarena.records import Digest, ExperimentId, ResearcherId, SessionId, TargetName, TaskId

CAMPAIGN_FILE = Path(__file__).parent / "fixtures" / "campaign.yaml"
NOW = datetime(2026, 12, 17, 9, 30, tzinfo=UTC)
COMMIT = "f0e1d2c3" * 5
TASK = TaskId("9f" * 32)
TARGET = TargetName("h100-vllm")
EXP_1 = ExperimentId("EXP-1")
EXP_3 = ExperimentId("EXP-3")
KERNELS = ResearcherId("researcher-1")
CONFIGS = ResearcherId("researcher-2")
SESSION = SessionId("ses-1")


def digest(seed: str) -> Digest:
    return Digest("sha256:" + (seed * 64)[:64])


def artifact(seed: str = "a", audience: Audience = "campaign") -> ArtifactRef:
    return ArtifactRef(
        digest=digest(seed), size=128, media_type="application/json", audience=audience
    )


def flag_change(**flags: int) -> ConfigCandidate:
    return ConfigCandidate(kind="config", config=ConfigChange(flags=dict(flags)))


IMAGE = "registry.example/swiftarena/engine@sha256:" + "cd" * 32
EVALUATOR_IMAGE = "registry.example/swiftarena/evaluator@sha256:" + "ef" * 32


def report_key(stage: str = "aa", epoch: int = 1) -> ReportKey:
    return ReportKey.model_validate(
        {
            "campaign": "cmp-01JF0000000000000000000000",
            "experiment": "campaign",
            "target": TARGET,
            "stage": stage,
            "task": TASK,
            "epoch": epoch,
        }
    )


def engine_task(**changes: object) -> TaskSpec:
    task = TaskSpec(
        key=report_key(),
        kind="aa",
        attempt=1,
        pods={
            "engine": Container(
                image=IMAGE, command=["worker", "run", "--role", "engine"], devices=1
            ),
            "evaluator": Container(
                image=EVALUATOR_IMAGE, command=["worker", "run", "--role", "evaluator"]
            ),
        },
        deadline_s=600,
    )
    return task.model_copy(update=changes) if changes else task


def kernel_task() -> TaskSpec:
    return TaskSpec(
        key=report_key("kernel"),
        kind="kernel",
        attempt=1,
        pods={
            "kernel": Container(
                image=IMAGE, command=["worker", "run", "--role", "runner"], devices=1
            )
        },
        deadline_s=600,
    )


def golden_tasks() -> dict[str, TaskSpec]:
    """The tasks whose DockerExecutor manifests are golden files."""
    engine = engine_task()
    pods = dict(engine.pods)
    pods["engine"] = pods["engine"].model_copy(
        update={
            "data": {"/data/model": "weights/qwen3-0.6b"},
            "shm_mb": 8192,
            "env": {"HF_HUB_OFFLINE": "1"},
        }
    )
    return {"aa": engine.model_copy(update={"pods": pods}), "kernel": kernel_task()}
