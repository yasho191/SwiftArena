import asyncio
import json
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TypeVar

from pydantic import BaseModel, JsonValue

from swiftannotate.annotators import Annotator
from swiftannotate.backends.base import Backend
from swiftannotate.components import ComponentSpec, RunContext, spec_of
from swiftannotate.connectors import RetryPolicy
from swiftannotate.labeler import LabelRecord
from swiftannotate.sandboxes.base import Limits, OutputCapture, Sandbox
from swiftannotate.stores.base import RecordStore, StoreHeader
from swiftannotate.types import Item, Message, Output, Usage

ItemT = TypeVar("ItemT", bound=Item)
LabelT = TypeVar("LabelT", bound=BaseModel)

NO_DELAY = RetryPolicy(base_delay=0.0)


class ScriptedBackend(Backend):
    """Backend that replays scripted replies in order and repeats the last; strings are raw text."""

    def __init__(
        self,
        replies: Sequence[JsonValue],
        *,
        latency: float = 0.0,
        input_tokens: int = 0,
        output_tokens: int = 0,
        retry: RetryPolicy = NO_DELAY,
    ) -> None:
        if not replies:
            raise ValueError("ScriptedBackend needs at least one reply")
        super().__init__(retry=retry)
        self.replies = list(replies)
        self.latency = float(latency)
        self.usage_per_call = Usage(input_tokens=input_tokens, output_tokens=output_tokens)
        self.calls: list[list[Message]] = []

    async def _complete(
        self, messages: Sequence[Message], output_type: type[BaseModel]
    ) -> Output[str]:
        self.calls.append(list(messages))
        reply = self.replies[min(len(self.calls), len(self.replies)) - 1]
        if self.latency:
            await asyncio.sleep(self.latency)
        return Output(reply if isinstance(reply, str) else json.dumps(reply), self.usage_per_call)

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            replies=self.replies,
            input_tokens=self.usage_per_call.input_tokens,
            output_tokens=self.usage_per_call.output_tokens,
            runtime={"latency": self.latency, "retry": self.retry},
        )


class MemoryStore(RecordStore):
    """A record store in memory; reopen it by opening the same object again."""

    def __init__(self) -> None:
        self.header: StoreHeader | None = None
        self.records: list[LabelRecord] = []

    def spec(self) -> ComponentSpec:
        return spec_of(self)

    async def _claim(self, header: StoreHeader) -> StoreHeader:
        if self.header is None:
            self.header = header
        return self.header

    async def _records(self) -> AsyncIterator[LabelRecord]:
        for record in list(self.records):
            yield record

    async def _append(self, record: LabelRecord) -> None:
        self.records.append(record)


@dataclass(frozen=True)
class ScriptedResult:
    """What a scripted command does: write its output, run for `seconds`, then exit."""

    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""
    seconds: float = 0.0

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            exit_code=self.exit_code,
            stdout=self.stdout,
            stderr=self.stderr,
            seconds=float(self.seconds),
        )


@dataclass
class ScriptedSession:
    """What one scripted session received, and whether it was destroyed."""

    id: str
    image: str
    limits: Limits
    files: dict[str, bytes] = field(default_factory=dict)
    commands: list[tuple[list[str], bytes]] = field(default_factory=list)
    destroyed: bool = False


class ScriptedSandbox(Sandbox):
    """Sandbox that runs nothing: commands replay scripted results in order and repeat the last."""

    timeout_grace_s = 0.0

    def __init__(
        self,
        results: Sequence[ScriptedResult],
        *,
        max_sessions: int = 4,
        retry: RetryPolicy = NO_DELAY,
    ) -> None:
        if not results:
            raise ValueError("ScriptedSandbox needs at least one result")
        super().__init__(max_sessions=max_sessions, retry=retry)
        self.results = list(results)
        self.sessions: list[ScriptedSession] = []
        self.peak_sessions = 0
        self._live = 0
        self._commands = 0

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            results=self.results,
            runtime={"max_sessions": self.max_sessions, "retry": self.retry},
        )

    async def _create(self, image: str, limits: Limits) -> str:
        session = ScriptedSession(str(len(self.sessions)), image, limits)
        self.sessions.append(session)
        self._live += 1
        self.peak_sessions = max(self.peak_sessions, self._live)
        return session.id

    async def _write(self, session: str, files: Mapping[str, bytes]) -> None:
        self.sessions[int(session)].files.update(files)

    async def _exec(
        self,
        session: str,
        command: Sequence[str],
        stdin: bytes,
        stdout: OutputCapture,
        stderr: OutputCapture,
    ) -> int:
        self.sessions[int(session)].commands.append((list(command), stdin))
        self._commands += 1
        result = self.results[min(self._commands, len(self.results)) - 1]
        stdout.write(result.stdout.encode())
        stderr.write(result.stderr.encode())
        await asyncio.sleep(result.seconds)
        return result.exit_code

    async def _destroy(self, session: str) -> None:
        self.sessions[int(session)].destroyed = True
        self._live -= 1


async def assert_deterministic(judge: Annotator[ItemT, LabelT], items: Iterable[ItemT]) -> None:
    """Annotate every item twice and fail if any label differs."""
    differing = []
    for item in items:
        first = await judge.annotate(item, RunContext(item.id))
        second = await judge.annotate(item, RunContext(item.id))
        if first.value != second.value:
            differing.append(item.id)
    if differing:
        raise AssertionError(f"{type(judge).__name__} changed its label for items {differing}")
