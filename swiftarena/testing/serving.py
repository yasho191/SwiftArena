import asyncio
import json
import os
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import httpx2

from swiftarena.components import ComponentSpec, spec_of
from swiftarena.serving.base import DeployTarget, Endpoint, ModelEntry
from swiftarena.serving.bench import REQUESTS, BenchResult

if TYPE_CHECKING:
    from litellm import ModelResponse

PROBE_REPLY = '{"answer": 4}'


class ScriptedEngine:
    """An in-memory OpenAI-compatible engine that lists `served` and answers chat with `reply`.

    `answer` serves HTTP, and `complete` takes `LiteLLMBackend`'s calls in place of LiteLLM's
    `acompletion`. A request that forces a function call gets `reply` as that call's arguments.
    """

    def __init__(
        self,
        *,
        api_key_env: str | None = "SCRIPTED_API_KEY",
        checks_key: bool = True,
        reply: str = PROBE_REPLY,
        output_tokens: int = 16,
        latency: float = 0.0,
    ) -> None:
        self.api_key_env = api_key_env
        self.checks_key = checks_key
        self.reply = reply
        self.output_tokens = output_tokens
        self.latency = float(latency)
        self.served: set[str] = set()

    async def answer(self, request: httpx2.Request) -> httpx2.Response:
        """Answer like an engine serving `served`; with nothing served, refuse the connection."""
        if not self.served:
            raise httpx2.ConnectError("connection refused", request=request)
        if self.checks_key and self.api_key_env is not None:
            key = os.environ.get(self.api_key_env, "")
            if request.headers.get("authorization") != f"Bearer {key}":
                return httpx2.Response(401, json={"error": "Unauthorized"})
        path = request.url.path
        if request.method == "GET" and path.endswith("/models"):
            listed = [{"id": model, "object": "model"} for model in sorted(self.served)]
            return httpx2.Response(200, json={"object": "list", "data": listed})
        if request.method == "POST" and path.endswith("/chat/completions"):
            await asyncio.sleep(self.latency)
            return httpx2.Response(200, json=self._completion(json.loads(request.content)))
        return httpx2.Response(404, json={"error": f"no route {request.method} {path}"})

    async def complete(self, **request: Any) -> "ModelResponse":
        """Answer a LiteLLM call as `answer` answers HTTP, through LiteLLM's mock response."""
        import litellm
        from litellm.exceptions import APIConnectionError, AuthenticationError

        model = request["model"]
        if not self.served:
            raise APIConnectionError("connection refused", llm_provider=None, model=model)
        key = os.environ.get(self.api_key_env, "") if self.api_key_env else None
        if self.checks_key and key is not None and request.get("api_key") != key:
            raise AuthenticationError("Unauthorized", llm_provider=None, model=model)
        await asyncio.sleep(self.latency)
        return await litellm.acompletion(**request, mock_response=self._completion(request))

    def _completion(self, body: Mapping[str, Any]) -> dict[str, object]:
        message: dict[str, object] = {"role": "assistant", "content": self.reply}
        forced = body.get("tool_choice")
        if isinstance(forced, dict):
            call = {"name": forced["function"]["name"], "arguments": self.reply}
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "call-0", "type": "function", "function": call}],
            }
        return {
            "id": "scripted",
            "object": "chat.completion",
            "created": 0,
            "model": body["model"],
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": {
                "prompt_tokens": 8,
                "completion_tokens": self.output_tokens,
                "total_tokens": 8 + self.output_tokens,
            },
        }


class ScriptedBench:
    """A bench that reports `tokens_per_s` for every endpoint, and records each one it measured."""

    def __init__(self, tokens_per_s: float = 100.0) -> None:
        self.tokens_per_s = float(tokens_per_s)
        self.measured: list[tuple[Endpoint, ModelEntry]] = []

    async def __call__(self, endpoint: Endpoint, model: ModelEntry) -> BenchResult:
        self.measured.append((endpoint, model))
        return BenchResult(
            requests=REQUESTS, output_tokens_per_s=self.tokens_per_s, ttft_ms=0.0, itl_ms=0.0
        )


class ScriptedTarget(DeployTarget):
    """Serves on an in-memory `ScriptedEngine`, reached by `http_client` and `acompletion`."""

    def __init__(
        self,
        *,
        base_url: str = "http://127.0.0.1:8000/v1",
        api_key_env: str | None = "SCRIPTED_API_KEY",
        checks_key: bool = True,
        reply: str = PROBE_REPLY,
        output_tokens: int = 16,
        latency: float = 0.0,
        tokens_per_s: float = 100.0,
        ready_timeout: float = 0.0,
    ) -> None:
        self.base_url = base_url
        self.engine = ScriptedEngine(
            api_key_env=api_key_env,
            checks_key=checks_key,
            reply=reply,
            output_tokens=output_tokens,
            latency=latency,
        )
        super().__init__(
            ready_timeout=ready_timeout,
            http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(self.engine.answer)),
            acompletion=self.engine.complete,
            bench=ScriptedBench(tokens_per_s),
        )
        self.tokens_per_s = float(tokens_per_s)

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            base_url=self.base_url,
            api_key_env=self.engine.api_key_env,
            checks_key=self.engine.checks_key,
            reply=self.engine.reply,
            output_tokens=self.engine.output_tokens,
            tokens_per_s=self.tokens_per_s,
            runtime={"latency": self.engine.latency, "ready_timeout": self.ready_timeout},
        )

    def _render(self, model: ModelEntry) -> Mapping[str, str]:
        return {"scripted.json": model.model_dump_json(indent=2) + "\n"}

    async def _apply(self, model: ModelEntry, files: Mapping[str, str]) -> None:
        self.engine.served.add(model.model)

    async def _endpoint(self, model: ModelEntry) -> Endpoint:
        return Endpoint(f"openai/{model.model}", self.base_url, self.engine.api_key_env)

    async def _destroy(self, model: ModelEntry) -> None:
        self.engine.served.discard(model.model)
