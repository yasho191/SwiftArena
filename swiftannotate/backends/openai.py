"""`OpenAIBackend`: one class for OpenAI and every OpenAI-compatible chat completions API."""

import asyncio
import json
import os
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from weakref import WeakKeyDictionary

import httpx2
import openai
from openai.lib._pydantic import to_strict_json_schema
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from openai.types.chat.chat_completion_message_function_tool_call import (
    ChatCompletionMessageFunctionToolCall,
)
from pydantic import BaseModel, JsonValue

from swiftannotate.backends.base import DEFAULT_RETRY, Backend, RetryPolicy, strip_constraints
from swiftannotate.backends.providers import PROVIDERS, Provider, StructuredOutput
from swiftannotate.components import ComponentSpec, spec_of
from swiftannotate.errors import BackendError, OutputParseError, TransientBackendError
from swiftannotate.types import JsonDict, Message, Output, Usage

_TRANSIENT_STATUS = frozenset({408, 409, 429})


@dataclass(frozen=True)
class Strategy:
    """How to ask a provider for structured output and where to read it from the reply."""

    build_request: Callable[[list[JsonDict], type[BaseModel]], dict[str, object]]
    read_reply: Callable[[ChatCompletionMessage], str]


def _json_schema_request(
    messages: list[JsonDict], output_type: type[BaseModel]
) -> dict[str, object]:
    # The SDK's own strict-mode transform, the one `chat.completions.parse` applies.
    schema = strip_constraints(to_strict_json_schema(output_type))
    return {
        "messages": messages,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": output_type.__name__, "schema": schema, "strict": True},
        },
    }


def _json_object_request(
    messages: list[JsonDict], output_type: type[BaseModel]
) -> dict[str, object]:
    schema = json.dumps(strip_constraints(output_type.model_json_schema()))
    instruction = f"Reply with one JSON object that matches this JSON schema:\n{schema}"
    return {
        "messages": _with_system_text(messages, instruction),
        "response_format": {"type": "json_object"},
    }


def _tool_call_request(messages: list[JsonDict], output_type: type[BaseModel]) -> dict[str, object]:
    name = output_type.__name__
    parameters = strip_constraints(output_type.model_json_schema())
    return {
        "messages": messages,
        "tools": [{"type": "function", "function": {"name": name, "parameters": parameters}}],
        "tool_choice": {"type": "function", "function": {"name": name}},
    }


def _with_system_text(messages: list[JsonDict], text: str) -> list[JsonDict]:
    first = messages[0] if messages else {}
    if first.get("role") == "system" and isinstance(first.get("content"), str):
        return [{**first, "content": f"{first['content']}\n\n{text}"}, *messages[1:]]
    return [{"role": "system", "content": text}, *messages]


def _read_content(message: ChatCompletionMessage) -> str:
    if message.content is None:
        raise OutputParseError(f"reply has no content (refusal: {message.refusal!r})")
    return message.content


def _read_tool_arguments(message: ChatCompletionMessage) -> str:
    calls = message.tool_calls or []
    call = calls[0] if calls else None
    if not isinstance(call, ChatCompletionMessageFunctionToolCall):
        raise OutputParseError("reply has no function call")
    return call.function.arguments


STRATEGIES: Mapping[StructuredOutput, Strategy] = MappingProxyType(
    {
        "json_schema": Strategy(_json_schema_request, _read_content),
        "json_object": Strategy(_json_object_request, _read_content),
        "tool_call": Strategy(_tool_call_request, _read_tool_arguments),
    }
)


class OpenAIBackend(Backend):
    """Backend for OpenAI and every OpenAI-compatible chat completions API."""

    def __init__(
        self,
        model: str,
        *,
        provider: str | Provider = "openai",
        base_url: str | None = None,
        api_key: str | None = None,
        params: Mapping[str, JsonValue] | None = None,
        timeout: float = 120.0,
        http_client: httpx2.AsyncClient | None = None,
        retry: RetryPolicy = DEFAULT_RETRY,
    ) -> None:
        super().__init__(retry=retry)
        self.model = model
        self.provider = _provider(provider)
        self.base_url = base_url
        self.params = dict(params or {})
        self.timeout = float(timeout)
        self._strategy = STRATEGIES[self.provider.structured_output]
        self._api_key = _api_key(self.provider, api_key)
        self._http_client = http_client
        self._clients: WeakKeyDictionary[
            asyncio.AbstractEventLoop, tuple[openai.AsyncOpenAI, AsyncGenerator[None]]
        ] = WeakKeyDictionary()

    async def _client(self) -> openai.AsyncOpenAI:
        # Pooled connections belong to the event loop that opened them, so each loop gets its
        # own client. A second `asyncio.run` would otherwise fail with "Event loop is closed".
        loop = asyncio.get_running_loop()
        if loop not in self._clients:
            client = openai.AsyncOpenAI(
                api_key=self._api_key,
                base_url=self.base_url or self.provider.base_url,
                timeout=self.timeout,
                max_retries=0,
                http_client=self._http_client,
            )
            lifetime = self._close_at_loop_shutdown(client)
            await anext(lifetime)
            self._clients[loop] = (client, lifetime)
        return self._clients[loop][0]

    async def _close_at_loop_shutdown(self, client: openai.AsyncOpenAI) -> AsyncGenerator[None]:
        # `asyncio.run` finalizes live async generators before it closes the loop, so this
        # `finally` closes the loop's connections while the loop can still run. A caller's
        # `http_client` stays open because the caller owns it.
        try:
            yield
        finally:
            if self._http_client is None:
                await client.close()

    async def _complete(
        self, messages: Sequence[Message], output_type: type[BaseModel]
    ) -> Output[str]:
        wire_messages = [message.model_dump(mode="json", exclude_none=True) for message in messages]
        body = {
            **self.params,
            "model": self.model,
            **self._strategy.build_request(wire_messages, output_type),
        }
        try:
            client = await self._client()
            completion = await client.post("/chat/completions", body=body, cast_to=ChatCompletion)
        except openai.OpenAIError as error:
            raise _backend_error(error) from error
        if not completion.choices:
            raise OutputParseError("reply has no choices")
        usage = (
            Usage(
                input_tokens=completion.usage.prompt_tokens,
                output_tokens=completion.usage.completion_tokens,
            )
            if completion.usage
            else Usage()
        )
        return Output(self._strategy.read_reply(completion.choices[0].message), usage)

    def spec(self) -> ComponentSpec:
        registered = PROVIDERS.get(self.provider.name) == self.provider
        return spec_of(
            self,
            model=self.model,
            provider=self.provider.name if registered else self.provider,
            base_url=self.base_url,
            params=self.params,
            runtime={"timeout": self.timeout, "retry": self.retry},
        )


def _provider(provider: str | Provider) -> Provider:
    if isinstance(provider, Provider):
        return provider
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}; known: {sorted(PROVIDERS)}")
    return PROVIDERS[provider]


def _api_key(provider: Provider, api_key: str | None) -> str:
    if api_key is not None:
        return api_key
    if provider.api_key_env is None:
        # The SDK rejects an empty key and would otherwise send OPENAI_API_KEY to this server.
        return "unused"
    key = os.environ.get(provider.api_key_env)
    if not key:
        raise ValueError(f"set {provider.api_key_env} or pass api_key for {provider.name!r}")
    return key


def _backend_error(error: openai.OpenAIError) -> BackendError:
    transient = isinstance(error, openai.APIConnectionError) or (
        isinstance(error, openai.APIStatusError)
        and (error.status_code in _TRANSIENT_STATUS or error.status_code >= 500)
    )
    return (TransientBackendError if transient else BackendError)(str(error))
