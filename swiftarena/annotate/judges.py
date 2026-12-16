import asyncio
import inspect
import multiprocessing
from collections.abc import Callable, Mapping
from concurrent.futures import ProcessPoolExecutor
from functools import cache
from typing import Any, Generic, Literal, TypeAlias, TypeVar

from pydantic import JsonValue

from swiftarena.annotate.annotators import Annotator, Feedback, RunContext, Score
from swiftarena.components import ComponentSpec, build, import_path, resolve
from swiftarena.types import Item, Output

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
        run_in: RunIn = "thread",
        options: Mapping[str, JsonValue] | None = None,
        check_options: Callable[..., None] | None = None,
    ) -> None:
        self.function = function
        self.version = version
        self.run_in = run_in
        self.options = dict(options or {})
        self.check_options = check_options
        bound = inspect.signature(function).bind(None, **self.options)
        bound.apply_defaults()
        self._options_with_defaults = dict(list(bound.arguments.items())[1:])
        # A judge fresh from @code_judge can need options to be valid, so it's checked when used.
        if self.options:
            self._check_options()

    def with_options(self, **options: JsonValue) -> "CodeJudge[ItemT]":
        """This judge with `options` passed to its function as keyword arguments."""
        return CodeJudge(
            self.function,
            version=self.version,
            run_in=self.run_in,
            options={**self.options, **options},
            check_options=self.check_options,
        )

    def __call__(self, item: ItemT) -> Score:
        self._check_options()
        return self.function(item, **self.options)

    async def annotate(
        self, item: ItemT, ctx: RunContext, feedback: Feedback[Score] | None = None
    ) -> Output[Score]:
        if self.run_in == "process":
            loop = asyncio.get_running_loop()
            return Output(await loop.run_in_executor(_process_pool(), self, item))
        return Output(await asyncio.to_thread(self, item))

    def spec(self) -> ComponentSpec:
        """The spec that rebuilds this judge; `TypeError` if no `@code_judge` declares it."""
        function = import_path(self.function)
        _declared(function)
        self._check_options()
        return ComponentSpec(
            type="code_judge",
            version=self.version,
            params={"function": function, "options": self.options},
            runtime={"run_in": self.run_in},
        )

    def __reduce__(self) -> tuple[Any, ...]:
        return build, (self.spec(),)

    def _check_options(self) -> None:
        if self.check_options is not None:
            self.check_options(**self._options_with_defaults)


def code_judge(
    *, version: str, run_in: RunIn = "thread", check_options: Callable[..., None] | None = None
) -> Callable[[Callable[[ItemT], Score]], CodeJudge[ItemT]]:
    """Wrap a module-level function from item to `Score` in a `CodeJudge`."""

    def wrap(function: Callable[[ItemT], Score]) -> CodeJudge[ItemT]:
        return CodeJudge(function, version=version, run_in=run_in, check_options=check_options)

    return wrap


def load_code_judge(
    function: str, options: Mapping[str, JsonValue], run_in: RunIn | None = None
) -> CodeJudge[Any]:
    judge = _declared(function)
    return CodeJudge(
        judge.function,
        version=judge.version,
        run_in=run_in or judge.run_in,
        options={**judge.options, **options},
        check_options=judge.check_options,
    )


def _declared(path: str) -> CodeJudge[Any]:
    """The `@code_judge` at `path`, the one place a judge's version is declared."""
    try:
        judge = resolve(path)
    except (ImportError, AttributeError):
        judge = None
    if not isinstance(judge, CodeJudge):
        raise TypeError(
            f"{path} is not a @code_judge, so no spec can rebuild this judge; decorate "
            "the module-level function with @code_judge(version=...) instead"
        )
    return judge


@cache
def _process_pool() -> ProcessPoolExecutor:
    # Spawn, because forking a process that runs threads can deadlock.
    return ProcessPoolExecutor(mp_context=multiprocessing.get_context("spawn"))
