"""What the campaign routes need from storage, and an implementation that keeps it in memory."""

import base64
import binascii
import hashlib
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Collection
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Literal

from pydantic import ValidationError

from swiftarena.api.errors import (
    CampaignFrozen,
    IdempotencyConflict,
    Invalid,
    InvalidTransition,
    NotFound,
    PreconditionFailed,
    invalid,
)
from swiftarena.api.models.campaigns import (
    Campaign,
    CampaignCreate,
    CampaignSummary,
    CampaignUpdate,
)
from swiftarena.api.models.common import FieldError, Page
from swiftarena.campaigns.campaign import new_campaign_id, revise_campaign
from swiftarena.campaigns.records import Campaign as CampaignRecord
from swiftarena.campaigns.records import CampaignDefinition, CampaignState
from swiftarena.errors import CampaignError, CampaignFrozenError
from swiftarena.evaluators.rules import EVALUATOR_VERSION
from swiftarena.records import CampaignId, TeamId

Action = Literal["start", "pause", "resume", "stop"]

# What a person or client may ask for, from which states, and where it leads.
ACTIONS = MappingProxyType(
    {
        "start": (frozenset({"draft"}), "baselining"),
        "pause": (frozenset({"running"}), "paused"),
        "resume": (frozenset({"paused"}), "running"),
        "stop": (frozenset({"baselining", "running", "paused"}), "stopping"),
    }
)
# What the platform moves a campaign through on its own: after its baseline, its stop, its end.
ADVANCES = frozenset({("baselining", "running"), ("stopping", "stopped"), ("running", "finished")})
MAX_PAGE = 200
_CAMPAIGN_ID = re.compile(r"cmp-[0-9A-HJKMNP-TV-Z]{26}")


class CampaignService(ABC):
    """Campaign storage behind the routes; the routes check who may call, the service the rest."""

    @abstractmethod
    async def create(
        self, definition: CampaignCreate, *, caller: str, idempotency_key: str | None
    ) -> Campaign:
        """A new draft campaign; the same key and body from the same caller return the first."""

    @abstractmethod
    async def get(self, campaign_id: str) -> Campaign: ...

    @abstractmethod
    async def list(
        self,
        *,
        teams: Collection[TeamId],
        state: CampaignState | None,
        cursor: str | None,
        limit: int,
    ) -> Page[CampaignSummary]:
        """Campaigns of `teams`, oldest first."""

    @abstractmethod
    async def update(self, campaign_id: str, update: CampaignUpdate, *, revision: int) -> Campaign:
        """Apply `update` if the campaign is still at `revision`."""

    @abstractmethod
    async def act(self, campaign_id: str, action: Action, *, revision: int | None) -> Campaign:
        """Move the campaign by a person's or client's action, such as start or stop."""

    @abstractmethod
    async def advance(self, campaign_id: str, state: CampaignState) -> Campaign:
        """Move the campaign as the platform does: after its baseline, its stop, or its end."""


class MemoryCampaignService(CampaignService):
    """Campaigns in a dict, for tests and for a single process."""

    def __init__(self, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.now = now
        self.campaigns: dict[CampaignId, Campaign] = {}
        self._idempotent: dict[tuple[str, str], tuple[str, CampaignId]] = {}

    async def create(
        self, definition: CampaignCreate, *, caller: str, idempotency_key: str | None
    ) -> Campaign:
        body = hashlib.sha256(definition.model_dump_json().encode()).hexdigest()
        if idempotency_key is not None:
            seen = self._idempotent.get((caller, idempotency_key))
            if seen is not None:
                if seen[0] != body:
                    raise IdempotencyConflict(
                        f"Idempotency-Key {idempotency_key!r} created another campaign"
                    )
                return self.campaigns[seen[1]]
        record = CampaignRecord(
            **dict(definition), id=new_campaign_id(), evaluator=EVALUATOR_VERSION
        )
        moment = self.now()
        campaign = Campaign(
            **dict(definition),
            id=record.id,
            state="draft",
            evaluator=record.evaluator,
            fingerprint=record.fingerprint(),
            revision=1,
            created_at=moment,
            updated_at=moment,
            started_at=None,
        )
        self.campaigns[campaign.id] = campaign
        if idempotency_key is not None:
            self._idempotent[(caller, idempotency_key)] = (body, campaign.id)
        return campaign

    async def get(self, campaign_id: str) -> Campaign:
        campaign = self.campaigns.get(CampaignId(campaign_id))
        if campaign is None:
            raise NotFound(f"no campaign {campaign_id}")
        return campaign

    async def list(
        self,
        *,
        teams: Collection[TeamId],
        state: CampaignState | None,
        cursor: str | None,
        limit: int,
    ) -> Page[CampaignSummary]:
        after = _decode_cursor(cursor) if cursor else ""
        chosen = [
            campaign
            for campaign_id, campaign in sorted(self.campaigns.items())
            if campaign_id > after
            and campaign.team in teams
            and (state is None or campaign.state == state)
        ]
        page, more = chosen[:limit], len(chosen) > limit
        return Page[CampaignSummary](
            items=[_summary(campaign) for campaign in page],
            next_cursor=_encode_cursor(page[-1].id) if more else None,
        )

    async def update(self, campaign_id: str, update: CampaignUpdate, *, revision: int) -> Campaign:
        current = await self.get(campaign_id)
        _check_revision(current, revision)
        changes = update.changes()
        try:
            definition = CampaignDefinition.model_validate(
                {**dict(_definition(current)), **changes}
            )
        except ValidationError as error:
            raise invalid(error) from None
        evaluator = EVALUATOR_VERSION if current.state == "draft" else current.evaluator
        try:
            record = revise_campaign(
                _record(current), current.state, **dict(definition), evaluator=evaluator
            )
        except CampaignFrozenError as error:
            raise CampaignFrozen(
                "once a campaign leaves draft, only name and budget may change",
                [
                    FieldError(field=field, message="frozen since the campaign started")
                    for field in error.fields
                ],
            ) from None
        except CampaignError as error:
            raise Invalid(str(error)) from None
        return self._store(
            current,
            **dict(definition),
            evaluator=record.evaluator,
            fingerprint=record.fingerprint(),
        )

    async def act(self, campaign_id: str, action: Action, *, revision: int | None) -> Campaign:
        current = await self.get(campaign_id)
        if revision is not None:
            _check_revision(current, revision)
        allowed, target = ACTIONS[action]
        if current.state not in allowed:
            raise InvalidTransition(
                f"can't {action} a campaign that is {current.state}; "
                f"{action} needs one that is {' or '.join(sorted(allowed))}"
            )
        started = self.now() if action == "start" else current.started_at
        return self._store(current, state=target, started_at=started)

    async def advance(self, campaign_id: str, state: CampaignState) -> Campaign:
        current = await self.get(campaign_id)
        if (current.state, state) not in ADVANCES:
            raise InvalidTransition(
                f"the platform doesn't move a campaign from {current.state} to {state}"
            )
        return self._store(current, state=state)

    def _store(self, current: Campaign, **changes: object) -> Campaign:
        stored = Campaign.model_validate(
            {**dict(current), **changes, "revision": current.revision + 1, "updated_at": self.now()}
        )
        self.campaigns[stored.id] = stored
        return stored


def _definition(campaign: Campaign) -> CampaignDefinition:
    fields = {name: getattr(campaign, name) for name in CampaignDefinition.model_fields}
    return CampaignDefinition.model_validate(fields)


def _record(campaign: Campaign) -> CampaignRecord:
    return CampaignRecord(
        **dict(_definition(campaign)), id=campaign.id, evaluator=campaign.evaluator
    )


def _summary(campaign: Campaign) -> CampaignSummary:
    return CampaignSummary(
        id=campaign.id,
        team=campaign.team,
        name=campaign.name,
        state=campaign.state,
        accelerator=campaign.hardware.accelerator,
        created_at=campaign.created_at,
        started_at=campaign.started_at,
    )


def _check_revision(campaign: Campaign, revision: int) -> None:
    if campaign.revision != revision:
        raise PreconditionFailed(
            f"the campaign is at revision {campaign.revision}, and the request read {revision}"
        )


def _encode_cursor(campaign_id: str) -> str:
    return base64.urlsafe_b64encode(campaign_id.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> str:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        decoded = base64.b64decode(padded, altchars=b"-_", validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        decoded = ""
    if not _CAMPAIGN_ID.fullmatch(decoded):
        raise Invalid(errors=[FieldError(field="cursor", message="not a cursor this API issued")])
    return decoded
