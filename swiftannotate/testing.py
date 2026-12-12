"""Offline test doubles for components."""

import asyncio
import json
from collections.abc import Sequence

from pydantic import BaseModel, JsonValue

from swiftannotate.backends.base import Backend, RetryPolicy
from swiftannotate.components import ComponentSpec, spec_of
from swiftannotate.types import Message, Output, Usage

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
            latency=self.latency,
            input_tokens=self.usage_per_call.input_tokens,
            output_tokens=self.usage_per_call.output_tokens,
            retry=self.retry,
        )
