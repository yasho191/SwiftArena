import asyncio
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest

from swiftannotate.backends import Provider
from swiftannotate.serving import BenchError, ModelEntry, bench, key_headers
from swiftannotate.serving.bench import CONCURRENCY, OUTPUT_TOKENS, REQUESTS

LOCAL = Provider("scripted", "http://127.0.0.1:8000/v1", "SCRIPTED_API_KEY", "json_schema")
KEYLESS = Provider("local", "http://127.0.0.1:11434/v1", None, "json_schema")
TINY = ModelEntry(name="tiny", model="tiny:1b", engine="ollama", context=2048, tokenizer="org/tiny")
REPO = ModelEntry(name="repo", model="org/repo", engine="vllm", gpu="L4", context=2048)
RECORDED = Path(__file__).parent / "fixtures" / "guidellm_report.json"

FAKE_GUIDELLM = """
import json, os, shutil, subprocess, sys, time

arguments = sys.argv[1:]
with open(arguments[arguments.index("--scenario") + 1]) as file:
    scenario = file.read()
with open(os.environ["FAKE_GUIDELLM_LOG"], "a") as log:
    key = os.environ.get("GUIDELLM__SPEC__BACKEND__API_KEY")
    log.write(json.dumps({"arguments": arguments, "scenario": scenario, "key": key}) + "\\n")
if os.environ.get("FAKE_GUIDELLM_FAILS"):
    sys.exit("RuntimeError: guidellm failed on purpose")
if "FAKE_GUIDELLM_WORKER" in os.environ:
    worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open(os.environ["FAKE_GUIDELLM_WORKER"], "w") as file:
        file.write(str(worker.pid))
    time.sleep(60)
shutil.copy(os.environ["FAKE_GUIDELLM_REPORT"], json.loads(scenario)["spec"]["outputs"][0]["path"])
"""

GuidellmCalls = Callable[[], list[dict[str, Any]]]


@pytest.fixture
def guidellm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GuidellmCalls:
    """A fake `guidellm` module that records each run and writes the recorded report."""
    package = tmp_path / "fake" / "guidellm"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "__main__.py").write_text(FAKE_GUIDELLM)
    log = tmp_path / "guidellm.jsonl"
    monkeypatch.setenv("PYTHONPATH", str(package.parent))
    monkeypatch.setenv("FAKE_GUIDELLM_LOG", str(log))
    monkeypatch.setenv("FAKE_GUIDELLM_REPORT", str(RECORDED))

    def calls() -> list[dict[str, Any]]:
        return [json.loads(line) for line in log.read_text().splitlines()]

    return calls


async def test_bench_reports_what_guidellm_measured(guidellm: GuidellmCalls) -> None:
    result = await bench(KEYLESS, TINY)

    # The recorded run served 8 requests of 128 tokens, 1024 tokens in 2.96 s.
    assert result.requests == REQUESTS
    assert result.output_tokens_per_s == pytest.approx(346.04, abs=0.01)
    assert (result.ttft_ms, result.itl_ms) == pytest.approx((66.13, 11.06), abs=0.01)


async def test_the_key_reaches_guidellm_in_its_environment_and_nowhere_else(
    guidellm: GuidellmCalls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCRIPTED_API_KEY", "scripted-secret")

    await bench(LOCAL, TINY)

    (call,) = guidellm()
    assert call["key"] == "scripted-secret"
    assert "scripted-secret" not in json.dumps(call["arguments"]) + call["scenario"]


async def test_a_keyless_provider_gives_guidellm_no_key(guidellm: GuidellmCalls) -> None:
    await bench(KEYLESS, TINY)

    assert guidellm()[0]["key"] is None


@pytest.mark.parametrize(("model", "tokenizer"), [(TINY, "org/tiny"), (REPO, "org/repo")])
async def test_guidellm_runs_the_fixed_workload_on_the_entry(
    guidellm: GuidellmCalls, model: ModelEntry, tokenizer: str
) -> None:
    await bench(KEYLESS, model)

    spec = json.loads(guidellm()[0]["scenario"])["spec"]
    assert (spec["backend"]["target"], spec["backend"]["model"]) == (KEYLESS.base_url, model.model)
    assert spec["tokenizer"]["model"] == tokenizer
    assert spec["profile"] == {"kind": "concurrent", "streams": CONCURRENCY}
    assert {"kind": "max_requests", "count": REQUESTS} in spec["constraints"]
    assert spec["data"][0]["output_tokens"] == OUTPUT_TOKENS


async def test_a_failed_guidellm_run_is_a_bench_error_with_its_last_line(
    guidellm: GuidellmCalls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_GUIDELLM_FAILS", "1")

    with pytest.raises(BenchError, match="failed on purpose"):
        await bench(KEYLESS, TINY)


async def test_a_run_with_failed_requests_is_a_bench_error(
    guidellm: GuidellmCalls, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = json.loads(RECORDED.read_text())
    totals = report["benchmarks"][0]["metrics"]["request_totals"]
    totals.update(successful=6, errored=2)
    path = tmp_path / "errored.json"
    path.write_text(json.dumps(report))
    monkeypatch.setenv("FAKE_GUIDELLM_REPORT", str(path))

    with pytest.raises(BenchError, match="6 of 8"):
        await bench(KEYLESS, TINY)


async def test_a_cancelled_bench_stops_guidellm_and_its_workers(
    guidellm: GuidellmCalls, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = tmp_path / "worker.pid"
    monkeypatch.setenv("FAKE_GUIDELLM_WORKER", str(worker))
    running = asyncio.create_task(bench(KEYLESS, TINY))
    while not worker.exists() or not worker.read_text():
        await asyncio.sleep(0.05)

    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(running, timeout=10)

    deadline = time.monotonic() + 5
    while _alive(int(worker.read_text())):
        assert time.monotonic() < deadline, "the worker outlived the cancelled bench"
        await asyncio.sleep(0.05)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_keyless_provider_sends_no_key_header() -> None:
    assert key_headers(KEYLESS) == {}


def test_a_provider_whose_key_variable_is_unset_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SCRIPTED_API_KEY", raising=False)

    with pytest.raises(ValueError):
        key_headers(LOCAL)


KEYED_MOCK_SERVER = """
import os, sys

from sanic import response

from guidellm.mock_server import MockServer
from guidellm.schemas.mock_server import MockServerConfig

config = MockServerConfig(
    port=int(sys.argv[1]), model="mock", ttft_ms=50, itl_ms=10, output_tokens=128
)
server = MockServer(config)


@server.app.middleware("request")
async def require_key(request):
    if request.headers.get("authorization") != "Bearer " + os.environ["MOCK_API_KEY"]:
        return response.json({"error": "Unauthorized"}, status=401)


server.run(access_log=False)
"""
MOCK = ModelEntry(
    name="mock",
    model="mock",
    engine="vllm",
    gpu="L4",
    context=4096,
    tokenizer="Qwen/Qwen2.5-0.5B-Instruct",
)


@pytest.fixture
def keyed_mock(monkeypatch: pytest.MonkeyPatch) -> Iterator[Provider]:
    """GuideLLM's mock server on loopback, refusing any request without `MOCK_API_KEY`."""
    monkeypatch.setenv("MOCK_API_KEY", "mock-secret")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-c", KEYED_MOCK_SERVER, str(port)])
    provider = Provider("mock", f"http://127.0.0.1:{port}/v1", "MOCK_API_KEY", "json_schema")
    try:
        deadline = time.monotonic() + 60
        while not _answers(f"{provider.base_url}/models"):
            assert time.monotonic() < deadline, "the mock server did not start"
            time.sleep(0.5)
        yield provider
    finally:
        server.terminate()
        server.wait()


def _answers(url: str) -> bool:
    try:
        return httpx2.get(url).status_code == 401
    except httpx2.TransportError:
        return False


@pytest.mark.live
async def test_a_live_bench_measures_the_rate_the_keyed_server_serves(
    keyed_mock: Provider,
) -> None:
    result = await bench(keyed_mock, MOCK)

    # Each request takes at least 50 ms + 127 * 10 ms, so 4 streams serve at most this rate.
    ceiling = CONCURRENCY * OUTPUT_TOKENS / (0.050 + 127 * 0.010)
    assert result.requests == REQUESTS
    assert ceiling / 2 < result.output_tokens_per_s <= ceiling * 1.05


@pytest.mark.live
async def test_a_live_bench_with_the_wrong_key_is_a_bench_error(
    keyed_mock: Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MOCK_API_KEY", "wrong-secret")

    with pytest.raises(BenchError):
        await bench(keyed_mock, MOCK)
