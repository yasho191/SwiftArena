import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from swiftarena.serving import BenchError, Endpoint, ModelEntry, bench, key_headers
from swiftarena.serving.bench import (
    CONCURRENCY,
    MAX_SECONDS,
    OUTPUT_TOKENS,
    PROMPT_TOKENS,
    REQUESTS,
)

LOCAL = Endpoint("tiny:1b", "http://127.0.0.1:8000/v1", "SCRIPTED_API_KEY")
KEYLESS = Endpoint("tiny:1b", "http://127.0.0.1:11434/v1", None)
TINY = ModelEntry(name="tiny", model="tiny:1b", engine="ollama", context=2048, tokenizer="org/tiny")
REPO = ModelEntry(name="repo", model="org/repo", engine="vllm", gpu="L4", context=2048)
RECORDED = Path(__file__).parent / "fixtures" / "profile_export_aiperf.json"

FAKE_AIPERF = """
import json, os, shutil, subprocess, sys, time
from pathlib import Path

import yaml

arguments = sys.argv[1:]
with open(arguments[arguments.index("--config") + 1]) as file:
    config = file.read()
benchmark = yaml.safe_load(config)["benchmark"]
reference = benchmark["endpoint"].get("apiKey")
key = os.environ.get(reference.removeprefix("${").removesuffix("}")) if reference else None
with open(os.environ["FAKE_AIPERF_LOG"], "a") as log:
    log.write(json.dumps({"arguments": arguments, "config": config, "key": key}) + "\\n")
artifacts = Path(benchmark["artifacts"]["dir"])
if os.environ.get("FAKE_AIPERF_EXITS_EARLY"):
    sys.exit("aiperf: error: failed on purpose before logging")
if os.environ.get("FAKE_AIPERF_FAILS"):
    (artifacts / "logs").mkdir(parents=True)
    (artifacts / "logs" / "aiperf.log").write_text(
        "2026-12-15 23:17:15.034 - system_controller - INFO - System state: stopping\\n"
        "2026-12-15 23:17:15.640 - dataset_manager - ERROR - failed on purpose\\n"
        "2026-12-15 23:17:15.641 - system_controller - ERROR - Failed for SystemController\\n"
    )
    sys.exit(1)
if "FAKE_AIPERF_WORKER" in os.environ:
    # Like AIPerf's services, the worker ignores SIGTERM, and writes its pid once it does.
    worker = '''
import os, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
with open(sys.argv[1], "w") as file:
    file.write(str(os.getpid()))
time.sleep(60)
'''
    subprocess.Popen([sys.executable, "-c", worker, os.environ["FAKE_AIPERF_WORKER"]])
    time.sleep(60)
artifacts.mkdir(parents=True)
shutil.copy(os.environ["FAKE_AIPERF_EXPORT"], artifacts / "profile_export_aiperf.json")
"""

AiperfCalls = Callable[[], list[dict[str, Any]]]


@pytest.fixture
def aiperf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AiperfCalls:
    """A fake `aiperf` module that records each run and writes the recorded export."""
    package = tmp_path / "fake" / "aiperf"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "__main__.py").write_text(FAKE_AIPERF)
    log = tmp_path / "aiperf.jsonl"
    monkeypatch.setenv("PYTHONPATH", str(package.parent))
    monkeypatch.setenv("FAKE_AIPERF_LOG", str(log))
    monkeypatch.setenv("FAKE_AIPERF_EXPORT", str(RECORDED))

    def calls() -> list[dict[str, Any]]:
        return [json.loads(line) for line in log.read_text().splitlines()]

    return calls


def benchmark_of(call: dict[str, Any]) -> dict[str, Any]:
    benchmark: dict[str, Any] = yaml.safe_load(call["config"])["benchmark"]
    return benchmark


async def test_bench_reports_what_aiperf_measured(aiperf: AiperfCalls) -> None:
    result = await bench(KEYLESS, TINY)

    # The recorded run served 8 requests of 128 tokens, 1024 tokens in 3.48 s.
    assert result.requests == REQUESTS
    assert result.output_tokens_per_s == pytest.approx(294.29, abs=0.01)
    assert (result.ttft_ms, result.itl_ms) == pytest.approx((55.89, 13.16), abs=0.01)


async def test_the_key_reaches_aiperf_in_its_environment_and_nowhere_else(
    aiperf: AiperfCalls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCRIPTED_API_KEY", "scripted-secret")

    await bench(LOCAL, TINY)

    (call,) = aiperf()
    assert call["key"] == "scripted-secret"
    assert "scripted-secret" not in json.dumps(call["arguments"]) + call["config"]


async def test_a_keyless_endpoint_gives_aiperf_no_key(aiperf: AiperfCalls) -> None:
    await bench(KEYLESS, TINY)

    assert "apiKey" not in benchmark_of(aiperf()[0])["endpoint"]


@pytest.mark.parametrize(("model", "tokenizer"), [(TINY, "org/tiny"), (REPO, "org/repo")])
async def test_aiperf_runs_the_fixed_workload_on_the_entry(
    aiperf: AiperfCalls, model: ModelEntry, tokenizer: str
) -> None:
    await bench(KEYLESS, model)

    (call,) = aiperf()
    benchmark = benchmark_of(call)
    endpoint = benchmark["endpoint"]
    assert call["arguments"][0] == "profile"
    assert (benchmark["model"], endpoint["url"]) == (KEYLESS.model, KEYLESS.api_base)
    assert (endpoint["path"], endpoint["streaming"]) == ("/chat/completions", True)
    assert endpoint["useLegacyMaxTokens"] is True
    assert benchmark["tokenizer"]["name"] == tokenizer
    assert benchmark["dataset"]["prompts"] == {"isl": PROMPT_TOKENS, "osl": OUTPUT_TOKENS}
    assert benchmark["profiling"] == {
        "type": "concurrency",
        "concurrency": CONCURRENCY,
        "requests": REQUESTS,
        "duration": MAX_SECONDS,
    }
    assert benchmark["runtime"]["ui"] == "none"


async def test_a_failed_aiperf_run_is_a_bench_error_with_the_first_error_it_logged(
    aiperf: AiperfCalls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AIPERF_FAILS", "1")

    with pytest.raises(BenchError, match=r"exited 1 .*: failed on purpose$"):
        await bench(KEYLESS, TINY)


async def test_aiperf_that_stops_before_it_logs_is_a_bench_error_with_its_last_line(
    aiperf: AiperfCalls, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AIPERF_EXITS_EARLY", "1")

    with pytest.raises(BenchError, match="failed on purpose before logging"):
        await bench(KEYLESS, TINY)


def recorded_with(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **fields: Any) -> None:
    """Have the fake write the recorded export with `fields` replaced, or removed when None."""
    export = json.loads(RECORDED.read_text())
    export.update(fields)
    path = tmp_path / "export.json"
    path.write_text(json.dumps({key: value for key, value in export.items() if value is not None}))
    monkeypatch.setenv("FAKE_AIPERF_EXPORT", str(path))


async def test_a_run_with_failed_requests_is_a_bench_error(
    aiperf: AiperfCalls, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded_with(
        tmp_path,
        monkeypatch,
        request_count={"unit": "requests", "avg": 6.0},
        error_request_count={"unit": "requests", "avg": 2.0},
    )

    with pytest.raises(BenchError, match="6 of 8 requests succeeded, 2 failed"):
        await bench(KEYLESS, TINY)


async def test_an_export_without_streamed_latencies_is_a_bench_error(
    aiperf: AiperfCalls, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded_with(tmp_path, monkeypatch, time_to_first_token=None, inter_token_latency=None)

    with pytest.raises(BenchError, match="time_to_first_token"):
        await bench(KEYLESS, TINY)


async def test_a_cancelled_bench_stops_aiperf_and_its_workers(
    aiperf: AiperfCalls, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = tmp_path / "worker.pid"
    monkeypatch.setenv("FAKE_AIPERF_WORKER", str(worker))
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


def test_a_keyless_endpoint_sends_no_key_header() -> None:
    assert key_headers(KEYLESS) == {}


def test_an_endpoint_whose_key_variable_is_unset_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SCRIPTED_API_KEY", raising=False)

    with pytest.raises(ValueError):
        key_headers(LOCAL)


TTFT_S = 0.050
ITL_S = 0.010
MOCK_KEY = "mock-secret"
MOCK = ModelEntry(
    name="mock", model="mock", engine="vllm", gpu="L4", context=4096, tokenizer="builtin"
)


class KeyedEngine(BaseHTTPRequestHandler):
    """Streams `max_tokens` chunks, TTFT_S then ITL_S apart, to requests that send `MOCK_KEY`."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        if self.headers.get("authorization") != f"Bearer {MOCK_KEY}":
            refused = b'{"error": "Unauthorized"}'
            self.send_response(401)
            self.send_header("content-length", str(len(refused)))
            self.end_headers()
            self.wfile.write(refused)
            return
        assert isinstance(self.server, KeyedServer)
        self.server.streaming.set()
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.send_header("transfer-encoding", "chunked")
        self.end_headers()
        time.sleep(TTFT_S)
        for index in range(body["max_tokens"]):
            if index:
                time.sleep(ITL_S)
            chunk = {"object": "chat.completion.chunk", "choices": [{"delta": {"content": " hi"}}]}
            self._send_chunk(f"data: {json.dumps(chunk)}\n\n".encode())
        self._send_chunk(b"data: [DONE]\n\n")
        self._send_chunk(b"")

    def _send_chunk(self, data: bytes) -> None:
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()


class KeyedServer(ThreadingHTTPServer):
    """`KeyedEngine` on a free loopback port; `streaming` is set once it starts a stream."""

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), KeyedEngine)
        self.streaming = threading.Event()

    def handle_error(self, request: Any, client_address: Any) -> None:
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


@pytest.fixture
def keyed_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[KeyedServer]:
    """A `KeyedServer` serving while the test runs, whose key `MOCK_API_KEY` holds."""
    monkeypatch.setenv("MOCK_API_KEY", MOCK_KEY)
    server = KeyedServer()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def keyed_mock(keyed_server: KeyedServer) -> Endpoint:
    return Endpoint("mock", f"http://127.0.0.1:{keyed_server.server_address[1]}/v1", "MOCK_API_KEY")


@pytest.mark.live
async def test_a_live_bench_measures_the_rate_the_keyed_server_serves(
    keyed_mock: Endpoint,
) -> None:
    result = await bench(keyed_mock, MOCK)

    # Each request takes at least TTFT_S + 127 ITL_S, so 4 streams serve at most this rate.
    ceiling = CONCURRENCY * OUTPUT_TOKENS / (TTFT_S + (OUTPUT_TOKENS - 1) * ITL_S)
    assert result.requests == REQUESTS
    assert ceiling / 2 < result.output_tokens_per_s <= ceiling * 1.05
    assert result.ttft_ms >= TTFT_S * 1000
    assert result.itl_ms >= ITL_S * 1000


def _aiperf_group() -> int | None:
    """The process group of the AIPerf this test process runs, which leads it, if one runs."""
    children = subprocess.run(["pgrep", "-P", str(os.getpid())], capture_output=True, text=True)
    return int(children.stdout.split()[0]) if children.stdout.split() else None


def _group_size(group: int) -> int:
    members = subprocess.run(["pgrep", "-g", str(group)], capture_output=True, text=True)
    return len(members.stdout.split())


@pytest.mark.live
async def test_a_bench_cancelled_mid_stream_leaves_no_aiperf_process(
    keyed_server: KeyedServer, keyed_mock: Endpoint
) -> None:
    running = asyncio.create_task(bench(keyed_mock, MOCK))
    deadline = time.monotonic() + 120
    while not keyed_server.streaming.is_set():
        assert not running.done() and time.monotonic() < deadline, "AIPerf sent no request"
        await asyncio.sleep(0.1)
    group = _aiperf_group()

    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(running, timeout=30)

    assert group is not None
    assert _group_size(group) == 0


@pytest.mark.live
async def test_a_live_bench_with_the_wrong_key_is_a_bench_error(
    keyed_mock: Endpoint, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MOCK_API_KEY", "wrong-secret")

    with pytest.raises(BenchError, match="failed"):
        await bench(keyed_mock, MOCK)
