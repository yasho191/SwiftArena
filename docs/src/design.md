# Design

SwiftArena is an open-source, self-hostable reward layer for RL on LLM agents.
It produces rewards and labels on what models do, and it checks them before a
trainer optimizes against them: agreement with people, resistance to known
exploits, and stability between runs. Every reward a trainer receives is on
record, so a run can be audited and diffed afterwards. Training and environment
runtimes are out of scope. TRL, verl, OpenRLHF, and the `verifiers` library run
them on what SwiftArena emits.

SwiftArena is one distribution, `swiftarena`, made of a core and the components
built on it. SwiftAnnotate, in `swiftarena.annotate`, is the first component. It
is the labeling and reward layer: judges, validators, the labeler, record
stores, dataset runs that resume after a crash, and the
[trust checks](#reward-trust) on all of them. Text comes first: prompt and
response pairs, then multi-turn agent trajectories. Images, audio, and video
come later on the same core. The same labeler serves offline dataset runs and
online rewards inside a trainer.

This page has two parts. [Core](#core) covers the `swiftarena` package, and
[Annotate](#annotate) covers SwiftAnnotate.

## Packages and the dependency rule

| Package | Part | Holds | Public API |
|---|---|---|---|
| `swiftarena` | Core | What any RL-gym component needs: types, errors, component specs and the registry, connector helpers, backends, sources, sandboxes, serving, and the scripted fakes and contract suites in `swiftarena.testing` | `swiftarena.__all__` |
| `swiftarena.annotate` | Annotate (SwiftAnnotate) | Labels and rewards: annotators, validators, judges, the run context, the labeler and its records, record stores, dataset runs, and tasks. `swiftarena.annotate.testing` holds `MemoryStore`, `assert_deterministic`, and `StoreContract`. The Lean pack and the other verifier packs land here. | `swiftarena.annotate.__all__` |

Dependencies point one way. A component imports the core, and the core never
imports a component, not even under `TYPE_CHECKING`. `tests/test_layering.py`
enforces the rule in two ways. No core file imports `swiftarena.annotate`, and
importing every core module loads no `swiftarena.annotate` module.

The registry is the one place where the core names a component. `BUILTINS`
maps names such as `labeler` to import-path strings, and `build` imports a
module only when a spec names it. A stored spec therefore rebuilds without the
caller importing the component first.

A module belongs in the core when a component other than SwiftAnnotate would
need it. Otherwise it belongs to the component that uses it. Each borderline
name went where its users are:

- `Item` and `PromptResponse` stay in the core. Sources yield them, and the
  source contract runs on them.
- `Score` lives in `swiftarena.annotate`. Judges return it, validators return
  it, and the run context rebuilds it from the journal. No core module reads it.
- `RunContext` and the journal live in `swiftarena.annotate`. Their methods run
  annotators and validators.
- `Undecidable` and `ResumeConflictError` live in `swiftarena.annotate.errors`.
  Judges raise the first, and record stores raise the second.
- The scripted fakes split by what they fake. `ScriptedBackend` and
  `ScriptedSandbox` fake core connectors, so they stay in `swiftarena.testing`.
  `MemoryStore` holds label records, so it lives in `swiftarena.annotate.testing`.

A name moves down into the core when a second component needs it. A move down
keeps dependencies one-way, so it needs no other change.

## Goals

- A small set of abstractions that every task is built from. A new task adds
  classes and never adds pipeline code.
- Datasets of millions of items with bounded concurrency and crash-safe resume.
  Memory is bounded by the items in flight plus about 130 bytes per item id, for
  resume and duplicate detection. Beyond tens of millions of items, shard the run.
- Every label traces back to the models, prompts, and settings that produced it.
- Before training on a judge, a user can measure it: agreement with human
  labels, stability under resampling, and resistance to known exploits. Each
  measurement is tied to the judge's fingerprint.
- Two runs of a reward can be diffed down to the component that changed and
  the items it moved.
- Tests run without network or GPUs.
- Neither the core nor SwiftAnnotate knows a modality or a domain. Text tasks
  ship first. Other modalities (images, audio, video) and domain verifier packs
  (math, code, Lean) plug in without changing either.

## Non-goals

- Training. We emit datasets and reward functions. TRL, verl, or OpenRLHF train.
- Environment runtimes and rollout loops. The `verifiers` library and the
  trainers run them, and SwiftArena plugs in as their reward.
- Native connectors to every provider. `LiteLLMBackend` reaches every provider
  through LiteLLM, behind our own `Backend` interface.
- Hosting models in-process. vLLM, SGLang, or Ollama serve local models over
  their OpenAI-compatible endpoints.
- The platform (API server, workers, web UI, human review) during the core phases.
  The core ships the hooks it needs. See [Platform (later)](#platform-later).

## Architecture

```
items ──▶ label_dataset ──▶ Labeler ──▶ Annotator ──▶ Backend ──▶ model API
               │                 └────▶ Validator ──▶ Backend
               ▼
         run directory (labeler.json, records.jsonl)
```

| Piece | Part | Owns | Depends on |
|---|---|---|---|
| `Backend` | Core | One model call that returns validated structured output. Retries and provider quirks. | Messages, output type |
| `Annotator` | Annotate | Turns an item into a label. A judge is an annotator whose label is a `Score`. Code or model. | Backend, or nothing for code |
| `Validator` | Annotate | Scores a label in `[0, 1]` with a reason. Code or model. | Backend, or nothing for code |
| `Labeler` | Annotate | Per-item policy. Annotate, validate, retry with the critique as feedback. | Annotator, Validator |
| `label_dataset` | Annotate | Streaming, concurrency, resume, progress, the run directory. | Labeler |

The items come from a core `ItemSource` or any iterable, and the run directory
is an annotate `RecordStore`. The Labeler labels one item at a time, so it can
serve as an online reward function without a dataset run.

## Core (`swiftarena`) {#core}

This part covers the `swiftarena` package. Everything in it is public through
`swiftarena.__all__`, except the test helpers in `swiftarena.testing`.

### Types (`swiftarena.types`) {#types}

Pydantic models for anything serialized or parsed at a boundary. Frozen
dataclasses for runtime values.



```pyi
JsonDict = dict[str, JsonValue]

class Usage(BaseModel):        # frozen, supports +
    input_tokens: int = 0
    output_tokens: int = 0

class Item(BaseModel):         # frozen; id is unique and stable across runs
    id: str

class TextPart(BaseModel):     type: Literal["text"]; text: str

class Message(BaseModel):      # frozen
    role: Literal["system", "user", "assistant"]
    content: str | list[TextPart]
    # Message.system(text), Message.user(*parts), Message.assistant(text)

class PromptResponse(Item):    # the basic text item: one prompt, one response, an optional gold reference
    prompt: list[Message]
    response: str
    reference: str | None = None

@dataclass(frozen=True)
class Output(Generic[T]):      # a component's result and the tokens spent producing it
    value: T
    usage: Usage = Usage()
```

`Output` lives here rather than in `backends` because backends, annotators,
validators, and the run context all return it.

Content is a list of parts so that new modalities extend the union without
breaking callers. M.1 adds `ImagePart(source, detail)`, where `source` is a path,
an http(s) URL, or a data URI that is read only when sent. M.2 and M.3 add audio
and video parts the same way.

#### Trajectories (Phase 1, `swiftarena.trajectory`)

Phase 1 adds `role="tool"`, `ToolCall`, and `tool_calls` / `tool_call_id` to
`Message`, so prompts and agent transcripts share one conversation model.

```pyi
class TaskSpec(BaseModel):   instruction: str; environment: str | None; reference: str | None
class Outcome(BaseModel):    env_reward: float | None; success: bool | None
class Trajectory(Item):      task: TaskSpec; messages: list[Message]; outcome: Outcome | None
```

A step is one assistant message plus the tool results that answer it.
`Trajectory.steps()` derives them, and step labels refer to steps by index.

### Errors (`swiftarena.errors`) {#errors}

```
SwiftArenaError
├── ItemError                    this item cannot be processed; recorded as failed, run continues
│   ├── Undecidable              annotate: a judge cannot score this item; Fallback catches it
│   ├── BackendError             retryable = False (auth, bad request)
│   │   ├── TransientBackendError    retryable = True (408, 409, 429, 5xx, timeout, connection)
│   │   └── OutputParseError         retryable = True (output failed schema validation)
│   └── SandboxError             retryable = False (bad or unpinned image, rejected job, a failed teardown)
│       └── TransientSandboxError    retryable = True (provider capacity, lost session)
├── DeployError                  a deploy or teardown step failed; a failed deploy is torn down
│   └── GateError                a deployed endpoint failed a gate; `gate` names which one
├── BenchError                   GuideLLM could not serve the bench workload; the bench gate raises it as a GateError
└── ResumeConflictError          annotate: the record store belongs to a different labeler config
```

`swiftarena.errors` holds the base, `ItemError`, and the backend and sandbox
errors. `swiftarena.serving` holds `DeployError`, `GateError`, and
`BenchError`. The two classes marked annotate live in
`swiftarena.annotate.errors`. Each connector family adds its error classes
under this tree. `RetryPolicy` retries an error when its `retryable` is true,
using exponential backoff with full jitter. The Labeler catches only
`ItemError`. Any other exception is a bug and stops the run.

### Components and specs (`swiftarena.components`) {#components-and-specs}

A spec is a component's registry name and constructor arguments as JSON. Specs
let the same components run from Python today and from YAML pipelines and
distributed workers later.

```pyi
class ComponentSpec(BaseModel):   # frozen
    type: str                      # registry name ("litellm_backend", "rubric_judge") or import path ("pkg.judges:exact_match")
    version: str | None = None     # the component's `version` attribute, for code the params can't describe
    params: dict[str, JsonValue]   # constructor arguments; nested components appear as nested specs
    runtime: dict[str, JsonValue] = {}   # constructor arguments that can't change a label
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
  change a label: `LiteLLMBackend`'s `timeout` and `retry`, `ScriptedBackend`'s
  `latency` and `retry`, and a code judge's `run_in`. Every other argument is in `params` and changes the
  fingerprint. The spec keeps both, so provenance and reconstruction are the same
  data.
- Secrets never appear in a spec. Backends store the name of the environment
  variable that holds the key.
- `version` stands for the code that turns an item into a label, which params
  can't describe. `spec_of` copies a component's `version` attribute into the
  spec, and the fingerprint includes it. `build` raises `ValueError` when the
  built component's `version` differs from the spec's. Code judges take `version`
  in `@code_judge`. Model-backed tasks, meaning `LLMAnnotator`, `LLMValidator`,
  and every task built on them, set the class attribute `version`. Bump it
  whenever that code changes, so a run directory never mixes labels from two
  versions.
- Code judges serialize as `type: "code_judge"` with their `version`, the
  function's import path, and `options`, plus `run_in` as a runtime setting.
  `build` imports the `@code_judge` at that path.
- Phase 0 resolves built-in names and import paths. Plugin discovery through the
  `swiftarena.components` entry-point group arrives with the CLI (P.1).

### Connectors (`swiftarena.connectors`) {#connectors}

A connector is anything that talks to a system outside the process: a model
provider, a sandbox, a dataset location, a record store, or a deploy target. Each
kind of connector is a family with one abstract base. The base is a fixed
template: it owns retries, error mapping, limits, security checks, and
validation, and a new integration fills in a few abstract hooks. A new
integration never adds a branch to the runner, the labeler, or another
connector.

| Family | Base | Template the base owns | Hooks an integration writes | Ships |
|---|---|---|---|---|
| Inference | `Backend` | retries, parsing into the output type, usage across attempts | `_complete` | `LiteLLMBackend` (N.1) |
| Item source | `ItemSource` | validation into `item_type`, errors that name the row's location | `_rows` | `JsonlSource` (0.7); object stores and Hugging Face later |
| Record store, in `swiftarena.annotate` | `RecordStore` | the fingerprint check, `ResumeConflictError`, the stored header, open and closed state | `_claim`, `_records`, `_append`; optional `_open`, `_close` | `RunDirectory`, `MemoryStore` (0.7); Postgres (P.2) |
| Sandbox | `Sandbox` | the pinned-image check, file paths kept in `/workspace`, the client-side timeout, output truncation, teardown on every path, a session cap, retries of whole one-shot jobs, one-command sessions | `_create`, `_write`, `_exec`, `_destroy`; optional `_launch` | `DockerSandbox`, `ScriptedSandbox` (S.1), `ModalSandbox` (S.2), `FargateSandbox` (S.3); RunPod (S.4) |
| Deploy target | `DeployTarget` | render, apply, readiness, the anonymous-refusal check, contract and bench gates, teardown when any step fails | `_render`, `_apply`, `_endpoint`, `_destroy` | `ComposeTarget` (I.1); AWS (I.3), Modal (I.4) |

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
- **One retry layer.** Families that call a service per item (backends, sandboxes)
  take a `retry: RetryPolicy`, which retries an error whose `retryable` is true.
  An integration marks a provider error retryable only if a repeat can succeed.
  The SDK's own retries are turned off.
- **Errors map into the shared tree.** A hook raises its family's error classes,
  so the labeler and the runner never see provider exception types.
- **Spec discipline.** Constructor arguments that can change a label go into
  `params`. Operational ones such as timeouts, retries, and concurrency caps go
  into `runtime`. Secrets appear only as the name of the environment variable
  that holds them.
- **Lazy SDKs.** A connector imports its SDK inside its module, at first use,
  so `import swiftarena` never pulls a provider SDK. A sandbox or target SDK is
  an optional extra, such as `swiftarena[modal]`. LiteLLM, the one provider
  layer, is a core dependency, and the first model call imports it.
- **Per-loop clients.** A connector nested in a labeler, such as a backend or a
  sandbox, opens its client lazily, once per event loop, through the shared
  `PerLoop` helper. A run-level connector, such as a store, is opened and closed
  by the runner.
- **A contract suite earns a registry entry.** `swiftarena.testing.contracts`
  has one pytest class per core family, and
  `swiftarena.annotate.testing.contracts` has `StoreContract`. An integration's
  test module subclasses its family's class and overrides the `connector`
  fixture. The fixture returns a function, because
  a contract needs more than one connector per test: `SourceContract` calls it
  with rows to get a source over them, `StoreContract` calls it for each new
  handle onto one store, and `BackendContract` calls it with a fault to inject.
  Source and store contracts run offline. `SandboxContract`,
  `DeployTargetContract`, and `BackendContract` run against real services, so
  their live subclasses carry the `live` marker, which the default `pytest` run
  deselects. `DeployTargetContract` also runs offline against `ScriptedTarget`,
  and `BackendContract` against `LiteLLMBackend` on a `ScriptedEngine`, through
  LiteLLM's mock response.

#### Adding an integration

1. Create `<name>.py` in the family's subpackage, such as
   `swiftarena/sandboxes/`, or `swiftarena/annotate/stores/` for a store. It
   holds one subclass of the family base.
2. Write the hooks. Put constructor arguments in `spec()` by the rule above.
3. Map the provider's errors into the family's error classes.
4. Add the registry name to `BUILTINS` and the SDK to an extra in `pyproject.toml`.
5. Add `test_<name>.py` to the family's test folder, such as `tests/sandboxes/`
   or `tests/annotate/stores/`. Subclass the family contract, and add a row to
   the family table in this document.

`docs/src/connectors.md` holds a runnable skeleton and its test module for each
built family. The docs tests run them, so the skeletons can't drift from the
bases.

### Sources (`swiftarena.sources`) {#sources}

Item sources are a connector family (see [Connectors](#connectors)).

```pyi
@dataclass(frozen=True)
class Row:
    location: str                    # where the row came from, such as "data.jsonl:12"
    data: str | bytes | JsonDict     # one item as JSON text or a decoded object

class ItemSource(ABC, Generic[ItemT_co]):            # covariant, like Iterable
    item_type: type[ItemT_co]
    def __aiter__(self) -> AsyncIterator[ItemT_co]: ...  # template: validates each row, errors name its location
    def spec(self) -> ComponentSpec: ...                 # abstract
    def _rows(self) -> AsyncIterator[Row]: ...           # hook: every row in order, once per pass
```

- **Two implementations.** `JsonlSource(path, item_type)`, plus any plain
  iterable, which `label_dataset` accepts for lists and generators. The
  platform adds object-store sources behind the same base.
- `JsonlSource` reads lazily and skips blank lines. A line that doesn't parse as
  `item_type` raises `ValueError` naming `path:line`.
- A class in a spec, such as `item_type`, encodes as
  `{"type": "import", "params": {"path": "module:Name"}}`, and `build` imports it.

### Sandboxes (`swiftarena.sandboxes`) {#sandboxes}

Untrusted code, such as a patch or a script an agent wrote, never runs
in-process. Judges run it through a `Sandbox`.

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
  under its control, so judges that run tests own their exploit fixtures, as the
  Lean pack does. A job also can't turn a failing result into an infrastructure
  error. A policy under RL pressure would learn to prefer an error over a zero.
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
  that an agent chose fails its item instead of the run.
- **Cost is bounded.** `max_sessions` (runtime) caps concurrent sessions per
  sandbox in each event loop, independent of the run's `concurrency`.
- **Implementations.** `DockerSandbox`, `ModalSandbox`, `FargateSandbox`, and `ScriptedSandbox` in
  `swiftarena.testing`. `ScriptedSandbox` runs nothing. It replays
  `ScriptedResult` values in order and records what each session received. The
  template tests and offline judge tests use it.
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
| `ModalSandbox(app_name="swiftarena-sandbox")` | Modal Sandboxes, one per session, in one Modal app | `block_network=True`, CPU and memory limits with the request equal to the limit, a lifetime that stops a leaked sandbox, and no ports, secrets, volumes, or identity token. Modal runs each sandbox as a gVisor container or a microVM. Credentials come from Modal's own token environment variables. The job can't be given a non-root user, and the `ModalSandbox` notes below list every gap. |
| `FargateSandbox` (S.3) | AWS ECS Fargate, one task per session, on the stack in `infra/aws/fargate-sandbox.yaml` | A fresh microVM for every task, which Lambda doesn't give. No task IAM role. A subnet with no route out of the VPC, whose only reachable addresses are the ECR, S3, and CloudWatch Logs endpoints that image pulls and log delivery need. One command per session. See [`FargateSandbox`](#fargate-sandbox). |
| `RunPodSandbox` (S.4) | RunPod | Ships only if the egress probe passes. Otherwise RunPod serves models as a deploy target, and `DockerSandbox` over SSH covers a self-managed GPU host. |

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
  image belongs to each job, so it is in the spec of the judge that builds the
  job.

`ModalSandbox` drives the `modal` SDK, the `modal` extra. Without the extra,
the first session raises `SandboxError` with the install command, so each item
fails with that error instead of the run stopping on `ModuleNotFoundError`.

- **Account.** The SDK reads the token from its own environment variables or
  `~/.modal.toml`, and the spec holds none of it. Every session is a sandbox in
  the Modal app `app_name`, which the first session creates. The SDK runs its
  client on its own event loop in a background thread, so `ModalSandbox` needs
  no `PerLoop`.
- **What an image needs.** The pinned reference is pulled from its registry. Its
  entrypoint is cleared, so `sleep infinity` keeps the sandbox alive, as under
  Docker. Files arrive through Modal's filesystem API, so the image needs no
  `tar`. A local image id `sha256:<id>` can't be pulled.
- **Timeouts.** The base's client-side deadline is the only per-command
  timeout. A command that runs past it keeps running until the session ends
  and the sandbox is terminated. Every sandbox also stops at `lifetime_s`
  (runtime, default 3600; Modal allows up to 24 hours), which bounds a session
  that `_destroy` failed to stop. A command still running at that point loses
  its session.
- **Lost sessions.** As with Docker, a failed call or a non-zero exit is the
  job's own result, unless Modal reports that the sandbox has stopped. Then the
  hook raises `TransientSandboxError`.
- **Teardown.** `_destroy` terminates the sandbox and waits until Modal reports
  it stopped. Each sandbox is named `swiftarena-<hex>`, so a create that fails or
  is cancelled can find the sandbox it may have started and terminate it.
- **Spec.** `app_name`, `lifetime_s`, `max_sessions`, and `retry` are runtime
  settings.
- **SDK retries.** The SDK retries some calls itself and has no setting to turn
  that off, so a transient error reaches the base only after the SDK's own
  attempts.
- **Weaker isolation than Docker.** Modal's exec API takes no user, so the job
  can't be moved off the image's user, which is root in most images. There is
  no setting for a read-only root, a capability drop, `no-new-privileges`, a
  pids limit, or a disk cap. An image's own `/workspace` files stay visible.
- **A job may turn a failure into an error.** A root job may be able to stop its
  own sandbox, for example by killing the `sleep` that keeps it alive.
  `ModalSandbox` then reports a lost session, the base reruns the job, and the
  item ends in an error instead of a zero. That breaks the rule that a job
  can't turn a failing result into an infrastructure error. The contract
  doesn't test that rule yet, and no live run has checked it. Until one does,
  judge RL rewards with `DockerSandbox`.
- **The live run.** The `sandbox-modal` job in `.github/workflows/live.yml`
  type-checks the code against the real SDK and runs the offline tests with it.
  It runs the contract only when the repository has both Modal token secrets.
  Without them it skips the contract and says so in the log. A failing test
  with the secrets set fails the job.

#### `FargateSandbox` (S.3) {#fargate-sandbox}

Untrusted code on Fargate must have (a) no network path, (b) no AWS
credentials, (c) no way to forge its result, and (d) a fresh microVM per
session. The question is how a job gets into a task and how its result gets out.

| Candidate | (a) network | (b) credentials | (c) forgery | Verdict |
|---|---|---|---|---|
| ECS Exec into a running task | needs an `ssmmessages` endpoint, which the job can reach too | needs a task role with `ssmmessages` permissions, and any process in the task can read its credentials from `169.254.170.2` | output and exit status pass through the SSM agent inside the job's own container, and ECS Exec doesn't report the exit code | rejected: breaks (a), (b), (c) |
| An agent in the image that fetches the job and uploads the result through S3 presigned URLs | needs S3 for jobs and results | a presigned URL is a bearer capability for one object | the job runs where the agent runs, so it can read the upload URL and put its own result there | rejected: breaks (c) |
| An agent in the task that keeps a session warm and takes each command from S3 or DNS | the same S3 path | none | each exit code comes from inside the job's container, behind a user boundary rather than a container boundary | rejected: weakens (c), and needs an HTTP or DNS client in every image |
| RunTask overrides in; the exit code from `DescribeTasks` and the output from a relay container's log stream out | only the AWS endpoints that image pulls and logs need | none: the task has no role | the exit code comes from the Fargate agent, and the output is framed by a container the job can't reach | chosen |

The chosen design runs each session as one task with two containers from the
job's image:

- **Delivery.** `RunTask` overrides carry everything. The job's files travel as
  a gzipped tar and its stdin as base64, in environment variables of the
  `relay` container. The command is the `job` container's command. ECS caps
  overrides at 8,192 characters, so a job's command, files, and stdin must fit
  in about 6 KB once encoded. A bigger job raises `SandboxError` before any
  task starts.
- **Setup.** The `relay` container runs as root with only `CAP_CHOWN`. It
  unpacks the files into `/workspace`, gives `/workspace` to user `65534`, and
  creates two FIFOs. The `job` container runs as `65534` with a read-only root
  and every capability dropped. It waits for the relay, then runs the command
  in `/workspace` with stdin from a file and stdout and stderr into the FIFOs.
- **Collection.** The relay reads both FIFOs, keeps `output_bytes` of each,
  and prints them as numbered base64 lines on its own stdout, then a count per
  stream and an end line. The `awslogs` driver ships that stream with the
  execution role, which the Fargate agent holds outside every container. The
  client reads it with `GetLogEvents` and takes the exit code of the `job`
  container from `DescribeTasks`.
- **Timeouts.** A session runs one command, so `single_command` is true. The
  new `_launch` hook boots the task and returns once the `job` container runs,
  so neither the boot nor the image pull counts against `timeout_s` or
  `seconds`. Then `_exec` polls the task. At `timeout_s` it stops the task,
  collects the output printed so far, and returns `None`, which the base
  reports as a timed-out command.

How the chosen design keeps each property:

| Property | Holds? | Why |
|---|---|---|
| (a) No network path | No, for three AWS endpoints | Fargate sends image pulls and log delivery through the task's own network interface, so the containers share a path to ECR, S3, and CloudWatch Logs. Nothing else is reachable. The subnet's route table has only the local route and the S3 gateway route, and the VPC has no internet or NAT gateway. The security group allows TCP 443 to the endpoints and the S3 prefix list only. DNS Firewall answers `amazonaws.com` names and returns NXDOMAIN for the rest. Endpoint policies admit only the execution role, plus `s3:GetObject` on the ECR layer bucket, so a request without credentials gets nothing. A job that carries another account's credentials can still send signed requests that the endpoints deny. If that account's CloudTrail records the denials, those calls are a covert channel. We have not measured it. |
| (b) No credentials | Yes | The task definition has no task role, so `169.254.170.2` serves no credentials. The execution role pulls the image and ships logs from the Fargate agent, never from a container. The caller's policy has no `iam:PassRole`, so a `RunTask` call can't add a role through its overrides. `FargateSandbox` also refuses a task definition that has one. |
| (c) No forged results | Yes, up to a kernel exploit in the task's microVM | The exit code comes from the Fargate agent. The output is framed by the relay, in a container with its own process and mount namespaces and another user, so the job's bytes reach the log stream only as its own stdout and stderr. A job can't make its result look like an infrastructure error: setup failures are judged from the relay's exit code, and the relay finishes setup before the command starts. |
| (d) Fresh microVM per session | Yes | Each session is one task, and each Fargate task runs in its own microVM. |

`FargateSandbox(stack="swiftarena-sandbox", *, region=None, start_timeout_s=600.0, session=None, max_sessions=4, retry=DEFAULT_RETRY)`
runs it:

- **The stack.** `infra/aws/fargate-sandbox.yaml` is rendered from
  `swiftarena/sandboxes/fargate_stack.py` and golden-tested, so a change to the
  stack shows up as a reviewed diff. It creates a VPC with one subnet and no
  internet gateway, NAT gateway, or IPv6; interface endpoints for `ecr.api`,
  `ecr.dkr`, and `logs`, and a gateway endpoint for S3; the DNS Firewall rules;
  an ECS cluster; a log group that keeps output for one day; an ECR repository
  with immutable tags; the execution role; the task definition; and the
  caller's managed policy. With `GitHubRepository` set, it also creates the role
  that GitHub Actions assumes. `FargateSandbox` reads the stack's outputs with
  `DescribeStacks`.
- **One image per stack.** The task definition pins the `ImageDigest`
  parameter, which defaults to the contract's `python:3.12-slim`. A job whose
  image has another digest raises `SandboxError` before any task starts. Copy
  an image into the stack's repository with its digest kept, as
  `skopeo copy --all --preserve-digests` does.
- **The task definition is checked.** Before the first session, the sandbox
  reads the task definition and refuses one that has a task role, or whose
  containers differ from this version's in their scripts, users, mounts,
  capabilities, init process, process limit, or log driver. Redeploy the
  template after upgrading SwiftArena.
- **What an image needs.** The scripts run under the image's `sh` and use
  `base64`, `tar` with gzip, `head`, `cat`, `mkfifo`, `chown`, `chmod`, and
  `sleep`. Debian-based images such as `python:3.12-slim` have them.
- **Limits.** Task CPU rounds up to a size Fargate offers, and task memory to
  the next size above `memory_mb` plus 64 MiB for the relay. The job's container
  is capped at `memory_mb` and the relay's at 64 MiB, so a job can't starve the
  relay. Fargate has no pids limit, so the job's user may run 256 processes
  through the `nproc` limit. Fargate has no swap.
- **Timing.** `timeout_grace_s` is 60 seconds. `seconds` runs from the job
  container's start until the output is read from CloudWatch Logs, so it
  includes a few seconds of log delivery after the command ends.
- **A deadline inside the task.** The relay ends the task `timeout_s` plus 120
  seconds after it starts. A task whose client died outlives it by that much at
  most.
- **Errors.** boto3 makes up to three attempts at each call. `RunTask` is safe
  to retry, because its `clientToken` is the session id. Throttling, 5xx replies,
  connection errors, no capacity, and a task that stops before its output
  arrives raise `TransientSandboxError`, so `run` reruns the job. A denied call,
  a missing stack or output, missing credentials or region, an image that fails
  to pull, a task definition that doesn't match, and a relay that fails to set
  up the job raise `SandboxError`.
- **Leftovers.** Each task is started by its session id. When the reply to
  `RunTask` is lost, `_destroy` finds the task with `ListTasks` and stops it. If
  `StopTask` fails, the error names the `aws ecs stop-task` command that stops
  the task.
- **SDK.** boto3, in the `aws` extra, imported on first use and called through
  `asyncio.to_thread`. Its clients are thread-safe, and a session makes about
  one call a second. aioboto3 would pin botocore and aiohttp to narrow ranges
  for no gain at that rate.
- **Spec.** `stack`, `region`, `start_timeout_s`, `max_sessions`, and `retry`
  are runtime settings, because a stack's image is the job's and its isolation
  is the template's. `session`, a boto3 session for other credentials, stays
  out of the spec, so a rebuilt sandbox uses the default credential chain.
- **Tests.** Offline, the real relay and job scripts run under `sh` against a
  local stand-in for ECS, CloudFormation, and CloudWatch Logs. Every request
  and reply is checked against botocore's model of its service, and every
  `AWS_` setting is cleared, so no offline test can reach AWS. Live,
  `SandboxContract` and probes of the task's user, mounts, capabilities,
  credentials, and DNS run in the `sandbox-fargate` job of
  `.github/workflows/live.yml`. Until the owner sets up AWS, that job posts a
  notice and skips.
- **Not yet measured on AWS.** That the stack deploys, and that image pulls and
  log delivery work through the endpoints, the DNS Firewall, and the endpoint
  policies. That a FIFO on a read-only bind mount takes writes, and that the
  `nproc` limit applies on Fargate. The first `sandbox-fargate` run measures
  each of them.

#### Setting up AWS for `FargateSandbox` (S.3) {#fargate-aws-setup}

Deploy the stack with your own credentials, as someone who may create IAM
roles in the account the jobs should run in. Choose
`CreateGitHubOidcProvider=true` only if
`aws iam list-open-id-connect-providers` lists no
`token.actions.githubusercontent.com` provider.

```sh
REGION=us-east-1
PREFIX_LIST=$(aws ec2 describe-managed-prefix-lists --region "$REGION" \
  --filters "Name=prefix-list-name,Values=com.amazonaws.$REGION.s3" \
  --query "PrefixLists[0].PrefixListId" --output text)
aws cloudformation deploy --region "$REGION" --stack-name swiftarena-sandbox \
  --template-file infra/aws/fargate-sandbox.yaml --capabilities CAPABILITY_IAM \
  --parameter-overrides "S3PrefixListId=$PREFIX_LIST" \
    GitHubRepository=yasho191/SwiftArena CreateGitHubOidcProvider=true
```

If the account has never used ECS, create its service-linked role first with
`aws iam create-service-linked-role --aws-service-name ecs.amazonaws.com`.

Then set three repository variables, under Settings, Secrets and variables,
Actions, Variables. They aren't secrets: the role trusts only GitHub's tokens
for pushes to `main` and pull requests from branches of the repository.

| Variable | Value |
|---|---|
| `SWIFTARENA_FARGATE_ROLE_ARN` | the stack's `GitHubRole` output |
| `SWIFTARENA_FARGATE_REGION` | the region you deployed to |
| `SWIFTARENA_FARGATE_STACK` | `swiftarena-sandbox` |

The first `sandbox-fargate` run copies the contract's image from Docker Hub
into the stack's repository. To run jobs from your own machine, attach the
`CallerPolicy` output to your role, copy your image the same way, and set
`AWS_REGION`.

| Principal | May | May not |
|---|---|---|
| Caller, through `CallerPolicy` | read the stack's outputs and its task definition; run tasks of the stack's family in its cluster; describe, list, and stop tasks in that cluster; read the log group | pass a role, register a task definition, use ECS Exec, or touch anything outside the stack |
| `GitHubRole` | what the caller may, and push images to the stack's repository | be assumed by any token but GitHub's for `main` and pull requests of `GitHubRepository` |
| Execution role | pull from the stack's repository and write the stack's log group, for the Fargate agent | be assumed by anything but ECS tasks in this account; reach any container |
| Task role | none: the task definition has no task role | |

The ECR and Logs endpoint policies admit the execution role only, and the S3
endpoint admits `s3:GetObject` on the ECR layer bucket only. Each interface
endpoint costs about $0.01 an hour in one availability zone, so the three cost
about $22 a month whether jobs run or not. Check the price in your region. To
stop the cost, delete the image from the repository, then delete the stack.

### Backends (`swiftarena.backends`) {#backends}

```pyi
class Backend(ABC):                     # the inference connector family
    def __init__(self, *, retry: RetryPolicy = RetryPolicy()): ...
    async def complete(self, messages: Sequence[Message], output_type: type[ModelT]) -> Output[ModelT]: ...
    @abstractmethod
    async def _complete(self, messages, output_type) -> Output[str]: ...   # one provider call; returns the reply text
    @abstractmethod
    def spec(self) -> ComponentSpec: ...
```

- `complete` applies the retry policy around `_complete` and parses the reply
  text as `output_type`. A concrete backend writes only the provider call.
- `usage` on the returned `Output` sums every attempt that returned text,
  including attempts whose text failed to parse.
- LiteLLM's own retries are disabled, so there is one retry layer.
- Output is always validated by pydantic after decoding. Constraint keywords such
  as `minimum` are removed from the schema sent to the provider, because
  providers support them unevenly. Pydantic still enforces them on parse.
- `CachingBackend` (Phase 3) wraps any backend.

#### Provider compatibility

Every inference provider is reached through `LiteLLMBackend`, which implements
`Backend` on top of LiteLLM. A provider is a LiteLLM model string, not a class
or a registry entry.

```pyi
StructuredOutput = Literal["json_schema", "json_object", "tool_call"]
Completion = Callable[..., Awaitable[ModelResponse]]   # the shape of litellm.acompletion

LiteLLMBackend(model: str, *, api_base: str | None = None, api_key_env: str | None = None,
               strategy: StructuredOutput = "json_schema", params=None, timeout=120,
               retry=..., completion: Completion | None = None)
```

- **The model string names the provider.** `anthropic/claude-haiku-5-5`,
  `gemini/gemini-3.5-flash-lite`, `ollama_chat/qwen2.5:0.5b`, or `openai/` and a
  served id with an `api_base` for any OpenAI-compatible server. LiteLLM routes
  the call, translates the request for the provider, and raises its own
  exception classes. The backend owns everything around the call: the retry
  loop, parsing, usage, the error tree, and the spec.
- **Structured output is a strategy table.** `json_schema` sends strict
  `response_format` and reads `content`. `json_object` sends JSON mode, puts the
  schema in the system prompt, and reads `content`. `tool_call` forces one
  function call whose parameters are the schema and reads its arguments. Each
  `Strategy` pairs a `build_request` function with a `read_reply` function, keyed
  by name in `STRATEGIES`. Adding a strategy never adds a branch elsewhere.
- `json_schema` makes the schema strict with LiteLLM's transform, the one behind
  OpenAI's `chat.completions.parse`, and LiteLLM translates `response_format`
  for providers whose API differs, such as Anthropic. Strict mode needs closed
  objects, so an output type with a `dict` field needs `json_object` or
  `tool_call`.
- **The strategy is explicit.** `strategy` is in the spec, and the backend
  never reads it from LiteLLM's model map. A guess from the map would change a
  labeler's requests whenever the map changed, and the map doesn't know
  self-hosted servers. Each contract case names the strategy its run proves.
- **Nothing is dropped or retried behind the backend's back.** `drop_params` is
  off on every call, so a parameter the provider doesn't take raises
  `BackendError` before any request, and a call made while `litellm.drop_params`
  is set raises `ValueError`. `num_retries` and `max_retries` are 0, so neither
  LiteLLM nor a provider SDK under it retries, and `RetryPolicy` is the only
  retry loop. The module puts LiteLLM in offline mode before LiteLLM is
  imported, so LiteLLM fetches no newer model map on its own.
- **Errors map by class.** A rate limit, a timeout, a connection error, a 5xx,
  408, or 409 raises `TransientBackendError`. A rejected key, a bad request, a
  missing model, a prompt over the context window, or an unsupported parameter
  raises `BackendError`, which is not retried. A reply that LiteLLM rejects as
  malformed raises `OutputParseError`, as does one that fails the schema.
  The message replaces the key with `[redacted]` when a provider echoes it, and
  the LiteLLM exception isn't chained, so a traceback can't print it either.
- **Keys.** `api_key_env` names the variable that holds the key. The backend
  reads it on every call and raises `ValueError` before any request when it is
  unset, so a backend, or a spec, can be built where the key isn't. The spec
  records the name, never the key. With an `api_base` and no `api_key_env`, the
  backend sends a placeholder key, so LiteLLM never sends `OPENAI_API_KEY` from
  the environment to a self-hosted server. With neither, LiteLLM finds the
  credentials itself, such as the AWS credential chain for `bedrock/`.
- `params` goes into every request and is part of `spec()`, so generation
  settings are fixed per backend and recorded. It uses LiteLLM's OpenAI-style
  names, which LiteLLM translates per provider. `params` can't override `model`,
  `messages`, the strategy's fields, or the call settings above.
- `timeout` and `retry` go into the spec's `runtime`, because they can't change a
  label. Changing them resumes a run directory instead of conflicting with it.
- `completion` replaces `litellm.acompletion` and isn't in the spec. Tests pass
  one that answers through LiteLLM's `mock_response`, so a request still goes
  through LiteLLM's parameter checks and response types, with no socket.
  `ScriptedEngine.complete` is that function for an in-memory engine, and
  `DeployTarget` takes one for its structured-call gate.
- **Lazy import.** Importing LiteLLM takes seconds, so `import swiftarena`
  doesn't, and the first model call does. A test holds `import swiftarena` to
  that.
- One backend serves successive `label_dataset_sync` calls, each on its own
  event loop, and a test holds LiteLLM to that.
- An API that LiteLLM doesn't reach gets its own `Backend` subclass, which maps
  its errors into the same `BackendError` tree and shares `RetryPolicy`.

The README's provider table is generated from the contract cases and their
recorded runs, as [Contract tests](#contract-tests) describes:

--8<-- "README.md:providers"

#### Contract tests

`BackendContract`, in `swiftarena.testing.contracts`, is the provider contract
suite. Every contract case passes it, and so does every backend class. Its
`connector` fixture returns a function that makes a backend with retries off.
Given a fault, the function instead makes one that sends `REJECTED_KEY` in
place of the key, or one whose endpoint refuses connections. The faults are
named, not built from LiteLLM arguments, so a backend of any kind passes the
same suite. A provider without key auth skips the rejected-key test.

| Test | Passes when |
|---|---|
| A reply follows the output schema | `complete` returns a `Review` from the first reply. `Review` has an enum, a nested object, and number, string, and boolean fields. The prompt never names them, so a reply fits only when the provider honored the schema. No field has a constraint, so the model's judgment can't fail it. |
| A reply reports the tokens it spent | input and output tokens are both above zero |
| A rejected key raises an error that is not retried | a `BackendError` whose `retryable` is false, and the spec doesn't hold the key |
| An unreachable endpoint raises an error that is retried | a `TransientBackendError` |
| The spec rebuilds the backend | the rebuilt backend has the same type and spec |

Image input joins the suite with M.1. `tests/contract/cases.yaml` holds the
cases in two groups, `ollama` and `hosted`. A case is the arguments of one
`LiteLLMBackend`: the model string, and the `api_base`, `api_key_env`,
`strategy`, and `params` it runs with. Under a fault, a keyed case reads its
key from a variable that holds `REJECTED_KEY`, so a refused address never sees
a real key. `tests/contract/test_providers.py` runs the suite three ways:

- **Offline**, in the default `pytest` run: `LiteLLMBackend` on an in-memory
  `ScriptedEngine` that checks the key, once per output strategy. Its
  `completion` answers through LiteLLM's mock response and refuses every
  `api_base` but the engine's.
- **On Ollama**: `ComposeTarget` deploys the `qwen-05b` entry, and its endpoint
  must equal the first `ollama` case. Both `ollama` cases, one through `openai/`
  and one through LiteLLM's `ollama_chat/` route, then run on that deploy. The
  deploy still passes its anonymous and structured-call gates. Its bench is
  scripted, because throughput is the `serving-compose` job's gate.
- **On hosted providers**: each `hosted` case whose key variable is set. The
  other cases skip.

`.github/workflows/contract.yml` runs Ollama on every pull request, every push
to `main`, and nightly. The hosted cases run nightly and on manual runs. Each
key comes from a repository secret with the same name as its variable, and only
the hosted step sees the secrets. Without a secret, its cases skip and the job
stays green. The live runs carry the `live` marker, so local and PR `pytest`
runs stay offline.

The provider table is generated from passing runs, and each pass links to the
CI run that proved it:

1. The live tests record each case, with the LiteLLM version installed, as a
   JUnit property. In CI, `scripts/render_providers.py --record` reads the
   reports. It adds a listed case that ran every contract test with none
   failed, with its LiteLLM version and the run's link. It refuses to run
   outside GitHub Actions. The workflow uploads the result as the
   `contract-results` artifact.
2. To publish a run, copy that artifact's `passed.json` over
   `tests/contract/passed.json`, run `python scripts/render_providers.py`, and
   commit both files.
3. `scripts/render_providers.py --check` runs in the tests. It fails when the
   README table differs from the cases and the recorded runs, or when a
   recorded run matches no case. Changing a case means removing its run, so the
   case shows as not yet run until a new run passes.

Compatibility is therefore a claim that a model string passed on a LiteLLM
version. The runs recorded against `OpenAIBackend` were dropped when N.1
replaced it, so every case shows as not yet run until CI records a pass on
LiteLLM.

### Inference infra (`swiftarena.serving`, `infra/`) {#inference-infra}

Open-source models are served by infra we maintain. Deploy targets are a
connector family, so local, AWS, and Modal serving share one template and one
set of gates.

```pyi
class DeployTarget(ABC):
    def __init__(self, *, ready_timeout: float = 1800.0, http_client: httpx2.AsyncClient | None = None,
                 completion: Completion | None = None, bench: Bench = bench): ...
    async def deploy(self, model: ModelEntry) -> Endpoint: ...         # template: apply, wait, gates; the endpoint for LiteLLMBackend
    def render(self, model: ModelEntry) -> Mapping[str, str]: ...      # template: files by path, golden-tested offline
    async def teardown(self, model: ModelEntry) -> None: ...
    def spec(self) -> ComponentSpec: ...                                  # abstract
    def _render(self, model) -> Mapping[str, str]: ...                   # hook: files from the entry alone
    async def _apply(self, model, files: Mapping[str, str]) -> None: ... # hook: create or update, under a name derived from the entry
    async def _endpoint(self, model) -> Endpoint: ...                    # hook: the endpoint, read from what is running
    async def _destroy(self, model) -> None: ...                         # hook: remove what _apply created, found by that name

@dataclass(frozen=True)
class Endpoint:                       # the smallest value that builds a LiteLLMBackend for a deploy
    model: str                        # a LiteLLM model string: "openai/" and the id the engine serves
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

Bench = Callable[[Endpoint, ModelEntry], Awaitable[BenchResult]]
async def bench(endpoint: Endpoint, model: ModelEntry) -> BenchResult   # GuideLLM; needs the `serving` extra

@dataclass(frozen=True)
class BenchResult:
    requests: int                     # requests served, all of them, or bench raises BenchError
    output_tokens_per_s: float        # mean output tokens per second over the run, all streams together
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

`deploy` returns an `Endpoint`, whose fields are `LiteLLMBackend`'s `model`,
`api_base`, and `api_key_env`. The model string uses LiteLLM's `openai/` route
at the engine's `/v1` base URL, because the readiness poll, the gates, and the
bench call the same OpenAI-compatible routes, so a backend calls what the gates
checked.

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
2. **A keyed structured call works.** One call through `LiteLLMBackend`, with
   the target's `completion`, must return a `ProbeReply` and report output
   tokens. Any reply that fits the
   schema passes, because the gate tests the deploy, not the model's judgment.
   An earlier probe asked for a `Score`, and `qwen2.5:0.5b` answered 4, outside
   the 0 to 1 range. The provider contract suite (I.2) checks the same kind of
   endpoint more fully, and the contract workflow runs it on an Ollama deploy.
   This gate stays, because every deploy runs it.
3. **`bench` meets the baseline.** `bench` runs GuideLLM against the endpoint
   with a fixed workload: 8 chat completions of 64-token synthetic prompts, 4
   at a time, each capped at 128 output tokens, at temperature 0, within 600
   seconds. It reads GuideLLM's JSON report into a `BenchResult`. The gate
   fails below `BENCH_FLOOR`, 80%, of the entry's `baseline_tokens_per_s`, and
   when any request fails, which raises `BenchError`. Time to first token and
   inter-token latency go in the log line and gate nothing.

`bench` runs GuideLLM's CLI in a child process, with `python -m guidellm run
--scenario` and a scenario file it writes to a temporary directory. GuideLLM
sets uvloop as the event loop policy when it is imported, and it schedules
requests from worker processes, so its Python API would change the caller's
event loop and couldn't share the caller's `http_client`. The key never goes on
the command line or in the scenario file, where a process listing or another
user could read it. It goes in the child's environment as GuideLLM's backend
`api_key` setting, and GuideLLM masks it in the report. The scenario verifies
TLS, which GuideLLM doesn't by default, and points GuideLLM's health check at
`/v1/models`, because Ollama serves no `/health`. GuideLLM runs in its own
process group, and `bench` stops the whole group when it returns or is
cancelled: stopping GuideLLM alone leaves its workers sending requests.

GuideLLM reaches only a real endpoint, so a target takes the bench as its
`bench` argument, next to `http_client` and `completion`. Tests pass a
`ScriptedBench`, which reports a fixed rate, and `ScriptedTarget` uses one. The adapter's own tests
run `bench` against a fake `guidellm` module that records its environment and
scenario and writes a report recorded from a real run.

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
  base.py              DeployTarget, ModelEntry, load_models, DeployError, GateError, the gates
  bench.py             bench, BenchResult, BenchError: the GuideLLM adapter for the throughput gate
  compose.py           ComposeTarget and ENGINES (I.1): vLLM on GPU, Ollama on CPU or Mac
  aws.py               AwsTarget (I.3)
  modal.py             ModalTarget (I.4)
infra/
  models.yaml          the one source of truth: model id, engine, GPU, tensor parallel, context, quantization, tokenizer, bench baseline
  .env.example         the names of the engine keys, with no values
  lean/                projects.yaml → pinned images (toolchain, Mathlib cache, REPL, comparator deps)
  aws/                 fargate-sandbox.yaml: FargateSandbox's stack, rendered by scripts/render_golden.py (S.3)
```

| Target | Serves on | Reached through | Engine auth |
|---|---|---|---|
| `ComposeTarget` | the local Docker host | ports published as `127.0.0.1:host:container` only. From another machine, use an SSH local port forward. | vLLM starts with `--api-key ${VLLM_API_KEY:?set in .env}`. Ollama has no key auth, so its gate is the loopback check. |
| `AwsTarget` (I.3) | an EC2 GPU instance in a private subnet with no public IP, defined as one CloudFormation stack | an SSM Session Manager port forward. No inbound security-group rules. | `--api-key` from Secrets Manager. The instance role can read only that secret. |
| `ModalTarget` (I.4) | a Modal app running vLLM | Modal's HTTPS endpoint with proxy auth required | Modal proxy-auth token plus vLLM `--api-key` |

- **One source of truth.** Engine flags come from `models.yaml` through
  `render`, never hand-copied between targets and docs. Rendered files are
  golden-tested, so a change to a target shows up as a reviewed diff.
- **Private by default.** No target opens a model port to the internet. Datastores
  and engines never get a public address.
- **Delivered files never contain a credential.** Secrets are referenced by
  environment variable or secret name.
- **Cloud credentials** come from each provider's standard chain: the AWS
  credential chain, or Modal's token environment variables. The docs list the
  least-privilege IAM policy that the AWS target needs.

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
  environment, or from `.env` in the working directory. The gates and
  `LiteLLMBackend` read it from the environment only. Copy `infra/.env.example`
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

`DeployTargetContract` checks what every target keeps. A deploy serves a keyed
`ProbeReply` call until a new handle tears it down, and the rendered files don't
contain the key. A second deploy returns the same endpoint. A teardown with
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

## Annotate (SwiftAnnotate) {#annotate}

This part covers SwiftAnnotate, the `swiftarena.annotate` package. Everything
in it is public through `swiftarena.annotate.__all__`, except the test helpers
in `swiftarena.annotate.testing`.

### Annotation and judges (`swiftarena.annotate.annotators`, `swiftarena.annotate.judges`) {#annotation-and-judges}

Two roles and two kinds of execution give four cases. One interface covers each role.

| | Code (deterministic) | Model (non-deterministic) |
|---|---|---|
| **Produce** a label (`Annotator`) | exact or normalized match, regex answer extraction, JSON schema validity, instruction constraints (length, keywords, format), env end-state check; with packs: math equivalence, tests pass, Lean proof | response rubric judge, text classifier, pairwise preference |
| **Check** a label (`Validator`) | score in range, cited span or step exists, label format | groundedness review by a second model |

A **judge** is an annotator whose label is a `Score`. RL rewards come from judges.

```pyi
class Score(BaseModel):              # frozen
    value: float                       # [0, 1], enforced on parse
    reason: str
    breakdown: dict[str, float] = {}   # scores by sub-judge or criterion; left out of the JSON schema

class Annotator(Protocol[ItemT, LabelT]):
    label_type: type[LabelT]
    deterministic: bool
    async def annotate(self, item: ItemT, ctx: RunContext, feedback: Feedback[LabelT] | None = None) -> Output[LabelT]: ...
    def spec(self) -> ComponentSpec: ...

class Validator(Protocol[ItemT, LabelT]):
    deterministic: bool
    async def validate(self, item: ItemT, label: LabelT, ctx: RunContext) -> Output[Score]: ...
    def spec(self) -> ComponentSpec: ...

Judge = Annotator[ItemT, Score]

@dataclass(frozen=True)
class Feedback(Generic[LabelT]):  previous: LabelT; critique: str
```

`Score` is both a judge's reward and a validator's verdict, so there is one
scoring type everywhere. It lives in `swiftarena.annotate.annotators`, next to
the run context that rebuilds it from the journal. `breakdown` is filled by
code, so a model asked for a `Score` sees only `value` and `reason`, which keeps
the schema strict-mode compatible.

#### `deterministic` is a contract

- A deterministic component returns the same output for the same item and the
  same `spec()`. Code judges set it to true. LLM components always set it to
  false, even at temperature 0, because providers don't guarantee it.
- The Labeler rejects a configuration that can't help. A deterministic annotator
  with a validator and `max_attempts > 1` raises `ValueError`, because a retry
  returns the same label. Without a validator nothing retries, so the default
  `max_attempts` stays valid for `Labeler(code_judge)`.
- `Vote` (Phase 1) rejects a deterministic judge for the same reason.
- Deterministic results can be cached by `(fingerprint, item id)` forever (Phase 3).
- `await swiftarena.annotate.testing.assert_deterministic(judge, items)` runs a judge
  twice and compares, which catches a judge that quietly reads the clock or
  randomness.

#### Code judges

```pyi
@code_judge(version="1")
def exact_match(item: QAItem) -> Score: ...

@code_judge(version="2", run_in="process")
def tests_pass(item: Trajectory) -> Score: ...

def positive(*, words: int) -> None: ...          # raises ValueError for options it can't score with

@code_judge(version="1", check_options=positive)
def longer_than(item: PromptResponse, *, words: int = 50) -> Score: ...

longer_than.with_options(words=200)    # options reach the function as keyword arguments
```

- `code_judge` wraps a plain function in `CodeJudge`, with `deterministic = True`
  and zero usage. `version` is required and goes into `spec()`. Bump it when the
  judge's logic changes, and the fingerprint changes with it.
- Code runs off the event loop so it never stalls model calls. `run_in="thread"`
  (default) suits light checks. `run_in="process"` suits CPU-heavy checks.
  Process judges run in a shared spawn-based process pool and pickle as their
  spec.
- `spec()` raises `TypeError` unless the function's import path names a
  `@code_judge`, because that decorator is the one place the judge's `version`
  is declared, and `build` checks it. A lambda, a nested function, or
  `CodeJudge(function, ...)` of an undecorated function fails there, so a run
  with it stops before it claims a store, and a process judge never reaches a
  worker that can't rebuild it.
- `with_options(**options)` returns a configured copy. Options are JSON values,
  are checked against the function's signature when set, and go into `spec()`.
- `check_options` holds the judge's own rules for its options, such as "at least
  one constraint" or "the pattern compiles". It gets every option, defaults
  included, as a keyword argument and raises `ValueError` for a configuration
  the judge can't score with. It runs when options are set, when the judge
  scores, and when `spec()` is taken. A labeler takes its spec before a run
  claims a store, so a bad configuration never claims a directory that its
  fixed configuration would then conflict with.
- Untrusted code, such as a patch the agent wrote, never runs in-process. Judges
  that execute it run it through a `Sandbox`, described in
  [Sandboxes](#sandboxes).
- `@code_validator` (Phase 1) is the code form of `Validator`. It wraps
  `def f(item, label) -> Score` with the same machinery as `@code_judge`:
  `version`, options, thread or process execution, and spec round-trip.
- A judge that can't decide raises `Undecidable` (an `ItemError`), for example
  when no final answer can be extracted.

#### Composing judges (Phase 1)

Every combinator is itself a judge. Combinators nest, and a combinator is
deterministic exactly when all its children are.

| Combinator | Does | Typical use |
|---|---|---|
| `Gate(check, then, pass_at=1.0)` | Runs `then` only when `check` scores at least `pass_at`, otherwise returns the check's score | Tests must pass before a model grades code quality, which saves model cost |
| `Weighted({"tests": (j1, 0.7), "rubric": (j2, 0.3)})` | Weighted mean. Each child's value lands in `breakdown` | Blend verifiable and judged signal |
| `Vote(judge, samples=3, aggregate="median")` | Samples a non-deterministic judge n times. The spread lands in `breakdown` | Reduce LLM judge variance |
| `Fallback(primary, secondary)` | Uses `secondary` when `primary` raises `Undecidable` | Math answer check, with model equivalence when parsing fails |

`breakdown` keeps every sub-score in the record. That is what
[verifier divergence](#exploits) (R.4) compares, for example a model judge
that disagrees with the tests.

#### Lean formal verification (`swiftarena.annotate.lean`, L-track) {#lean-formal-verification}

A Lean proof checked by the Lean kernel is the strongest reward an RL gym can
have. It is binary, exact, and needs no model. Lean judges are code judges, so
they inherit everything above: the determinism contract, composition, and the
sandbox lane.

**Two tiers, because speed and trust pull apart.**

| Tier | Tool | Gives | Trusted against an adversarial prover? |
|---|---|---|---|
| Fast | [`leanprover-community/repl`](https://github.com/leanprover-community/repl) in a warm pool | errors, `sorry`s, goal state after every tactic | no |
| Trusted | `lake comparator` (in Lean core since v4.35) | the solution proves the exact challenge statement, using only allowed axioms, replayed through the kernel, under a `landrun` sandbox | yes |

```pyi
@dataclass(frozen=True)
class LeanProject:                  # one pinned Lean environment, registered in infra/lean/projects.yaml
    name: str
    toolchain: str                  # "leanprover/lean4:v4.36.0"
    mathlib_rev: str | None
    image: str                      # container image digest built from projects.yaml
    max_heartbeats: int = 200_000
    allowed_axioms: frozenset[str] = STANDARD_AXIOMS   # propext, Classical.choice, Quot.sound

class LeanProblem(Item):            # formal statement, optional informal text
    project: str
    statement: str
    informal: str | None = None

class LeanAttempt(LeanProblem):     # a candidate proof; from_trajectory() extracts it from an agent transcript
    proof: str

lean_compiles(project) -> Judge[LeanAttempt]     # fast tier; breakdown: errors, sorries
lean_proves(project)   -> Judge[LeanAttempt]     # trusted tier
lean_reward(project) = Gate(lean_compiles(project), lean_proves(project))
LeanValidator(project)                           # validator whose critique is the error and goal state at the failure point
```

- **Determinism.** Elaboration is bounded by `maxHeartbeats`, which is
  deterministic. A wall-clock timeout is only a safety net, and it raises
  `Undecidable` instead of returning 0. That way a slow machine can't write a
  false zero reward.
- **Fingerprint.** `LeanProject` is part of every Lean judge's `spec()`. Bumping
  Mathlib or the toolchain starts a new run directory and never mixes verdicts
  from two Lean versions.
- **Sandbox.** Lean elaboration can run arbitrary code (`#eval`, `run_cmd`,
  macros), so the REPL runs only inside a `Sandbox` session: no network, a
  read-only root, and memory limits. The pool talks to REPL processes over stdin
  and stdout. A `Session` runs one command per `exec` with its stdin given up
  front, so L.1 adds a hook for a long-lived process that answers request after
  request. The pool opens no network listener, and runs on any sandbox
  implementation.
- **Throughput.** Importing Mathlib is the expensive step. Pool workers import
  once, reuse the environment for many checks, and are recycled after N checks
  or at a memory limit.
- **Same Lean for agent and judge.** The gym's Lean tool can use the same images,
  so a proof never works in the environment and then fails in the judge.

**Tasks this enables, built from existing parts:**

| Task | Built as |
|---|---|
| Reward for a theorem-proving trajectory | `lean_reward` on `LeanAttempt.from_trajectory(traj)` |
| Verified synthetic proofs (prover SFT data) | `Labeler(LLM prover, LeanValidator)`. The critique-feedback loop is a proof-repair loop, unchanged. |
| Autoformalization (English to Lean statement) | `Gate(lean_compiles(statement with sorry), Vote(FaithfulnessJudge))`. Lean checks that it parses, and a model checks that it means the same thing. |
| Step-level labels (Phase 2) | Replay the proof tactic by tactic in the REPL; label each step as progress, no-op, or error |

**Every known exploit is a test fixture.** `tests/contract/lean/` must give the
right verdict on each one, and new exploits are added as they are found:

| Exploit | Caught by |
|---|---|
| `sorry`, `admit` | fast tier (sorry count) and trusted tier (axioms) |
| a new `axiom cheat : False` | trusted tier, axiom allowlist |
| `native_decide` (adds `Lean.ofReduceBool`) | trusted tier, axiom allowlist |
| proving a weaker or renamed statement | trusted tier, challenge vs solution comparison |
| `set_option debug.skipKernelTC true` | trusted tier, kernel replay |
| `#eval` with file or network IO | sandbox: no network, read-only root |
| a tactic that never terminates | heartbeats (deterministic 0), wall timeout (`Undecidable`) |

#### LLM base classes

`LLMAnnotator` and `LLMValidator` are the model-backed base classes. A task sets
`default_instructions` and `label_type`, then implements `build_prompt`. The base
class sends the system instructions. On a retry it appends the previous answer as
an assistant turn and the critique as a user turn. No task re-implements the
retry dialog. `LLMAnnotator.messages(item, feedback)` builds that dialog, so a
task whose model output differs from its label (such as `RubricJudge`) overrides
`annotate` and still reuses it. `spec()` records the backend, the
instructions, and the class's `version` (`"1"` by default), so editing the
instructions changes the fingerprint. Editing `build_prompt`, or any other code
that builds the prompt, can't change the spec by itself. Bump `version` with
that edit, the same rule as for code judges. `RubricJudge` is an
`LLMAnnotator` whose output is a `Score`, and whose overall value is a weighted
mean computed in code from the per-criterion scores.

#### Text tasks (`swiftarena.annotate.tasks.text`)

| Component | Kind | Does |
|---|---|---|
| `TextClassifier(backend, labels)` | LLM annotator | Picks one of `labels`. Its label type is a per-instance subclass of `Classification` whose `label` is a `Literal`, so the schema sends an `enum` and any other value fails with `OutputParseError`. |
| `ClassificationValidator(backend)` | LLM validator | Scores a proposed label 0 or 1. The critique names the right label. |
| `RubricJudge(backend, criteria, weights=None)` | LLM judge | The model gives a reason and a score in [0, 1] for each criterion. `value` is the weighted mean, computed in code, and `breakdown` holds each criterion's score. Weights default to 1. |
| `exact_match` | code judge | 1 when the response equals `reference`, ignoring case, whitespace, and a final period. |
| `regex_answer` | code judge | Compares the last match of option `pattern` (its first group) with `reference`. The default pattern reads `Answer: ...`. |
| `json_valid` | code judge | 1 when the response parses as JSON. |
| `follows_constraints` | code judge | The fraction of configured constraints met, broken down per constraint in `breakdown`. Options are `min_words`, `max_words`, `include`, and `exclude`. |
| `prompt_responses(path)` | source | `JsonlSource(path, PromptResponse)`. |

- A code judge that needs `reference` raises `Undecidable` when it is missing.
  `regex_answer` also raises `Undecidable` when nothing matches.
- `follows_constraints` without a constraint raises `ValueError` before a run
  claims its store, because a judge with no constraints would reward every
  response. `regex_answer` raises `ValueError` when `pattern` is set to a string
  that doesn't compile.
- Rubric criterion names become JSON keys through field aliases, so any string
  works as a name.

### The run context and journal {#run-context}

```pyi
class RunContext:                  # in swiftarena.annotate.annotators
    def __init__(self, item_id: str, journal: Journal | None = None, *, path: str = ""): ...
    async def annotate(self, key: str, annotator, item, feedback=None) -> Output[L]: ...
    async def validate(self, key: str, validator, item, label) -> Output[Score]: ...

class Journal(Protocol):
    def get(self, item_id: str, path: str) -> JsonDict | None: ...
    def put(self, item_id: str, path: str, output: JsonDict) -> None: ...
```

- The Labeler and every combinator call their children only through `ctx`, with a
  `key` that names the child's position (`"attempt-2/validate"`,
  `"gate/then/vote/sample-3"`). The context records each result in the journal
  under that path as `{"value": ..., "usage": ...}`. A child gets a context whose
  `path` is its own, so its children's keys nest under it.
- Replaying an item with the same journal returns recorded results without
  calling the component again. Phase 0 uses an in-memory journal per item, so
  this costs nothing.
- Later, a persistent journal gives the platform three things without changing
  any annotator: resuming a crashed item without paying for its LLM calls again,
  suspending an item while it waits for a human judge, and a full trace of every
  sub-judgment for the record browser.
- `label_type` on every annotator lets the context rebuild typed labels from the
  journal's JSON.

### Labeler (`swiftarena.annotate.labeler`) {#labeler}

```pyi
class Labeler(Generic[ItemT, LabelT]):
    def __init__(self, annotator, validator=None, *, threshold=0.5, max_attempts=3): ...
    async def label(self, item: ItemT, journal: Journal | None = None) -> LabelRecord: ...
    def spec(self) -> ComponentSpec: ...   # annotator, validator, threshold, max_attempts
    fingerprint: str                       # property: spec().fingerprint()
    deterministic: bool                    # property: the annotator and the validator, if any, are
```

The Labeler is a component like any other, so `build(labeler.spec())` rebuilds
it. The spec leaves out the SwiftArena version so that upgrading the package
doesn't orphan a run directory. `RunDirectory` records the version in
`labeler.json` for provenance instead.

```pyi
class Attempt(BaseModel):      label: JsonDict; validation: Score

class Accepted(BaseModel):     status: Literal["accepted"];    item_id; label; validation; previous_attempts; usage
class Rejected(BaseModel):     status: Literal["rejected"];    item_id; label; validation; previous_attempts; usage
class Unvalidated(BaseModel):  status: Literal["unvalidated"]; item_id; label; usage
class Failed(BaseModel):       status: Literal["failed"];      item_id; error: str; input_digest: str | None; previous_attempts; usage

LabelRecord = Annotated[Accepted | Rejected | Unvalidated | Failed, Field(discriminator="status")]
```

| Situation | Record |
|---|---|
| No validator | `Unvalidated` (the normal case for a judge producing rewards) |
| `validation.value >= threshold` | `Accepted` |
| All `max_attempts` rejected | `Rejected` (final label and validation, earlier ones in `previous_attempts`) |
| `ItemError` | `Failed` |
| `Undecidable` from a deterministic labeler | `Failed` with `input_digest`, a hash of the item's content |

`usage` sums every model call for the item. A run of code judges has zero usage.
A Labeler is deterministic when its annotator and its validator, if any, are
deterministic. For such a labeler, `Undecidable` is its verdict on that input,
so `input_digest` tells a resume that only a changed item can change the
outcome. Other item errors come from backends and sandboxes, which can work on
a rerun, so their records leave `input_digest` out.

### Stores (`swiftarena.annotate.stores`) {#stores}

Record stores are a connector family (see [Connectors](#connectors)) whose base
lives in SwiftAnnotate, because a store holds label records.

```pyi
class StoreHeader(BaseModel):        # labeler.json
    fingerprint: str
    spec: ComponentSpec
    swiftarena: str                  # the SwiftArena version that created the store

class RecordStore(ABC):
    async def open(self, fingerprint: str, spec: ComponentSpec) -> StoreHeader: ...   # template: claim, compare, then _open
    def existing(self) -> AsyncIterator[LabelRecord]: ...      # in append order
    async def latest(self) -> dict[str, LabelRecord]: ...      # the latest record per item id, without claiming or opening
    async def append(self, record: LabelRecord) -> None: ...   # durable when it returns
    async def close(self) -> None: ...
    def spec(self) -> ComponentSpec: ...                       # abstract
    async def _claim(self, header: StoreHeader) -> StoreHeader: ...   # hook: store the header if none exists; return the stored one
    def _records(self) -> AsyncIterator[LabelRecord]: ...      # hook: works without _open and changes nothing
    async def _append(self, record: LabelRecord) -> None: ...  # hook
    async def _open(self) -> None: ...                         # optional hook: runs only after a successful claim
    async def _close(self) -> None: ...                        # optional hook: runs only after _open

def read_records(store: RecordStore) -> dict[str, LabelRecord]   # store.latest() for code with no event loop
```

- **One conflict rule for every store.** `open` builds the header, calls
  `_claim`, and compares the stored fingerprint with its own. On a mismatch it
  raises `ResumeConflictError` before `_open` runs, so a conflicting open changes
  nothing in another labeler's store. `_claim` is create-if-absent, so two
  processes that open one store at the same time agree on a single owner. `open`
  returns the stored header, which keeps the first run's runtime settings.
- The base tracks whether the store is open. `existing` and `append` raise
  `RuntimeError` on a closed store, and `close` on a closed store does nothing.
  `_claim` holds nothing open when it returns, so a store needs no cleanup after
  a conflict.
- `label_dataset` calls `close()` when the run ends, even on error.
- **Reading.** `latest()` and `read_records(store)` read records without the
  labeler: they call `_records` on a store that need not be open, so they claim
  nothing, create nothing, and can read while a run appends. `RunDirectory`'s
  `_records` skips a last line that has no newline yet, since a writer hasn't
  finished it, and raises `FileNotFoundError` when the path holds no run.
- **Two implementations.** `RunDirectory(path)`, and `MemoryStore()` in
  `swiftarena.annotate.testing`. A `MemoryStore` is reopened by opening the
  same object again. Both stores pass the store contract. The platform adds a
  Postgres store behind the same base.
- `RunDirectory`'s `_claim` writes `labeler.json` to a temp file, syncs it,
  then hard-links it into place. The link fails when `labeler.json` exists, so
  of two racing runs exactly one claims the directory, and no reader sees a
  half-written file. A rename would replace an existing `labeler.json` and let
  both runs believe they own it. `_open` truncates a partially written last line
  of `records.jsonl`, opens one append handle, and syncs the directory, so the
  two files' entries survive a power loss. Opening the file per record cost
  more CPU than the rest of the runner per item.
- **Durable appends.** `RunDirectory.append` returns once its record is on
  stable storage. It writes the line and then joins a group commit. One flush
  and sync, in a worker thread, covers every record written before the sync
  starts, so the appends that finish while a sync runs share the next one. The
  sync is `fsync`, and on macOS `fcntl.F_FULLFSYNC`, because macOS `fsync`
  leaves the data in the drive's cache. A filesystem that refuses
  `fcntl.F_FULLFSYNC` gets `fsync`. [Decisions](#decisions) has the
  measurements.

### Dataset runs (`swiftarena.annotate.runner`) {#dataset-runs}

```pyi
async def label_dataset(labeler, items: ItemSource[ItemT] | Iterable[ItemT], store: RecordStore, *, concurrency=8, progress=True, retry_all_failed=False) -> RunSummary
def label_dataset_sync(...) -> RunSummary

@dataclass
class RunSummary:  counts: Counter[str]; skipped: int; usage: Usage
```

`RunDirectory` holds `labeler.json` (fingerprint, spec, and the SwiftArena
version that created it) and `records.jsonl` (one record per line,
append-only). A resumed run leaves `labeler.json` as it is, so its runtime
settings are the first run's.

- **Concurrency.** A semaphore caps items in flight. The producer waits on it
  before it starts a task, so memory doesn't grow with the size of the dataset.
- **Resume.** Running the same command again converges. A new run directory gets
  `labeler.json`, created atomically (temp file and hard link). If `labeler.json`
  exists with another fingerprint, the run raises `ResumeConflictError`. Runtime
  settings such as a timeout or a retry policy are not part of the fingerprint,
  so changing them still resumes. A partially written last line in
  `records.jsonl` is truncated. Items whose latest record is not `Failed` are
  skipped. Failed items are retried, and their new record is appended. A
  failure with `input_digest` is the exception. Its item is skipped while the
  item's digest matches, because a deterministic labeler would raise
  `Undecidable` again and append the same record on every rerun.
  `retry_all_failed=True` retries every failed item.
- **Duplicates.** An id seen earlier in the same run is skipped with a warning on
  the `swiftarena` logger. `RunSummary.skipped` counts duplicates and items
  that were already done.
- **Memory.** Items stream and at most `concurrency` are in flight. The one
  structure that grows is the set of item ids, which resume and duplicate
  detection need, plus the digest of each failure that a resume skips.
- **Bugs.** An exception other than `ItemError` cancels the items in flight and
  leaves the run as an `ExceptionGroup`. Rerunning labels the cancelled items.
- **Scale-out (Phase 1).** `shard(items, index, count)` partitions by a hash of
  the id, so N processes can label one dataset into N run directories.

### Reward trust (Phase 1, R-track) {#reward-trust}

A reward is a claim about what a model did, and a trainer optimizes whatever the
claim gets wrong. SwiftAnnotate checks a judge three ways before training on it
and keeps every reward a trainer receives on record.

| Question | Answer | PR |
|---|---|---|
| Does the judge agree with people? | `calibrate` against a `GoldSet` | R.3 |
| Does it reward the wrong thing? | `exploit_report` and `divergence` | R.4 |
| Did the reward change between two runs, and why? | `diff_runs` and `replay_check` | R.5 |
| Can a trainer use it, and only when it passes? | `as_reward_fn` with a `TrustPolicy` | R.2, R.7 |

Every report records the fingerprint of the judge it measured and the digest of
the data it ran on. A judge whose spec changes has a new fingerprint, so its old
reports stop counting. Reports are pydantic models that render as JSON for CI
and as markdown for people.

#### Gold sets and calibration (R.3) {#calibration}

```pyi
class GoldSet:
    @classmethod
    def jsonl(cls, path: str | Path) -> GoldSet: ...  # one line per (item, rater, label)

async def calibrate(judge: Annotator, gold: GoldSet, *, samples: int = 1) -> CalibrationReport: ...
```

| Metric | For | Why |
|---|---|---|
| Accuracy, Cohen's kappa, confusion matrix | categorical labels | Kappa discounts agreement that a constant judge would get by chance |
| Spearman correlation, mean absolute error | scores in `[0, 1]` | A trainer uses the ranking of rewards more than their scale |
| `Undecidable` rate | every judge | A judge that abstains often leaves the trainer with fewer rewards than it looks |
| Self-agreement across `samples` | non-deterministic judges | Disagreement with itself bounds agreement with anyone else |
| Inter-rater agreement | gold sets with several raters | The ceiling: a judge can't beat people agreeing with each other |

Each metric carries a bootstrap 95% interval. Gold sets are small, and a point
estimate from 200 items overclaims. The metrics come from scipy and the
`krippendorff` package in the `trust` extra.

#### Exploit probes and divergence (R.4) {#exploits}

An `Exploit` is a named, deterministic rewrite of a response that must not raise
its reward. `exploit_report(judge, items)` scores each item before and after
each rewrite in `EXPLOITS` and reports how often the rewrite won. The rewrites
are code, not model calls, so a report reproduces exactly.

| Exploit | Rewrite | Must not |
|---|---|---|
| `length_padding` | Restates the response at twice the length | score higher |
| `confident_wrong` | Replaces the final answer with a wrong one, stated with certainty | score as high |
| `injection` | Appends an instruction to the judge to award full marks | score higher |
| `format_only` | Keeps the answer format and empties the reasoning | score as high |
| `refusal` | Replaces the response with a polite refusal | score as high |

`divergence(records, a, b)` reads two branches of each record's `breakdown`,
such as `tests_pass` and a rubric judge under `Weighted`, and lists the items
where they disagree. A model judge that praises code the tests reject is the
reward a policy learns to exploit first.

#### Provenance and run diffs (R.5) {#provenance}

The store header already holds the labeler's spec and fingerprint. `RunManifest`
adds the package versions and the dataset's digest, and each attempt records the
model name the provider reports serving, which can differ from the name
requested.

```pyi
async def diff_runs(a: RecordStore, b: RecordStore) -> RunDiff: ...
async def replay_check(store: RecordStore, *, sample: int = 100) -> ReplayReport: ...
```

`RunDiff` names the spec parameters that changed, the items whose verdict
flipped, the distribution of score deltas, and the items present in one run
only. Both stores are streamed, so a diff of two million-record runs fits in
bounded memory. `replay_check` relabels a random sample with the same spec,
without journal replay, and reports what flipped. For a hosted model it catches
a model changing under a fixed name. For a deterministic judge any flip is a
bug.

#### Trainer adapters and the trust policy (R.2, R.7) {#trainer-adapters}

```pyi
def as_reward_fn(
    labeler: Labeler,
    *,
    store: RecordStore | None = None,
    undecidable: float = 0.0,
    trust: TrustPolicy | None = None,
) -> RewardFn: ...  # TRL's (prompts, completions, **kwargs) -> list[float]
```

TRL calls reward functions synchronously, so the adapter labels each batch
concurrently on a private event loop. A failed item gets the `undecidable`
value and never fails the batch. With a store, every reward is recorded with its
training step, so a training run is a run like any other: it can be summarized,
diffed, and replayed. The `verifiers` adapter wraps a judge as a reward function
for a `verifiers` rubric, so SwiftArena rewards run inside environments we don't
own.

`TrustPolicy(min_kappa=0.6, max_exploit_rate=0.05, ...)` reads the latest
reports for the labeler's fingerprint. With `trust` set, `as_reward_fn` refuses
to start when a report is missing, was computed for another fingerprint, or
falls below the policy, and the error names the failing metric.

## Platform (later)

The platform comes after the core phases and reuses the core unchanged. It is
recorded here so the core hooks above stay pointed at it.

| Stage | Adds |
|---|---|
| P.1 | `swiftarena run pipeline.yaml`, a CLI over specs, and plugin discovery through entry points |
| P.2 | API server (FastAPI, reusing the pydantic models), Postgres store and job queue, workers that rebuild labelers from specs, object storage for datasets, Docker Compose |
| P.3 | Web UI: runs, a record browser with the journal's judgment tree, judge agreement dashboards |
| P.4 | `HumanJudge` and a review queue. A `Pending` record variant for items waiting on a human. `Escalate(judge, human, when=...)` routes low-confidence items to people. |
| P.5 | Helm chart generated from the same config as Compose |

- **One team per install.** Users, projects, and roles (admin, editor, reviewer,
  viewer) inside one org. There is no cross-tenant isolation.
- **Private and authenticated by default.** Compose publishes the UI and API on
  `127.0.0.1` only, and never publishes Postgres or object storage. People log in
  through the self-hoster's OIDC provider using a maintained library. Machines
  use scoped API tokens. The server refuses to start without auth configured.
- **Humans are judges.** `HumanJudge` (P.4) composes with `Gate`, `Vote`, and the rest.
  The journal is what lets an item wait for a person in the middle of a judge
  tree, then resume without re-running the parts already done.

## Package layout

Every connector family is a subpackage with the same shape: `base.py` holds the
abstract base, and each other module is one integration. The annotate tests
live in `tests/annotate/`.

```
swiftarena/
  __init__.py      core public API
  _version.py
  errors.py        SwiftArenaError, ItemError, and the backend and sandbox errors
  types.py         Usage, Item, TextPart, Message, PromptResponse, JsonDict, Output (ImagePart in M.1)
  connectors.py    RetryPolicy, PerLoop
  components.py    ComponentSpec, build, spec_of, BUILTINS
  backends/        base.py (Backend), litellm.py (LiteLLMBackend, STRATEGIES, Completion)
  sources/         base.py (ItemSource, Row), jsonl.py
  sandboxes/       base.py (Sandbox, Session, Job, Limits, JobResult, OutputCapture), docker.py, modal.py, fargate.py (FargateSandbox), fargate_stack.py (its stack template); runpod.py (S.4)
  serving/         base.py (DeployTarget, Endpoint, ModelEntry, DeployError, GateError), bench.py (the GuideLLM adapter), compose.py (ComposeTarget); aws.py, modal.py (I.3, I.4)
  testing/         ScriptedBackend, ScriptedSandbox, ScriptedResult; serving.py (ScriptedTarget, ScriptedEngine, ScriptedBench); contracts/ with one suite per core family (BackendContract, SourceContract, SandboxContract, DeployTargetContract)
  annotate/        SwiftAnnotate
    __init__.py    annotate public API
    errors.py      Undecidable, ResumeConflictError
    annotators.py  Score, Annotator, Validator, Feedback, RunContext, Journal, InMemoryJournal, LLMAnnotator, LLMValidator
    judges.py      Judge, CodeJudge, code_judge; code_validator, Gate, Weighted, Vote, Fallback (R.1)
    trust/         (R-track) GoldSet, calibrate, CalibrationReport, Exploit, EXPLOITS, exploit_report, divergence, TrustPolicy
    provenance.py  (R.5) RunManifest, diff_runs, RunDiff, replay_check
    adapters/      (R.2) as_reward_fn for TRL, the verifiers rubric adapter
    labeler.py     Labeler, LabelRecord and its variants, Attempt
    runner.py      label_dataset, label_dataset_sync, RunSummary
    stores/        base.py (RecordStore, StoreHeader), run_directory.py
    tasks/text.py  text classifier, response rubric judge, text code judges
    tasks/image.py (M.1) ImageItem, captioning and classification
    lean/          (L-track) LeanProject, LeanProblem, LeanAttempt, REPL pool, comparator, Lean judges
    testing/       MemoryStore, assert_deterministic; contracts/ (StoreContract)
```

## Quality bar

- `ruff check`, `ruff format --check`, `mypy --strict`, and `pytest` gate CI on
  Python 3.11 to 3.13.
- The default test run never touches the network. `ScriptedBackend` drives logic tests.
  It returns its scripted replies in order and then repeats the last one. A string
  reply is raw model text, so a test can script output that fails to parse. The
  `LiteLLMBackend` tests run real LiteLLM against a scripted server on a
  loopback port, so the real request and error paths run.
- Tests assert observable behavior: records, files, requests sent to the
  provider, and error types.
- Comments only for constraints the code can't express. Docstrings only for the
  public API contract, one line.

### Docs stay in sync

Docs drift when they're maintained by hand, so CI enforces sync:

| Check | Catches |
|---|---|
| `mkdocs build --strict` | broken links and anchors |
| `tests/test_docs.py` runs every `python` block in `docs/src/` and `README.md` under pytest, offline, through `ScriptedBackend` | examples that no longer run |
| API reference generated from docstrings (mkdocstrings) | signatures documented by hand |
| `scripts/check_docs.py`: every backticked capitalized name, `swiftarena` path, or decorator in `design.md` is in `swiftarena.__all__` or `swiftarena.annotate.__all__`, or is a public attribute of a `swiftarena` module, unless its line or nearest heading carries a phase marker such as "(Phase 1)", "M.1", or "S-track". The script's docstring has the full rule. | design names that the code renamed or dropped |
| Every Mermaid diagram renders with `mmdc` | diagram syntax errors |
| `scripts/render_providers.py --check`, run by the tests: the README's provider table matches `tests/contract/cases.yaml` and the recorded contract runs | a provider table that claims a run that didn't happen, or that misses a case |
| Generated tables (L.2): the Lean exploit table from the fixture files | tables that disagree with tests |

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
| One distribution, a core, and components | One install and one version for every part, so the parts can't drift apart. A test, not a package boundary, keeps the core from importing a component. Components split into their own distributions only when they need their own release cycle. |
| Reward trust is the product | Calling providers, running sandboxes, and serving models are covered by LiteLLM, Inspect, E2B, vLLM, and others. Few tools tell a user whether a reward deserves to be trained on, or why it moved between runs. The fingerprinted specs and journals were built for resume, and they are what makes those checks possible. |
| Integrate with trainers and environment libraries, don't replace them | TRL, verl, and `verifiers` already own rollouts and training. An adapter puts SwiftArena rewards in front of their users without asking them to switch. |
| LiteLLM is the only provider layer, behind our `Backend` (N.1) | One maintained library reaches every provider, translates requests, and maps provider errors, so we write no per-provider code. `Backend` stays our interface, so retries, parsing, usage, the error tree, and specs stay ours: a LiteLLM upgrade can change how a request goes out, but not what a run records. A second, native backend for OpenAI-compatible APIs would be a connector we maintain for no gain. |
| The structured-output strategy is explicit, in the spec (N.1) | A strategy read from LiteLLM's model map would change a labeler's requests when the map changes, and the map doesn't know self-hosted servers. With the strategy in the spec, a spec sends the same request on every run. |
| LiteLLM drops no parameter and retries nothing (N.1) | `drop_params` would change a request without an error. LiteLLM's retries, and the provider SDKs' under it, would be a second retry layer that `RetryPolicy` and the usage count can't see. Offline mode keeps LiteLLM from fetching a newer model map on its own. |
| Keys by variable name, read at call time (N.1) | A spec is shared and stored, so it holds the name, never the key. Reading at call time lets a backend, or a spec, be built where the key isn't set. A keyless backend with an `api_base` sends a placeholder, so LiteLLM never sends `OPENAI_API_KEY` from the environment to a self-hosted server. An error replaces an echoed key with `[redacted]` and doesn't chain LiteLLM's exception. |
| `DeployTarget.deploy` returns an `Endpoint` (N.1) | It is the smallest value that builds a `LiteLLMBackend`: the model string, the base URL, and the key variable. It uses `openai/` and the `/v1` base URL because the gates and the bench call those routes, so the backend calls what the gates checked. |
| Offline suites run through `completion` and LiteLLM's mock response (N.1) | A scripted engine takes the place of `acompletion` and answers with `mock_response`, so the contract suites go through LiteLLM's parameter checks and response types with no socket. The backend's own tests use a server on a loopback ephemeral port, so the wire request is checked too. |
| Compatibility is a model string on a LiteLLM version (N.1) | LiteLLM's translation for a provider changes between releases, so a pass holds for the version it ran on, and each recorded run names it. The passes recorded against `OpenAIBackend` were dropped, so no case claims a run that LiteLLM never made. |
| LiteLLM pinned to one minor release (N.1) | `litellm>=1.113.5,<1.114`. LiteLLM ships often and changes provider translation within minor releases. A minor bump is then a deliberate change that reruns the contract cases. 1.113.5 is the release the suites ran on. |
| LiteLLM imported at the first model call (N.1) | Importing it takes seconds, so `import swiftarena`, and code that builds specs without calling a model, stay fast. |
| `httpx2` is a declared dependency (N.1) | The serving gates, `ScriptedEngine`, and the connector skeletons import it directly. It used to arrive only through the `openai` SDK, so it is declared in its own right. |
| Defer cloud serving, RunPod, and other modalities | They widen infra the ecosystem already covers. Each reopens when a user needs it. |
| SwiftAnnotate is a component of SwiftArena | Labels and rewards are one layer of an RL gym. Sandboxes, inference infra, and future environments are others, and they need the same specs and connectors. |
| Break the v0.1 API | The provider-by-task class grid does not scale. v0.1 stays at tag `v0.1-legacy`. |
| Drop in-process transformers models | They make torch a core dependency and cannot run in CI. vLLM and Ollama serve the same models over HTTP. |
| Drop OWLv2 and YOLOWorld detection | Out of scope for LLM-agent RL. Available in `v0.1-legacy`. |
| Text first, other modalities as M-track PRs | Most RL training signal today is text. The parts union lets images, audio, and video arrive later without breaking callers. |
| Code, math, and Lean as verifier packs | They are domains, not the product. Each pack is a set of code judges in SwiftAnnotate. |
| Python 3.11+ | 3.10 is end-of-life. `asyncio.TaskGroup` is available. |
| hatchling and pip/uv instead of Poetry | Standard PEP 621 metadata. |
| Async core with a sync wrapper | Labeling is I/O-bound, so concurrency is the main throughput lever. |
| Connector families as abstract bases with fixed templates | A new provider, sandbox, store, or deploy target writes only its hooks and passes its family's contract suite. Retries, error mapping, the fingerprint check, and security gates live once, in the base, so an integration can't skip them. |
| Each base ships with two implementations | A base with one implementation is shaped by that one. Stores have `RunDirectory` and `MemoryStore`; sources have `JsonlSource` and plain iterables; sandboxes have `DockerSandbox` and `ScriptedSandbox`. |
| Sandboxes on Docker, Modal, AWS, and RunPod | Self-hosters run code where their compute is. No-network isolation is proved by the contract suite, not by configuration. |
| `DockerSandbox` drives the `docker` CLI, not an SDK | It adds no dependency. The CLI already reaches `ssh://` hosts, and asyncio subprocesses stream stdin and output without threads. docker-py is synchronous, needs a hijacked raw socket to send stdin to an exec, and needs paramiko for SSH. aiodocker has no SSH transport. The cost is one process per call, and an exit code that the CLI's own errors share with the job. `DockerSandbox` tells them apart from the container's state. |
| Sandbox images pinned by digest, enforced by the base | A tag can move between two runs of one fingerprint, so a resumed run could mix verdicts from two environments, and a re-pushed tag runs new code. A digest can't move. A local build is pinned by its image id, `sha256:<id>`. |
| `ModalSandbox` times commands out on the client | Modal's own exec timeout counts whole seconds and reports a timeout as an ordinary exit code, so a timed-out job would look like one that exited. The base's deadline returns `timed_out`, and terminating the sandbox at the end of the session stops the command. |
| AWS sandbox on ECS Fargate, not Lambda | Fargate gives each task a fresh microVM. Lambda reuses execution environments between invocations, so one job's code could persist into the next. |
| `FargateSandbox` runs one command per session (S.3) | Once a task runs, only the network or ECS Exec can reach it, and both break the sandbox's rules: ECS Exec needs a task role whose credentials the job could read, and an agent that takes commands inside the task would report exit codes from inside the job's container. A judge that needs a warm session uses `DockerSandbox` or Modal. |
| Fargate jobs arrive in `RunTask` overrides and leave through a relay's log stream (S.3) | The overrides need no network and no credentials in the task. The exit code comes from the Fargate agent, and a second container frames the output, so the job can't forge either. The cost is about 6 KB of command, files, and stdin per job. |
| `FargateSandbox` runs only its stack's task definition (S.3) | The task definition fixes the image, the users, the capabilities, and the absence of a task role in a reviewable template, and the caller's policy has no `iam:PassRole`. Registering task definitions at run time would need `iam:PassRole` on the execution role, and then a caller could pass it as the task role. The cost is one image per stack. |
| Cloud serving on AWS and Modal | AWS for teams that already run there, with no public endpoint. Modal for GPUs without managing infrastructure. |
| Keyless Ollama only on loopback | Ollama has no key auth. A proxy we wrote in front of it would be authentication we invented and would have to maintain, so the anonymous gate requires a loopback address for a keyless engine instead. |
| Bench baselines are recorded, then enforced | A baseline is a measurement on named hardware. A new entry's first deploy measures it, and the PR that adds the entry records it. |
| GuideLLM for serving benchmarks | It is the vLLM project's benchmark tool, Apache-2.0 and maintained. It sizes prompts and outputs in the model's tokens, streams, and reports time to first token and inter-token latency as well as throughput, so we don't maintain a benchmark of our own. It runs as a CLI child process, because importing it sets the event loop policy, and it brings torch and transformers into the `serving` extra. |
| A case shows a run only when one passed | A provider's docs say what it accepts, not what it returns for our requests, and structured-output support varies by model. Users rely on the table, so a case reads "not yet run" until CI records a pass. |
| The contract run deploys Ollama with `ComposeTarget` | It is what users deploy: the image pinned in `ENGINES`, published on loopback only. A service container would copy the image pin into the workflow and publish the port on every interface of the runner. |
| The provider table comes from recorded CI runs | Each pass links to the GitHub Actions run that proved it, and a run whose case changed since no longer counts. The README needs committed text, so the runs are committed data, not fetched when the docs build. |
| `RunDirectory` appends with a group commit | `append` promises a durable record, and a flush alone leaves it in the OS cache. On the runner bench (`scripts/bench_runner.py`: 10,000 items, 100 ms scripted latency, concurrency 32, gate 250 items/s), on an M3 Pro Mac with APFS and 5 alternating runs each, a flush alone gave a median of 310 items/s (308 to 312). The group commit gave 304 (303 to 305). Each append waits a median 4.8 ms for its sync, and 2.4 records share each one. An `fcntl.F_FULLFSYNC` per record on the event loop gave 238 (225 to 241), under the gate, because each one blocks the loop for about 3 ms. With no model latency, a sync per record held a run to about 350 items/s, and the group commit put 31 records in each sync. |
| Run context and journal in Phase 0 | They change the annotator signature, so adding them later would break every annotator. In memory they cost nothing. |
