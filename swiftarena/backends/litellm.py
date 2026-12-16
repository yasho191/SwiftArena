import json
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, JsonValue

from swiftarena.backends.base import Backend, strip_constraints
from swiftarena.components import ComponentSpec, spec_of
from swiftarena.connectors import DEFAULT_RETRY, RetryPolicy
from swiftarena.errors import BackendError, OutputParseError, TransientBackendError
from swiftarena.types import JsonDict, Message, Output, Usage

if TYPE_CHECKING:
    from litellm import Message as Reply
    from litellm import ModelResponse

# LiteLLM reads this when it is imported. In offline mode it fetches nothing on its own, such as a
# newer model map, so a spec sends the same request until LiteLLM itself is upgraded.
os.environ.setdefault("LITELLM_OFFLINE_MODE", "true")

StructuredOutput = Literal["json_schema", "json_object", "tool_call"]
CompletionFn = Callable[..., Awaitable["ModelResponse"]]

_NO_KEY = "unused"
_TRANSIENT_STATUS = frozenset({408, 409, 429})


@dataclass(frozen=True)
class Strategy:
    """How a structured-output strategy asks for the schema, and where it reads the reply."""

    build_request: Callable[[list[JsonDict], type[BaseModel]], dict[str, object]]
    read_reply: Callable[["Reply"], str]


def _json_schema_request(
    messages: list[JsonDict], output_type: type[BaseModel]
) -> dict[str, object]:
    from litellm.llms.base_llm.base_utils import type_to_response_format_param

    response_format: Any = type_to_response_format_param(output_type)
    json_schema = response_format["json_schema"]
    return {
        "messages": messages,
        "response_format": {
            **response_format,
            "json_schema": {**json_schema, "schema": strip_constraints(json_schema["schema"])},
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


def _read_content(reply: "Reply") -> str:
    if not isinstance(reply.content, str):
        raise OutputParseError("reply has no content")
    return reply.content


def _read_tool_arguments(reply: "Reply") -> str:
    calls = reply.tool_calls or []
    arguments = calls[0].function.arguments if calls else None
    if not isinstance(arguments, str):
        raise OutputParseError("reply has no function call")
    return arguments


STRATEGIES: Mapping[StructuredOutput, Strategy] = MappingProxyType(
    {
        "json_schema": Strategy(_json_schema_request, _read_content),
        "json_object": Strategy(_json_object_request, _read_content),
        "tool_call": Strategy(_tool_call_request, _read_tool_arguments),
    }
)


class LiteLLMBackend(Backend):
    """Backend for every provider LiteLLM reaches, named by a LiteLLM model string."""

    def __init__(
        self,
        model: str,
        *,
        api_base: str | None = None,
        api_key_env: str | None = None,
        strategy: StructuredOutput = "json_schema",
        params: Mapping[str, JsonValue] | None = None,
        timeout: float = 120.0,
        retry: RetryPolicy = DEFAULT_RETRY,
        acompletion: CompletionFn | None = None,
    ) -> None:
        super().__init__(retry=retry)
        self.model = model
        self.api_base = api_base
        self.api_key_env = api_key_env
        self.strategy: StructuredOutput = strategy
        self.params = dict(params or {})
        self.timeout = float(timeout)
        self.acompletion = acompletion
        self._strategy = STRATEGIES[strategy]

    async def _complete(
        self, messages: Sequence[Message], output_type: type[BaseModel]
    ) -> Output[str]:
        import litellm
        from litellm.exceptions import LITELLM_EXCEPTION_TYPES

        # LiteLLM otherwise prints a help banner to stdout for every error it raises.
        litellm.suppress_debug_info = True
        if litellm.drop_params:
            raise ValueError("unset litellm.drop_params: it drops request fields without an error")
        wire_messages = [message.model_dump(mode="json", exclude_none=True) for message in messages]
        key = self._api_key()
        request = {
            **self.params,
            **self._strategy.build_request(wire_messages, output_type),
            "model": self.model,
            "api_base": self.api_base,
            "api_key": key,
            "timeout": self.timeout,
            "drop_params": False,
            "num_retries": 0,
            "max_retries": 0,
        }
        complete = self.acompletion or litellm.acompletion
        litellm_errors: tuple[type[Exception], ...] = tuple(LITELLM_EXCEPTION_TYPES)
        try:
            response = await complete(**request)
        except litellm_errors as error:
            secret = key if self.api_key_env else None
            # A chained cause would print the provider's message, key and all, in a traceback.
            raise _backend_error(error, secret) from None
        if not isinstance(response, litellm.ModelResponse):
            raise TypeError(f"expected one reply, not a stream: {self.params}")
        choice = response.choices[0] if response.choices else None
        if not isinstance(choice, litellm.Choices):
            raise OutputParseError("reply has no choices")
        usage = getattr(response, "usage", None)
        tokens = (
            Usage(input_tokens=usage.prompt_tokens or 0, output_tokens=usage.completion_tokens or 0)
            if usage
            else Usage()
        )
        return Output(self._strategy.read_reply(choice.message), tokens)

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            model=self.model,
            api_base=self.api_base,
            api_key_env=self.api_key_env,
            strategy=self.strategy,
            params=self.params,
            runtime={"timeout": self.timeout, "retry": self.retry},
        )

    def _api_key(self) -> str | None:
        if self.api_key_env is None:
            # Without a key, LiteLLM would send one from the environment, such as OPENAI_API_KEY.
            return _NO_KEY if self.api_base else None
        key = os.environ.get(self.api_key_env)
        if not key:
            raise ValueError(f"set {self.api_key_env} to the key {self.model!r} calls with")
        return key


def _backend_error(error: Exception, secret: str | None) -> BackendError:
    from litellm import exceptions

    message = str(error).replace(secret, "[redacted]") if secret else str(error)
    if isinstance(error, exceptions.APIResponseValidationError):
        return OutputParseError(message)
    transient_types = (
        exceptions.APIConnectionError,
        exceptions.BadGatewayError,
        exceptions.InternalServerError,
        exceptions.RateLimitError,
        exceptions.ServiceUnavailableError,
        exceptions.Timeout,
    )
    status = getattr(error, "status_code", None)
    transient = isinstance(error, transient_types) or (
        isinstance(status, int) and (status in _TRANSIENT_STATUS or status >= 500)
    )
    return (TransientBackendError if transient else BackendError)(message)
