"""ScriptedSandbox, which runs nothing and replays ScriptedResults."""

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from swiftarena.components import ComponentSpec, spec_of
from swiftarena.connectors import RetryPolicy
from swiftarena.sandboxes.base import Limits, OutputCapture, Sandbox

NO_DELAY = RetryPolicy(base_delay=0.0)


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
