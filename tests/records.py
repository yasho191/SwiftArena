from datetime import UTC, datetime
from pathlib import Path

from swiftarena.artifacts import ArtifactRef, Audience, ReportKey
from swiftarena.executors import Container, TaskSpec
from swiftarena.experiments import Candidate, PatchFile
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


# The engine image in fixtures/campaign.yaml, and the registry its campaign's repository is in.
ENGINE_IMAGE = "vllm/vllm-openai:v0.35.0@sha256:" + "ab" * 32
REGISTRY = "123456789012.dkr.ecr.us-west-2.amazonaws.com"


def flag_change(**flags: int) -> Candidate:
    return Candidate(image=ENGINE_IMAGE, flags=dict(flags))


def patch(name: str = "0001-fuse-rmsnorm.patch", seed: str = "e") -> PatchFile:
    return PatchFile(name=name, digest=digest(seed), size=2048)


def pushed(campaign: str, seed: str = "9", *patches: PatchFile) -> Candidate:
    """A candidate image pushed to `campaign`'s repository, with the patches that build it."""
    image = f"{REGISTRY}/swiftarena/{campaign}@sha256:" + seed * 64
    return Candidate(image=image, patches=list(patches) or [patch()])


IMAGE = "registry.example/swiftarena/engine@sha256:" + "cd" * 32
EVALUATOR_IMAGE = "registry.example/swiftarena/evaluator@sha256:" + "ef" * 32


def report_key(stage: str = "aa", epoch: int = 1) -> ReportKey:
    return ReportKey.model_validate(
        {
            "campaign": "cmp-01jf0000000000000000000000",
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
            "experiment": Container(
                image=IMAGE, command=["worker", "run", "--role", "experiment"], devices=1
            ),
            "evaluator": Container(
                image=EVALUATOR_IMAGE, command=["worker", "run", "--role", "evaluator"]
            ),
        },
        deadline_s=600,
    )
    return task.model_copy(update=changes) if changes else task
