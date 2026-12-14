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

[Connectors](design.md#connectors-swiftannotateconnectors) in the design lists
each family's template and hooks. The
[connector diagram](architecture.md#every-connector-fills-in-the-same-template)
shows them side by side.

## Backend

A backend makes one model call. Write `_complete` and `spec()`:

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

from swiftannotate import (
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
from swiftannotate.components import spec_of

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

Backends have no offline contract suite yet. The provider contract suite (I.2)
will run every backend against real endpoints. Until then, test the hooks
against a mock transport. Check that a reply parses, that retryable errors are
retried and the rest are not, and that the spec rebuilds the backend without
the key:

```python
from collections.abc import AsyncIterator, Callable

import httpx2
import pytest

from swiftannotate import BackendError, Message, RetryPolicy, Score, Usage, build

GenerateReply = httpx2.Response | httpx2.TransportError
MakeBackend = Callable[..., GenerateBackend]


def generated(text: str) -> httpx2.Response:
    return httpx2.Response(200, json={"text": text, "input_tokens": 9, "output_tokens": 4})


class TestGenerateBackend:
    @pytest.fixture
    async def connector(self, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[MakeBackend]:
        monkeypatch.setenv("GENERATE_API_KEY", "secret-key")
        replies: list[GenerateReply] = []

        def answer(request: httpx2.Request) -> httpx2.Response:
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply

        client = httpx2.AsyncClient(transport=httpx2.MockTransport(answer))

        def make(*scripted: GenerateReply) -> GenerateBackend:
            replies.extend(scripted)
            return GenerateBackend(
                "small-model",
                base_url="https://generate.test",
                http_client=client,
                retry=RetryPolicy(max_attempts=3, base_delay=0.0),
            )

        yield make
        await client.aclose()

    async def test_a_reply_parses_as_the_output_type(self, connector: MakeBackend) -> None:
        backend = connector(generated('{"value": 0.8, "reason": "on topic"}'))

        output = await backend.complete([Message.user("Rate this.")], Score)

        assert output.value == Score(value=0.8, reason="on topic")
        assert output.usage == Usage(input_tokens=9, output_tokens=4)

    async def test_rate_limits_and_dropped_connections_are_retried(
        self, connector: MakeBackend
    ) -> None:
        backend = connector(
            httpx2.Response(429),
            httpx2.ConnectError("refused"),
            generated('{"value": 1.0, "reason": "fine"}'),
        )

        output = await backend.complete([Message.user("Rate this.")], Score)

        assert output.value.value == 1.0

    async def test_a_rejected_key_is_not_retried(self, connector: MakeBackend) -> None:
        backend = connector(httpx2.Response(401), generated('{"value": 1.0, "reason": "x"}'))

        with pytest.raises(BackendError) as raised:
            await backend.complete([Message.user("Rate this.")], Score)

        assert not raised.value.retryable

    async def test_spec_rebuilds_the_backend_and_holds_no_key(
        self, connector: MakeBackend
    ) -> None:
        backend = connector()

        assert build(backend.spec()).spec() == backend.spec()
        assert "secret-key" not in backend.spec().model_dump_json()
```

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

from swiftannotate import ComponentSpec, Item, ItemSource, Row
from swiftannotate.components import spec_of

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

from swiftannotate import JsonDict, PromptResponse
from swiftannotate.testing.contracts import SourceContract
from swiftannotate.testing.contracts.source import MakeSource


class TestJsonDirectorySource(SourceContract):
    @pytest.fixture
    def connector(self, tmp_path: Path) -> MakeSource:
        def make(rows: Sequence[JsonDict]) -> JsonDirectorySource[PromptResponse]:
            for number, row in enumerate(rows):
                (tmp_path / f"{number:04}.json").write_text(json.dumps(row))
            return JsonDirectorySource(tmp_path, PromptResponse)

        return make
```

## Record store

A record store keeps one labeler configuration's records. Write `_claim`,
`_records`, `_append`, and `spec()`, plus `_open` and `_close` if the store holds
a connection:

- `_claim` stores the header only if the store has none, in one atomic step, and
  returns the stored header. Two processes that claim at once must agree on one
  owner. `_claim` holds nothing open when it returns.
- The base compares the stored fingerprint with the labeler's and raises
  `ResumeConflictError` on a mismatch, before `_open` runs. A conflicting open
  changes nothing.
- `_append` returns only when the record is durable.

This skeleton keeps the header and the records in SQLite. `INSERT OR IGNORE`
into a one-row table makes the claim atomic:

```python
import sqlite3
from collections.abc import AsyncIterator
from contextlib import closing
from pathlib import Path

from swiftannotate import ComponentSpec, LabelRecord, RecordStore, StoreHeader
from swiftannotate.components import spec_of
from swiftannotate.labeler import LABEL_RECORD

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
        for (line,) in self._db.execute("SELECT json FROM records ORDER BY rowid"):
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

from swiftannotate.testing.contracts import StoreContract
from swiftannotate.testing.contracts.store import OpenStore


class TestSqliteStore(StoreContract):
    @pytest.fixture
    def connector(self, tmp_path: Path) -> OpenStore:
        return lambda: SqliteStore(tmp_path / "records.db")
```

## Sandbox (S.1, not built yet)

S.1 builds the `Sandbox` base. Until then, this sketch shows the hooks from the
design, and the docs tests don't run it. The base owns the no-network check,
limits, the client-side timeout, output truncation, teardown on every path, and
the session cap. S.1 fixes the exact hook signatures.

```pyi
class MySandbox(Sandbox):
    async def _create(self, image: str, limits: Limits) -> str: ...      # start an isolated session, return its id
    async def _write(self, session: str, files: Mapping[str, bytes]) -> None: ...
    async def _exec(self, session: str, command: Sequence[str], stdin: bytes) -> JobResult: ...
    async def _destroy(self, session: str) -> None: ...
    def spec(self) -> ComponentSpec: ...
```

Its test module will subclass the sandbox contract, which runs an egress probe
that must fail to connect. See
[Sandboxes](design.md#sandboxes-swiftannotatesandboxes-phase-1) in the design.

## Deploy target

A deploy target serves an entry of `infra/models.yaml` on infrastructure it
creates. Write `_render`, `_apply`, `_endpoint`, `_destroy`, and `spec()`:

- `_render` returns the files that serve the entry, by path, from the entry
  alone, so you can golden-test them. The files name each secret and never hold
  its value.
- `_apply` creates or updates what serves the entry, under a name derived from
  the entry. Applying twice converges on one deploy.
- `_endpoint` reads where the entry is served from what is running, and returns
  it as a `Provider` that names the key's environment variable. `OpenAIBackend`
  calls that endpoint.
- `_destroy` removes what `_apply` created, found by that name, and nothing
  else. A name with nothing behind it is not an error.
- Raise `DeployError` when the infrastructure refuses a step.

The base runs the gates: the anonymous request is refused, a keyed structured
call works, and the bench meets the entry's baseline. It tears the deploy down
after any failure, so a hook never cleans up after itself.

This skeleton deploys to a made-up hosting API. `PUT /apps/{name}` runs an app
from a JSON spec, `DELETE /apps/{name}` removes it, and each app serves its
engine under `/apps/{name}/v1`. The API copies a stored secret into the
engine's `VLLM_API_KEY` environment variable, where vLLM reads its key:

```python
import json
import os
from collections.abc import Mapping

import httpx2

from swiftannotate import ComponentSpec, DeployError, DeployTarget, ModelEntry, Provider
from swiftannotate.components import spec_of


class HostedTarget(DeployTarget):
    """Serves vLLM entries as apps on a hosting API, one app per entry."""

    def __init__(
        self,
        api_url: str,
        *,
        token_env: str = "HOSTING_TOKEN",
        ready_timeout: float = 1800.0,
        http_client: httpx2.AsyncClient | None = None,
    ) -> None:
        super().__init__(ready_timeout=ready_timeout, http_client=http_client)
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
            "image": "vllm/vllm-openai:v0.35.0",
            "args": [model.model, "--max-model-len", str(model.context)],
            "gpus": model.tensor_parallel,
            "secrets": {"VLLM_API_KEY": "vllm-api-key"},
        }
        return {"app.json": json.dumps(app, indent=2) + "\n"}

    async def _apply(self, model: ModelEntry, files: Mapping[str, str]) -> None:
        response = await self._call("PUT", model, files["app.json"])
        if response.status_code not in (200, 201):
            raise DeployError(f"PUT app {model.name}: {response.status_code}")

    async def _endpoint(self, model: ModelEntry) -> Provider:
        base_url = f"{self.api_url}/apps/{model.name}/v1"
        return Provider(model.name, base_url, "VLLM_API_KEY", "json_schema")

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
returns a function that opens a new handle onto one hosting account. The
suite reaches each endpoint through the `http_client` fixture, which here wraps
a mock transport. Behind it, a `ScriptedEngine` from
`swiftannotate.testing.serving` answers for each app the way an
OpenAI-compatible engine does, and it refuses a request without the key:

```python
import json
import os

import httpx2
import pytest

from swiftannotate import ModelEntry
from swiftannotate.testing.contracts import DeployTargetContract
from swiftannotate.testing.contracts.target import MakeTarget
from swiftannotate.testing.serving import ScriptedEngine


class Hosting:
    """The hosting API in memory: a `ScriptedEngine` per app, served under `/apps/{name}/v1`."""

    def __init__(self) -> None:
        self.apps: dict[str, ScriptedEngine] = {}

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
    def http_client(self, monkeypatch: pytest.MonkeyPatch) -> httpx2.AsyncClient:
        monkeypatch.setenv("HOSTING_TOKEN", "hosting-token")
        monkeypatch.setenv("VLLM_API_KEY", "engine-secret")
        return httpx2.AsyncClient(transport=httpx2.MockTransport(Hosting().answer))

    @pytest.fixture
    def connector(self, http_client: httpx2.AsyncClient) -> MakeTarget:
        return lambda: HostedTarget("https://hosting.test", http_client=http_client)

    @pytest.fixture
    def model(self) -> ModelEntry:
        return ModelEntry(
            name="qwen-7b", model="Qwen/Qwen2.5-7B-Instruct", engine="vllm", gpu="L4", context=8192
        )
```

`ComposeTarget` is the full example: it pins images, waits on healthchecks, and
reads the published port back. See
[Compose target](design.md#compose-target) in the design.
