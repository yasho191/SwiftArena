import asyncio
import contextlib
import json
import os
import signal
import sys
import tempfile
from asyncio.subprocess import STDOUT
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, ValidationError

from swiftarena.errors import SwiftArenaError

if TYPE_CHECKING:
    from swiftarena.serving.base import Endpoint, ModelEntry

REQUESTS = 8
CONCURRENCY = 4
PROMPT_TOKENS = 64
OUTPUT_TOKENS = 128
MAX_SECONDS = 600
_KEY_VARIABLE = "GUIDELLM__SPEC__BACKEND__API_KEY"


@dataclass(frozen=True)
class BenchResult:
    """What GuideLLM measured: requests served, output tokens/s, and median TTFT and ITL in ms."""

    requests: int
    output_tokens_per_s: float
    ttft_ms: float
    itl_ms: float


class BenchError(SwiftArenaError):
    """GuideLLM could not serve bench's workload from the endpoint; the bench gate fails."""


async def bench(endpoint: "Endpoint", model: "ModelEntry") -> BenchResult:
    """Run GuideLLM's fixed workload on `endpoint` serving `model`; needs the `serving` extra."""
    environment = {**os.environ}
    key = _key(endpoint)
    if key is not None:
        environment[_KEY_VARIABLE] = key
    with tempfile.TemporaryDirectory(prefix="swiftarena-bench-") as directory:
        scenario, report = Path(directory, "scenario.json"), Path(directory, "report.json")
        scenario.write_text(json.dumps(_scenario(endpoint, model, report)), encoding="utf-8")
        log = Path(directory, "guidellm.log")
        with log.open("wb") as output:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "guidellm",
                "run",
                "--scenario",
                str(scenario),
                "--disable-console",
                cwd=directory,
                env=environment,
                stdout=output,
                stderr=STDOUT,
                start_new_session=True,
            )
        try:
            await process.wait()
        finally:
            # GuideLLM's worker processes outlive it when it is stopped, and keep sending requests.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
            await process.wait()
        if process.returncode != 0:
            lines = log.read_text(errors="replace").strip().splitlines() or ["no output"]
            raise BenchError(
                f"guidellm exited {process.returncode} against {endpoint.api_base}: {lines[-1]}"
            )
        return _read_report(report.read_text(encoding="utf-8"))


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


def _scenario(endpoint: "Endpoint", model: "ModelEntry", report: Path) -> dict[str, object]:
    return {
        "spec": {
            "backend": {
                "kind": "openai_http",
                "target": endpoint.api_base,
                "model": model.model,
                "verify": True,
                # Ollama serves no /health, and every engine we deploy lists its models.
                "api_routes": {"/health": "v1/models"},
                # Ollama reads max_tokens, not max_completion_tokens, and has no ignore_eos.
                "extras": {"body": {"max_tokens": OUTPUT_TOKENS, "temperature": 0.0}},
            },
            "tokenizer": {"kind": "huggingface_auto", "model": model.tokenizer or model.model},
            "data": [
                {
                    "kind": "synthetic_text",
                    "prompt_tokens": PROMPT_TOKENS,
                    "output_tokens": OUTPUT_TOKENS,
                }
            ],
            "profile": {"kind": "concurrent", "streams": CONCURRENCY},
            "constraints": [
                {"kind": "max_requests", "count": REQUESTS},
                {"kind": "max_duration", "seconds": MAX_SECONDS},
            ],
            "outputs": [{"kind": "json", "path": str(report)}],
        }
    }


class _Stat(BaseModel):
    mean: float
    median: float


class _OfSuccessful(BaseModel):
    successful: _Stat


class _Totals(BaseModel):
    successful: int
    errored: int
    incomplete: int


class _Metrics(BaseModel):
    request_totals: _Totals
    output_tokens_per_second: _OfSuccessful
    time_to_first_token_ms: _OfSuccessful
    inter_token_latency_ms: _OfSuccessful


class _Benchmark(BaseModel):
    metrics: _Metrics


class _Report(BaseModel):
    benchmarks: list[_Benchmark] = Field(min_length=1, max_length=1)


def _read_report(text: str) -> BenchResult:
    try:
        (benchmark,) = _Report.model_validate_json(text).benchmarks
    except ValidationError as error:
        raise BenchError(f"unexpected GuideLLM report: {error}") from error
    metrics = benchmark.metrics
    totals = metrics.request_totals
    if totals.successful < REQUESTS:
        raise BenchError(
            f"{totals.successful} of {REQUESTS} requests succeeded: "
            f"{totals.errored} errored, {totals.incomplete} incomplete"
        )
    return BenchResult(
        requests=totals.successful,
        output_tokens_per_s=metrics.output_tokens_per_second.successful.mean,
        ttft_ms=metrics.time_to_first_token_ms.successful.median,
        itl_ms=metrics.inter_token_latency_ms.successful.median,
    )
