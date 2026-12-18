"""Who is calling, and what their role on a team lets them do.

The verifiers that turn a request into a `Principal` (OIDC for people, client-credential
tokens for scripts, pod-bound tokens for pods) arrive with the deployed API. Until one is
configured, `refuse_all` rejects every request, so the API fails closed.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request

from swiftarena.api.errors import Unauthenticated
from swiftarena.api.models.principal import Principal

Authenticate = Callable[[Request], Awaitable[Principal]]


async def refuse_all(request: Request) -> Principal:
    raise Unauthenticated("no authentication is configured, so every request is refused")


async def _caller(request: Request) -> Principal:
    authenticate: Authenticate = request.app.state.authenticate
    return await authenticate(request)


Caller = Annotated[Principal, Depends(_caller)]
