"""The task routes: what a trusted pod calls to read its task and upload its report.

- `GET /v1/tasks/{task}` returns the caller's task.
- `PUT /v1/tasks/{task}/objects/{name}?epoch=<n>` writes `report.json` or an evidence object
  under the task's report key, create-only: 201 when written, 412 when it exists, 409 for
  another epoch, 411 without a length, 413 past the cap, and 400 for a bad name.

`caller` says which task a request comes from. Behind a Unix socket the socket names it,
since each pod's socket is mounted into that pod alone; H.7 resolves pod-bound tokens instead.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse, Response

from swiftarena.errors import ArtifactError, ArtifactExistsError
from swiftarena.harness.artifacts.base import REPORT_MAX_BYTES, ArtifactStore
from swiftarena.harness.executors.base import TaskSpec

router = APIRouter(prefix="/v1/tasks")


def caller(request: Request, task: str) -> TaskSpec:
    """The task this request comes from, which must be the task its path names."""
    own: TaskSpec = request.app.state.task
    if task != own.key.task:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "this caller belongs to another task")
    return own


def store(request: Request) -> ArtifactStore:
    found: ArtifactStore = request.app.state.store
    return found


Caller = Annotated[TaskSpec, Depends(caller)]
Store = Annotated[ArtifactStore, Depends(store)]


@router.get("/{task}")
async def read_task(own: Caller) -> Response:
    return Response(own.model_dump_json(), media_type="application/json")


@router.put("/{task}/objects/{name}", status_code=status.HTTP_201_CREATED)
async def write_object(
    own: Caller, objects: Store, request: Request, name: str, epoch: Annotated[int, Query()]
) -> PlainTextResponse:
    if epoch != own.key.epoch:
        raise HTTPException(status.HTTP_409_CONFLICT, "the epoch is not the task's current one")
    try:
        key = own.key.report() if name == "report.json" else own.key.evidence(name)
    except ValueError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from None
    length = request.headers.get("content-length")
    if length is None or not length.isdigit():
        raise HTTPException(status.HTTP_411_LENGTH_REQUIRED, "send Content-Length")
    cap = REPORT_MAX_BYTES if name == "report.json" else objects.max_bytes
    if int(length) > cap:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, f"the cap is {cap} bytes")
    try:
        await objects.create(key, request.stream())
    except ArtifactExistsError:
        raise HTTPException(status.HTTP_412_PRECONDITION_FAILED, "the object exists") from None
    except ArtifactError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from None
    request.app.state.written.append(key)
    return PlainTextResponse(key, status_code=status.HTTP_201_CREATED)


def task_app(task: TaskSpec, objects: ArtifactStore) -> FastAPI:
    """The task routes for one pod of `task`, with no docs or schema routes."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.task = task
    app.state.store = objects
    app.state.written = []
    app.include_router(router)
    return app
