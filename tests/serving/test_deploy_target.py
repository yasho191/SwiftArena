import asyncio
import logging
from collections.abc import Mapping

import httpx2
import pytest

from swiftarena.backends.litellm import CompletionFn
from swiftarena.serving import (
    BenchError,
    BenchResult,
    DeployError,
    Endpoint,
    GateError,
    ModelEntry,
)
from swiftarena.testing.contracts import DeployTargetContract
from swiftarena.testing.contracts.target import MakeTarget
from swiftarena.testing.serving import ScriptedBench, ScriptedEngine, ScriptedTarget

TINY = ModelEntry(name="tiny", model="tiny:1b", engine="ollama", context=2048, tokenizer="org/tiny")


@pytest.fixture(autouse=True)
def engine_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCRIPTED_API_KEY", "scripted-secret")


class TestScriptedTarget(DeployTargetContract):
    @pytest.fixture
    def target(self) -> ScriptedTarget:
        return ScriptedTarget()

    @pytest.fixture
    def connector(self, target: ScriptedTarget) -> MakeTarget:
        return lambda: target

    @pytest.fixture
    def model(self) -> ModelEntry:
        return TINY

    @pytest.fixture
    def acompletion(self, target: ScriptedTarget) -> CompletionFn | None:
        return target.acompletion


async def test_a_deploy_returns_the_endpoint_that_passed_the_gates() -> None:
    target = ScriptedTarget()

    endpoint = await target.deploy(TINY)

    assert endpoint == Endpoint("openai/tiny:1b", "http://127.0.0.1:8000/v1", "SCRIPTED_API_KEY")
    assert target.engine.served == {"tiny:1b"}


async def test_an_endpoint_that_answers_without_a_key_fails_and_is_torn_down() -> None:
    target = ScriptedTarget(checks_key=False)

    with pytest.raises(GateError) as raised:
        await target.deploy(TINY)

    assert raised.value.gate == "anonymous"
    assert target.engine.served == set()


async def test_an_endpoint_that_guards_only_the_model_list_fails_the_anonymous_gate() -> None:
    target = ScriptedTarget()
    open_chat = ScriptedEngine(checks_key=False)
    open_chat.served = target.engine.served

    async def answer(request: httpx2.Request) -> httpx2.Response:
        engine = open_chat if request.url.path.endswith("/chat/completions") else target.engine
        return await engine.answer(request)

    target.http_client = httpx2.AsyncClient(transport=httpx2.MockTransport(answer))

    with pytest.raises(GateError) as raised:
        await target.deploy(TINY)

    assert raised.value.gate == "anonymous"
    assert target.engine.served == set()


@pytest.mark.parametrize(
    ("host", "passes"),
    [
        ("127.0.0.1", True),
        ("127.8.9.10", True),
        ("[::1]", True),
        ("localhost", False),
        ("0.0.0.0", False),
        ("10.0.0.5", False),
        ("models.example", False),
    ],
)
async def test_an_endpoint_without_key_auth_passes_only_on_a_loopback_address(
    host: str, passes: bool
) -> None:
    target = ScriptedTarget(api_key_env=None, base_url=f"http://{host}:11434/v1")

    if passes:
        await target.deploy(TINY)
    else:
        with pytest.raises(GateError) as raised:
            await target.deploy(TINY)
        assert raised.value.gate == "anonymous"

    assert target.engine.served == ({"tiny:1b"} if passes else set())


@pytest.mark.parametrize(
    "target",
    [ScriptedTarget(reply="the answer is 4"), ScriptedTarget(output_tokens=0)],
    ids=["unparseable-reply", "no-usage"],
)
async def test_an_endpoint_that_breaks_structured_output_fails_the_contract_gate(
    target: ScriptedTarget,
) -> None:
    with pytest.raises(GateError) as raised:
        await target.deploy(TINY)

    assert raised.value.gate == "contract"
    assert target.engine.served == set()


@pytest.mark.parametrize(("baseline", "passes"), [(100.0, True), (125.0, True), (126.0, False)])
async def test_the_bench_gate_fails_below_80_percent_of_the_baseline(
    baseline: float, passes: bool
) -> None:
    target = ScriptedTarget(tokens_per_s=100.0)
    model = TINY.model_copy(update={"baseline_tokens_per_s": baseline})

    if passes:
        await target.deploy(model)
    else:
        with pytest.raises(GateError) as raised:
            await target.deploy(model)
        assert raised.value.gate == "bench"

    assert target.engine.served == ({"tiny:1b"} if passes else set())


async def test_the_bench_gate_measures_the_endpoint_the_deploy_returns() -> None:
    target = ScriptedTarget()

    endpoint = await target.deploy(TINY)

    assert isinstance(target.bench, ScriptedBench)
    assert target.bench.measured == [(endpoint, TINY)]


async def test_a_failed_bench_fails_the_bench_gate_and_is_torn_down() -> None:
    target = ScriptedTarget()

    async def fails(endpoint: Endpoint, model: ModelEntry) -> BenchResult:
        raise BenchError("guidellm exited 1")

    target.bench = fails

    with pytest.raises(GateError) as raised:
        await target.deploy(TINY)

    assert raised.value.gate == "bench"
    assert target.engine.served == set()


async def test_a_model_without_a_baseline_passes_and_logs_the_rate_to_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    target = ScriptedTarget(tokens_per_s=42.5)

    with caplog.at_level(logging.WARNING, logger="swiftarena"):
        await target.deploy(TINY)

    assert target.engine.served == {"tiny:1b"}
    assert "record baseline_tokens_per_s: 42.5" in caplog.text


class ServesNothing(ScriptedTarget):
    async def _apply(self, model: ModelEntry, files: Mapping[str, str]) -> None:
        pass


async def test_an_endpoint_that_never_lists_the_model_fails_after_the_ready_timeout() -> None:
    with pytest.raises(DeployError) as raised:
        await ServesNothing(ready_timeout=0.05).deploy(TINY)

    assert type(raised.value) is DeployError


class StaleKey(ScriptedTarget):
    async def _endpoint(self, model: ModelEntry) -> Endpoint:
        return Endpoint(f"openai/{model.model}", self.base_url, "STALE_API_KEY")


async def test_an_endpoint_that_refuses_the_key_fails_without_waiting_and_is_torn_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("STALE_API_KEY", "stale")
    target = StaleKey(ready_timeout=3600)

    with pytest.raises(DeployError) as raised:
        await asyncio.wait_for(target.deploy(TINY), timeout=5)

    assert type(raised.value) is DeployError
    assert target.engine.served == set()


class FailsHalfway(ScriptedTarget):
    async def _apply(self, model: ModelEntry, files: Mapping[str, str]) -> None:
        await super()._apply(model, files)
        raise DeployError("apply failed after starting the engine")


async def test_a_failed_apply_is_torn_down() -> None:
    target = FailsHalfway()

    with pytest.raises(DeployError):
        await target.deploy(TINY)

    assert target.engine.served == set()


async def test_a_cancelled_deploy_is_torn_down() -> None:
    target = ScriptedTarget(latency=30)
    deploying = asyncio.create_task(target.deploy(TINY))
    await asyncio.sleep(0.05)

    deploying.cancel()
    with pytest.raises(asyncio.CancelledError):
        await deploying

    assert target.engine.served == set()


def test_the_spec_names_the_key_variable_and_never_holds_the_key() -> None:
    spec = ScriptedTarget().spec()

    assert spec.params["api_key_env"] == "SCRIPTED_API_KEY"
    assert "scripted-secret" not in spec.model_dump_json()


async def test_an_unset_key_variable_fails_the_deploy_and_is_torn_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SCRIPTED_API_KEY")
    target = ScriptedTarget()

    with pytest.raises(DeployError, match="SCRIPTED_API_KEY") as raised:
        await target.deploy(TINY)

    assert type(raised.value) is DeployError
    assert target.engine.served == set()
