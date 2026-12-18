import os
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack

import httpx2
import pytest

from swiftarena.components import build
from swiftarena.serving.base import DeployTarget, GateError, probe
from swiftarena.serving.records import ModelEntry, ProbeReply

MakeTarget = Callable[[], DeployTarget]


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
    async def http(self, connector: MakeTarget) -> AsyncIterator[httpx2.AsyncClient]:
        """The client the suite calls endpoints with: the target's own, else a new one."""
        async with AsyncExitStack() as stack:
            client = connector().http_client
            if client is None:
                client = await stack.enter_async_context(httpx2.AsyncClient())
            yield client

    async def test_a_deploy_serves_until_another_handle_tears_it_down(
        self, connector: MakeTarget, model: ModelEntry, http: httpx2.AsyncClient
    ) -> None:
        endpoint = await connector().deploy(model)
        try:
            served = await probe(http, endpoint)
            rendered = "".join(connector().render(model).values())
        finally:
            await connector().teardown(model)

        assert isinstance(served, ProbeReply)
        if endpoint.api_key_env is not None:
            assert os.environ[endpoint.api_key_env] not in rendered
        with pytest.raises(GateError):
            await probe(http, endpoint)

    async def test_deploying_twice_converges_on_one_endpoint(
        self, connector: MakeTarget, model: ModelEntry, http: httpx2.AsyncClient
    ) -> None:
        target = connector()
        first = await target.deploy(model)
        try:
            second = await target.deploy(model)
        finally:
            await target.teardown(model)

        assert second == first
        with pytest.raises(GateError):
            await probe(http, first)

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
