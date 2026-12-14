import asyncio
import os
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass

import httpx2
from openai.types.chat import ChatCompletion

from swiftannotate.backends.providers import Provider

PROMPT = "Count from 1 to 200, separated by spaces."
REQUESTS = 8
CONCURRENCY = 4
MAX_TOKENS = 128
_REQUEST_TIMEOUT_S = 300.0


@dataclass(frozen=True)
class BenchResult:
    """What `bench`'s fixed workload got served: requests, output tokens, and wall seconds."""

    requests: int
    output_tokens: int
    seconds: float

    @property
    def output_tokens_per_s(self) -> float:
        return self.output_tokens / self.seconds if self.seconds > 0 else 0.0


async def bench(
    provider: Provider, model: str, *, http_client: httpx2.AsyncClient | None = None
) -> BenchResult:
    """Send `REQUESTS` completions of `PROMPT`, `CONCURRENCY` at a time, and time them."""
    body = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT}],
        "max_tokens": MAX_TOKENS,
        "temperature": 0.0,
    }
    headers = key_headers(provider)
    slots = asyncio.Semaphore(CONCURRENCY)

    async def complete(http: httpx2.AsyncClient) -> int:
        async with slots:
            response = await http.post(
                f"{provider.base_url}/chat/completions",
                json=body,
                headers=headers,
                timeout=_REQUEST_TIMEOUT_S,
            )
        response.raise_for_status()
        usage = ChatCompletion.model_validate_json(response.content).usage
        return usage.completion_tokens if usage else 0

    async with AsyncExitStack() as stack:
        http = http_client
        if http is None:
            http = await stack.enter_async_context(httpx2.AsyncClient())
        start = time.perf_counter()
        tokens = await asyncio.gather(*(complete(http) for _ in range(REQUESTS)))
        seconds = time.perf_counter() - start
    return BenchResult(requests=REQUESTS, output_tokens=sum(tokens), seconds=seconds)


def key_headers(provider: Provider) -> dict[str, str]:
    """The bearer header for `provider`'s key, read from its `api_key_env`; none when keyless."""
    if provider.api_key_env is None:
        return {}
    key = os.environ.get(provider.api_key_env)
    if not key:
        raise ValueError(f"set {provider.api_key_env} to the key {provider.name!r} serves with")
    return {"Authorization": f"Bearer {key}"}
