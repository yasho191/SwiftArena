import pytest
from records import CAMPAIGN_FILE

from swiftarena.campaigns import Campaign, load_campaign


@pytest.fixture
def campaign() -> Campaign:
    return load_campaign(CAMPAIGN_FILE)
