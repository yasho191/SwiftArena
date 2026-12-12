# Design

SwiftAnnotate is an open-source, self-hostable framework for producing training
signal for RL on LLMs and LLM agents: rewards, preferences, and step-level labels,
plus quality control on that signal. Text comes first: prompt and response pairs,
then multi-turn agent trajectories. Images, audio, and video come later, using
the same core. Offline labeling comes first. Online reward serving reuses the
same components later.

## Goals

- A small set of abstractions that every task is built from. A new task adds
  classes and never adds pipeline code.
- Datasets of millions of items with bounded concurrency and crash-safe resume.
  Memory is bounded by the items in flight plus about 130 bytes per item id, for
  resume and duplicate detection. Beyond tens of millions of items, shard the run.
- Every label traces back to the models, prompts, and settings that produced it.
- Tests run without network or GPUs.
- The core knows no modality and no domain. Text tasks ship first. Other
  modalities (images, audio, video) and domain verifier packs (math, code, Lean)
  plug in without changing the core.

## Non-goals

- Training. We emit datasets and reward functions. TRL, verl, or OpenRLHF train.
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

| Piece | Owns | Depends on |
|---|---|---|
| `Backend` | One model call that returns validated structured output. Retries and provider quirks. | Messages, output type |
| `Annotator` | Turns an item into a label. A judge is an annotator whose label is a `Score`. Code or model. | Backend, or nothing for code |
| `Validator` | Scores a label in `[0, 1]` with a reason. Code or model. | Backend, or nothing for code |
| `Labeler` | Per-item policy. Annotate, validate, retry with the critique as feedback. | Annotator, Validator |
| `label_dataset` | Streaming, concurrency, resume, progress, the run directory. | Labeler |

The Labeler labels one item at a time, so it can serve as an online reward
function without a dataset run.

## Types

Pydantic models for anything serialized or parsed at a boundary. Frozen
dataclasses for runtime values.

### `swiftannotate.types`

```python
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

### Trajectories (Phase 1, `swiftannotate.trajectory`)

Phase 1 adds `role="tool"`, `ToolCall`, and `tool_calls` / `tool_call_id` to
`Message`, so prompts and agent transcripts share one conversation model.

```python
class TaskSpec(BaseModel):   instruction: str; environment: str | None; reference: str | None
class Outcome(BaseModel):    env_reward: float | None; success: bool | None
class Trajectory(Item):      task: TaskSpec; messages: list[Message]; outcome: Outcome | None
```

A step is one assistant message plus the tool results that answer it.
`Trajectory.steps()` derives them, and step labels refer to steps by index.

## Backends (`swiftannotate.backends`)

```python
@dataclass(frozen=True)
class RetryPolicy:
    max_attempts: int = 4
    base_delay: float = 1.0
    max_delay: float = 30.0

class Backend(ABC):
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
- The SDK's own retries are disabled, so there is one retry layer.
- Output is always validated by pydantic after decoding. Constraint keywords such
  as `minimum` are removed from the schema sent to the provider, because
  providers support them unevenly. Pydantic still enforces them on parse.
- `CachingBackend` (Phase 3) wraps any backend.

### Provider compatibility

Every inference provider is reached through one of three backends. A provider is
data, not a class.

| Backend | Reaches |
|---|---|
| `OpenAIBackend` | OpenAI, Azure OpenAI, Gemini, and every OpenAI-compatible API: self-hosted vLLM, SGLang, Ollama, llama.cpp, LM Studio; hosted Groq, Together, Fireworks, DeepInfra, OpenRouter, Mistral, xAI |
| `AnthropicBackend` | Anthropic Messages API (extra `swiftannotate[anthropic]`) |
| `BedrockBackend` | AWS Bedrock Converse API (extra `swiftannotate[bedrock]`) |

```python
StructuredOutput = Literal["json_schema", "json_object", "tool_call"]

@dataclass(frozen=True)
class Provider:
    name: str
    base_url: str                     # always explicit, so OPENAI_BASE_URL can't redirect a run
    api_key_env: str | None           # None for keyless local servers
    structured_output: StructuredOutput

PROVIDERS: Mapping[str, Provider]     # "openai", "vllm", "sglang", "ollama", "together", ...

OpenAIBackend(model, *, provider: str | Provider = "openai", base_url=None, api_key=None,
              params=None, timeout=120, http_client=None, retry=...)
```

- **Structured output is a strategy table.** `json_schema` sends strict
  `response_format` and reads `content`. `json_object` sends JSON mode, puts the
  schema in the system prompt, and reads `content`. `tool_call` forces one
  function call whose parameters are the schema and reads its arguments. Each
  `Strategy` pairs a `build_request` function with a `read_reply` function, keyed
  by name in `STRATEGIES`. Adding a strategy never adds a branch elsewhere.
- `json_schema` makes the schema strict with the SDK's own transform, the one
  `chat.completions.parse` uses. Strict mode needs closed objects, so an output
  type with a `dict` field needs `json_object` or `tool_call`.
- **Registry entries are earned.** A provider enters `PROVIDERS` only together
  with a passing contract test (below). Its `structured_output` is the strategy
  that test proved. Unlisted servers still work by passing `Provider(...)` or
  `base_url` directly.
- `params` goes straight into the request body and is part of `spec()`, so
  generation settings are fixed per backend and recorded. Provider-specific
  names such as `max_tokens` vs `max_completion_tokens`, or vLLM's `top_k`, stay
  the caller's choice. `params` can't override `model`, `messages`, or the
  strategy's fields.
- `timeout` and `retry` go into the spec's `runtime`, because they can't change a
  label. Changing them resumes a run directory instead of conflicting with it.
- **Keys.** An explicit `api_key` wins. Otherwise the key comes from the
  provider's `api_key_env`, and construction raises `ValueError` when that
  variable is unset. A keyless provider gets a placeholder key, so the SDK never
  falls back to `OPENAI_API_KEY` and sends it to a local server. The spec records
  the provider, never the key.
- `http_client` takes an `httpx2.AsyncClient` for proxies, custom TLS, or a
  mock transport in tests. The backend still owns the URL, key, timeout, and
  retries (SDK retries off). The caller owns the client and closes it.
- Each event loop gets its own SDK client, because pooled connections belong to
  the loop that opened them. The backend closes a loop's client when
  `asyncio.run` shuts that loop down, so one backend serves successive
  `label_dataset_sync` calls.
- Native backends map their own errors into the same `BackendError` tree and
  share `RetryPolicy`.
- Rejected alternative: LiteLLM as the only backend. It covers more providers,
  but it brings a large dependency, its own retry and error semantics (two retry
  layers), and provider bugs we can't fix. We revisit it only if a provider can't
  be reached through the three backends.

### Contract tests

`tests/contract/` holds one parametrized suite that every provider entry must
pass: strict structured output, image input once M.1 lands, error
mapping for a bad key, and usage reporting. It runs against real endpoints.

- Self-hosted engines run in CI. Ollama runs on CPU with a small text model and a
  small vision model.
- Hosted providers run nightly when their API key secret is present and are
  skipped otherwise.
- The default test run (`pytest`) excludes contract tests, so local and PR runs
  stay offline.

## Inference infra (`infra/`)

Open-source models are served by our own maintained infra. `infra/` lives in the
repo but is not part of the Python package.

```
infra/
  models.yaml          the one source of truth: model id, engine, GPU, tensor parallel, context, quantization
  render.py            models.yaml → engine launch args and compose services
  compose.yaml         local stack: vLLM (GPU) and Ollama (CPU/Mac)
  cloud/               cloud deploy target (to be decided)
  bench.py             throughput and latency probe against a running endpoint
  lean/                projects.yaml → pinned images (toolchain, Mathlib cache, REPL, comparator deps)
```

- **One source of truth.** Engine flags are generated from `models.yaml` by
  `render.py`, never hand-copied between compose, cloud configs, and docs.
- **Private by default.** Compose publishes ports on `127.0.0.1` only. Services
  talk over the compose network. Remote access uses an SSH local port forward.
  Cloud deploys use private networking with ingress limited to named sources,
  and never open a model port to `0.0.0.0/0`.
- **Engine auth on.** vLLM and SGLang start with `--api-key` read from a secret
  (`${VLLM_API_KEY:?set in .env}`). Delivered files never contain a credential.
- **Verified deploys.** A deploy is done when the contract suite passes against
  it and `bench.py` reports throughput against the baseline in `models.yaml`.
  An anonymous request must be refused before any deploy counts as done.

### Errors

```
SwiftAnnotateError
├── ItemError                    this item cannot be labeled; recorded as failed, run continues
│   ├── Undecidable              a judge cannot score this item; Fallback catches it
│   └── BackendError             retryable = False (auth, bad request)
│       ├── TransientBackendError    retryable = True (408, 409, 429, 5xx, timeout, connection)
│       └── OutputParseError         retryable = True (output failed schema validation)
└── ResumeConflictError          run directory belongs to a different labeler config
```

`RetryPolicy` retries a `BackendError` when its `retryable` is true, using
exponential backoff with full jitter. The Labeler catches only `ItemError`. Any
other exception is a bug and stops the run.

## Annotation and judges (`swiftannotate.annotators`, `swiftannotate.judges`)

Two roles and two kinds of execution give four cases. One interface covers each role.

| | Code (deterministic) | Model (non-deterministic) |
|---|---|---|
| **Produce** a label (`Annotator`) | exact or normalized match, regex answer extraction, JSON schema validity, instruction constraints (length, keywords, format), env end-state check; with packs: math equivalence, tests pass, Lean proof | response rubric judge, text classifier, pairwise preference |
| **Check** a label (`Validator`) | score in range, cited span or step exists, label format | groundedness review by a second model |

A **judge** is an annotator whose label is a `Score`. RL rewards come from judges.

```python
class Score(BaseModel):              # frozen, in swiftannotate.types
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
scoring type everywhere. It lives in `swiftannotate.types` because the run
context rebuilds it from the journal. `breakdown` is filled by code, so a model
asked for a `Score` sees only `value` and `reason`, which keeps the schema
strict-mode compatible.

### `deterministic` is a contract

- A deterministic component returns the same output for the same item and the
  same `spec()`. Code judges set it to true. LLM components always set it to
  false, even at temperature 0, because providers don't guarantee it.
- The Labeler rejects a configuration that can't help. A deterministic annotator
  with a validator and `max_attempts > 1` raises `ValueError`, because a retry
  returns the same label. Without a validator nothing retries, so the default
  `max_attempts` stays valid for `Labeler(code_judge)`.
- `Vote` rejects a deterministic judge for the same reason.
- Deterministic results can be cached by `(fingerprint, item id)` forever (Phase 3).
- `await swiftannotate.testing.assert_deterministic(judge, items)` runs a judge
  twice and compares, which catches a judge that quietly reads the clock or
  randomness.

### Code judges

```python
@code_judge(version="1")
def exact_match(item: QAItem) -> Score: ...

@code_judge(version="2", run_in="process")
def tests_pass(item: Trajectory) -> Score: ...

@code_judge(version="1")
def longer_than(item: PromptResponse, *, words: int = 50) -> Score: ...

longer_than.with_options(words=200)    # options reach the function as keyword arguments
```

- `code_judge` wraps a plain function in `CodeJudge`, with `deterministic = True`
  and zero usage. `name` defaults to the function name. `version` is required and
  goes into `spec()`. Bump it when the judge's logic changes, and the fingerprint
  changes with it.
- Code runs off the event loop so it never stalls model calls. `run_in="thread"`
  (default) suits light checks. `run_in="process"` suits CPU-heavy checks and
  needs a module-level function. Process judges run in a shared spawn-based
  process pool and pickle as their spec.
- `with_options(**options)` returns a configured copy. Options are JSON values,
  are checked against the function's signature when set, and go into `spec()`.
- Untrusted code, such as a patch the agent wrote, never runs in-process. Judges
  that execute it use a `Sandbox` (Phase 1): `DockerSandbox` with no network, a
  read-only root, and CPU, memory, and time limits.
- A judge that can't decide raises `Undecidable` (an `ItemError`), for example
  when no final answer can be extracted.

### Composing judges

Every combinator is itself a judge. Combinators nest, and a combinator is
deterministic exactly when all its children are.

| Combinator | Does | Typical use |
|---|---|---|
| `Gate(check, then, pass_at=1.0)` | Runs `then` only when `check` scores at least `pass_at`, otherwise returns the check's score | Tests must pass before a model grades code quality, which saves model cost |
| `Weighted({"tests": (j1, 0.7), "rubric": (j2, 0.3)})` | Weighted mean. Each child's value lands in `breakdown` | Blend verifiable and judged signal |
| `Vote(judge, samples=3, aggregate="median")` | Samples a non-deterministic judge n times. The spread lands in `breakdown` | Reduce LLM judge variance |
| `Fallback(primary, secondary)` | Uses `secondary` when `primary` raises `Undecidable` | Math answer check, with model equivalence when parsing fails |

`breakdown` keeps every sub-score in the record. That is what Phase 4
reward-hacking detection compares, for example a judge that disagrees with the
tests.

### Lean formal verification (`swiftannotate.lean`)

A Lean proof checked by the Lean kernel is the strongest reward an RL gym can
have. It is binary, exact, and needs no model. Lean judges are code judges, so
they inherit everything above: the determinism contract, composition, and the
sandbox lane.

**Two tiers, because speed and trust pull apart.**

| Tier | Tool | Gives | Trusted against an adversarial prover? |
|---|---|---|---|
| Fast | [`leanprover-community/repl`](https://github.com/leanprover-community/repl) in a warm pool | errors, `sorry`s, goal state after every tactic | no |
| Trusted | `lake comparator` (in Lean core since v4.35) | the solution proves the exact challenge statement, using only allowed axioms, replayed through the kernel, under a `landrun` sandbox | yes |

```python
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
  macros), so the REPL runs only inside the sandbox lane: no network, a read-only
  root, and memory limits. The pool talks to REPL processes over stdin and
  stdout inside containers. It opens no network listener.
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

### LLM base classes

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
sum computed in code from the per-criterion scores.

### Text tasks (`swiftannotate.tasks.text`)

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
- `follows_constraints` with no options raises `ValueError` and stops the run,
  because a judge with no constraints would reward every response.
- Rubric criterion names become JSON keys through field aliases, so any string
  works as a name.

### Labeler (`swiftannotate.labeler`)

```python
class Labeler(Generic[ItemT, LabelT]):
    def __init__(self, annotator, validator=None, *, threshold=0.5, max_attempts=3): ...
    async def label(self, item: ItemT, journal: Journal | None = None) -> LabelRecord: ...
    def spec(self) -> ComponentSpec: ...   # annotator, validator, threshold, max_attempts
    fingerprint: str                       # property: spec().fingerprint()
```

The Labeler is a component like any other, so `build(labeler.spec())` rebuilds
it. The spec leaves out the SwiftAnnotate version so that upgrading the package
doesn't orphan a run directory. `RunDirectory` records the version in
`labeler.json` for provenance instead.

```python
class Attempt(BaseModel):      label: JsonDict; validation: Score

class Accepted(BaseModel):     status: Literal["accepted"];    item_id; label; validation; previous_attempts; usage
class Rejected(BaseModel):     status: Literal["rejected"];    item_id; label; validation; previous_attempts; usage
class Unvalidated(BaseModel):  status: Literal["unvalidated"]; item_id; label; usage
class Failed(BaseModel):       status: Literal["failed"];      item_id; error: str; previous_attempts; usage

LabelRecord = Annotated[Accepted | Rejected | Unvalidated | Failed, Field(discriminator="status")]
```

| Situation | Record |
|---|---|
| No validator | `Unvalidated` (the normal case for a judge producing rewards) |
| `validation.value >= threshold` | `Accepted` |
| All `max_attempts` rejected | `Rejected` (final label and validation, earlier ones in `previous_attempts`) |
| `ItemError` | `Failed` |

`usage` sums every model call for the item. A run of code judges has zero usage.

## Components, specs, and the run context (`swiftannotate.components`)

Two hooks let the same core run from Python today and from YAML pipelines and
distributed workers later.

### Specs round-trip

```python
class ComponentSpec(BaseModel):   # frozen
    type: str                      # registry name ("openai", "rubric_judge") or import path ("pkg.judges:exact_match")
    version: str | None = None     # the component's `version` attribute, for code the params can't describe
    params: dict[str, JsonValue]   # constructor arguments; nested components appear as nested specs
    runtime: dict[str, JsonValue] = {}   # constructor arguments that can't change a label
    def fingerprint(self) -> str: ...   # sha256 of the canonical JSON without runtime

def build(spec: ComponentSpec) -> Any   # registry lookup, construct from params and runtime, check version
def spec_of(component, *, runtime=None, **params) -> ComponentSpec   # what every spec() calls
```

- `BUILTINS` in `components.py` maps each registry name to an import path,
  so `build` imports a module only when a spec names it.
- `spec_of` encodes every constructor argument as JSON. A value with a `spec()`
  method becomes its spec as a nested object `{"type": ..., "version": ...,
  "params": ..., "runtime": ...}`. That covers components and value objects such
  as `RetryPolicy` and `Provider`. `build` turns every object whose keys are
  `type`, `params`, and optionally `version` and `runtime` back into a component
  before it calls the constructor.
- `build` imports the modules that a spec names, so build only specs you trust.

- Every component's `spec()` satisfies `build(c.spec())` ≅ `c`. A test asserts
  this for every built-in component, so a spec can never silently lose a setting.
- The fingerprint is the hash of the canonical spec with `runtime` left out, in
  the spec and in every nested spec. Runtime settings are the arguments that can't
  change a label: `OpenAIBackend`'s `timeout` and `retry`, and `ScriptedBackend`'s
  `latency` and `retry`. Every other argument is in `params` and changes the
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
  function's import path, and `options`. `build` imports the `@code_judge` at that
  path.
- Phase 0 resolves built-in names and import paths. Plugin discovery through the
  `swiftannotate.components` entry-point group arrives with the CLI (P.1).

### The run context and journal

```python
class RunContext:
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

### Sources and stores

```python
class ItemSource(Protocol[ItemT]):       # any iterable of items with a spec
    def __iter__(self) -> Iterator[ItemT]: ...
    def spec(self) -> ComponentSpec: ...

class RecordStore(Protocol):
    def open(self, fingerprint: str, spec: ComponentSpec) -> None: ...   # raises ResumeConflictError on mismatch
    def existing(self) -> Iterator[LabelRecord]: ...
    def append(self, record: LabelRecord) -> None: ...
    def close(self) -> None: ...
```

`label_dataset` calls `close()` when the run ends, even on error. `RunDirectory`
keeps one append handle open between `open` and `close` and flushes after every
record, because opening the file per record cost more CPU than the rest of the
runner per item.

Phase 0 ships `JsonlSource(path, item_type)` and `RunDirectory(path)`. The
platform adds object-store sources and a Postgres store behind the same
protocols. `label_dataset(labeler, items, store)` accepts any iterable for
`items`.

- `JsonlSource` reads lazily, skips blank lines, and raises `ValueError` naming
  `path:line` for a line that doesn't parse as `item_type`.
- A class in a spec, such as `item_type`, encodes as
  `{"type": "import", "params": {"path": "module:Name"}}`, and `build` imports it.

## Dataset runs (`swiftannotate.runner`)

```python
async def label_dataset(labeler, items: Iterable[ItemT], store: RecordStore, *, concurrency=8, progress=True) -> RunSummary
def label_dataset_sync(...) -> RunSummary

@dataclass
class RunSummary:  counts: Counter[str]; skipped: int; usage: Usage
```

`RunDirectory` holds `labeler.json` (fingerprint, spec, and the SwiftAnnotate
version that created it) and `records.jsonl` (one record per line,
append-only). A resumed run leaves `labeler.json` as it is, so its runtime
settings are the first run's.

- **Concurrency.** A semaphore caps items in flight. The producer waits on it
  before it starts a task, so memory doesn't grow with the size of the dataset.
- **Resume.** Running the same command again converges. A new run directory gets
  `labeler.json`, written atomically (temp file and rename). If `labeler.json`
  exists with another fingerprint, the run raises `ResumeConflictError`. Runtime
  settings such as a timeout or a retry policy are not part of the fingerprint,
  so changing them still resumes. A partially written last line in
  `records.jsonl` is truncated. Items whose latest record is not `Failed` are
  skipped. Failed items are retried, and their new record is appended.
- **Duplicates.** An id seen earlier in the same run is skipped with a warning on
  the `swiftannotate` logger. `RunSummary.skipped` counts duplicates and items
  that were already done.
- **Memory.** Items stream and at most `concurrency` are in flight. The one
  structure that grows is the set of item ids, which resume and duplicate
  detection need.
- **Bugs.** An exception other than `ItemError` cancels the items in flight and
  leaves the run as an `ExceptionGroup`. Rerunning labels the cancelled items.
- **Scale-out (Phase 1).** `shard(items, index, count)` partitions by a hash of
  the id, so N processes can label one dataset into N run directories.

## Platform (later)

The platform comes after the core phases and reuses the core unchanged. It is
recorded here so the core hooks above stay pointed at it.

| Stage | Adds |
|---|---|
| P.1 | `swiftannotate run pipeline.yaml`, a CLI over specs, and plugin discovery through entry points |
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
- **Humans are judges.** `HumanJudge` composes with `Gate`, `Vote`, and the rest.
  The journal is what lets an item wait for a person in the middle of a judge
  tree, then resume without re-running the parts already done.

## Package layout

```
swiftannotate/
  __init__.py      public API
  _version.py
  errors.py
  types.py         Usage, Item, TextPart, Message, PromptResponse, JsonDict, Output, Score (ImagePart in M.1)
  backends/        Backend, RetryPolicy, Provider, PROVIDERS, OpenAIBackend,
                   AnthropicBackend, BedrockBackend
  components.py    ComponentSpec, build, spec_of, BUILTINS, RunContext, Journal, InMemoryJournal
  annotators.py    Annotator, Validator, Feedback, LLMAnnotator, LLMValidator
  judges.py        Judge, CodeJudge, code_judge; Gate, Weighted, Vote, Fallback (Phase 1)
  lean/            LeanProject, LeanProblem, LeanAttempt, REPL pool, comparator, Lean judges
  labeler.py       Labeler, LabelRecord and its variants, Attempt
  sources.py       ItemSource, JsonlSource
  stores.py        RecordStore, RunDirectory
  runner.py        label_dataset, label_dataset_sync, RunSummary
  testing.py       ScriptedBackend, assert_deterministic
  tasks/text.py    text classifier, response rubric judge, text code judges
  tasks/image.py   (M.1) ImageItem, captioning and classification
```

## Quality bar

- `ruff check`, `ruff format --check`, `mypy --strict`, and `pytest` gate CI on
  Python 3.11 to 3.13.
- The default test run never touches the network. `ScriptedBackend` drives logic tests.
  It returns its scripted replies in order and then repeats the last one. A string
  reply is raw model text, so a test can script output that fails to parse. The
  `OpenAIBackend` tests mock the HTTP transport, so the real SDK request and
  error paths run.
- Tests assert observable behavior: records, files, requests sent to the
  provider, and error types.
- Comments only for constraints the code can't express. Docstrings only for the
  public API contract, one line.

### Docs stay in sync

Docs drift when they're maintained by hand, so CI enforces sync:

| Check | Catches |
|---|---|
| `mkdocs build --strict` | broken links and anchors |
| Every code block in `docs/` and `README.md` runs under pytest, offline, through `ScriptedBackend` | examples that no longer run |
| API reference generated from docstrings (mkdocstrings) | signatures documented by hand |
| `scripts/check_docs.py`: every backticked public name in `design.md` exists in `swiftannotate.__all__`, or carries a phase marker such as "(Phase 1)" or "M.1" | design names that the code renamed or dropped |
| Every Mermaid diagram renders with `mmdc` | diagram syntax errors |
| Generated tables: provider compatibility from contract runs, the Lean exploit table from the fixture files | tables that disagree with tests |

`design.md` is the source of truth for interfaces and tables. The architecture
page holds the diagrams and links to design sections, not copies of their
tables. A PR that changes public behavior updates the docs in the same PR, and
the checks above fail it otherwise.

## Decisions

| Decision | Why |
|---|---|
| Break the v0.1 API | The provider-by-task class grid does not scale. v0.1 stays at tag `v0.1-legacy`. |
| Drop in-process transformers models | They make torch a core dependency and cannot run in CI. vLLM and Ollama serve the same models over HTTP. |
| Drop OWLv2 and YOLOWorld detection | Out of scope for LLM-agent RL. Available in `v0.1-legacy`. |
| Text first, other modalities as M-track PRs | Most RL training signal today is text. The parts union lets images, audio, and video arrive later without breaking callers. |
| Code, math, and Lean as verifier packs | They are domains, not the product. Each pack is a set of code judges on the shared core. |
| Python 3.11+ | 3.10 is end-of-life. `asyncio.TaskGroup` is available. |
| hatchling and pip/uv instead of Poetry | Standard PEP 621 metadata. |
| Async core with a sync wrapper | Labeling is I/O-bound, so concurrency is the main throughput lever. |
| `RecordStore` and `ItemSource` protocols with one implementation each | The platform's Postgres store and object-store sources are planned second implementations. The protocols are a few lines and keep the runner free of storage details. |
| Run context and journal in Phase 0 | They change the annotator signature, so adding them later would break every annotator. In memory they cost nothing. |
