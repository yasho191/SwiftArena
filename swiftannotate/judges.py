"""Judges are annotators whose label is a `Score`. Code judges wrap plain functions."""

import asyncio
import inspect
import multiprocessing
from collections.abc import Callable, Mapping
from concurrent.futures import ProcessPoolExecutor
from functools import cache
from typing import Any, Generic, Literal, TypeAlias, TypeVar

from pydantic import JsonValue

from swiftannotate.annotators import Annotator, Feedback
from swiftannotate.components import ComponentSpec, RunContext, resolve
from swiftannotate.types import Item, Output, Score

ItemT = TypeVar("ItemT", bound=Item)
RunIn = Literal["thread", "process"]

Judge: TypeAlias = Annotator[ItemT, Score]


class CodeJudge(Generic[ItemT]):
    """A deterministic judge that runs a function from item to `Score` off the event loop."""

    label_type: type[Score] = Score
    deterministic = True

    def __init__(
        self,
        function: Callable[..., Score],
        *,
        version: str,
        name: str | None = None,
        run_in: RunIn = "thread",
        options: Mapping[str, JsonValue] | None = None,
    ) -> None:
        self.function = function
        self.version = version
        self.name = name or function.__name__
        self.run_in = run_in
        self.options = dict(options or {})
        inspect.signature(function).bind(None, **self.options)

    def with_options(self, **options: JsonValue) -> "CodeJudge[ItemT]":
        """This judge with `options` passed to its function as keyword arguments."""
        return CodeJudge(
            self.function,
            version=self.version,
            name=self.name,
            run_in=self.run_in,
            options={**self.options, **options},
        )

    def __call__(self, item: ItemT) -> Score:
        return self.function(item, **self.options)

    async def annotate(
        self, item: ItemT, ctx: RunContext, feedback: Feedback[Score] | None = None
    ) -> Output[Score]:
        if self.run_in == "process":
            loop = asyncio.get_running_loop()
            return Output(await loop.run_in_executor(_process_pool(), self, item))
        return Output(await asyncio.to_thread(self, item))

    def spec(self) -> ComponentSpec:
        return ComponentSpec(
            type="code_judge",
            params={
                "function": _path(self.function),
                "version": self.version,
                "options": self.options,
            },
        )

    def __reduce__(self) -> tuple[Any, ...]:
        return load_code_judge, (_path(self.function), self.version, self.options)


def code_judge(
    *, version: str, name: str | None = None, run_in: RunIn = "thread"
) -> Callable[[Callable[[ItemT], Score]], CodeJudge[ItemT]]:
    """Wrap a module-level function from item to `Score` in a `CodeJudge`."""

    def wrap(function: Callable[[ItemT], Score]) -> CodeJudge[ItemT]:
        return CodeJudge(function, version=version, name=name, run_in=run_in)

    return wrap


def load_code_judge(
    function: str, version: str, options: Mapping[str, JsonValue]
) -> CodeJudge[Any]:
    """The `@code_judge` at import path `function`, checked against `version`."""
    judge = resolve(function)
    if not isinstance(judge, CodeJudge):
        raise TypeError(f"{function} is not a @code_judge")
    if judge.version != version:
        raise ValueError(f"{function} is version {judge.version!r}, the spec has {version!r}")
    return judge.with_options(**options)


def _path(function: Callable[..., Score]) -> str:
    return f"{function.__module__}:{function.__qualname__}"


@cache
def _process_pool() -> ProcessPoolExecutor:
    # Spawn, because forking a process that runs threads can deadlock.
    return ProcessPoolExecutor(mp_context=multiprocessing.get_context("spawn"))
