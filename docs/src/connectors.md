# Connectors

A connector talks to a system outside the process: a sandbox or a deploy
target. Each kind is a family with one abstract base. The base owns retries,
validation, and security gates. A new integration subclasses the base and
writes only its hooks.

Follow the five steps in [Adding an integration](design.md#adding-an-integration)
to add one. This page gives you the code to start from: a skeleton for each
family, with its test module. The docs tests run every skeleton and its tests,
so the skeletons can't drift from the bases.

Each family's contract suite, the tests every connector of the family passes,
lives in the repository's tests, under `tests/contracts/`, and the scripted
fakes the suites use under `tests/fakes/`. They aren't part of the installed
package. A connector in this repository imports them as the examples below do.
A connector elsewhere copies the suite it needs, and the fakes it imports, into
its own tests, with the same module names.

[Connectors](design.md#connectors) in the design lists
each family's template and hooks. The
[connector diagram](architecture.md#every-connector-fills-in-the-same-template)
shows them side by side.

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
- Open the HTTP client through `PerLoop`, so each event loop gets its own.
  When the caller passes a client, the caller closes it.
- Put where jobs run, such as a URL or a host, in the spec's runtime. A pinned
  image gives the same result anywhere. Store the name of the key's
  environment variable, never the key.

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
from contracts.sandbox import MakeSandbox, OpenSessions, SandboxContract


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
  it as an `Endpoint`: the model id the engine lists, the base URL of its
  OpenAI-compatible routes, ending in `/v1`, and the name of the key's
  environment variable. The gates and the bench call those routes.
- `_destroy` removes what `_apply` created, found by that name, and nothing
  else. A name with nothing behind it is not an error.
- Raise `DeployError` when the infrastructure refuses a step.

The base runs the gates: the anonymous request is refused, a keyed structured
call works, and AIPerf's bench meets the entry's baseline. It tears the deploy
down after any failure, so a hook never cleans up after itself. Pass
`http_client` and `bench` through to the base, so tests can replace them:
`http_client` carries every gate's HTTP requests, the structured call
included, and `bench` replaces AIPerf, which runs in its own process and
reaches only a real endpoint.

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
        bench: Bench = bench,
    ) -> None:
        super().__init__(ready_timeout=ready_timeout, http_client=http_client, bench=bench)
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
        return Endpoint(model.model, base_url, "VLLM_API_KEY")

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
the suite calls each endpoint through that same client. Behind it, a
`ScriptedEngine` from `tests/fakes/serving.py` answers for each app the
way an OpenAI-compatible engine does, and it refuses a request without the
key. A `ScriptedBench` stands in for AIPerf and reports a fixed rate:

```python
import json
import os

import httpx2
import pytest

from swiftarena import ModelEntry
from contracts.target import DeployTargetContract, MakeTarget
from fakes.serving import ScriptedBench, ScriptedEngine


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
    def hosting(self, monkeypatch: pytest.MonkeyPatch) -> Hosting:
        monkeypatch.setenv("HOSTING_TOKEN", "hosting-token")
        monkeypatch.setenv("VLLM_API_KEY", "engine-secret")
        return Hosting()

    @pytest.fixture
    def connector(self, hosting: Hosting) -> MakeTarget:
        http_client = httpx2.AsyncClient(transport=httpx2.MockTransport(hosting.answer))
        return lambda: HostedTarget(
            "https://hosting.test", http_client=http_client, bench=ScriptedBench()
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
