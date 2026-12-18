import asyncio
import contextlib
import os
import signal
import sys
import tempfile
from asyncio.subprocess import STDOUT
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, JsonValue, ValidationError

from swiftarena.errors import SwiftArenaError

if TYPE_CHECKING:
    from swiftarena.serving.base import Endpoint
    from swiftarena.serving.records import ModelEntry

REQUESTS = 8
CONCURRENCY = 4
PROMPT_TOKENS = 64
OUTPUT_TOKENS = 128
MAX_SECONDS = 600
_KEY_VARIABLE = "SWIFTARENA_BENCH_API_KEY"


@dataclass(frozen=True)
class BenchResult:
    """What AIPerf measured: requests served, output tokens/s, and median TTFT and ITL in ms."""

    requests: int
    output_tokens_per_s: float
    ttft_ms: float
    itl_ms: float


class BenchError(SwiftArenaError):
    """AIPerf could not serve bench's workload from the endpoint; the bench gate fails."""


async def bench(endpoint: "Endpoint", model: "ModelEntry") -> BenchResult:
    """Run AIPerf's fixed workload on `endpoint` serving `model`; needs the `serving` extra."""
    import yaml

    environment = {**os.environ}
    key = _key(endpoint)
    if key is not None:
        environment[_KEY_VARIABLE] = key
    with tempfile.TemporaryDirectory(prefix="swiftarena-bench-") as directory:
        config, artifacts = Path(directory, "config.yaml"), Path(directory, "artifacts")
        document = _config(endpoint, model, artifacts, keyed=key is not None)
        config.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        console = Path(directory, "console.log")
        with console.open("wb") as output:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "aiperf",
                "profile",
                "--config",
                str(config),
                cwd=directory,
                env=environment,
                stdout=output,
                stderr=STDOUT,
                start_new_session=True,
            )
        try:
            await process.wait()
        finally:
            # AIPerf stops its services on SIGINT, as on Ctrl-C; they ignore SIGTERM and outlive it.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGINT)
            await process.wait()
        if process.returncode != 0:
            failure = _first_error(artifacts / "logs" / "aiperf.log", console)
            raise BenchError(
                f"aiperf exited {process.returncode} against {endpoint.api_base}: {failure}"
            )
        return _read_export((artifacts / "profile_export_aiperf.json").read_text(encoding="utf-8"))


def key_headers(endpoint: "Endpoint") -> dict[str, str]:
    """The bearer header for `endpoint`'s key, read from its `api_key_env`; none when keyless."""
    key = _key(endpoint)
    return {} if key is None else {"Authorization": f"Bearer {key}"}


def _key(endpoint: "Endpoint") -> str | None:
    if endpoint.api_key_env is None:
        return None
    key = os.environ.get(endpoint.api_key_env)
    if not key:
        raise ValueError(f"set {endpoint.api_key_env} to the key {endpoint.api_base} serves with")
    return key


def _config(
    endpoint: "Endpoint", model: "ModelEntry", artifacts: Path, *, keyed: bool
) -> dict[str, JsonValue]:
    chat: dict[str, JsonValue] = {
        "url": endpoint.api_base,
        # AIPerf appends `path` to `url` as is; its default chat path would add a /v1.
        "path": "/chat/completions",
        "type": "chat",
        "streaming": True,
        # Ollama reads max_tokens, not max_completion_tokens, and has no ignore_eos.
        "useLegacyMaxTokens": True,
        "extra": {"temperature": 0.0},
    }
    if keyed:
        # AIPerf substitutes the key from its environment, so it lands in no file or argument.
        chat["apiKey"] = f"${{{_KEY_VARIABLE}}}"
    return {
        "schemaVersion": "2.0",
        "benchmark": {
            "model": endpoint.model,
            "endpoint": chat,
            "tokenizer": {"name": model.tokenizer or model.model},
            "dataset": {
                "type": "synthetic",
                "prompts": {"isl": PROMPT_TOKENS, "osl": OUTPUT_TOKENS},
            },
            "profiling": {
                "type": "concurrency",
                "concurrency": CONCURRENCY,
                "requests": REQUESTS,
                "duration": MAX_SECONDS,
            },
            "artifacts": {"dir": str(artifacts)},
            "runtime": {"ui": "none"},
            # The bench measures the endpoint alone, not the GPU or the engine's own metrics.
            "gpuTelemetry": {"enabled": False},
            "serverMetrics": {"enabled": False},
        },
    }


def _first_error(log: Path, console: Path) -> str:
    """The first error AIPerf logged, or the last line it printed if it stopped before logging."""
    if log.exists():
        for line in log.read_text(errors="replace").splitlines():
            _, level, message = line.partition(" - ERROR - ")
            if level:
                return message
    lines = console.read_text(errors="replace").strip().splitlines()
    return lines[-1] if lines else "no output"


class _Requests(BaseModel):
    unit: Literal["requests"]
    avg: int


class _Throughput(BaseModel):
    unit: Literal["tokens/sec"]
    avg: float


class _Latency(BaseModel):
    unit: Literal["ms"]
    p50: float


class _Export(BaseModel):
    request_count: _Requests
    # AIPerf leaves the error count out when no request failed.
    error_request_count: _Requests = _Requests(unit="requests", avg=0)
    output_token_throughput: _Throughput
    time_to_first_token: _Latency
    inter_token_latency: _Latency


def _read_export(text: str) -> BenchResult:
    try:
        export = _Export.model_validate_json(text)
    except ValidationError as error:
        raise BenchError(f"unexpected AIPerf export: {error}") from error
    succeeded = export.request_count.avg
    if succeeded < REQUESTS:
        failed = export.error_request_count.avg
        raise BenchError(f"{succeeded} of {REQUESTS} requests succeeded, {failed} failed")
    return BenchResult(
        requests=succeeded,
        output_tokens_per_s=export.output_token_throughput.avg,
        ttft_ms=export.time_to_first_token.p50,
        itl_ms=export.inter_token_latency.p50,
    )
