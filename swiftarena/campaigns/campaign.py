"""Campaign files, new campaign ids, and the rule that freezes a started campaign."""

import re
import secrets
import time
from pathlib import Path

from pydantic import ValidationError

from swiftarena.campaigns.records import Campaign, CampaignState
from swiftarena.errors import CampaignError, CampaignFrozenError
from swiftarena.records import CampaignId

# Lowercase, so a campaign id can name its S3 prefix, its ECR repository, and its researchers'
# service account alike: ECR and Kubernetes names are lowercase. Crockford decodes either case.
_CROCKFORD = "0123456789abcdefghjkmnpqrstvwxyz"
# A validator that spans fields names the field it faults at the start of its message.
_PREFIXED = re.compile(r"(?P<field>[A-Za-z_][\w.]*): (?P<message>.+)", re.DOTALL)


def new_campaign_id() -> CampaignId:
    """A fresh `cmp-<ulid>` id; ids sort by creation time to the millisecond."""
    value = (time.time_ns() // 1_000_000) << 80 | secrets.randbits(80)
    return CampaignId(
        "cmp-" + "".join(_CROCKFORD[(value >> 5 * i) & 31] for i in range(25, -1, -1))
    )


def load_campaign(path: str | Path) -> Campaign:
    """Parse a `campaign.yaml`, minting an id when it has none; needs the `harness` extra."""
    import yaml

    path = Path(path)
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise CampaignError(f"{path}: not valid YAML: {error}") from error
    if not isinstance(document, dict):
        raise CampaignError(f"{path}: expected a mapping of campaign fields")
    try:
        return Campaign.model_validate({"id": new_campaign_id(), **document})
    except ValidationError as error:
        raise CampaignError(f"{path}: {describe(error)}") from error


def revise_campaign(campaign: Campaign, state: CampaignState, **changes: object) -> Campaign:
    """The campaign with `changes`; after draft, only name, budget, and runtime may change."""
    try:
        revised = Campaign.model_validate({**dict(campaign), **changes})
    except ValidationError as error:
        raise CampaignError(f"{campaign.id}: {describe(error)}") from error
    if revised.id != campaign.id:
        raise CampaignError(f"{campaign.id}: id: a campaign keeps its id")
    if state != "draft":
        before, after = campaign.identity(), revised.identity()
        frozen = [field for field in after if after[field] != before[field]]
        if frozen:
            raise CampaignFrozenError(
                f"{campaign.id}: {', '.join(frozen)}: frozen since the campaign started; "
                "create a new campaign to change it",
                frozen,
            )
    return revised


def describe(error: ValidationError) -> str:
    """Every problem in `error`, each led by the dotted path of its field."""
    problems = []
    for item in error.errors():
        location = [str(part) for part in item["loc"]]
        message = item["msg"].removeprefix("Value error, ")
        prefixed = _PREFIXED.fullmatch(message)
        if prefixed:
            location.append(prefixed["field"])
            message = prefixed["message"]
        where = ".".join(location)
        problems.append(f"{where}: {message}" if where else message)
    return "; ".join(problems)
