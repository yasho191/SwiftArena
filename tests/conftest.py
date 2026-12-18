from collections.abc import AsyncIterator

import httpx2
import pytest
from api_samples import Clock, authenticate
from emulator import aws, emulator
from records import CAMPAIGN_FILE

from swiftarena.api import MemoryCampaignService, MemoryEvaluatorService, create_app
from swiftarena.campaigns import Campaign, load_campaign

# The contract suites and fakes are helper modules, not test modules, so pytest rewrites their
# asserts only when they are named before a test module imports them.
pytest.register_assert_rewrite("contracts", "fakes")


@pytest.fixture
def campaign() -> Campaign:
    return load_campaign(CAMPAIGN_FILE)


@pytest.fixture
def service() -> MemoryCampaignService:
    return MemoryCampaignService(now=Clock())


@pytest.fixture
def evaluators() -> MemoryEvaluatorService:
    return MemoryEvaluatorService(now=Clock())


@pytest.fixture
async def api(
    service: MemoryCampaignService, evaluators: MemoryEvaluatorService
) -> AsyncIterator[httpx2.AsyncClient]:
    app = create_app(service, evaluators, authenticate=authenticate)
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://api") as client:
        client.headers["X-Test-Principal"] = "member"
        yield client


__all__ = ["aws", "emulator"]
