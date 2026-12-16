import os
from collections.abc import Callable

import pytest

from swiftarena.backends.litellm import CompletionFn, LiteLLMBackend
from swiftarena.components import build
from swiftarena.connectors import RetryPolicy
from swiftarena.errors import BackendError
from swiftarena.serving.base import PROBE, DeployTarget, Endpoint, ModelEntry, ProbeReply

MakeTarget = Callable[[], DeployTarget]


async def probe(endpoint: Endpoint, acompletion: CompletionFn | None) -> ProbeReply:
    """One keyed structured call to `endpoint`, the way a labeler makes it."""
    backend = LiteLLMBackend(
        endpoint.model,
        api_base=endpoint.api_base,
        api_key_env=endpoint.api_key_env,
        retry=RetryPolicy(max_attempts=1),
        acompletion=acompletion,
    )
    return (await backend.complete(PROBE, ProbeReply)).value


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
    def acompletion(self) -> CompletionFn | None:
        """How the suite calls an endpoint, LiteLLM by default; a target in memory overrides it."""
        return None

    async def test_a_deploy_serves_until_another_handle_tears_it_down(
        self, connector: MakeTarget, model: ModelEntry, acompletion: CompletionFn | None
    ) -> None:
        endpoint = await connector().deploy(model)
        try:
            served = await probe(endpoint, acompletion)
            rendered = "".join(connector().render(model).values())
        finally:
            await connector().teardown(model)

        assert isinstance(served, ProbeReply)
        if endpoint.api_key_env is not None:
            assert os.environ[endpoint.api_key_env] not in rendered
        with pytest.raises(BackendError):
            await probe(endpoint, acompletion)

    async def test_deploying_twice_converges_on_one_endpoint(
        self, connector: MakeTarget, model: ModelEntry, acompletion: CompletionFn | None
    ) -> None:
        target = connector()
        first = await target.deploy(model)
        try:
            second = await target.deploy(model)
        finally:
            await target.teardown(model)

        assert second == first
        with pytest.raises(BackendError):
            await probe(first, acompletion)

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
