# API

`swiftarena.api` is the layer above the harness: the harness never imports it,
and the core imports neither. It serves two route groups: the campaign routes,
for people and clients, and the task routes, for a task's trusted pods.

The contract is the generated OpenAPI schema, committed as
[`openapi.json`](openapi.json). A test fails when the API changes without it, so
regenerate it with `python scripts/render_golden.py` and review the diff. Every
error is an RFC 9457 problem, `application/problem+json`, whose `errors` name
the fields at fault.

| Route | Does |
|---|---|
| `POST /v1/campaigns` | create a draft from `campaign.yaml`; takes `Idempotency-Key` |
| `GET /v1/campaigns` | list the caller's campaigns; `team`, `state`, `cursor`, `limit` |
| `GET /v1/campaigns/{id}` | read one, with its `ETag` |
| `PATCH /v1/campaigns/{id}` | revise; needs `If-Match`; after draft, only `name` and `budget` |
| `POST /v1/campaigns/{id}/start`, `pause`, `resume`, `stop` | move it through its states |

::: swiftarena.api

::: swiftarena.api.models

::: swiftarena.api.auth

::: swiftarena.api.errors

::: swiftarena.api.services.campaigns

::: swiftarena.api.routes.campaigns

::: swiftarena.api.routes.tasks

::: swiftarena.api.sockets
