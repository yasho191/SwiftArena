"""`swiftarena worker run <task> --role <role>`: what each task pod runs.

- `engine` reads `/task/task.json` and becomes the engine process its `secret.engine` names.
- `evaluator` fetches its task over the API socket, waits for its engine to answer, and
  uploads `report.json` under the task's report key.
- `runner` reads `/task/task.json`, runs `secret.kernel`'s command with its output sent to
  files, and prints its report as the one framed line on stdout.

These are the H.2 roles. The supervisor (H.3) takes over the engine role, and the stages of
the ladder replace the evaluator's readiness report and the runner's exit report.
"""

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Literal, TypeVar

import httpx2
from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, ValidationError

from swiftarena.executors.base import API_SOCKET, TASK_FILE
from swiftarena.executors.frame import frame_report
from swiftarena.executors.records import TaskSpec

Role = Literal["engine", "evaluator", "runner"]
TEMPORARY_FAILURE = 75
_POLL_S = 0.5
SecretT = TypeVar("SecretT", bound=BaseModel)


def task_file() -> Path:
    return Path(os.environ.get("SWIFTARENA_TASK_FILE", TASK_FILE))


def api_socket() -> str:
    return os.environ.get("SWIFTARENA_API_SOCKET", API_SOCKET)


def read_task(task_id: str) -> TaskSpec:
    task = TaskSpec.model_validate_json(task_file().read_text(encoding="utf-8"))
    if task.key.task != task_id:
        raise SystemExit(f"{task_file()} holds task {task.key.task}, not {task_id}")
    return task


class Command(BaseModel):
    """A command that a role starts: `secret.engine` or `secret.kernel`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command: list[str] = Field(min_length=1)
    env: dict[str, str] = {}


class EvaluatorSettings(BaseModel):
    """`secret.evaluator`: where the engine answers when it is ready, and how long to wait."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ready_path: str = "/v1/models"
    ready_timeout_s: PositiveFloat | None = None


def _secret(task: TaskSpec, name: str, model: type[SecretT]) -> SecretT:
    try:
        return model.model_validate(task.secret.get(name, {}))
    except ValidationError as error:
        raise SystemExit(f"the task's secret.{name} is not valid: {error}") from None


def engine(task_id: str) -> None:
    """Become the engine process: exec its command, so it gets the container's signals."""
    spec = _secret(read_task(task_id), "engine", Command)
    os.execvpe(spec.command[0], spec.command, {**os.environ, **spec.env})


def runner(task_id: str, scratch: Path = Path("/tmp/runner")) -> int:
    """Run the kernel command with its output in files, then print the framed report."""
    task = read_task(task_id)
    spec = _secret(task, "kernel", Command)
    scratch.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with open(scratch / "stdout.log", "wb") as stdout, open(scratch / "stderr.log", "wb") as stderr:
        try:
            completed = subprocess.run(
                spec.command,
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                env={**os.environ, **spec.env},
                timeout=task.deadline_s,
                check=False,
            )
            exit_code: int | None = completed.returncode
        except subprocess.TimeoutExpired:
            exit_code = None
    report = {
        "task": task.key.task,
        "epoch": task.key.epoch,
        "exit_code": exit_code,
        "seconds": round(time.monotonic() - started, 3),
    }
    sys.stdout.buffer.write(frame_report(json.dumps(report, sort_keys=True).encode()))
    sys.stdout.buffer.flush()
    return 0


async def evaluator(task_id: str) -> int:
    """Wait for the engine to answer, then upload the readiness report; 75 if it can't."""
    started = time.monotonic()
    transport = httpx2.AsyncHTTPTransport(uds=api_socket())
    async with httpx2.AsyncClient(transport=transport, base_url="http://swiftarena") as api:
        response = await api.get(f"/v1/tasks/{task_id}")
        if response.status_code != 200:
            print(f"the task API answered {response.status_code}", file=sys.stderr)
            return TEMPORARY_FAILURE
        task = TaskSpec.model_validate(response.json())
        settings = _secret(task, "evaluator", EvaluatorSettings)
        wait_s = settings.ready_timeout_s or float(task.deadline_s)
        engine_url = os.environ["SWIFTARENA_ENGINE_URL"]
        ready_s = await _wait_for_engine(engine_url + settings.ready_path, started, wait_s)
        report = {
            "task": task.key.task,
            "epoch": task.key.epoch,
            "verdict": "pass" if ready_s is not None else "fail",
            "rule": None if ready_s is not None else "engine.unready",
            "summary": {"engine_ready_s": ready_s},
        }
        uploaded = await api.put(
            f"/v1/tasks/{task_id}/objects/report.json",
            params={"epoch": task.key.epoch},
            content=json.dumps(report, sort_keys=True).encode(),
        )
    if uploaded.status_code not in {201, 412}:
        print(f"the upload answered {uploaded.status_code}: {uploaded.text}", file=sys.stderr)
        return TEMPORARY_FAILURE
    return 0


async def _wait_for_engine(url: str, started: float, wait_s: float) -> float | None:
    async with httpx2.AsyncClient(timeout=5.0) as http:
        while time.monotonic() - started < wait_s:
            try:
                if (await http.get(url)).status_code == 200:
                    return round(time.monotonic() - started, 3)
            except httpx2.TransportError:
                pass
            await asyncio.sleep(_POLL_S)
    return None


def run(task_id: str, role: Role) -> int:
    if role == "engine":
        engine(task_id)
    if role == "runner":
        return runner(task_id)
    return asyncio.run(evaluator(task_id))
