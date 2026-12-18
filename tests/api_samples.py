from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx2
import yaml
from fastapi import Request

from swiftarena.api import Principal
from swiftarena.api.errors import Unauthenticated
from swiftarena.records import TeamId

CAMPAIGN_FILE = Path(__file__).parent / "fixtures" / "campaign.yaml"


def definition() -> dict[str, Any]:
    """The body of a valid create: the worked example's campaign.yaml."""
    loaded: dict[str, Any] = yaml.safe_load(CAMPAIGN_FILE.read_text(encoding="utf-8"))
    return loaded


TEAM = TeamId("inference")
PRINCIPALS = {
    "member": Principal(subject="ana", kind="person", roles={TEAM: "member"}),
    "viewer": Principal(subject="bo", kind="person", roles={TEAM: "viewer"}),
    "outsider": Principal(subject="cy", kind="person", roles={TeamId("research"): "admin"}),
    "pod": Principal(subject="pod-1", kind="pod", roles={TEAM: "admin"}),
    "reader-client": Principal(
        subject="ci", kind="client", roles={TEAM: "member"}, scopes=frozenset({"campaigns:read"})
    ),
    "writer-client": Principal(
        subject="evolve",
        kind="client",
        roles={TEAM: "member"},
        scopes=frozenset({"campaigns:read", "campaigns:write"}),
    ),
    "evaluator-client": Principal(
        subject="rules-bot",
        kind="client",
        scopes=frozenset({"evaluators:read", "evaluators:write"}),
    ),
}


async def authenticate(request: Request) -> Principal:
    name = request.headers.get("X-Test-Principal")
    if name not in PRINCIPALS:
        raise Unauthenticated()
    return PRINCIPALS[name]


class Clock:
    def __init__(self) -> None:
        self.moment = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.moment += timedelta(seconds=1)
        return self.moment


def as_(name: str) -> dict[str, str]:
    return {"X-Test-Principal": name}


def problem(response: httpx2.Response, status: int, slug: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    body: dict[str, Any] = response.json()
    assert body["type"] == f"https://swiftarena.dev/problems/{slug}"
    assert body["status"] == status
    return body
