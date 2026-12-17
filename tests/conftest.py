from types import MappingProxyType

import pytest
from records import CAMPAIGN_FILE

from swiftarena.campaigns import Campaign, load_campaign
from swiftarena.evaluators import EVALUATOR_VERSION, rules


@pytest.fixture
def campaign() -> Campaign:
    return load_campaign(CAMPAIGN_FILE)


@pytest.fixture
def retired_evaluator(monkeypatch: pytest.MonkeyPatch) -> str:
    """A second rulebook version, "0", known beside the current one but no longer current."""
    current = rules.RULES[EVALUATOR_VERSION]
    retired = current.model_copy(update={"version": "0"})
    monkeypatch.setattr(rules, "RULES", MappingProxyType({**rules.RULES, "0": retired}))
    return "0"
