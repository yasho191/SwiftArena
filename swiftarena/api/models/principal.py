"""Who is calling: a person, a client such as a script, or a task's pod, and its roles."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from swiftarena.api.errors import Forbidden
from swiftarena.records import TeamId

Role = Literal["viewer", "member", "admin"]
_RANK: dict[Role, int] = {"viewer": 1, "member": 2, "admin": 3}


class Principal(BaseModel):
    """An authenticated caller: a person, a client such as a script, or a task's pod.

    `roles` are per team. A client also carries the scopes its token grants, and every
    action needs both the role and, for a client, the scope.
    """

    model_config = ConfigDict(frozen=True)

    subject: str
    kind: Literal["person", "client", "pod"]
    roles: dict[TeamId, Role] = {}
    scopes: frozenset[str] | None = None

    def can(self, team: TeamId, role: Role, scope: str) -> bool:
        held = self.roles.get(team)
        if held is None or _RANK[held] < _RANK[role]:
            return False
        if role != "viewer" and self.kind == "pod":
            return False
        return self.scopes is None or scope in self.scopes

    def require(self, team: TeamId, role: Role, scope: str) -> None:
        if not self.can(team, role, scope):
            raise Forbidden(f"{scope} on team {team} needs the {role} role")

    def require_scope(self, scope: str, *, write: bool) -> None:
        """For what no team owns, such as evaluators: anyone may read; pods never write."""
        if write and self.kind == "pod":
            raise Forbidden(f"{scope}: a task's pod may not change this")
        if self.scopes is not None and scope not in self.scopes:
            raise Forbidden(f"{scope}: the caller's token doesn't grant it")

    def readable(self) -> list[TeamId]:
        """The teams whose campaigns this caller may read."""
        return sorted(team for team in self.roles if self.can(team, "viewer", "campaigns:read"))
