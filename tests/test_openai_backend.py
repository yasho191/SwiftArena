import asyncio
import json
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel, Field

from swiftannotate.backends import OpenAIBackend, Provider, RetryPolicy, StructuredOutput
from swiftannotate.components import ComponentSpec, build
from swiftannotate.errors import (
    BackendError,
    OutputParseError,
    ResumeConflictError,
    TransientBackendError,
)
from swiftannotate.labeler import Labeler
from swiftannotate.runner import RunSummary, label_dataset
from swiftannotate.stores import RunDirectory
from swiftannotate.tasks import Classification, TextClassifier
from swiftannotate.types import Message, Output, PromptResponse, Usage

PROMPT = [Message.system("You grade answers."), Message.user("Grade: 2 + 2 = 4")]
NO_DELAY = RetryPolicy(max_attempts=3, base_delay=0.0)


class Verdict(BaseModel):
    value: float = Field(ge=0.0, le=1.0)
    reason: str


class ScriptedTransport:
    """Replays scripted HTTP responses and records each request the SDK sends."""

    def __init__(self) -> None:
        self.responses: list[httpx2.Response | Exception] = []
        self.requests: list[httpx2.Request] = []
        self.client = httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle))

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        response = self.responses[min(len(self.requests), len(self.responses)) - 1]
        if isinstance(response, Exception):
            raise response
        return response

    @property
    def bodies(self) -> list[dict[str, object]]:
        return [json.loads(request.content) for request in self.requests]


@pytest.fixture
async def transport() -> AsyncIterator[ScriptedTransport]:
    transport = ScriptedTransport()
    yield transport
    await transport.client.aclose()


def completion(
    content: str | None = None, arguments: str | None = None, usage: bool = True
) -> httpx2.Response:
    message: dict[str, object] = {"role": "assistant", "content": content}
    if arguments is not None:
        message["tool_calls"] = [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "Verdict", "arguments": arguments},
            }
        ]
    body: dict[str, object] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 0,
        "model": "judge-model",
        "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
    }
    if usage:
        body["usage"] = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
    return httpx2.Response(200, json=body)


def error(status: int) -> httpx2.Response:
    return httpx2.Response(status, json={"error": {"message": f"status {status}"}})


def backend(
    transport: ScriptedTransport, strategy: StructuredOutput = "json_schema"
) -> OpenAIBackend:
    return OpenAIBackend(
        "judge-model",
        provider=Provider("local", "http://inference.test/v1", None, strategy),
        params={"temperature": 0, "max_tokens": 256},
        http_client=transport.client,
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
    transport: ScriptedTransport,
) -> None:
    transport.responses = [completion(VERDICT_JSON)]

    output = await backend(transport, "json_schema").complete(PROMPT, Verdict)

    assert output == Output(
        Verdict(value=1.0, reason="correct"), Usage(input_tokens=11, output_tokens=7)
    )
    assert transport.requests[0].url == "http://inference.test/v1/chat/completions"
    assert transport.bodies == [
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


async def test_json_object_puts_the_schema_in_the_system_prompt(
    transport: ScriptedTransport,
) -> None:
    transport.responses = [completion(VERDICT_JSON)]

    output = await backend(transport, "json_object").complete(PROMPT, Verdict)

    assert output.value == Verdict(value=1.0, reason="correct")
    [body] = transport.bodies
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"] == [
        {
            "role": "system",
            "content": "You grade answers.\n\nReply with one JSON object that matches this "
            f"JSON schema:\n{json.dumps(VERDICT_SCHEMA)}",
        },
        WIRE_PROMPT[1],
    ]


async def test_json_object_adds_a_system_turn_when_there_is_none(
    transport: ScriptedTransport,
) -> None:
    transport.responses = [completion(VERDICT_JSON)]

    await backend(transport, "json_object").complete(PROMPT[1:], Verdict)

    [body] = transport.bodies
    assert isinstance(body["messages"], list)
    assert [message["role"] for message in body["messages"]] == ["system", "user"]


async def test_tool_call_forces_one_function_and_reads_its_arguments(
    transport: ScriptedTransport,
) -> None:
    transport.responses = [completion(arguments=VERDICT_JSON)]

    output = await backend(transport, "tool_call").complete(PROMPT, Verdict)

    assert output.value == Verdict(value=1.0, reason="correct")
    [body] = transport.bodies
    assert body["messages"] == WIRE_PROMPT
    assert body["tools"] == [
        {"type": "function", "function": {"name": "Verdict", "parameters": VERDICT_SCHEMA}}
    ]
    assert body["tool_choice"] == {"type": "function", "function": {"name": "Verdict"}}


async def test_tool_call_without_a_call_raises_output_parse_error(
    transport: ScriptedTransport,
) -> None:
    transport.responses = [completion(content="I think it is right.")]

    with pytest.raises(OutputParseError):
        await backend(transport, "tool_call").complete(PROMPT, Verdict)


async def test_429_is_retried(transport: ScriptedTransport) -> None:
    transport.responses = [error(429), completion(VERDICT_JSON)]

    output = await backend(transport).complete(PROMPT, Verdict)

    assert output.value.reason == "correct"
    assert len(transport.requests) == 2


@pytest.mark.parametrize(
    "failure", [error(500), error(503), error(408), httpx2.ConnectError("refused")]
)
async def test_server_and_network_errors_are_transient(
    transport: ScriptedTransport, failure: httpx2.Response | Exception
) -> None:
    transport.responses = [failure]

    with pytest.raises(TransientBackendError):
        await backend(transport).complete(PROMPT, Verdict)
    assert len(transport.requests) == NO_DELAY.max_attempts


@pytest.mark.parametrize("status", [400, 401, 403, 404])
async def test_client_errors_are_not_retried(transport: ScriptedTransport, status: int) -> None:
    transport.responses = [error(status)]

    with pytest.raises(BackendError) as raised:
        await backend(transport).complete(PROMPT, Verdict)
    assert not raised.value.retryable
    assert len(transport.requests) == 1


@pytest.mark.parametrize("content", ["{not json", '{"value": 3, "reason": "out of range"}'])
async def test_bad_output_raises_output_parse_error(
    transport: ScriptedTransport, content: str
) -> None:
    transport.responses = [completion(content)]

    with pytest.raises(OutputParseError):
        await backend(transport).complete(PROMPT, Verdict)
    assert len(transport.requests) == NO_DELAY.max_attempts


async def test_missing_usage_reports_zero(transport: ScriptedTransport) -> None:
    transport.responses = [completion(VERDICT_JSON, usage=False)]

    output = await backend(transport).complete(PROMPT, Verdict)

    assert output.usage == Usage()


async def test_keyless_provider_never_sends_the_openai_key(
    transport: ScriptedTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-secret")
    transport.responses = [completion(VERDICT_JSON)]

    await backend(transport).complete(PROMPT, Verdict)

    assert "sk-openai-secret" not in transport.requests[0].headers["authorization"]


async def test_key_is_read_from_the_provider_env_var(
    transport: ScriptedTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TOGETHER_KEY", "tg-123")
    transport.responses = [completion(VERDICT_JSON)]
    hosted = OpenAIBackend(
        "m",
        provider=Provider("together", "http://together.test/v1", "TOGETHER_KEY", "json_object"),
        http_client=transport.client,
    )

    await hosted.complete(PROMPT, Verdict)

    assert transport.requests[0].headers["authorization"] == "Bearer tg-123"


def test_missing_key_fails_at_construction(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        OpenAIBackend("gpt-4o-mini")


def test_unknown_provider_name_fails_at_construction() -> None:
    with pytest.raises(ValueError, match="no-such-provider"):
        OpenAIBackend("m", provider="no-such-provider")


def test_spec_round_trips_and_holds_no_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")
    original = OpenAIBackend("gpt-4o-mini", api_key="sk-passed-in", params={"seed": 7})

    spec = original.spec()

    assert "sk-" not in spec.model_dump_json()
    assert spec.params["provider"] == "openai"
    assert build(spec).spec() == spec


PAIRS = [
    PromptResponse(id=f"p{n}", prompt=[Message.user("Is 2 + 2 = 4?")], response="Yes.")
    for n in range(3)
]


def classifier(
    transport: ScriptedTransport, model: str = "judge-model", **runtime: Any
) -> Labeler[PromptResponse, Classification]:
    backend = OpenAIBackend(
        model,
        provider=Provider("local", "http://inference.test/v1", None, "json_schema"),
        http_client=transport.client,
        **runtime,
    )
    return Labeler(TextClassifier(backend, ["right", "wrong"]))


@pytest.mark.parametrize("change", [{"timeout": 5.0}, {"retry": RetryPolicy(max_attempts=1)}])
async def test_a_run_resumes_after_a_runtime_change(
    transport: ScriptedTransport, tmp_path: Path, change: dict[str, Any]
) -> None:
    transport.responses = [completion('{"label": "right"}')]
    first = classifier(transport)
    await label_dataset(first, PAIRS, RunDirectory(tmp_path), progress=False)

    resumed = await label_dataset(
        classifier(transport, **change), PAIRS, RunDirectory(tmp_path), progress=False
    )

    assert resumed == RunSummary(skipped=len(PAIRS))
    assert len(transport.requests) == len(PAIRS)
    written = json.loads((tmp_path / "labeler.json").read_text())
    assert ComponentSpec.model_validate(written["spec"]) == first.spec()


async def test_a_model_change_conflicts_with_the_run(
    transport: ScriptedTransport, tmp_path: Path
) -> None:
    transport.responses = [completion('{"label": "right"}')]
    await label_dataset(classifier(transport), PAIRS, RunDirectory(tmp_path), progress=False)

    with pytest.raises(ResumeConflictError):
        await label_dataset(
            classifier(transport, model="other-model"),
            PAIRS,
            RunDirectory(tmp_path),
            progress=False,
        )


@contextmanager
def loopback_server(reply: bytes) -> Iterator[str]:
    """A keep-alive HTTP server on 127.0.0.1 that answers every POST with `reply`."""

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1"
    finally:
        server.shutdown()
        server.server_close()


def test_one_backend_serves_successive_event_loops() -> None:
    with loopback_server(completion(VERDICT_JSON).content) as base_url:
        local = OpenAIBackend("m", provider=Provider("local", base_url, None, "json_schema"))

        outputs = [asyncio.run(local.complete(PROMPT, Verdict)) for _ in range(2)]

    assert [output.value.reason for output in outputs] == ["correct", "correct"]
