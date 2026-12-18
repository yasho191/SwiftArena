"""`swiftarena worker run <task> --role <role>`: what each task pod runs.

Every pod reads its task from `/task/task.json`, its own Secret, which holds only its own part
of the task's secret.

- `experiment` becomes the engine process its `secret.experiment` names, serving the
  candidate's image. The pod has no network beyond its evaluator.
- `evaluator` waits for the experiment pod's engine to answer, then uploads `report.json` to
  the presigned URL its `secret.evaluator.uploads` holds. It reaches nothing else: no API, no
  AWS credential.

These roles carry the reports; the supervisor (H.3) and the stages of the ladder fill them in.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, ValidationError

from swiftarena.executors.base import ENGINE_PORT
from swiftarena.executors.records import TaskSpec

Role = Literal["experiment", "evaluator"]
TASK_FILE = "/task/task.json"
# The exit status that asks the scheduler to retry the task: EX_TEMPFAIL.
TEMPORARY_FAILURE = 75
_POLL_S = 0.5
_HTTP_TIMEOUT_S = 10.0
SecretT = TypeVar("SecretT", bound=BaseModel)


def task_file() -> Path:
    return Path(os.environ.get("SWIFTARENA_TASK_FILE", TASK_FILE))


def read_task(task_id: str) -> TaskSpec:
    task = TaskSpec.model_validate_json(task_file().read_text(encoding="utf-8"))
    if task.key.task != task_id:
        raise SystemExit(f"{task_file()} holds task {task.key.task}, not {task_id}")
    return task


def engine_url(task: TaskSpec) -> str:
    """The experiment pod's address: JobSet names it `<jobset>-<job>-0-0` under its subdomain."""
    return f"http://{task.name}-experiment-0-0.{task.name}:{ENGINE_PORT}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_: object) -> None:
        return None


def _open(request: urllib.request.Request | str, timeout: float) -> Any:
    """Open with no proxy from the environment and no redirects: a request goes only where its
    URL says, and a 3xx is an answer, not a new destination."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    return opener.open(request, timeout=timeout)


class Command(BaseModel):
    """The command the experiment role becomes: `secret.experiment`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command: list[str] = Field(min_length=1)
    env: dict[str, str] = {}


class EvaluatorSettings(BaseModel):
    """`secret.evaluator`: where the engine answers when it is ready, how long to wait, and the
    presigned URLs the scheduler made for this attempt's objects, by name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ready_path: str = "/v1/models"
    ready_timeout_s: PositiveFloat | None = None
    uploads: dict[str, Annotated[str, Field(pattern=r"^https?://")]] = Field(min_length=1)


def _secret(task: TaskSpec, name: str, model: type[SecretT]) -> SecretT:
    try:
        return model.model_validate(task.secret.get(name, {}))
    except ValidationError as error:
        raise SystemExit(f"the task's secret.{name} is not valid: {error}") from None


def experiment(task_id: str) -> None:
    """Become the engine process: exec its command, so it gets the container's signals."""
    spec = _secret(read_task(task_id), "experiment", Command)
    os.execvpe(spec.command[0], spec.command, {**os.environ, **spec.env})


def evaluator(task_id: str) -> int:
    """Wait for the engine to answer, then upload the readiness report; 75 if it can't."""
    started = time.monotonic()
    task = read_task(task_id)
    settings = _secret(task, "evaluator", EvaluatorSettings)
    url = settings.uploads.get("report.json")
    if url is None:
        raise SystemExit("the task's secret.evaluator.uploads holds no report.json")
    wait_s = settings.ready_timeout_s or float(task.deadline_s)
    ready_s = _wait_for_engine(engine_url(task) + settings.ready_path, started, wait_s)
    report = {
        "task": task.key.task,
        "epoch": task.key.epoch,
        "verdict": "pass" if ready_s is not None else "fail",
        "rule": None if ready_s is not None else "engine.unready",
        "summary": {"engine_ready_s": ready_s},
    }
    return upload(url, json.dumps(report, sort_keys=True).encode())


def upload(url: str, body: bytes) -> int:
    """PUT `body` to a presigned URL, create-only; a 412 means an earlier attempt of this same
    upload already wrote it, which is success."""
    request = urllib.request.Request(url, data=body, method="PUT", headers={"If-None-Match": "*"})
    try:
        with _open(request, _HTTP_TIMEOUT_S):
            return 0
    except urllib.error.HTTPError as error:
        if error.code == 412:
            return 0
        print(f"the upload answered {error.code}: {error.read()[:500]!r}", file=sys.stderr)
    except OSError as error:
        print(f"the upload failed: {error}", file=sys.stderr)
    return TEMPORARY_FAILURE


def _wait_for_engine(url: str, started: float, wait_s: float) -> float | None:
    while (remaining := wait_s - (time.monotonic() - started)) > 0:
        try:
            with _open(url, min(_HTTP_TIMEOUT_S, remaining)) as response:
                if response.status == 200:
                    return round(time.monotonic() - started, 3)
        except OSError:
            pass
        time.sleep(_POLL_S)
    return None


def run(task_id: str, role: Role) -> int:
    if role == "experiment":
        experiment(task_id)
    return evaluator(task_id)
