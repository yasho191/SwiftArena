# Connectors

A connector talks to a system outside the process: a model provider, a dataset
location, a record store, a sandbox, or a deploy target. Each kind is a family
with one abstract base. The base owns retries, validation, the fingerprint
check, and security gates. A new integration subclasses the base and writes only
its hooks.

Follow the five steps in [Adding an integration](design.md#adding-an-integration)
to add one. This page gives you the code to start from: a skeleton for each
family, with its test module. The docs tests run every skeleton and its tests,
so the skeletons can't drift from the bases.

[Connectors](design.md#connectors) in the design lists
each family's template and hooks. The
[connector diagram](architecture.md#every-connector-fills-in-the-same-template)
shows them side by side.

## Backend

`LiteLLMBackend` reaches every provider that LiteLLM supports, so write a
backend only for an API that LiteLLM doesn't reach. A backend makes one model
call. Write `_complete` and `spec()`:

- `_complete` sends the messages and returns the reply text, which the base
  parses as `output_type`, and the tokens the call spent. It makes one attempt.
  The base retries it.
- Map each provider error into the shared tree. Raise `TransientBackendError`
  when a repeat can succeed, such as a 429, a 5xx, or a dropped connection.
  Raise `BackendError` otherwise.
- Open the HTTP client through `PerLoop`, so each event loop gets its own.
  When the caller passes a client, the caller closes it.
- Put arguments that can change a label in the spec's params, and timeouts and
  retries in its runtime. Store the name of the key's environment variable,
  never the key.

This skeleton reaches a made-up API that answers `POST /generate` with the reply
text and its token counts:

```python
import os
from collections.abc import Sequence

import httpx2
from pydantic import BaseModel

from swiftarena import (
    Backend,
    BackendError,
    ComponentSpec,
    Message,
    Output,
    PerLoop,
    RetryPolicy,
    TransientBackendError,
    Usage,
)
from swiftarena.components import spec_of

TRANSIENT_STATUS = {408, 409, 429}


class GenerateBackend(Backend):
    """Backend for an API that answers `POST /generate` with reply text and token counts."""

    def __init__(
        self,
        model: str,
        *,
        base_url: str,
        api_key_env: str = "GENERATE_API_KEY",
        timeout: float = 60.0,
        http_client: httpx2.AsyncClient | None = None,
        retry: RetryPolicy = RetryPolicy(),
    ) -> None:
        super().__init__(retry=retry)
        if not os.environ.get(api_key_env):
            raise ValueError(f"set {api_key_env}")
        self.model = model
        self.base_url = base_url
        self.api_key_env = api_key_env
        self.timeout = timeout
        self._client = PerLoop(
            lambda: http_client or httpx2.AsyncClient(),
            close=None if http_client else httpx2.AsyncClient.aclose,
        )

    async def _complete(
        self, messages: Sequence[Message], output_type: type[BaseModel]
    ) -> Output[str]:
        body = {
            "model": self.model,
            "messages": [message.model_dump(mode="json") for message in messages],
            "json_schema": output_type.model_json_schema(),
        }
        headers = {"Authorization": f"Bearer {os.environ[self.api_key_env]}"}
        try:
            client = await self._client.get()
            response = await client.post(
                f"{self.base_url}/generate", json=body, headers=headers, timeout=self.timeout
            )
            response.raise_for_status()
        except httpx2.HTTPStatusError as error:
            status = error.response.status_code
            transient = status in TRANSIENT_STATUS or status >= 500
            raise (TransientBackendError if transient else BackendError)(str(error)) from error
        except httpx2.TransportError as error:
            raise TransientBackendError(str(error)) from error
        reply = response.json()
        usage = Usage(input_tokens=reply["input_tokens"], output_tokens=reply["output_tokens"])
        return Output(reply["text"], usage)

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            model=self.model,
            base_url=self.base_url,
            api_key_env=self.api_key_env,
            runtime={"timeout": self.timeout, "retry": self.retry},
        )
```

Its test module subclasses `BackendContract`, the provider contract suite. The
`connector` fixture returns a function that makes a backend with retries off.
Given a fault, the function makes one that sends `REJECTED_KEY` instead of the
key, or one whose endpoint refuses connections. The suite checks that a reply
follows the output schema and reports its tokens, that the rejected key raises
an error that isn't retried, that the refused connection raises one that is,
and that the spec rebuilds the backend without the key. Here the API runs in
memory behind a mock transport, so the suite runs offline. Point the same
fixture at the real API, mark the class `live`, and it runs there too:

```python
import os
from collections.abc import AsyncIterator

import httpx2
import pytest

from swiftarena import RetryPolicy
from swiftarena.testing.contracts import BackendContract
from swiftarena.testing.contracts.backend import REJECTED_KEY, Fault, Grade, MakeBackend, Review

REVIEW = Review(verdict="correct", grade=Grade(score=1.0, reason="2 + 2 is 4"), confident=True)


def generate_api(request: httpx2.Request) -> httpx2.Response:
    """The API in memory: on generate.test, it answers the right key with a review."""
    if request.url.host != "generate.test":
        raise httpx2.ConnectError("connection refused", request=request)
    if request.headers["authorization"] != f"Bearer {os.environ['GENERATE_API_KEY']}":
        return httpx2.Response(401)
    reply = {"text": REVIEW.model_dump_json(), "input_tokens": 9, "output_tokens": 4}
    return httpx2.Response(200, json=reply)


class TestGenerateBackend(BackendContract):
    @pytest.fixture
    async def connector(self, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[MakeBackend]:
        monkeypatch.setenv("GENERATE_API_KEY", "secret-key")
        monkeypatch.setenv("REJECTED_GENERATE_KEY", REJECTED_KEY)
        async with httpx2.AsyncClient(transport=httpx2.MockTransport(generate_api)) as client:

            def make(fault: Fault | None) -> GenerateBackend:
                host = "unreachable.test" if fault == "unreachable" else "generate.test"
                key_env = "REJECTED_GENERATE_KEY" if fault == "rejected_key" else "GENERATE_API_KEY"
                return GenerateBackend(
                    "small-model",
                    base_url=f"https://{host}",
                    api_key_env=key_env,
                    http_client=client,
                    retry=RetryPolicy(max_attempts=1),
                )

            yield make
```

A real provider can't be made to answer a 429 or a 503 on demand, so test that
mapping as a unit test against the same mock transport.

## Item source

An item source reads rows from where a dataset lives. Write `_rows` and
`spec()`:

- `_rows` yields every row in order, once per pass, as a `Row`. A row holds one
  item as JSON text, bytes, or a decoded object, and its location.
- The base validates each row as `item_type`. A row that doesn't validate raises
  `ValueError` with the row's location, so `_rows` never validates.

This skeleton reads one item per `.json` file in a directory:

```python
from collections.abc import AsyncIterator
from pathlib import Path
from typing import TypeVar

from swiftarena import ComponentSpec, Item, ItemSource, Row
from swiftarena.components import spec_of

ItemT = TypeVar("ItemT", bound=Item)


class JsonDirectorySource(ItemSource[ItemT]):
    """Items stored one per `.json` file in a directory, read in file-name order."""

    def __init__(self, directory: str | Path, item_type: type[ItemT]) -> None:
        self.directory = Path(directory)
        self.item_type = item_type

    async def _rows(self) -> AsyncIterator[Row]:
        for path in sorted(self.directory.glob("*.json")):
            yield Row(str(path), path.read_bytes())

    def spec(self) -> ComponentSpec:
        return spec_of(self, directory=str(self.directory), item_type=self.item_type)
```

Its test module subclasses `SourceContract`. The `connector` fixture returns a
function that stores rows where the source reads and returns a source over them:

```python
import json
from collections.abc import Sequence

import pytest

from swiftarena import JsonDict, Completion
from swiftarena.testing.contracts import SourceContract
from swiftarena.testing.contracts.source import MakeSource


class TestJsonDirectorySource(SourceContract):
    @pytest.fixture
    def connector(self, tmp_path: Path) -> MakeSource:
        def make(rows: Sequence[JsonDict]) -> JsonDirectorySource[Completion]:
            for number, row in enumerate(rows):
                (tmp_path / f"{number:04}.json").write_text(json.dumps(row))
            return JsonDirectorySource(tmp_path, Completion)

        return make
```

## Record store

A record store keeps one labeler configuration's records. Its base lives in
SwiftAnnotate, `swiftarena.annotate`, because a store holds label records. Write
`_claim`, `_records`, `_append`, and `spec()`, plus `_open` and `_close` if the
store holds a connection:

- `_claim` stores the header only if the store has none, in one atomic step, and
  returns the stored header. Two processes that claim at once must agree on one
  owner. `_claim` holds nothing open when it returns.
- The base compares the stored fingerprint with the labeler's and raises
  `ResumeConflictError` on a mismatch, before `_open` runs. A conflicting open
  changes nothing.
- `_records` yields every record in append order without `_open`, and changes
  nothing, because `latest()` and `read_records` read a store that no run has
  opened. A store whose `_open` holds a connection opens its own for reading.
- `_append` returns only when the record is durable. Appends from items in
  flight can share one commit, as `RunDirectory`'s do.

This skeleton keeps the header and the records in SQLite. `INSERT OR IGNORE`
into a one-row table makes the claim atomic:

```python
import sqlite3
from collections.abc import AsyncIterator
from contextlib import closing
from pathlib import Path

from swiftarena import ComponentSpec
from swiftarena.annotate import LabelRecord, RecordStore, StoreHeader
from swiftarena.annotate.labeler import LABEL_RECORD
from swiftarena.components import spec_of

SCHEMA = """
CREATE TABLE IF NOT EXISTS header (id INTEGER PRIMARY KEY CHECK (id = 1), json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS records (json TEXT NOT NULL);
"""


class SqliteStore(RecordStore):
    """Records in a SQLite file, with the store header in a one-row table."""

    _db: sqlite3.Connection

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def spec(self) -> ComponentSpec:
        return spec_of(self, path=str(self.path))

    async def _claim(self, header: StoreHeader) -> StoreHeader:
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(SCHEMA)
            db.execute("INSERT OR IGNORE INTO header VALUES (1, ?)", (header.model_dump_json(),))
            (stored,) = db.execute("SELECT json FROM header").fetchone()
        return StoreHeader.model_validate_json(stored)

    async def _open(self) -> None:
        self._db = sqlite3.connect(self.path)

    async def _records(self) -> AsyncIterator[LabelRecord]:
        read_only = f"{self.path.absolute().as_uri()}?mode=ro"
        with closing(sqlite3.connect(read_only, uri=True)) as db:
            for (line,) in db.execute("SELECT json FROM records ORDER BY rowid"):
                yield LABEL_RECORD.validate_json(line)

    async def _append(self, record: LabelRecord) -> None:
        with self._db:
            self._db.execute("INSERT INTO records VALUES (?)", (LABEL_RECORD.dump_json(record),))

    async def _close(self) -> None:
        self._db.close()
```

Its test module subclasses `StoreContract`. The `connector` fixture returns a
function that opens a new handle onto one store, which starts empty:

```python
from pathlib import Path

import pytest

from swiftarena.annotate.testing.contracts import StoreContract
from swiftarena.annotate.testing.contracts.store import OpenStore


class TestSqliteStore(StoreContract):
    @pytest.fixture
    def connector(self, tmp_path: Path) -> OpenStore:
        return lambda: SqliteStore(tmp_path / "records.db")
```

## Sandbox

A sandbox runs untrusted commands with no network. Write `_create`, `_write`,
`_exec`, `_destroy`, and `spec()`:

- `_create` starts an isolated session with networking off, under the `Limits`
  it gets, and returns the session's id. If the provider can create a session
  without answering, name the session yourself, as `DockerSandbox` does, and
  remove it when the call fails.
- `_write` writes each file at its path under `/workspace`. The base has already
  checked that every path is relative and stays inside `/workspace`.
- `_exec` runs the command in `/workspace`, writes its output into the two
  `OutputCapture` objects, and returns the exit code that the provider reports.
  The base enforces the timeout, keeps at most `output_bytes` per stream, and
  measures the time. Return `None` only when the provider stopped the command
  at `timeout_s` itself.
- `_launch` is optional. A provider that boots a machine for each command
  starts it there, so the boot doesn't count against `timeout_s`. Such a
  provider also sets `single_command = True`, and the base refuses a second
  command in the session.
- `_destroy` removes the session. A session that is already gone is not an
  error.
- Raise `TransientSandboxError` when a repeat can succeed, such as a 429, a 5xx,
  a dropped connection, or a lost session. Raise `SandboxError` otherwise. The
  base reruns a whole job after a transient error, and never reruns a failed
  `_destroy`.
- Never decide from the job's output that the infrastructure failed. The job
  controls what it prints.
- Put where jobs run, such as a URL or a host, in the spec's runtime. A pinned
  image gives the same result anywhere.

This skeleton reaches a made-up service that runs containers with no network
behind a small REST API. The service answers when the command ends, so `_exec`
writes the output once. A provider that streams output writes each chunk as it
arrives, and then a job that times out keeps what it printed.

```python
import base64
import os
from collections.abc import Mapping, Sequence
from typing import Any

import httpx2

from swiftarena import (
    ComponentSpec,
    Limits,
    OutputCapture,
    PerLoop,
    RetryPolicy,
    Sandbox,
    SandboxError,
    TransientSandboxError,
)
from swiftarena.components import spec_of


class JobsApiSandbox(Sandbox):
    """Sandbox on a service that runs containers with no network behind a REST API."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key_env: str = "JOBS_API_KEY",
        http_client: httpx2.AsyncClient | None = None,
        max_sessions: int = 4,
        retry: RetryPolicy = RetryPolicy(),
    ) -> None:
        super().__init__(max_sessions=max_sessions, retry=retry)
        if not os.environ.get(api_key_env):
            raise ValueError(f"set {api_key_env}")
        self.base_url = base_url
        self.api_key_env = api_key_env
        self._client = PerLoop(
            lambda: http_client or httpx2.AsyncClient(),
            close=None if http_client else httpx2.AsyncClient.aclose,
        )

    async def _create(self, image: str, limits: Limits) -> str:
        body = {
            "image": image,
            "network": "none",
            "cpus": limits.cpus,
            "memory_mb": limits.memory_mb,
        }
        response = await self._call("POST", "/sessions", json=body)
        return str(response.json()["id"])

    async def _write(self, session: str, files: Mapping[str, bytes]) -> None:
        for path, data in files.items():
            await self._call("PUT", f"/sessions/{session}/files/{path}", content=data)

    async def _exec(
        self,
        session: str,
        command: Sequence[str],
        stdin: bytes,
        stdout: OutputCapture,
        stderr: OutputCapture,
    ) -> int:
        body = {"command": list(command), "stdin": base64.b64encode(stdin).decode()}
        reply = (await self._call("POST", f"/sessions/{session}/exec", json=body)).json()
        stdout.write(base64.b64decode(reply["stdout"]))
        stderr.write(base64.b64decode(reply["stderr"]))
        return int(reply["exit_code"])

    async def _destroy(self, session: str) -> None:
        await self._call("DELETE", f"/sessions/{session}", gone_ok=True)

    async def _call(
        self, method: str, path: str, *, gone_ok: bool = False, **request: Any
    ) -> httpx2.Response:
        headers = {"Authorization": f"Bearer {os.environ[self.api_key_env]}"}
        try:
            client = await self._client.get()
            response = await client.request(
                method, f"{self.base_url}{path}", headers=headers, **request
            )
            if not (gone_ok and response.status_code == 404):
                response.raise_for_status()
        except httpx2.HTTPStatusError as error:
            status = error.response.status_code
            transient = status in {408, 429} or status >= 500
            raise (TransientSandboxError if transient else SandboxError)(str(error)) from error
        except httpx2.TransportError as error:
            raise TransientSandboxError(str(error)) from error
        return response

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            api_key_env=self.api_key_env,
            runtime={
                "base_url": self.base_url,
                "max_sessions": self.max_sessions,
                "retry": self.retry,
            },
        )
```

Test the hooks offline against a mock transport. This fake service keeps its
sessions in memory and echoes each command's files and stdin. Check that a job
reaches the service and its output comes back, that the session is gone after
the job, that retryable errors are retried and the rest are not, and that the
spec rebuilds the sandbox without the key:

```python
import json
from collections.abc import AsyncIterator, Callable

import httpx2
import pytest

from swiftarena import Job, RetryPolicy, SandboxError, build

IMAGE = "python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
MakeJobsSandbox = Callable[[], JobsApiSandbox]


class FakeJobsApi:
    """The made-up service in memory; each command prints its session's files and stdin."""

    def __init__(self) -> None:
        self.sessions: dict[str, dict[str, bytes]] = {}
        self.created: list[dict[str, object]] = []
        self.refusals: list[int] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        parts = request.url.path.strip("/").split("/", 3)
        if request.method == "POST" and parts == ["sessions"]:
            if self.refusals:
                return httpx2.Response(self.refusals.pop(0))
            self.created.append(json.loads(request.content))
            session = str(len(self.created))
            self.sessions[session] = {}
            return httpx2.Response(201, json={"id": session})
        files = self.sessions.get(parts[1])
        if files is None:
            return httpx2.Response(404)
        if request.method == "PUT":
            files[parts[3]] = request.content
            return httpx2.Response(204)
        if request.method == "POST":
            body = json.loads(request.content)
            printed = b"".join(files.values()) + base64.b64decode(body["stdin"])
            command = " ".join(body["command"]).encode()
            return httpx2.Response(
                200,
                json={
                    "exit_code": 0,
                    "stdout": base64.b64encode(printed).decode(),
                    "stderr": base64.b64encode(command).decode(),
                },
            )
        del self.sessions[parts[1]]
        return httpx2.Response(204)


class TestJobsApiSandbox:
    @pytest.fixture
    def service(self) -> FakeJobsApi:
        return FakeJobsApi()

    @pytest.fixture
    async def connector(
        self, service: FakeJobsApi, monkeypatch: pytest.MonkeyPatch
    ) -> AsyncIterator[MakeJobsSandbox]:
        monkeypatch.setenv("JOBS_API_KEY", "secret-key")
        client = httpx2.AsyncClient(transport=httpx2.MockTransport(service))

        def make() -> JobsApiSandbox:
            return JobsApiSandbox(
                base_url="https://jobs.test",
                http_client=client,
                retry=RetryPolicy(max_attempts=3, base_delay=0.0),
            )

        yield make
        await client.aclose()

    async def test_a_job_runs_in_a_session_with_no_network_that_is_deleted_after(
        self, connector: MakeJobsSandbox, service: FakeJobsApi
    ) -> None:
        job = Job(IMAGE, ["cat", "main.py"], files={"main.py": b"print(1)\n"}, stdin=b"input")

        result = await connector().run(job)

        assert (result.exit_code, result.stdout, result.stderr) == (
            0,
            b"print(1)\ninput",
            b"cat main.py",
        )
        assert service.created[0]["network"] == "none"
        assert service.sessions == {}

    async def test_an_overloaded_service_is_retried(
        self, connector: MakeJobsSandbox, service: FakeJobsApi
    ) -> None:
        service.refusals = [503, 429]

        result = await connector().run(Job(IMAGE, ["true"]))

        assert result.exit_code == 0

    async def test_a_rejected_job_is_not_retried(
        self, connector: MakeJobsSandbox, service: FakeJobsApi
    ) -> None:
        service.refusals = [400]

        with pytest.raises(SandboxError) as raised:
            await connector().run(Job(IMAGE, ["true"]))

        assert not raised.value.retryable
        assert service.created == []

    def test_spec_rebuilds_the_sandbox_and_holds_no_key(self, connector: MakeJobsSandbox) -> None:
        sandbox = connector()

        assert build(sandbox.spec()).spec() == sandbox.spec()
        assert "secret-key" not in sandbox.spec().model_dump_json()
```

The sandbox contract runs real jobs on the service, so its test class carries
the `live` marker, which the default `pytest` run deselects. Its
`open_sessions` fixture lists the sessions that the service still holds, so the
contract can check that no job leaves one behind. Run the contract with
`pytest -m live`:

```python
from swiftarena.testing.contracts import SandboxContract
from swiftarena.testing.contracts.sandbox import MakeSandbox, OpenSessions


@pytest.mark.live
class TestJobsApiSandboxContract(SandboxContract):
    @pytest.fixture
    def connector(self) -> MakeSandbox:
        return lambda: JobsApiSandbox(base_url=os.environ["JOBS_API_URL"])

    @pytest.fixture
    def open_sessions(self) -> OpenSessions:
        async def listed() -> set[str]:
            headers = {"Authorization": f"Bearer {os.environ['JOBS_API_KEY']}"}
            async with httpx2.AsyncClient() as client:
                response = await client.get(f"{os.environ['JOBS_API_URL']}/sessions", headers=headers)
            return {session["id"] for session in response.json()}

        return listed
```

See [Sandboxes](design.md#sandboxes) in the design.

## Deploy target

A deploy target serves an entry of `infra/models.yaml` on infrastructure it
creates. Write `_render`, `_apply`, `_endpoint`, `_destroy`, and `spec()`:

- `_render` returns the files that serve the entry, by path, from the entry
  alone, so you can golden-test them. The files name each secret and never hold
  its value.
- `_apply` creates or updates what serves the entry, under a name derived from
  the entry. Applying twice converges on one deploy.
- `_endpoint` reads where the entry is served from what is running, and returns
  it as an `Endpoint`: the LiteLLM model string, the base URL, and the name of
  the key's environment variable, which are `LiteLLMBackend`'s arguments. For an
  OpenAI-compatible engine, that is `openai/` and the model's served id at a base
  URL ending in `/v1`, the routes that the gates and the bench call.
- `_destroy` removes what `_apply` created, found by that name, and nothing
  else. A name with nothing behind it is not an error.
- Raise `DeployError` when the infrastructure refuses a step.

The base runs the gates: the anonymous request is refused, a keyed structured
call works, and GuideLLM's bench meets the entry's baseline. It tears the
deploy down after any failure, so a hook never cleans up after itself. Pass
`http_client`, `acompletion`, and `bench` through to the base, so tests can
replace them: `http_client` carries the gates' HTTP requests, `acompletion`
takes the place of LiteLLM's `acompletion` in the structured call, and `bench`
replaces GuideLLM, which runs in its own process and reaches only a real
endpoint.

This skeleton deploys to a made-up hosting API. `PUT /apps/{name}` runs an app
from a JSON spec, `DELETE /apps/{name}` removes it, and each app serves its
engine under `/apps/{name}/v1`. The API copies a stored secret into the
engine's `VLLM_API_KEY` environment variable, where vLLM reads its key:

```python
import json
import os
from collections.abc import Mapping

import httpx2

from swiftarena import ComponentSpec, DeployError, DeployTarget, Endpoint, ModelEntry
from swiftarena.backends import CompletionFn
from swiftarena.components import spec_of
from swiftarena.serving import Bench, bench
from swiftarena.serving.compose import VLLM_IMAGE


class HostedTarget(DeployTarget):
    """Serves vLLM entries as apps on a hosting API, one app per entry."""

    def __init__(
        self,
        api_url: str,
        *,
        token_env: str = "HOSTING_TOKEN",
        ready_timeout: float = 1800.0,
        http_client: httpx2.AsyncClient | None = None,
        acompletion: CompletionFn | None = None,
        bench: Bench = bench,
    ) -> None:
        super().__init__(
            ready_timeout=ready_timeout, http_client=http_client, acompletion=acompletion, bench=bench
        )
        self.api_url = api_url
        self.token_env = token_env

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            api_url=self.api_url,
            token_env=self.token_env,
            runtime={"ready_timeout": self.ready_timeout},
        )

    def _render(self, model: ModelEntry) -> Mapping[str, str]:
        app = {
            "image": VLLM_IMAGE,
            "args": [model.model, "--max-model-len", str(model.context)],
            "gpus": model.tensor_parallel,
            "secrets": {"VLLM_API_KEY": "vllm-api-key"},
        }
        return {"app.json": json.dumps(app, indent=2) + "\n"}

    async def _apply(self, model: ModelEntry, files: Mapping[str, str]) -> None:
        response = await self._call("PUT", model, files["app.json"])
        if response.status_code not in (200, 201):
            raise DeployError(f"PUT app {model.name}: {response.status_code}")

    async def _endpoint(self, model: ModelEntry) -> Endpoint:
        base_url = f"{self.api_url}/apps/{model.name}/v1"
        return Endpoint(f"openai/{model.model}", base_url, "VLLM_API_KEY")

    async def _destroy(self, model: ModelEntry) -> None:
        response = await self._call("DELETE", model)
        if response.status_code not in (200, 204, 404):
            raise DeployError(f"DELETE app {model.name}: {response.status_code}")

    async def _call(self, method: str, model: ModelEntry, body: str = "") -> httpx2.Response:
        url = f"{self.api_url}/apps/{model.name}"
        headers = {"Authorization": f"Bearer {os.environ[self.token_env]}"}
        try:
            if self.http_client is not None:
                return await self.http_client.request(method, url, content=body, headers=headers)
            async with httpx2.AsyncClient() as client:
                return await client.request(method, url, content=body, headers=headers)
        except httpx2.TransportError as error:
            raise DeployError(f"{method} {url}: {error!r}") from error
```

Its test module subclasses `DeployTargetContract`. The `connector` fixture
returns a function that opens a new handle onto one hosting account. Here the
account is in memory: the target's `http_client` wraps a mock transport, and
the suite's `acompletion` fixture, which the target also gets, routes each
LiteLLM call by its base URL. Behind both, a `ScriptedEngine` from
`swiftarena.testing.serving` answers for each app the way an
OpenAI-compatible engine does, and it refuses a request without the key. A
`ScriptedBench` stands in for GuideLLM and reports a fixed rate:

```python
import json
import os
from typing import Any

import httpx2
import pytest
from litellm import ModelResponse

from swiftarena import ModelEntry
from swiftarena.backends import CompletionFn
from swiftarena.testing.contracts import DeployTargetContract
from swiftarena.testing.contracts.target import MakeTarget
from swiftarena.testing.serving import ScriptedBench, ScriptedEngine


class Hosting:
    """The hosting API in memory: a `ScriptedEngine` per app, served under `/apps/{name}/v1`."""

    def __init__(self) -> None:
        self.apps: dict[str, ScriptedEngine] = {}

    async def complete(self, **request: Any) -> ModelResponse:
        name = request["api_base"].removeprefix("https://hosting.test/apps/").partition("/")[0]
        return await self.apps.get(name, ScriptedEngine()).complete(**request)

    async def answer(self, request: httpx2.Request) -> httpx2.Response:
        _, _, name, *engine_path = request.url.path.split("/")
        if engine_path:
            engine = self.apps.get(name)
            return await engine.answer(request) if engine else httpx2.Response(404)
        if request.headers["authorization"] != f"Bearer {os.environ['HOSTING_TOKEN']}":
            return httpx2.Response(401)
        if request.method == "DELETE":
            return httpx2.Response(204 if self.apps.pop(name, None) else 404)
        app = json.loads(request.content)
        engine = ScriptedEngine(api_key_env=next(iter(app["secrets"])))
        engine.served.add(app["args"][0])
        self.apps[name] = engine
        return httpx2.Response(201)


class TestHostedTarget(DeployTargetContract):
    @pytest.fixture
    def hosting(self, monkeypatch: pytest.MonkeyPatch) -> Hosting:
        monkeypatch.setenv("HOSTING_TOKEN", "hosting-token")
        monkeypatch.setenv("VLLM_API_KEY", "engine-secret")
        return Hosting()

    @pytest.fixture
    def acompletion(self, hosting: Hosting) -> CompletionFn:
        return hosting.complete

    @pytest.fixture
    def connector(self, hosting: Hosting, acompletion: CompletionFn) -> MakeTarget:
        http_client = httpx2.AsyncClient(transport=httpx2.MockTransport(hosting.answer))
        return lambda: HostedTarget(
            "https://hosting.test",
            http_client=http_client,
            acompletion=acompletion,
            bench=ScriptedBench(),
        )

    @pytest.fixture
    def model(self) -> ModelEntry:
        return ModelEntry(
            name="qwen-7b", model="Qwen/Qwen2.5-7B-Instruct", engine="vllm", gpu="L4", context=8192
        )
```

`ComposeTarget` is the full example: it pins images, waits on healthchecks, and
reads the published port back. See
[Compose target](design.md#compose-target) in the design.
