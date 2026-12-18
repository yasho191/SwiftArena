"""What the evaluator routes need from storage, and an implementation that keeps it in memory."""

import hashlib
import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime

from swiftarena.api.errors import AlreadyExists, IdempotencyConflict, InUse, NotFound
from swiftarena.api.models.common import Page
from swiftarena.api.models.evaluators import Evaluator, EvaluatorCreate
from swiftarena.api.services.paging import decode_cursor, encode_cursor
from swiftarena.evaluators.records import DEFAULT_EVALUATOR

_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
BUILT_IN = (Evaluator(**dict(DEFAULT_EVALUATOR), created_by=None, created_at=None),)


class EvaluatorService(ABC):
    """Evaluator storage behind the routes: create, read, list, and delete; never change."""

    @abstractmethod
    async def create(
        self, body: EvaluatorCreate, *, caller: str, idempotency_key: str | None
    ) -> Evaluator:
        """A new evaluator; the same key and body from the same caller return the first."""

    @abstractmethod
    async def get(self, name: str) -> Evaluator: ...

    @abstractmethod
    async def list(self, *, cursor: str | None, limit: int) -> Page[Evaluator]:
        """Every evaluator, by name."""

    @abstractmethod
    async def delete(self, name: str) -> None:
        """Remove an evaluator; the routes first check that no campaign names it."""


class MemoryEvaluatorService(EvaluatorService):
    """Evaluators in a dict, for tests and for a single process; starts with the built-ins."""

    def __init__(self, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.now = now
        self.evaluators: dict[str, Evaluator] = {e.name: e for e in BUILT_IN}
        self._idempotent: dict[tuple[str, str], tuple[str, str]] = {}

    async def create(
        self, body: EvaluatorCreate, *, caller: str, idempotency_key: str | None
    ) -> Evaluator:
        digest = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
        if idempotency_key is not None:
            seen = self._idempotent.get((caller, idempotency_key))
            if seen is not None:
                if seen[0] != digest:
                    raise IdempotencyConflict(
                        f"Idempotency-Key {idempotency_key!r} created another evaluator"
                    )
                return self.evaluators[seen[1]]
        if body.name in self.evaluators:
            raise AlreadyExists(
                f"an evaluator named {body.name!r} exists, and evaluators never change; "
                "create one with another name"
            )
        evaluator = Evaluator(**dict(body), created_by=caller, created_at=self.now())
        self.evaluators[evaluator.name] = evaluator
        if idempotency_key is not None:
            self._idempotent[(caller, idempotency_key)] = (digest, evaluator.name)
        return evaluator

    async def get(self, name: str) -> Evaluator:
        evaluator = self.evaluators.get(name)
        if evaluator is None:
            raise NotFound(f"no evaluator {name}")
        return evaluator

    async def list(self, *, cursor: str | None, limit: int) -> Page[Evaluator]:
        after = decode_cursor(cursor, _NAME) if cursor else ""
        chosen = [e for name, e in sorted(self.evaluators.items()) if name > after]
        page, more = chosen[:limit], len(chosen) > limit
        return Page[Evaluator](
            items=page, next_cursor=encode_cursor(page[-1].name) if more else None
        )

    async def delete(self, name: str) -> None:
        await self.get(name)
        if any(name == built_in.name for built_in in BUILT_IN):
            raise InUse(f"{name} is built in: every campaign that names no evaluator uses it")
        del self.evaluators[name]
