import json
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from records import engine_task

from swiftarena.executors import TaskSpec
from swiftarena.worker import TEMPORARY_FAILURE, evaluator


def write_task(tmp_path: Path, task: TaskSpec, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "task.json"
    path.write_text(task.model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("SWIFTARENA_TASK_FILE", str(path))


def with_secret(task: TaskSpec, **secret: object) -> TaskSpec:
    return task.model_copy(update={"secret": secret})


class Loopback:
    """A loopback HTTP server for one test: an engine that becomes ready, and a bucket that
    takes create-only PUTs."""

    def __init__(self, ready_after: int = 2, put_status: int | None = None) -> None:
        self.ready_after = ready_after
        self.put_status = put_status
        self.get_delay_s = 0.0
        self.redirect_to: str | None = None
        self.gets = 0
        self.objects: dict[str, bytes] = {}
        self.headers: list[dict[str, str]] = []
        loopback = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None:
                pass

            def do_GET(self) -> None:
                loopback.gets += 1
                time.sleep(loopback.get_delay_s)
                if loopback.redirect_to is not None and self.path != "/ready":
                    self.redirect(loopback.redirect_to + "/ready")
                    return
                self.send_response(200 if loopback.gets > loopback.ready_after else 503)
                self.send_header("content-length", "0")
                self.end_headers()

            def redirect(self, location: str) -> None:
                self.send_response(307)
                self.send_header("location", location)
                self.send_header("content-length", "0")
                self.end_headers()

            def do_PUT(self) -> None:
                body = self.rfile.read(int(self.headers["content-length"]))
                loopback.headers.append(dict(self.headers))
                if loopback.redirect_to is not None:
                    self.redirect(loopback.redirect_to + self.path)
                    return
                if loopback.put_status is not None:
                    status = loopback.put_status
                elif self.path in loopback.objects and self.headers.get("If-None-Match") == "*":
                    status = 412
                else:
                    loopback.objects[self.path] = body
                    status = 200
                self.send_response(status)
                self.send_header("content-length", "0")
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def __enter__(self) -> "Loopback":
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def loopback(monkeypatch: pytest.MonkeyPatch) -> Iterator[Loopback]:
    monkeypatch.setattr("swiftarena.worker._POLL_S", 0.01)
    with Loopback() as server:
        monkeypatch.setattr("swiftarena.worker.engine_url", lambda _task: server.url)
        yield server


def evaluator_task(url: str, **settings: object) -> TaskSpec:
    return with_secret(
        engine_task(), evaluator={"uploads": {"report.json": f"{url}/report.json"}, **settings}
    )


def test_a_worker_refuses_another_tasks_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_task(tmp_path, evaluator_task("https://s3.example"), monkeypatch)

    with pytest.raises(SystemExit, match="not"):
        evaluator("f" * 64)


def test_the_experiment_role_becomes_the_engine_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = "import os; print(os.environ['ENGINE_FLAG'], os.getpid())"
    task = with_secret(
        engine_task(),
        experiment={"command": [sys.executable, "-c", script], "env": {"ENGINE_FLAG": "on"}},
    )
    write_task(tmp_path, task, monkeypatch)
    worker = [sys.executable, "-m", "swiftarena.cli", "worker", "run", task.key.task]

    probe = subprocess.Popen([*worker, "--role", "experiment"], stdout=subprocess.PIPE, text=True)
    output, _ = probe.communicate(timeout=60)

    assert output.split() == ["on", str(probe.pid)]


def test_the_evaluator_uploads_its_report_create_only_once_the_engine_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loopback: Loopback
) -> None:
    write_task(tmp_path, evaluator_task(loopback.url), monkeypatch)

    assert evaluator(engine_task().key.task) == 0

    report = json.loads(loopback.objects["/report.json"])
    assert (report["verdict"], report["rule"]) == ("pass", None)
    assert report["summary"]["engine_ready_s"] >= 0
    assert loopback.gets == 3
    assert loopback.headers[0]["If-None-Match"] == "*"


def test_a_repeated_upload_is_success_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loopback: Loopback
) -> None:
    write_task(tmp_path, evaluator_task(loopback.url), monkeypatch)
    assert evaluator(engine_task().key.task) == 0
    first = loopback.objects["/report.json"]

    assert evaluator(engine_task().key.task) == 0

    assert loopback.objects["/report.json"] == first
    assert len(loopback.headers) == 2


def test_an_engine_that_never_answers_fails_the_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loopback: Loopback
) -> None:
    loopback.ready_after = 10**9
    write_task(tmp_path, evaluator_task(loopback.url, ready_timeout_s=0.2), monkeypatch)

    assert evaluator(engine_task().key.task) == 0

    report = json.loads(loopback.objects["/report.json"])
    assert (report["verdict"], report["rule"]) == ("fail", "engine.unready")


def test_a_refused_upload_asks_for_a_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loopback: Loopback
) -> None:
    loopback.put_status = 403
    write_task(tmp_path, evaluator_task(loopback.url), monkeypatch)

    assert evaluator(engine_task().key.task) == TEMPORARY_FAILURE


@pytest.mark.parametrize(
    "uploads",
    [{}, {"evidence.jsonl": "https://s3.example/e"}, {"report.json": "file:///etc/passwd"}],
)
def test_the_evaluator_needs_a_presigned_url_for_its_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, uploads: dict[str, str]
) -> None:
    secret = {"uploads": uploads, "ready_timeout_s": 0.1}
    write_task(tmp_path, with_secret(engine_task(), evaluator=secret), monkeypatch)

    with pytest.raises(SystemExit):
        evaluator(engine_task().key.task)


def test_the_engine_url_names_the_experiment_pod_under_its_jobset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from swiftarena.worker import engine_url

    monkeypatch.setenv("SWIFTARENA_ENGINE_URL", "http://elsewhere:1")
    task = engine_task()

    assert engine_url(task) == f"http://{task.name}-experiment-0-0.{task.name}:8000"


def test_an_engine_that_redirects_is_not_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loopback: Loopback
) -> None:
    loopback.ready_after = 0
    with Loopback(ready_after=0) as elsewhere:
        loopback.redirect_to = elsewhere.url
        write_task(tmp_path, evaluator_task(elsewhere.url, ready_timeout_s=0.2), monkeypatch)

        assert evaluator(engine_task().key.task) == 0

    report = json.loads(elsewhere.objects["/report.json"])
    assert (report["verdict"], report["rule"]) == ("fail", "engine.unready")
    assert elsewhere.gets == 0


def test_an_upload_that_redirects_asks_for_a_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loopback: Loopback
) -> None:
    with Loopback() as elsewhere:
        upload_to = Loopback()
        upload_to.redirect_to = elsewhere.url
        with upload_to:
            write_task(tmp_path, evaluator_task(upload_to.url), monkeypatch)

            assert evaluator(engine_task().key.task) == TEMPORARY_FAILURE

        assert elsewhere.objects == {}


def test_the_worker_ignores_a_proxy_in_its_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loopback: Loopback
) -> None:
    for name in ("http_proxy", "HTTP_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    write_task(tmp_path, evaluator_task(loopback.url, ready_timeout_s=5), monkeypatch)

    assert evaluator(engine_task().key.task) == 0
    assert json.loads(loopback.objects["/report.json"])["verdict"] == "pass"


def test_a_hanging_engine_is_given_up_on_at_the_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loopback: Loopback
) -> None:
    loopback.get_delay_s = 3.0
    write_task(tmp_path, evaluator_task(loopback.url, ready_timeout_s=0.3), monkeypatch)
    started = time.monotonic()

    assert evaluator(engine_task().key.task) == 0

    assert time.monotonic() - started < 2.0
    report = json.loads(loopback.objects["/report.json"])
    assert report["verdict"] == "fail"
