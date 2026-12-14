import os
from collections.abc import AsyncIterator, Callable

import httpx2
import pytest

from swiftannotate.backends.openai import OpenAIBackend
from swiftannotate.backends.providers import Provider
from swiftannotate.components import build
from swiftannotate.connectors import RetryPolicy
from swiftannotate.errors import BackendError
from swiftannotate.serving.base import DeployTarget, ModelEntry
from swiftannotate.types import Message, Score

MakeTarget = Callable[[], DeployTarget]

QUESTION = [Message.user("From 0 to 1, how well does 'Paris' answer 'Capital of France?'")]


async def score(provider: Provider, model: ModelEntry, http_client: httpx2.AsyncClient) -> Score:
    """One keyed structured call to `provider`, the way a labeler makes it."""
    backend = OpenAIBackend(
        model.model, provider=provider, http_client=http_client, retry=RetryPolicy(max_attempts=1)
    )
    return (await backend.complete(QUESTION, Score)).value


class DeployTargetContract:
    """Behavior every `DeployTarget` keeps; subclass it and override `connector` and `model`."""

    @pytest.fixture
    def connector(self) -> MakeTarget:
        """A function that returns a handle, new or not, onto the place the target deploys to."""
        raise NotImplementedError("override `connector` in the integration's test class")

    @pytest.fixture
    def model(self) -> ModelEntry:
        """A model the target serves well enough to pass every gate."""
        raise NotImplementedError("override `model` in the integration's test class")

    @pytest.fixture
    async def http_client(self) -> AsyncIterator[httpx2.AsyncClient]:
        """How the suite reaches an endpoint; a target that serves in memory overrides it."""
        async with httpx2.AsyncClient() as client:
            yield client

    async def test_a_deploy_serves_until_another_handle_tears_it_down(
        self, connector: MakeTarget, model: ModelEntry, http_client: httpx2.AsyncClient
    ) -> None:
        provider = await connector().deploy(model)
        try:
            served = await score(provider, model, http_client)
            rendered = "".join(connector().render(model).values())
        finally:
            await connector().teardown(model)

        assert isinstance(served, Score)
        if provider.api_key_env is not None:
            assert os.environ[provider.api_key_env] not in rendered
        with pytest.raises(BackendError):
            await score(provider, model, http_client)

    async def test_deploying_twice_converges_on_one_endpoint(
        self, connector: MakeTarget, model: ModelEntry, http_client: httpx2.AsyncClient
    ) -> None:
        target = connector()
        first = await target.deploy(model)
        try:
            second = await target.deploy(model)
        finally:
            await target.teardown(model)

        assert second == first
        with pytest.raises(BackendError):
            await score(first, model, http_client)

    async def test_tearing_down_what_was_never_deployed_does_nothing(
        self, connector: MakeTarget, model: ModelEntry
    ) -> None:
        await connector().teardown(model)
        await connector().teardown(model)

    def test_render_is_repeatable(self, connector: MakeTarget, model: ModelEntry) -> None:
        assert connector().render(model) == connector().render(model)

    def test_spec_rebuilds_a_target_of_the_same_kind(self, connector: MakeTarget) -> None:
        target = connector()

        rebuilt = build(target.spec())

        assert type(rebuilt) is type(target)
        assert rebuilt.spec() == target.spec()
