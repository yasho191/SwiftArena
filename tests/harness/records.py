from datetime import UTC, datetime
from pathlib import Path

from swiftarena.harness import (
    ArtifactRef,
    Audience,
    ConfigCandidate,
    ConfigChange,
    Digest,
    ExperimentId,
    ResearcherId,
    SessionId,
    TargetName,
    TaskId,
)

CAMPAIGN_FILE = Path(__file__).parent / "fixtures" / "campaign.yaml"
NOW = datetime(2026, 12, 17, 9, 30, tzinfo=UTC)
COMMIT = "f0e1d2c3" * 5
TASK = TaskId("9f" * 32)
TARGET = TargetName("h100-vllm")
EXP_1 = ExperimentId("EXP-1")
EXP_3 = ExperimentId("EXP-3")
KERNELS = ResearcherId("kernels")
CONFIGS = ResearcherId("configs")
SESSION = SessionId("ses-1")


def digest(seed: str) -> Digest:
    return Digest("sha256:" + (seed * 64)[:64])


def artifact(seed: str = "a", audience: Audience = "campaign") -> ArtifactRef:
    return ArtifactRef(
        digest=digest(seed), size=128, media_type="application/json", audience=audience
    )


def flag_change(**flags: int) -> ConfigCandidate:
    return ConfigCandidate(kind="config", config=ConfigChange(flags=dict(flags)))
