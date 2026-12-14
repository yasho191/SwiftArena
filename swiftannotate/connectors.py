import asyncio
import random
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from typing import Generic, TypeVar
from weakref import WeakKeyDictionary

from swiftannotate.components import ComponentSpec, spec_of

ClientT = TypeVar("ClientT")


@dataclass(frozen=True)
class RetryPolicy:
    """Exponential backoff with full jitter for errors whose `retryable` is true."""

    max_attempts: int = 4
    base_delay: float = 1.0
    max_delay: float = 30.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")

    def delay(self, attempt: int) -> float:
        """Seconds to wait after failed attempt number `attempt`, counting from 1."""
        return random.uniform(0.0, min(self.max_delay, self.base_delay * 2 ** (attempt - 1)))

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            max_attempts=self.max_attempts,
            base_delay=float(self.base_delay),
            max_delay=float(self.max_delay),
        )


DEFAULT_RETRY = RetryPolicy()


class PerLoop(Generic[ClientT]):
    """A client per event loop, opened on first use and closed when `asyncio.run` ends the loop."""

    def __init__(
        self,
        open: Callable[[], ClientT],
        close: Callable[[ClientT], Awaitable[object]] | None = None,
    ) -> None:
        self._open = open
        self._close = close
        self._clients: WeakKeyDictionary[
            asyncio.AbstractEventLoop, tuple[ClientT, AsyncGenerator[None]]
        ] = WeakKeyDictionary()

    async def get(self) -> ClientT:
        """The running loop's client."""
        # Pooled connections belong to the loop that opened them; a client reused on a second
        # `asyncio.run` fails with "Event loop is closed".
        loop = asyncio.get_running_loop()
        if loop not in self._clients:
            client = self._open()
            lifetime = self._closed_at_loop_shutdown(client)
            await anext(lifetime)
            self._clients[loop] = (client, lifetime)
        return self._clients[loop][0]

    async def _closed_at_loop_shutdown(self, client: ClientT) -> AsyncGenerator[None]:
        # `asyncio.run` finalizes live async generators before it closes the loop, so this
        # `finally` closes the client while its loop can still run.
        try:
            yield
        finally:
            if self._close is not None:
                await self._close(client)
