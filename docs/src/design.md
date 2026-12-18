# Design

This page describes the core of SwiftArena, the `swiftarena` package. The core
holds types, errors, component specs, connector families, sandboxes, and
serving. It is built and tested.

SwiftArena is becoming a self-hostable harness for inference optimization
research, with a control plane and a data plane. The [architecture](architecture.md)
shows it, and [Harness design](harness.md) specifies it. The harness is
being built on this core, step by step, as its [roadmap](harness.md#roadmap)
lists. H.0 removed the RL reward layer that the core first served. Tag `v0.2-rl`
keeps it.

## Packages and the dependency rule

| Package | Holds | Public API |
|---|---|---|
| `swiftarena` | Types, errors, component specs and the registry, connector helpers, sandboxes, serving, and the scripted fakes and contract suites in `swiftarena.testing` | `swiftarena.__all__` |
| `swiftarena.records` | What every record shares: the base, the ids, and their constrained forms | the module |
| `swiftarena.aws` | `AwsConfig` and the shared boto3 clients for S3, DynamoDB, SQS, and Bedrock Runtime, which take credentials only from the default chain | `swiftarena.aws.__all__` |
| `swiftarena.artifacts` | `ArtifactRef`, `ReportKey`, the artifact stores (memory, file, and S3), and `ArtifactStoreContract` | `swiftarena.artifacts.__all__` |
| `swiftarena.researchers` | `Researcher`, `PluginRef`, and sessions | `swiftarena.researchers.__all__` |
| `swiftarena.targets` | `Hardware` and the baseline `Engine` | `swiftarena.targets.__all__` |
| `swiftarena.evaluators` | Evaluators (an accuracy part and a perf part), baselines, splits, stage reports, and the leaderboard | `swiftarena.evaluators.__all__` |
| `swiftarena.campaigns` | The campaign definition, `campaign.yaml` loading, and the rule that freezes a started campaign | `swiftarena.campaigns.__all__` |
| `swiftarena.experiments` | Candidates, experiments and their status, and `submit` | `swiftarena.experiments.__all__` |
| `swiftarena.executors` | `Executor`, `DockerExecutor`, `TaskSpec`, the framed runner report, and `ScriptedExecutor` | `swiftarena.executors.__all__` |
| `swiftarena.worker`, `swiftarena.cli` | The pod roles, and the `swiftarena` command | the modules |
| `swiftarena.api` | The HTTP API, above everything else: the campaign routes with their committed OpenAPI contract, the task routes that trusted pods call, and `TaskServer`, which serves the task routes on per-pod Unix sockets | `swiftarena.api.__all__` |

Dependencies point one way, in three layers. The core imports none of the
packages above it. Those packages are ranked, and each imports only packages
ranked below it: `records`, then `aws`, then `artifacts`, then `researchers` and `targets`,
then `evaluators`, `campaigns`, `experiments`, `executors`, and the `worker`.
The entrypoints, `api` and `cli`, sit on top, and nothing imports them. No
import crosses a layer upward, not even inside a function or under
`TYPE_CHECKING`. Two lint checks enforce this. `lint-imports` reads the layers
from `[tool.importlinter]` in `pyproject.toml` and fails on any import that
crosses one upward. `scripts/check_code_rules.py` checks that every top-level
module belongs to a layer and that importing a layer loads nothing above it.

Each package defines its public models in its `records.py`, and the API defines
its own under `swiftarena/api/models/`. A module that is a layer by itself, such
as `worker.py`, holds its own. `scripts/check_code_rules.py` enforces this too.

The registry is the one place where the core may name a module above it.
`BUILTINS` maps registry names, such as `docker_sandbox`, to import-path
strings, and `build` imports a module only when a spec names it. A stored spec
therefore rebuilds without the caller importing the component first.

## Goals

- Every connector family is one abstract base with a fixed template. A new
  integration writes only its hooks and passes its family's contract suite.
- Every component rebuilds from its spec, and its fingerprint changes only
  when a setting that can change its result changes.
- Untrusted code runs only in a sandbox with no network.
- A served model passes its gates before anything calls it.
- Tests run without network or GPUs.

## Non-goals

- Calling hosted models. The core calls only engines it deployed, over their
  OpenAI-compatible routes. Researchers in the harness reach Amazon Bedrock
  through its [model gateway](harness.md#gateway).
- A benchmark or an eval suite of our own.
  [AIPerf](https://github.com/ai-dynamo/aiperf) measures serving performance
  and grades accuracy benchmarks.
- Hosting models in-process. vLLM, SGLang, or Ollama serve local models over
  their OpenAI-compatible endpoints.
- Training. [What we build and what we don't](harness.md#scope) covers the
  harness's scope.

## Architecture

| Piece | Owns | Depends on |
|---|---|---|
| `Sandbox` | Untrusted commands in an isolated session with no network, under limits | A pinned image |
| `DeployTarget` | Serving one entry of `infra/models.yaml`, behind three gates | The entry |
| `ComponentSpec` | The JSON that rebuilds a component, and its fingerprint | Nothing |

[The existing core](harness.md#prune) in the harness design lists how the
harness reuses each piece.

## Core (`swiftarena`) {#core}

Everything in `swiftarena` is public through `swiftarena.__all__`, except the
test helpers in `swiftarena.testing`.

### Types (`swiftarena.types`) {#types}

Pydantic models for anything serialized or parsed at a boundary. Frozen
dataclasses for runtime values. The shared types module holds one alias:

```pyi
JsonDict = dict[str, JsonValue]
```

### Errors (`swiftarena.errors`) {#errors}

```
SwiftArenaError
├── ItemError                    one unit of work failed; the caller records it and goes on
│   ├── SandboxError             retryable = False (bad or unpinned image, rejected job, a failed teardown)
│   │   └── TransientSandboxError    retryable = True (provider capacity, lost session)
│   └── TaskError                retryable = False: a harness task's infrastructure failed
│       └── TransientTaskError   retryable = True
├── CampaignError                a campaign file, revision, or submission breaks a rule; the message names the field
│   └── CampaignFrozenError      a revision changes what a started campaign registered; `fields` names it
├── DeployError                  a deploy or teardown step failed; a failed deploy is torn down
│   └── GateError                a deployed endpoint failed a gate; `gate` names which one
└── BenchError                   AIPerf could not serve the bench workload; the bench gate raises it as a GateError
```

`swiftarena.errors` holds the base, `ItemError`, the sandbox and task errors, and `CampaignError`. `swiftarena.serving` holds `DeployError`, `GateError`, and
`BenchError`. Each connector family adds its error classes under this tree.
`RetryPolicy` retries an error when its `retryable` is true, using exponential
backoff with full jitter. A caller that runs many jobs catches only
`ItemError`. Any other exception is a bug.

### Components and specs (`swiftarena.components`) {#components-and-specs}

A spec is a component's registry name and constructor arguments as JSON. A
spec can be stored, sent to another process, and rebuilt there.

```pyi
class ComponentSpec(BaseModel):   # frozen
    type: str                      # registry name ("docker_sandbox", "compose") or import path ("pkg.module:Name")
    version: str | None = None     # the component's `version` attribute, for code the params can't describe
    params: dict[str, JsonValue]   # constructor arguments; nested components appear as nested specs
    runtime: dict[str, JsonValue] = {}   # constructor arguments that can't change a result
    def fingerprint(self) -> str: ...   # sha256 of the canonical JSON without runtime

def build(spec: ComponentSpec) -> Any   # registry lookup, construct from params and runtime, check version
def spec_of(component, *, runtime=None, **params) -> ComponentSpec   # what every spec() calls
```

- `BUILTINS` in `swiftarena/components.py` maps each registry name to an import path,
  so `build` imports a module only when a spec names it. `spec_of` maps the
  path back to the name, so a test checks that each path is where its target is
  defined. A class that moves modules would otherwise change the type, and the
  fingerprint, of every spec that names it.
- `spec_of` encodes every constructor argument as JSON. A value with a `spec()`
  method becomes its spec as a nested object `{"type": ..., "version": ...,
  "params": ..., "runtime": ...}`. That covers components and value objects such
  as `RetryPolicy`. `build` turns every object whose keys are
  `type`, `params`, and optionally `version` and `runtime` back into a component
  before it calls the constructor.
- `build` imports the modules that a spec names, so build only specs you trust.

- Every component's `spec()` satisfies `build(c.spec())` ≅ `c`. A test asserts
  this for every built-in component, so a spec can never silently lose a setting.
- The fingerprint is the hash of the canonical spec with `runtime` left out, in
  the spec and in every nested spec. Runtime settings are the arguments that can't
  change a result, such as a sandbox's `max_sessions` and `retry`, and a deploy
  target's `ready_timeout`. Every other
  argument is in `params` and changes the fingerprint. The spec keeps both, so
  provenance and reconstruction are the same data.
- Secrets never appear in a spec. Connectors store the name of the environment
  variable that holds the key.
- `version` stands for code that params can't describe. `spec_of` copies a
  component's `version` attribute into the spec, and the fingerprint includes
  it. `build` raises `ValueError` when the built component's `version` differs
  from the spec's. Bump a component's `version` whenever that code changes, so
  two results with one fingerprint never come from two versions of it.
- `build` resolves built-in names and import paths. With `registry_only=True`
  it accepts registry names only, at every level of nesting, and refuses the
  `import` entry, so a spec that arrives through the API can't name a module.

### Connectors (`swiftarena.connectors`) {#connectors}

A connector is anything that talks to a system outside the process: a sandbox
or a deploy target. Each
kind of connector is a family with one abstract base. The base is a fixed
template: it owns retries, error mapping, limits, security checks, and
validation, and a new integration fills in a few abstract hooks. A new
integration never adds a branch to its callers or to another connector.

| Family | Base | Template the base owns | Hooks an integration writes | Ships |
|---|---|---|---|---|
| Sandbox | `Sandbox` | the pinned-image check, file paths kept in `/workspace`, the client-side timeout, output truncation, teardown on every path, a session cap, retries of whole one-shot jobs, one-command sessions | `_create`, `_write`, `_exec`, `_destroy`; optional `_launch` | `DockerSandbox`, `ScriptedSandbox` (S.1) |
| Deploy target | `DeployTarget` | render, apply, readiness, the anonymous-refusal check, contract and bench gates, teardown when any step fails | `_render`, `_apply`, `_endpoint`, `_destroy` | `ComposeTarget` (I.1) |

`swiftarena.connectors` holds what the families share:

```pyi
@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 4
    base_delay: float = 1.0
    max_delay: float = 30.0
    def delay(self, attempt: int) -> float: ...   # full jitter: uniform(0, min(max_delay, base_delay * 2 ** (attempt - 1)))

class PerLoop(Generic[ClientT]):
    def __init__(self, open: Callable[[], ClientT], close: Callable[[ClientT], Awaitable[object]] | None = None): ...
    async def get(self) -> ClientT: ...           # the running loop's client
```

`PerLoop.get` opens a client on the first call in each event loop and keeps it
for that loop. When `asyncio.run` ends the loop, `close` runs on the loop's
client while the loop can still run it. `open` is synchronous, so two tasks that
ask at once can't open two clients. Pass `close=None` when the client needs no
closing, as with a sandbox's session semaphore, or when the caller owns it.

Every family base follows the same rules:

- **Hooks only.** The public methods live on the base and are not overridden. A
  hook does one provider operation and nothing else: no retry loop, no
  validation, no logging policy.
- **One retry layer.** A family that calls a service per job, such as
  sandboxes, takes a `retry: RetryPolicy`, which retries an error whose
  `retryable` is true.
  An integration marks a provider error retryable only if a repeat can succeed.
  The SDK's own retries are turned off.
- **Errors map into the shared tree.** A hook raises its family's error classes,
  so callers never see provider exception types.
- **Spec discipline.** Constructor arguments that can change a result go into
  `params`. Operational ones such as timeouts, retries, and concurrency caps go
  into `runtime`. Secrets appear only as the name of the environment variable
  that holds them.
- **Lazy SDKs.** A connector imports its SDK inside its module, at first use,
  so `import swiftarena` never pulls a provider SDK. A sandbox or target SDK is
  an optional extra, such as `swiftarena[serving]`.
- **Per-loop clients.** A connector, such as a sandbox, opens its
  client lazily, once per event loop, through the shared `PerLoop` helper.
- **A contract suite earns a registry entry.** `swiftarena.testing.contracts`
  has one pytest class per family. An integration's test module subclasses its
  family's class and overrides the `connector` fixture. The fixture returns a
  function, because a contract needs more than one connector per test:
  `DeployTargetContract` calls it for each new handle onto one deploy.
  `SandboxContract` and `DeployTargetContract` run against real services, so
  their live subclasses carry the `live` marker, which the default `pytest` run
  deselects. `DeployTargetContract` also runs offline against `ScriptedTarget`.

#### Adding an integration

1. Create `<name>.py` in the family's subpackage, such as
   `swiftarena/sandboxes/`. It holds one subclass of the family base.
2. Write the hooks. Put constructor arguments in `spec()` by the rule above.
3. Map the provider's errors into the family's error classes.
4. Add the registry name to `BUILTINS` and the SDK to an extra in `pyproject.toml`.
5. Add `test_<name>.py` to the family's test folder, such as `tests/sandboxes/`.
   Subclass the family contract, and add a row to the family table in this
   document.

`docs/src/connectors.md` holds a runnable skeleton and its test module for each
built family. The docs tests run them, so the skeletons can't drift from the
bases.

### Sandboxes (`swiftarena.sandboxes`) {#sandboxes}

Untrusted code, such as a patch or a script an agent wrote, never runs
in-process. Callers run it through a `Sandbox`.

```pyi
@dataclass(frozen=True)
class Limits:                             # per session; positive, except output_bytes may be 0
    cpus: float = 1.0
    memory_mb: int = 2048
    timeout_s: float = 60.0               # per command
    output_bytes: int = 1 << 20           # kept per stream; the rest is dropped

@dataclass(frozen=True)
class Job:
    image: str                            # OCI image, pinned by digest
    command: Sequence[str]                # a list of arguments, never one string
    files: Mapping[str, bytes] = {}       # written under /workspace before the command runs
    stdin: bytes = b""
    limits: Limits = Limits()

@dataclass(frozen=True)
class JobResult:
    exit_code: int | None                 # None when the command timed out
    stdout: bytes                         # at most limits.output_bytes
    stderr: bytes
    seconds: float
    @property
    def timed_out(self) -> bool: ...      # exit_code is None, so the two can't disagree

class Sandbox(ABC):
    timeout_grace_s: ClassVar[float] = 2.0
    single_command: ClassVar[bool] = False    # each session runs one command
    def __init__(self, *, max_sessions: int = 4, retry: RetryPolicy = RetryPolicy()): ...
    async def run(self, job: Job) -> JobResult: ...       # template: a fresh session, write, exec, destroy
    def session(self, image: str, limits: Limits = Limits()) -> AsyncContextManager[Session]: ...   # template: one warm container
    def spec(self) -> ComponentSpec: ...                  # abstract
    async def _create(self, image: str, limits: Limits) -> str: ...                 # hook: an isolated session with no network; returns its id
    async def _write(self, session: str, files: Mapping[str, bytes]) -> None: ...   # hook: relative paths under /workspace
    async def _launch(self, session: str, command: Sequence[str], stdin: bytes) -> None: ...  # optional hook: boot before timeout_s counts
    async def _exec(self, session: str, command: Sequence[str], stdin: bytes,
                    stdout: OutputCapture, stderr: OutputCapture) -> int | None: ...  # hook: streams output, returns the exit code, or None if the provider stopped it at timeout_s
    async def _destroy(self, session: str) -> None: ...                             # hook: a session already gone is not an error

class Session:
    async def write(self, files: Mapping[str, bytes]) -> None: ...
    async def exec(self, command: Sequence[str], *, stdin: bytes = b"") -> JobResult: ...

class OutputCapture:                      # one output stream, kept up to a byte limit
    def write(self, data: bytes) -> None: ...
    def getvalue(self) -> bytes: ...
```

- **No network, always.** There is no parameter that turns networking on. Images
  are built with their dependencies. The base can't see the network from
  outside, so each implementation turns it off, and its contract run proves it
  with an egress probe. An implementation that can't block egress does not ship
  as a sandbox.
- **Fresh per session.** Nothing one job writes is visible to a later job. A
  session is one warm container. Its files and processes stay between `exec`
  calls until its `async with` block ends, and two sessions share nothing. A
  provider that can't reach a machine once it boots sets `single_command`.
  Then each session runs one command, and a second `exec` or `write` raises
  `RuntimeError`.
- **Results are collected from outside.** The exit code and output come from the
  provider's API, never from a file the job wrote. What the job prints is still
  under its control, so a caller that reads it treats it as untrusted. A job
  also can't turn a failing result into an infrastructure error. Code under
  optimization pressure would learn to prefer an error over a zero.
- **Timeouts are results.** `Session.exec` waits `timeout_s` plus the
  implementation's `timeout_grace_s`, which covers the provider's time to start
  and stop a command. After that, it returns `timed_out=True` with the output
  printed so far. A `TimeoutError` that a hook raises is an error, not a timed-out
  job. A provider that enforces the timeout itself returns `None` from `_exec`,
  which is a timed-out command too. A provider that boots a machine per command
  does it in `_launch`, before `timeout_s` and `seconds` start counting. The
  provider may still run a timed-out command, so the session then refuses more
  commands with `RuntimeError`. Open a new session.
- **Retries.** `run` reruns the whole job in a new session when a hook raises
  `TransientSandboxError`. A session is never retried, because its state can't
  be replayed. A `_destroy` that fails raises a non-retryable `SandboxError`,
  because a rerun would leave another session behind.
- **Pinned images.** `session` refuses an image without `@sha256:<digest>`, or a
  local image id `sha256:<id>`, with a non-retryable `SandboxError`. The
  [Decisions](#decisions) table says why.
- **Paths stay in the workspace.** A file path must be relative and stay inside
  `/workspace`. A path such as `../x` raises `SandboxError`, so a bad file name
  that an agent chose fails its job instead of stopping the caller.
- **Cost is bounded.** `max_sessions` (runtime) caps concurrent sessions per
  sandbox in each event loop, however many jobs the caller starts.
- **Implementations.** `DockerSandbox`, and `ScriptedSandbox` in
  `swiftarena.testing`. `ScriptedSandbox` runs nothing. It replays
  `ScriptedResult` values in order and records what each session received. The
  template tests use it.
- **The contract runs live.** `SandboxContract` runs real jobs on
  `python:3.12-slim`, pinned by digest. Its egress probe tries TCP over IPv4 and
  IPv6, the cloud metadata address, a DNS lookup, and a DNS query over UDP. Each
  must fail while a loopback connection works. The suite also checks the memory
  limit, the timeout, truncation, isolation between jobs and between sessions,
  files kept between the commands of a warm session or a second command refused
  in a one-command session, and that no session outlives a job that passes,
  fails, times out, is cancelled, or raises in its block. The `sandbox-docker` job in
  `.github/workflows/live.yml` runs `pytest -m live tests/sandboxes` on every
  pull request and push to `main`. Without Docker, the live tests skip, except
  in CI, where they fail.

| Implementation | Runs jobs on | Isolation |
|---|---|---|
| `DockerSandbox(docker_host=None)` | the local Docker daemon, or a self-managed host over `ssh://` | `--network none`, read-only root, tmpfs `/workspace` and `/tmp`, all capabilities dropped, `no-new-privileges`, a non-root user, a pids limit, CPU and memory limits with no swap, and no published ports. The Docker API is reached over the local socket or SSH, never over an open TCP port. |

`DockerSandbox` drives the `docker` CLI:

- **Host.** `docker_host` defaults to `$DOCKER_HOST`, then to
  `unix:///var/run/docker.sock`. A value that is not a `unix://` socket or an
  `ssh://` host raises `ValueError` at construction. Every call passes `--host`,
  so a Docker context can't send a run somewhere else. Over SSH, the CLI opens
  a connection per call. Add `ControlMaster auto`, `ControlPath ~/.ssh/control-%C`,
  and `ControlPersist 10m` to the host's entry in your SSH config to reuse one.
- **Users.** The job runs as user `65534:65534`. The process that keeps the
  container alive runs as `65533:65533`, so a job can't signal it to stop its own
  container.
- **Lost sessions.** The CLI's own errors also exit non-zero, and the job
  controls what its stderr says. So a non-zero exit is the job's result, unless
  `docker inspect` shows that the container stopped. Then `_exec` raises
  `TransientSandboxError`.
- **What an image needs.** `sleep` keeps the container alive, and `tar` receives
  the job's files. A job without files needs no `tar`.
- **Leftovers.** Every container starts with `--label swiftarena.sandbox`. If
  `_destroy` fails, `docker ps --filter label=swiftarena.sandbox` lists the
  container it left.
- **Spec.** `docker_host`, `max_sessions`, and `retry` are runtime settings. The
  image belongs to each job, so it is in the spec of whatever builds the job.

### Inference infra (`swiftarena.serving`, `infra/`) {#inference-infra}

Open-source models are served by infra we maintain. Deploy targets are a
connector family, so every target shares one template and one set of gates.

```pyi
class DeployTarget(ABC):
    def __init__(self, *, ready_timeout: float = 1800.0, http_client: httpx2.AsyncClient | None = None,
                 bench: Bench = bench): ...
    async def deploy(self, model: ModelEntry) -> Endpoint: ...         # template: apply, wait, gates; the endpoint that passed them
    def render(self, model: ModelEntry) -> Mapping[str, str]: ...      # template: files by path, golden-tested offline
    async def teardown(self, model: ModelEntry) -> None: ...
    def spec(self) -> ComponentSpec: ...                                  # abstract
    def _render(self, model) -> Mapping[str, str]: ...                   # hook: files from the entry alone
    async def _apply(self, model, files: Mapping[str, str]) -> None: ... # hook: create or update, under a name derived from the entry
    async def _endpoint(self, model) -> Endpoint: ...                    # hook: the endpoint, read from what is running
    async def _destroy(self, model) -> None: ...                         # hook: remove what _apply created, found by that name

@dataclass(frozen=True)
class Endpoint:                       # what an OpenAI-compatible client needs to call a deploy
    model: str                        # the id the engine serves and lists, such as "qwen2.5:0.5b"
    api_base: str                     # the engine's OpenAI-compatible base URL, ending in /v1
    api_key_env: str | None           # None for an engine without key auth

class ModelEntry(BaseModel):          # frozen; one entry of infra/models.yaml, whose key is the name
    name: str                         # lowercase letters, digits, and dashes; names the target's resources
    model: str                        # the id the engine serves: a Hugging Face repo for vLLM, a tag for Ollama
    engine: Literal["vllm", "ollama"]
    gpu: str | None = None            # GPU type, such as "L4"; None serves on CPU
    tensor_parallel: int = 1          # GPUs the engine shards the model across
    context: int                      # longest context, in tokens
    quantization: str | None = None
    tokenizer: str | None = None      # Hugging Face repo whose tokenizer sizes the bench prompts; None uses model
    baseline_tokens_per_s: float | None = None

def load_models(path) -> Mapping[str, ModelEntry]   # needs the `serving` extra, for PyYAML

class ProbeReply(BaseModel):          # the contract gate's schema: any reply that fits shows structured output works
    answer: int

async def probe(http: httpx2.AsyncClient, endpoint: Endpoint) -> ProbeReply   # one keyed structured call

Bench = Callable[[Endpoint, ModelEntry], Awaitable[BenchResult]]
async def bench(endpoint: Endpoint, model: ModelEntry) -> BenchResult   # AIPerf; needs the `serving` extra

@dataclass(frozen=True)
class BenchResult:
    requests: int                     # requests served, all of them, or bench raises BenchError
    output_tokens_per_s: float        # output tokens per second over the run, all requests together
    ttft_ms: float                    # median time to first token, recorded and not gated
    itl_ms: float                     # median inter-token latency, recorded and not gated
```

`ModelEntry` refuses an entry its engine can't serve: vLLM without a GPU, and an
Ollama model without a tag, with a quantization, with tensor parallelism, or
without a tokenizer. The Ollama tag picks the quantization and is the id the
server lists. It is not a Hugging Face repo, so the entry names the repo whose
tokenizer the bench uses, such as `Qwen/Qwen2.5-0.5B-Instruct`.

`_apply` takes the entry as well as the files, because the name that a target
creates resources under comes from the entry. `_destroy` gets only the entry,
and it finds what to remove by that name, so a new handle in a new process can
tear down a deploy.

`deploy` returns an `Endpoint`: the model id the engine lists, the engine's
`/v1` base URL, and the name of the key's variable. That is what any
OpenAI-compatible client needs. The readiness poll, the gates, and the bench
call the same routes, so a caller calls what the gates checked.

`deploy` renders, applies, reads the endpoint, and waits until the endpoint
lists the model. An endpoint that names a key variable that isn't set fails the
deploy with `DeployError`, which tears it down like any other failure. Then
`deploy` runs three gates in order:

1. **An anonymous request is refused.** The check follows the engine's own
   auth. When the endpoint names a key variable, an unkeyed `GET /models` and an
   unkeyed `POST /chat/completions` must both get a 401 or a 403. An engine
   without key auth, such as Ollama, passes only when the endpoint's host is a
   loopback IP address. A hosts file can point `localhost` anywhere, so
   `localhost` fails. We don't put a proxy we wrote in front of Ollama, because
   that would be authentication we invented and would have to maintain.
2. **A keyed structured call works.** `probe` sends one keyed
   `POST /chat/completions` whose `response_format` is a `json_schema` for
   `ProbeReply`, through the target's `http_client`. It retries a transport
   error, a 429, or a 5xx. Any other error status, content that doesn't parse
   as a `ProbeReply`, or a reply that reports no completion tokens fails the
   gate. Any reply that fits the schema passes, because the gate tests the
   deploy, not the model's judgment. An earlier probe asked for a score from 0
   to 1, and `qwen2.5:0.5b` answered 4. `probe` is public, so the harness's
   `integration` stage can call it against an engine pod (H.4).
3. **`bench` meets the baseline.** `bench` runs AIPerf against the endpoint
   with a fixed workload: 8 streamed chat completions of 64-token synthetic
   prompts, 4 at a time, each capped at 128 output tokens, at temperature 0.
   AIPerf sends no new request after 600 seconds
   ([CLI options](https://github.com/ai-dynamo/aiperf/blob/main/docs/cli-options.md)),
   and a request it didn't send fails the gate. `bench` reads AIPerf's
   summary, `profile_export_aiperf.json`, into a `BenchResult`. The gate fails
   below `BENCH_FLOOR`, 80%, of the entry's `baseline_tokens_per_s`, and when
   any request fails, which raises `BenchError`. Its message is the first error
   in AIPerf's log. Time to first token and inter-token latency go in the log
   line and gate nothing.

`bench` runs `aiperf profile` in a child process, from a YAML config it writes
to a private temporary directory. AIPerf runs its controller, workers, and
record processors as services in their own processes
([architecture](https://github.com/ai-dynamo/aiperf/blob/main/docs/architecture.md)),
so it runs as a command, not as a library inside the caller's event loop.
Those services outlive the main process when it alone is stopped, so `bench`
starts AIPerf in its own process group and stops the whole group when it
returns or is cancelled. It sends SIGINT, as Ctrl-C would: AIPerf's services
ignore SIGTERM, and a measured run left nine of them sending requests after
SIGTERM, while SIGINT stops them all in under a second.

The key never goes on the command line or in the config file, where a process
listing or another user could read it. The config holds a `${...}` reference
to an environment variable in place of the key, which AIPerf fills in when it
loads the file
([YAML config](https://github.com/ai-dynamo/aiperf/blob/main/docs/tutorials/yaml-config.md#substituting-environment-variables)),
and `bench` sets that variable in the child's environment only.
`profile_export_aiperf.json` also records the run's configuration, and in a
run recorded with AIPerf 0.15.0 it shows the key as `<redacted>`. AIPerf's
other files aren't checked, so `bench` deletes the directory when it returns.

AIPerf reaches only a real endpoint, so a target takes the bench as its `bench`
argument, next to `http_client`. Tests pass a `ScriptedBench`, which reports a
fixed rate, and `ScriptedTarget` uses one. The adapter's offline tests run
`bench` against a fake `aiperf` module that records its config and the key it
received, then writes a summary recorded from a real run. Its live tests run
the real AIPerf against a keyed streaming server on loopback.

A new entry has no baseline yet: record, then enforce. Its deploy passes the
bench gate and logs the measured rate as a warning on the `swiftarena`
logger. Record that rate in `infra/models.yaml` in the PR that adds the entry,
and every later deploy enforces it. A GPU entry's baseline is measured on its
`gpu`. A CPU entry's baseline is measured on the `ubuntu-latest` runner of the
live workflow, so a slower CPU can fail the gate.

Any failure tears the deploy down before it propagates: an error in a hook, a
readiness timeout, a failed gate, or a cancelled task. A failed gate raises
`GateError`, whose `gate` attribute names the gate. Other failures raise
`DeployError`. Readiness fails at once when the endpoint refuses the key,
instead of polling until `ready_timeout`. `teardown` and `_destroy` remove only
resources the target created, such as the compose project.

```
swiftarena/serving/
  records.py           ModelEntry, ProbeReply, Engine
  base.py              DeployTarget, Endpoint, load_models, DeployError, GateError, probe, the gates
  bench.py             bench, BenchResult, BenchError: the AIPerf adapter for the throughput gate
  compose.py           ComposeTarget and ENGINES (I.1): vLLM on GPU, Ollama on CPU or Mac
infra/
  models.yaml          the one source of truth: model id, engine, GPU, tensor parallel, context, quantization, tokenizer, bench baseline
  .env.example         the names of the engine keys, with no values
```

| Target | Serves on | Reached through | Engine auth |
|---|---|---|---|
| `ComposeTarget` | the local Docker host | ports published as `127.0.0.1:host:container` only. From another machine, use an SSH local port forward. | vLLM starts with `--api-key ${VLLM_API_KEY:?set in .env}`. Ollama has no key auth, so its gate is the loopback check. |

- **One source of truth.** Engine flags come from `models.yaml` through
  `render`, never hand-copied between targets and docs. Rendered files are
  golden-tested, so a change to a target shows up as a reviewed diff.
- **Private by default.** No target opens a model port to the internet. Datastores
  and engines never get a public address.
- **Delivered files never contain a credential.** Secrets are referenced by
  environment variable or secret name.

#### Compose target

- `render` returns one `compose.yaml` per entry, whose project name is
  `swiftarena-` and the entry's name. Every `docker compose` command gets that
  file on stdin and that `--project-name`, so a command touches only that
  project.
- `ENGINES` has one `ComposeEngine` per engine: the image, pinned by tag and
  digest, the container port, the key variable, the service, and an optional
  setup command. A new engine is a new row and a new `Engine` value.
- `_apply` runs `up --detach --wait`, which waits on each engine's healthcheck,
  so an engine that crashes fails the deploy at once. Then Ollama pulls its tag
  through `exec`. `_endpoint` reads the published address back with
  `docker compose port`, so the loopback check sees the real binding.
- `_destroy` runs `down --volumes --remove-orphans`. It removes the project's
  containers, its network, and its model cache volume. Pulled images stay,
  because other projects can use them.
- Keys come from the environment. Compose reads `VLLM_API_KEY` from the
  environment, or from `.env` in the working directory. The gates and the bench
  read it from the environment only. Copy `infra/.env.example`
  to `.env`, which git ignores, set the value, and export it with
  `set -a; . ./.env; set +a`.
- Ollama has no key auth, so any process on the host can call it on
  `127.0.0.1`. On a machine that other people log in to, serve a vLLM entry.
  vLLM's `/health` and `/metrics` routes also answer without the key, on
  loopback only.
- On Linux, use Docker Engine 28.0 or later. Earlier versions let another host
  on the same network reach a port published on `127.0.0.1`.
- Golden files in `tests/serving/golden/compose/` cover every entry. After you
  change a target or an entry, run `python scripts/render_golden.py` and review
  the diff. Tests also check each rendered file for the loopback publish and the
  key reference, so a regenerated golden file can't drop them unnoticed.

`DeployTargetContract` checks what every target keeps. A deploy answers
`probe` until a new handle tears it down, and the rendered files don't contain
the key. The suite calls `probe` through the target's `http_client`, or a new
client when the target has none. A second deploy returns the same endpoint. A teardown with
nothing deployed does nothing. `render` is repeatable, and the spec rebuilds the
target. `ScriptedTarget` in `swiftarena.testing.serving` is the second
implementation. It serves on an in-memory `ScriptedEngine` through a mock
transport, so it passes the contract offline. Its tests make each gate fail and
check that the deploy was torn down.

Tests that need real services carry the `live` marker, which the default
`pytest` run deselects. `ComposeTarget` runs the contract live with the
`qwen-05b` entry on Ollama. The `serving-compose` job in
`.github/workflows/live.yml` runs those tests on `ubuntu-latest`. It also
checks that the published port listens on `127.0.0.1` only, and that teardown
left no container, volume, or network behind. vLLM needs a GPU, so the golden
files are its only test.

## Package layout

Every connector family is a subpackage with the same shape: `base.py` holds the
abstract base, and each other module is one integration.

```
swiftarena/
  __init__.py      core public API
  _version.py
  errors.py        SwiftArenaError, ItemError, the sandbox and task errors, CampaignError
  types.py         JsonDict
  connectors.py    RetryPolicy, PerLoop
  components.py    ComponentSpec, build, spec_of, BUILTINS
  sandboxes/       base.py (Sandbox, Session, Job, Limits, JobResult, OutputCapture), docker.py (DockerSandbox)
  serving/         records.py (ModelEntry, ProbeReply), base.py (DeployTarget, Endpoint, DeployError, GateError, probe), bench.py (the AIPerf adapter), compose.py (ComposeTarget)
  testing/         ScriptedSandbox, ScriptedResult; serving.py (ScriptedTarget, ScriptedEngine, ScriptedBench); contracts/ with one suite per family (SandboxContract, DeployTargetContract)
  api/             app.py (create_app), models/ (every API model, Principal), routes/, services/ (CampaignService, EvaluatorService), auth.py, errors.py, sockets.py (TaskServer)
  records.py       Record, the ids and their constrained forms
  aws/             records.py (AwsConfig), clients.py (AwsClients, iterate_in_thread)
  artifacts/       records.py (ArtifactRef, ReportKey), base.py (ArtifactStore), file.py, memory.py, s3.py (S3ArtifactStore), testing.py
  researchers/     records.py (Researcher, PluginRef, Session)
  targets/         records.py (Hardware, Engine)
  evaluators/      records.py (Evaluator, AccuracyRule, PerfRule, Baseline, StageReport, LeaderboardEntry)
  campaigns/       records.py (CampaignDefinition, Campaign), campaign.py (load_campaign, revise_campaign)
  experiments/     records.py (candidates, Experiment), submit.py
  executors/       records.py (TaskSpec, Container), base.py (Executor), docker.py (DockerExecutor), frame.py, testing.py
  worker.py        the pod roles
  cli.py           the swiftarena command
```

## Quality bar

- `ruff check`, `ruff format --check`, `mypy --strict`, and `pytest` gate CI on
  Python 3.11 to 3.13.
- The default test run never touches the network. Scripted fakes drive logic
  tests: `ScriptedSandbox` replays results, and `ScriptedTarget` serves on a
  `ScriptedEngine` behind a mock HTTP transport, so the gates send real
  requests with no socket.
- Tests assert observable behavior: records, files, requests sent to the
  service, and error types.
- Comments only for constraints the code can't express. Docstrings only for the
  public API contract, one line.

### Docs stay in sync

Docs drift when they're maintained by hand, so CI enforces sync:

| Check | Catches |
|---|---|
| `mkdocs build --strict` | broken links and anchors |
| `tests/test_docs.py` runs every `python` block in `docs/src/` and `README.md` under pytest, offline, against scripted fakes | examples that no longer run |
| API reference generated from docstrings (mkdocstrings) | signatures documented by hand |
| `scripts/check_docs.py`: every backticked capitalized name, `swiftarena` path, or decorator in `design.md` is in `swiftarena.__all__`, or is a public attribute of a `swiftarena` module, unless its line or nearest heading names a harness roadmap step such as "(H.1)". The script's docstring has the full rule. | design names that the code renamed or dropped |
| Every Mermaid diagram renders with `mmdc` | diagram syntax errors |

A page's `python` blocks run in order in one namespace, so a later block can use
an earlier block's names. Interface sketches, like the ones in this document,
are signatures rather than programs. Fence them as `pyi`, the stub-file
language: they get Python highlighting, and the docs tests skip them.

`design.md` is the source of truth for interfaces and tables. The architecture
page holds the diagrams and links to design sections, not copies of their
tables. A PR that changes public behavior updates the docs in the same PR, and
the checks above fail it otherwise.

## Decisions

| Decision | Why |
|---|---|
| One distribution, a core, and the harness on it | One install and one version for every part, so the parts can't drift apart. A test, not a package boundary, keeps the core from importing the harness. A part splits into its own distribution only when it needs its own release cycle. |
| Keys by variable name, read at call time | A spec is shared and stored, so it holds the name, never the key. The gates and the bench read the key when they send a request, so a target, or a spec, can be built where the key isn't set. |
| No model-provider layer in the core | The core calls only engines it deployed, and their OpenAI-compatible routes take one HTTP request. Researchers reach Amazon Bedrock through the harness's own gateway (H.8), so no core code calls a hosted model. LiteLLM brought a large dependency, pinned to one minor release, and a provider contract suite in CI, for calls the harness no longer makes. |
| The contract gate is one HTTP request | `probe` sends the request that a caller sends, `response_format` with a `json_schema`, and checks the reply and its token count. It retries only what a repeat can fix, such as an engine that answers 503 while it warms up, so a broken schema fails at once. |
| `DeployTarget.deploy` returns an `Endpoint` | It is the smallest value an OpenAI-compatible client needs: the served model id, the `/v1` base URL, and the key variable. The gates and the bench call those routes, so a caller calls what the gates checked. |
| Offline suites run over a mock HTTP transport | `ScriptedEngine` answers `/models` and `/chat/completions` behind `httpx2`'s mock transport, so the gates, `probe`, and the contract suite build and send real requests with no socket. |
| `httpx2` is a core dependency | The gates, `probe`, `ScriptedEngine`, and the connector skeletons import it directly. |
| Break the v0.1 API | The provider-by-task class grid does not scale. v0.1 stays at tag `v0.1-legacy`. |
| Drop in-process transformers models | They make torch a core dependency and cannot run in CI. vLLM and Ollama serve the same models over HTTP. |
| Drop OWLv2 and YOLOWorld detection | Out of scope. Available in `v0.1-legacy`. |
| Python 3.11+ | 3.10 is end-of-life. `asyncio.TaskGroup` is available. |
| hatchling and pip/uv instead of Poetry | Standard PEP 621 metadata. |
| Async core | Engine calls, sandbox jobs, and deploys are I/O-bound, so concurrency is the main throughput lever. |
| Connector families as abstract bases with fixed templates | A new sandbox or deploy target writes only its hooks and passes its family's contract suite. Retries, error mapping, and security gates live once, in the base, so an integration can't skip them. |
| Each base ships with two implementations | A base with one implementation is shaped by that one. Sandboxes have `DockerSandbox` and `ScriptedSandbox`, and deploy targets have `ComposeTarget` and `ScriptedTarget`. |
| Only `DockerSandbox` ships | The harness has no caller for the Modal or Fargate sandboxes, and Fargate has no GPU. Tag `v0.2-rl` keeps both. No-network isolation is proved by the contract suite, not by configuration. |
| `DockerSandbox` drives the `docker` CLI, not an SDK | It adds no dependency. The CLI already reaches `ssh://` hosts, and asyncio subprocesses stream stdin and output without threads. docker-py is synchronous, needs a hijacked raw socket to send stdin to an exec, and needs paramiko for SSH. aiodocker has no SSH transport. The cost is one process per call, and an exit code that the CLI's own errors share with the job. `DockerSandbox` tells them apart from the container's state. |
| Sandbox images pinned by digest, enforced by the base | A tag can move between two runs of one fingerprint, so two results with one fingerprint could come from two environments, and a re-pushed tag runs new code. A digest can't move. A local build is pinned by its image id, `sha256:<id>`. |
| Keyless Ollama only on loopback | Ollama has no key auth. A proxy we wrote in front of it would be authentication we invented and would have to maintain, so the anonymous gate requires a loopback address for a keyless engine instead. |
| Bench baselines are recorded, then enforced | A baseline is a measurement on named hardware. A new entry's first deploy measures it, and the PR that adds the entry records it. |
| AIPerf for serving benchmarks | It is NVIDIA's benchmark tool, Apache-2.0 and maintained. It sizes prompts and outputs in the model's tokens, streams, and reports time to first token, inter-token latency, and goodput as well as throughput. It also generates seeded, fixed-length traffic at a rate or a concurrency and grades accuracy benchmarks, so one tool serves the bench gate and both of the evaluators' axes ([harness](harness.md#two-axes)), and we maintain no benchmark of our own. It runs as a child process because it runs its own services, and it brings transformers, datasets, and pandas into the `serving` extra. |
| AIPerf pinned to one minor release | `aiperf>=0.15,<0.16`. It is still 0.x and has shipped a minor release about every month in 2026 ([PyPI](https://pypi.org/project/aiperf/#history)), so a minor bump is a deliberate change that reruns the bench tests and a live deploy. |
