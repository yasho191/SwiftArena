from pathlib import Path
from typing import Any

import yaml

CAMPAIGN_FILE = Path(__file__).parents[1] / "harness" / "fixtures" / "campaign.yaml"


def definition() -> dict[str, Any]:
    """The body of a valid create: the worked example's campaign.yaml."""
    loaded: dict[str, Any] = yaml.safe_load(CAMPAIGN_FILE.read_text(encoding="utf-8"))
    return loaded
