"""`LiteLLMBackend` through real LiteLLM, against a scripted OpenAI-compatible loopback server."""

import asyncio
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import litellm
import pytest
from pydantic import BaseModel, Field

from swiftarena.annotate.errors import ResumeConflictError
from swiftarena.annotate.labeler import Labeler
from swiftarena.annotate.runner import RunSummary, label_dataset
from swiftarena.annotate.stores import RunDirectory
from swiftarena.annotate.tasks import Classification, TextClassifier
from swiftarena.backends import LiteLLMBackend, StructuredOutput
from swiftarena.components import ComponentSpec, build
from swiftarena.connectors import RetryPolicy
from swiftarena.errors import BackendError, OutputParseError, TransientBackendError
from swiftarena.types import Message, Output, PromptResponse, Usage

PROMPT = [Message.system("You grade answers."), Message.user("Grade: 2 + 2 = 4")]
NO_DELAY = RetryPolicy(max_attempts=3, base_delay=0.0)
REFUSED = "http://127.0.0.1:9/v1"

Reply = tuple[int, dict[str, Any]]


class Verdict(BaseModel):
    value: float = Field(ge=0.0, le=1.0)
    reason: str


@dataclass(frozen=True)
class Received:
    path: str
    headers: dict[str, str]
    body: dict[str, Any]


@dataclass
class ScriptedServer:
    """An OpenAI-compatible server on loopback that answers `replies` in order, then the last."""

    base_url: str = ""
    replies: list[Reply] = field(default_factory=list)
    received: list[Received] = field(default_factory=list)

    @property
    def bodies(self) -> list[dict[str, Any]]:
        return [request.body for request in self.received]

    def answer(self, path: str, headers: dict[str, str], body: dict[str, Any]) -> Reply:
        self.received.append(Received(path, headers, body))
        return self.replies[min(len(self.received), len(self.replies)) - 1]


@pytest.fixture
def server() -> Iterator[ScriptedServer]:
    scripted = ScriptedServer()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            headers = {name.lower(): value for name, value in self.headers.items()}
            status, reply = scripted.answer(self.path, headers, body)
            content = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def log_message(self, format: str, *args: object) -> None:
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, args=(0.01,), daemon=True)
    thread.start()
    scripted.base_url = f"http://127.0.0.1:{http.server_port}/v1"
    try:
        yield scripted
    finally:
        http.shutdown()
        http.server_close()


def completion(
    content: str | None = None, arguments: str | None = None, usage: bool = True
) -> Reply:
    message: dict[str, object] = {"role": "assistant", "content": content}
    if arguments is not None:
        call = {"name": "Verdict", "arguments": arguments}
        message["tool_calls"] = [{"id": "call_1", "type": "function", "function": call}]
    body: dict[str, Any] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "judge-model",
        "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
    }
    if usage:
        body["usage"] = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
    return 200, body


def error(status: int) -> Reply:
    return status, {"error": {"message": f"status {status}"}}


def backend(server: ScriptedServer, strategy: StructuredOutput = "json_schema") -> LiteLLMBackend:
    return LiteLLMBackend(
        "openai/judge-model",
        api_base=server.base_url,
        strategy=strategy,
        params={"temperature": 0, "max_tokens": 256},
        retry=NO_DELAY,
    )


VERDICT_SCHEMA = {
    "properties": {
        "value": {"title": "Value", "type": "number"},
        "reason": {"title": "Reason", "type": "string"},
    },
    "required": ["value", "reason"],
    "title": "Verdict",
    "type": "object",
}
WIRE_PROMPT = [
    {"role": "system", "content": "You grade answers."},
    {"role": "user", "content": "Grade: 2 + 2 = 4"},
]
VERDICT_JSON = '{"value": 1.0, "reason": "correct"}'


async def test_json_schema_sends_a_strict_schema_and_reads_content(
    server: ScriptedServer,
) -> None:
    server.replies = [completion(VERDICT_JSON)]

    output = await backend(server, "json_schema").complete(PROMPT, Verdict)

    assert output == Output(
        Verdict(value=1.0, reason="correct"), Usage(input_tokens=11, output_tokens=7)
    )
    assert server.received[0].path == "/v1/chat/completions"
    assert server.bodies == [
        {
            "temperature": 0,
            "max_tokens": 256,
            "model": "judge-model",
            "messages": WIRE_PROMPT,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "Verdict",
                    "schema": {**VERDICT_SCHEMA, "additionalProperties": False},
                    "strict": True,
                },
            },
        }
    ]


async def test_json_object_puts_the_schema_in_the_system_prompt(server: ScriptedServer) -> None:
    server.replies = [completion(VERDICT_JSON)]

    output = await backend(server, "json_object").complete(PROMPT, Verdict)

    assert output.value == Verdict(value=1.0, reason="correct")
    [body] = server.bodies
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"] == [
        {
            "role": "system",
            "content": "You grade answers.\n\nReply with one JSON object that matches this "
            f"JSON schema:\n{json.dumps(VERDICT_SCHEMA)}",
        },
        WIRE_PROMPT[1],
    ]


async def test_json_object_adds_a_system_turn_when_there_is_none(server: ScriptedServer) -> None:
    server.replies = [completion(VERDICT_JSON)]

    await backend(server, "json_object").complete(PROMPT[1:], Verdict)

    [body] = server.bodies
    assert [message["role"] for message in body["messages"]] == ["system", "user"]


async def test_tool_call_forces_one_function_and_reads_its_arguments(
    server: ScriptedServer,
) -> None:
    server.replies = [completion(arguments=VERDICT_JSON)]

    output = await backend(server, "tool_call").complete(PROMPT, Verdict)

    assert output.value == Verdict(value=1.0, reason="correct")
    [body] = server.bodies
    assert body["messages"] == WIRE_PROMPT
    assert body["tools"] == [
        {"type": "function", "function": {"name": "Verdict", "parameters": VERDICT_SCHEMA}}
    ]
    assert body["tool_choice"] == {"type": "function", "function": {"name": "Verdict"}}


async def test_tool_call_without_a_call_raises_output_parse_error(server: ScriptedServer) -> None:
    server.replies = [completion(content="I think it is right.")]

    with pytest.raises(OutputParseError):
        await backend(server, "tool_call").complete(PROMPT, Verdict)


async def test_429_is_retried(server: ScriptedServer) -> None:
    server.replies = [error(429), completion(VERDICT_JSON)]

    output = await backend(server).complete(PROMPT, Verdict)

    assert output.value.reason == "correct"
    assert len(server.received) == 2


@pytest.mark.parametrize("status", [500, 503, 408, 409])
async def test_server_errors_are_transient_and_litellm_never_retries_them(
    server: ScriptedServer, status: int
) -> None:
    server.replies = [error(status)]

    with pytest.raises(TransientBackendError):
        await backend(server).complete(PROMPT, Verdict)
    assert len(server.received) == NO_DELAY.max_attempts


async def test_a_refused_connection_is_transient() -> None:
    refused = LiteLLMBackend("openai/judge-model", api_base=REFUSED, retry=NO_DELAY)

    with pytest.raises(TransientBackendError):
        await refused.complete(PROMPT, Verdict)


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_client_errors_are_not_retried(server: ScriptedServer, status: int) -> None:
    server.replies = [error(status)]

    with pytest.raises(BackendError) as raised:
        await backend(server).complete(PROMPT, Verdict)
    assert not raised.value.retryable
    assert len(server.received) == 1


@pytest.mark.parametrize("content", ["{not json", '{"value": 3, "reason": "out of range"}'])
async def test_bad_output_raises_output_parse_error(server: ScriptedServer, content: str) -> None:
    server.replies = [completion(content)]

    with pytest.raises(OutputParseError):
        await backend(server).complete(PROMPT, Verdict)
    assert len(server.received) == NO_DELAY.max_attempts


async def test_missing_usage_reports_zero(server: ScriptedServer) -> None:
    server.replies = [completion(VERDICT_JSON, usage=False)]

    output = await backend(server).complete(PROMPT, Verdict)

    assert output.usage == Usage()


async def test_a_param_the_provider_lacks_raises_before_any_request(
    server: ScriptedServer,
) -> None:
    unsupported = LiteLLMBackend(
        "ollama_chat/qwen2.5:0.5b",
        api_base=server.base_url,
        params={"logprobs": True},
        retry=NO_DELAY,
    )

    with pytest.raises(BackendError) as raised:
        await unsupported.complete(PROMPT, Verdict)
    assert not raised.value.retryable
    assert server.received == []


async def test_a_global_drop_params_is_refused(
    server: ScriptedServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(litellm, "drop_params", True)

    with pytest.raises(ValueError, match="drop_params"):
        await backend(server).complete(PROMPT, Verdict)
    assert server.received == []


async def test_a_keyless_backend_never_sends_a_key_from_the_environment(
    server: ScriptedServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-secret")
    server.replies = [completion(VERDICT_JSON)]

    await backend(server).complete(PROMPT, Verdict)

    assert "sk-openai-secret" not in server.received[0].headers["authorization"]


async def test_the_key_is_read_from_its_variable_at_call_time(
    server: ScriptedServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.replies = [completion(VERDICT_JSON)]
    hosted = LiteLLMBackend(
        "openai/m", api_base=server.base_url, api_key_env="TOGETHER_KEY", strategy="json_object"
    )
    monkeypatch.setenv("TOGETHER_KEY", "tg-123")

    await hosted.complete(PROMPT, Verdict)

    assert server.received[0].headers["authorization"] == "Bearer tg-123"


async def test_an_error_that_echoes_the_key_does_not_carry_it(
    server: ScriptedServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.replies = [(401, {"error": {"message": "Incorrect API key provided: tg-123"}})]
    hosted = LiteLLMBackend("openai/m", api_base=server.base_url, api_key_env="TOGETHER_KEY")
    monkeypatch.setenv("TOGETHER_KEY", "tg-123")

    with pytest.raises(BackendError) as raised:
        await hosted.complete(PROMPT, Verdict)

    assert "Incorrect API key" in str(raised.value)
    assert "tg-123" not in str(raised.value)


async def test_an_unset_key_variable_fails_the_call_before_any_request(
    server: ScriptedServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    hosted = LiteLLMBackend(
        "openai/gpt-4o-mini", api_base=server.base_url, api_key_env="OPENAI_API_KEY"
    )

    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        await hosted.complete(PROMPT, Verdict)
    assert server.received == []


def test_unknown_strategy_fails_at_construction() -> None:
    with pytest.raises(KeyError):
        LiteLLMBackend("openai/m", strategy="xml")  # type: ignore[arg-type]


def test_spec_round_trips_and_names_the_key_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")
    original = LiteLLMBackend(
        "openai/gpt-4o-mini", api_key_env="OPENAI_API_KEY", params={"seed": 7}
    )

    spec = original.spec()

    assert "sk-" not in spec.model_dump_json()
    assert spec.type == "litellm_backend"
    assert spec.params["api_key_env"] == "OPENAI_API_KEY"
    assert build(spec).spec() == spec


PAIRS = [
    PromptResponse(id=f"p{n}", prompt=[Message.user("Is 2 + 2 = 4?")], response="Yes.")
    for n in range(3)
]


def classifier(
    server: ScriptedServer, model: str = "openai/judge-model", **runtime: Any
) -> Labeler[PromptResponse, Classification]:
    judge = LiteLLMBackend(model, api_base=server.base_url, **runtime)
    return Labeler(TextClassifier(judge, ["right", "wrong"]))


@pytest.mark.parametrize("change", [{"timeout": 5.0}, {"retry": RetryPolicy(max_attempts=1)}])
async def test_a_run_resumes_after_a_runtime_change(
    server: ScriptedServer, tmp_path: Path, change: dict[str, Any]
) -> None:
    server.replies = [completion('{"label": "right"}')]
    first = classifier(server)
    await label_dataset(first, PAIRS, RunDirectory(tmp_path), progress=False)

    resumed = await label_dataset(
        classifier(server, **change), PAIRS, RunDirectory(tmp_path), progress=False
    )

    assert resumed == RunSummary(skipped=len(PAIRS))
    assert len(server.received) == len(PAIRS)
    written = json.loads((tmp_path / "labeler.json").read_text())
    assert ComponentSpec.model_validate(written["spec"]) == first.spec()


async def test_a_model_change_conflicts_with_the_run(
    server: ScriptedServer, tmp_path: Path
) -> None:
    server.replies = [completion('{"label": "right"}')]
    await label_dataset(classifier(server), PAIRS, RunDirectory(tmp_path), progress=False)

    with pytest.raises(ResumeConflictError):
        await label_dataset(
            classifier(server, model="openai/other-model"),
            PAIRS,
            RunDirectory(tmp_path),
            progress=False,
        )


def test_one_backend_serves_successive_event_loops(server: ScriptedServer) -> None:
    server.replies = [completion(VERDICT_JSON)]
    local = LiteLLMBackend("openai/m", api_base=server.base_url)

    outputs = [asyncio.run(local.complete(PROMPT, Verdict)) for _ in range(2)]

    assert [output.value.reason for output in outputs] == ["correct", "correct"]
