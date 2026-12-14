import httpx2
import pytest

from swiftannotate.backends import Provider
from swiftannotate.serving import bench, key_headers
from swiftannotate.serving.bench import CONCURRENCY, REQUESTS
from swiftannotate.testing.serving import ScriptedEngine

LATENCY = 0.05
LOCAL = Provider("scripted", "http://127.0.0.1:8000/v1", "SCRIPTED_API_KEY", "json_schema")


async def test_bench_sends_the_keyed_workload_concurrency_at_a_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SCRIPTED_API_KEY", "scripted-secret")
    engine = ScriptedEngine(output_tokens=10, latency=LATENCY)
    engine.served.add("m")

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(engine.answer)) as client:
        result = await bench(LOCAL, "m", http_client=client)

    assert (result.requests, result.output_tokens) == (REQUESTS, REQUESTS * 10)
    assert REQUESTS / CONCURRENCY * LATENCY <= result.seconds < REQUESTS * LATENCY
    assert result.output_tokens_per_s == result.output_tokens / result.seconds


def test_a_keyless_provider_sends_no_key_header() -> None:
    assert key_headers(Provider("local", "http://127.0.0.1:1/v1", None, "json_schema")) == {}


def test_a_provider_whose_key_variable_is_unset_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SCRIPTED_API_KEY", raising=False)

    with pytest.raises(ValueError):
        key_headers(LOCAL)
