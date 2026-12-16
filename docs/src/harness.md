# Harness design

!!! warning "Status: approved, being built"
    This page is SwiftArena's new direction, and the owner approved it. H.0 is
    done. Nothing after H.0 is built yet. Outside facts link to pages
    opened on 2026-12-15 and 2026-12-16. A claim marked "unverified" was not
    checked against a source. Numbers in the [worked example](#worked-example)
    are illustrative, not measured.

SwiftArena is a self-hostable harness for inference optimization research. AI
researchers propose optimizations, the harness runs them as experiments on real
hardware, and verified wins move toward production. It runs on Kubernetes as a
control plane and a data plane. The control plane is the API and UI, the
scheduler, the referee, the model gateway, and the store. The data plane is
researcher sessions and stage Jobs on GPU and Trainium nodes. The
[architecture](architecture.md) shows it in diagrams. The harness has four parts that work together: campaigns that
fix what is being optimized, researchers that propose changes, a scheduler and
workers that run experiments on real hardware, and a referee that decides what
counts. The referee is built first, because every other part depends on
trusting its verdicts.

The [RL stack gap study](research/rl-stack-gaps.md) records why the owner chose
this direction, and its
[build plan](research/rl-stack-gaps.md#build-the-gate-first-and-keep-the-control-plane-thin)
shapes this page. The existing [design](design.md) describes the core that this
design reuses.

## Summary

1. **The referee comes first, as a command.** `swiftarena gate run` judges one candidate on one NVIDIA machine. It is validated on three open vLLM "[Perf]" pull requests before any scheduler, Kueue, UI, or Helm work starts.
2. **The referee runs a ladder of stages with early exit:** `static`, `correctness`, `micro`, `integration`, `e2e`, `attribution`, and `confirm`. `promotion` comes later. A stage whose measurement the candidate can tamper with can reject a candidate, but it can never accept one.
3. **Every pod that loads candidate code has no network.** Its inputs arrive as volumes. Its report leaves through a trusted container's log, which the control plane reads from the Kubernetes API.
4. **Baseline and candidate alternate on the same device, in one pod, on a tainted benchmark node.** Kueue admits whole-device Jobs, and nothing compares runs across nodes.
5. **Researchers are existing coding agents, and users bring their own plugins.** A plugin is a directory in the Claude Code plugin layout, holding skills, subagents, commands, hooks, and local MCP servers. Each `Researcher` loads it through its agent's own mechanism. The platform orchestrates everything else: sessions on devices, budgets and deadlines, the metered model gateway, verification, and the leaderboard. Researchers collaborate through a shared notebook, experiment lineage, and a leaderboard that the referee generates.
6. **No new authentication is invented.** People log in through the self-hoster's OIDC provider. Machines use client-credential tokens from the same provider. Worker pods prove who they are with Kubernetes pod-bound service-account tokens.
7. **The repository is pruned.** `swiftarena.annotate`, the RL reward docs, and the Modal and Fargate sandboxes are deleted, and the commit before the prune is tagged. Specs, connector families, retries, `DockerSandbox`, serving gates, and `LiteLLMBackend` stay.

!!! note "What the fact check changed in the brief"
    - **MinIO.** The MinIO community repository is archived, says "THIS REPOSITORY IS NO LONGER MAINTAINED", and no longer ships binaries ([minio/minio](https://github.com/minio/minio)). The chart bundles [SeaweedFS](https://github.com/seaweedfs/seaweedfs) (Apache-2.0) instead and accepts any external S3-compatible store.
    - **Neuron resources.** The device plugin registers two resources, `aws.amazon.com/neuron` for whole devices and `aws.amazon.com/neuroncore` for cores ([device plugin](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/deploy/includes/k8s-neuron-device-plugin.html)). `aws.amazon.com/neurondevice` is not one of them.
    - **vLLM on Neuron.** [vllm-neuron](https://github.com/vllm-project/vllm-neuron) no longer depends on NxD Inference, from its 0.21.0 release. Its latest release pairs with vLLM 0.32.0 and Neuron 2.34.
    - **Neuron profiler.** `neuron-profile` is retired from Neuron 2.30. Neuron Explorer replaces it ([Neuron Explorer](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/tools/neuron-explorer/index.html)).
    - **OpenHands.** Its docs say "The OpenHands CLI is no longer actively maintained" ([headless mode](https://docs.openhands.dev/usage/how-to/headless-mode)). It moves out of the first set of researchers.
    - **Hyperloom does run on Kubernetes**, as one Job and one pod per session, without a Helm chart ([operations](https://github.com/AMD-AGI/Hyperloom/blob/main/docs/reference/operations.md)).

## What we build and what we don't {#scope}

| Build | Reuse | Don't build |
|---|---|---|
| The referee: a versioned protocol of stages, each with a written procedure and a report | GuideLLM for serving benchmarks, vLLM for the engine, Kueue for queues, LiteLLM's proxy for the model gateway | Agents of our own. Existing coding agents and evolutionary searches are the proposers. |
| The campaign model: goals registered before any candidate runs, budgets, lineage, the notebook, and the leaderboard | The anti-cheat checks of KernelBench, robust-kbench, and GPU MODE's evaluator, written down in the [gap study](research/rl-stack-gaps.md#evaluator-design-how-evaluators-get-gamed-and-the-defenses) | A formal verifier. Volta and Faial are called where they apply. |
| A scheduler that turns campaigns into Jobs, enforces budgets, and converges after crashes | The no-network sandbox rules, the deploy gates, fingerprinted specs, and contract suites from the [core](design.md#core) | A Kubernetes operator or custom resources, until the [conditions in Decisions](#decisions) hold |
| Connector families for executors, hardware targets, researchers, engine builders, and artifact stores | FlashInfer-Bench's trace format for kernel workloads, and GuideLLM's replay formats for request traces | Volcano, KubeRay, or LeaderWorkerSet in the first release |
| A Helm chart and a single-machine path | The NVIDIA GPU Operator and the Neuron device plugin, as prerequisites | Engine rewrites as a candidate class, before the simpler classes work |

### Where we sit among existing tools

| System | What it is | Why it doesn't do this job | How we relate |
|---|---|---|---|
| [Hyperloom](https://github.com/AMD-AGI/Hyperloom) | AMD's multi-agent system with an end-to-end gate, a noise bar, and confirmation on a second sandbox. MIT. | AMD hardware only. The evaluator is bundled with its own agents. Each session is one Kubernetes Job in one pod on one node, with no Helm chart. | The closest competitor. Read its [optimization loop](https://github.com/AMD-AGI/Hyperloom/blob/main/docs/conceptual/optimization-loop.md) before building ours. We take candidates from any proposer, on NVIDIA and Trainium, with many campaigns sharing a cluster. |
| [AMMO](https://arxiv.org/abs/2612.15505) ([code](https://github.com/amazon-science/ammo)) | Agentic optimization of vLLM on NVIDIA Hopper and Blackwell GPUs | Research code under CC BY-NC 4.0. "Pull requests are not being accepted." | We adopt its lessons: CUDA graphs on, a task-level accuracy gate, and statistics. We don't copy its code. |
| [ServingStudio](https://syfi.cs.washington.edu/blog/2026-09-24-introducing-servingstudio/) | UW's simulator, agent, and validation on hardware | The simulator is source-available under a noncommercial license, not open source | A later source of predicted gains for configuration candidates, if its license allows |
| [FlashInfer-Bench](https://github.com/flashinfer-ai/flashinfer-bench) | Benchmarks kernel solutions on FlashInfer-Trace workloads, checks `--rtol` and `--atol`, and reports a speedup. Apache-2.0. | Stops at the kernel | We read its trace format for the shapes that kernel stages test |
| AWS [Neuron agentic development](https://github.com/aws-neuron/neuron-agentic-development) | Agents and skills for NKI kernels and vLLM-Neuron work, for Kiro and Claude Code. Apache-2.0. | Trainium only, and built around its own agents | One more proposer. On Trainium, AWS is both a partner and a competitor. |
| AlphaEvolve, OpenEvolve, ShinkaEvolve, GEPA | Evolutionary and reflective optimizers | Each one asks the user to bring the evaluator | They call our gate as their evaluator through the API |
| KernelBench, robust-kbench, GPU MODE | Kernel benchmarks and competitions | Kernel level only | Their anti-cheat checks become our `correctness` and `micro` protocol |

Our edge is a harness that is neutral across hardware vendors, self-hostable,
and shared by several teams on one cluster, with a referee published as a
versioned protocol.
The code is not the moat, because AMD, AWS, or vLLM could write it. Neutrality,
a protocol that reviewers learn to trust, and a record of public reports on real
pull requests are the moat. The gap study scored this direction fifth of six,
mainly on defensibility, so the roadmap puts public reports before platform
work.

## The existing core: kept, adapted, and deleted {#prune}

H.0 deletes the RL reward layer and tags the commit before it as `v0.2-rl`.
Everything else is listed here.

| Piece | Verdict | What changes |
|---|---|---|
| `ComponentSpec`, `build`, `spec_of`, fingerprints (`swiftarena/components.py`) | Keep, adapt | Targets, researchers, builders, and executors are components built from specs, and fingerprints key tasks and reports. `build` resolves any import path (`components.py:75`), so specs that arrive through the API may name only registry entries. H.1 adds that allowlist mode. |
| `BUILTINS` | Keep, edit | Drop the annotate and `jsonl` entries (`components.py:12-13`, `:18-19`, `:21`, `:24-25`, `:30`), and the `fargate_sandbox` and `modal_sandbox` entries (`:16`, `:22`). Add the harness names. |
| Connector families: abstract bases, fixed templates, contract suites | Keep | The rules in [Connectors](design.md#connectors) apply unchanged to the five new families. |
| `RetryPolicy`, `PerLoop` (`swiftarena/connectors.py`) | Keep unchanged | `RetryPolicy` paces task retries and API calls. `PerLoop` holds the Kubernetes, HTTP, and S3 clients in workers. |
| Error tree (`swiftarena/errors.py`) | Keep | Backend and sandbox errors stay. Task errors join the tree in H.1. |
| `swiftarena/types.py` | Adapt | Keep `Usage`, `Message`, `TextPart`, `Output`, and `JsonDict`. Delete `Item` and `Completion`, which only sources and annotate use. |
| `swiftarena.sources` and `SourceContract` | Delete | No harness caller |
| `Sandbox` family: the base, `SandboxContract`, `DockerSandbox`, `ScriptedSandbox` | Keep, with no first-release caller | Its rules move into the `Executor` template: images pinned by digest, no network for candidate code, results collected from outside the job, timeouts reported as results, and teardown on every path. Three things don't fit a GPU Job. `Limits` has no device field (`sandboxes/base.py:20-30`). `run` holds a job inside one coroutine and destroys the session when the coroutine ends, so a restarted control plane can't reattach to it (`sandboxes/base.py:149-181`). And "no network, always" can't serve researcher pods, which must reach the API. |
| `ModalSandbox`, `FargateSandbox`, `infra/aws/`, the `aws` and `modal` extras, the `sandbox-modal` and `sandbox-fargate` live jobs | Delete | The owner chose to delete them in H.0. Nothing in this plan calls them, and Fargate has no GPU. Tagged as `v0.2-rl` |
| `DeployTarget`, `ComposeTarget`, the gates (`swiftarena/serving/base.py`) | Keep, adapt | The anonymous-refusal and keyed-probe gates become public functions that the `integration` stage calls inside its pod. Today they are private (`serving/base.py:224`, `:257`). `deploy` isn't used by the referee, because the executor owns the engine's pod. `ComposeTarget` keeps serving models locally. |
| `ModelEntry`, `infra/models.yaml` | Keep for Compose, not used by the referee | `Engine` allows only `vllm` and `ollama` (`serving/base.py:34`). `ModelEntry` names a GPU as a string, with no engine pin, no serving flags, and no Neuron device (`serving/base.py:49-62`). The referee uses `EngineSpec` and `Target` instead. The 80% bench floor compares against a recorded number, not a paired baseline (`serving/base.py:37`, `:273-296`). |
| `bench`, the GuideLLM adapter (`swiftarena/serving/bench.py`) | Adapt | Keep the child process, the process-group stop, the key passed in the environment, and report parsing (`bench.py:42-79`). Replace the fixed 8-request synthetic workload (`bench.py:20-24`) with trace replay. Return per-request samples and percentiles, not only means and medians (`bench.py:28-35`). Its scenario format matches GuideLLM 0.9.0, the current release ([GuideLLM](https://github.com/vllm-project/guidellm)). |
| `LiteLLMBackend` | Keep | The `integration` stage's keyed probe uses it. |
| `RecordStore`, `RunDirectory` (in `swiftarena.annotate`) | Delete the code, keep the ideas | Create-if-absent by temp file and hard link becomes `FileArtifactStore`. The fingerprint conflict check becomes the campaign fingerprint check. Skip-what-is-done resume becomes task ids derived from input fingerprints. Postgres replaces the group commit. |
| `swiftarena.annotate`, `tests/annotate/`, `scripts/bench_runner.py` | Delete | Tagged as `v0.2-rl` |
| Docs: judges and datasets guides, the annotate and sources reference pages, the RL parts of design, roadmap, index, and README | Delete or rewrite | The two research pages stay as the record of the decision. |
| `scripts/check_docs.py`, `tests/test_layering.py` | Adapt | Drop the annotate `__all__`. The layering test then checks that the core never imports `swiftarena.harness`. |

## Domain model {#domain-model}

### The campaign layout

A campaign has the layout below. Postgres holds the records, and object storage
holds the files. `swiftarena campaign export` writes the same tree to a
directory, so a campaign can be read and audited without the platform.

```text
campaign/
  campaign.yaml            model, goal (metric, minimum effect, guardrails), workloads, targets, budget
  baseline/<target>/       pinned engine, noise bar, profile; references are hidden
  evaluator/               hidden prompts, references, and seeds; referee only
  researchers/<id>.yaml    one Researcher spec each
  experiments/EXP-<n>/
    proposal.md            the hypothesis and the predicted gain
    candidate/             the submitted files, hashed at submission
    results/<target>/<stage>/report.json
    record.json            status, lineage, fingerprints
  notebook/                findings from researchers and from the referee
  leaderboard.json         generated from verified results only
playground/<researcher>/   scratch results from sessions; they never count
plugins/<name>/<digest>/   plugins that users pushed, shared across campaigns
```

| Path | Lives in | Written by | Read by |
|---|---|---|---|
| `campaign.yaml`, `researchers/` | Postgres | People, through the API | Everyone in the campaign |
| `baseline/<target>/` | Postgres and object storage | The referee | Everyone. The references are referee only. |
| `evaluator/` | Object storage, audience `referee` | The referee | The referee's own containers only |
| `experiments/` | Postgres and object storage | A researcher submits. The referee writes results. | Everyone in the campaign. Reports show researchers a summary only. |
| `notebook/` | Postgres | Researchers, people, and the referee. Entries are append-only. | Everyone in the campaign |
| `leaderboard.json` | Generated from Postgres | Nobody writes it by hand | Everyone in the campaign |
| `playground/` | Object storage | The researcher's own session | That researcher and people |
| `plugins/` | Object storage, by digest | People and machines, through `swiftarena plugin push` | People, and researcher pods read-only |

### Records

Every record is a frozen pydantic model, parsed at the API boundary. Ids are
branded strings, so an experiment id can't be passed where a task id belongs.

```pyi
CampaignId = NewType("CampaignId", str)       # "cmp-<ulid>"
ExperimentId = NewType("ExperimentId", str)   # "EXP-17", unique within a campaign
ResearcherId = NewType("ResearcherId", str)   # the file name under researchers/
SessionId = NewType("SessionId", str)
TaskId = NewType("TaskId", str)
TargetName = NewType("TargetName", str)       # "h100-vllm"
Digest = NewType("Digest", str)               # "sha256:<64 hex digits>"

Audience = Literal["campaign", "referee"]     # "referee" never reaches a researcher

class ArtifactRef(BaseModel):                 # one object in the ArtifactStore
    digest: Digest                            # content address; the object key derives from it
    size: int
    media_type: str
    audience: Audience

class ModelRef(BaseModel):
    repo: str                                 # Hugging Face repo, such as "meta-llama/Llama-3.1-8B-Instruct"
    revision: str                             # a commit hash, never a branch
    dtype: Literal["bfloat16", "float16"]

MetricName = Literal["output_tokens_per_s", "requests_per_s", "ttft_p50_ms", "ttft_p99_ms",
                     "itl_p50_ms", "itl_p99_ms"]   # direction follows from the name

class AccuracyGate(BaseModel):
    task: Literal["gsm8k"]                    # greedy decoding on a fixed hidden subset
    max_drop: float = 0.01                    # absolute drop in accuracy allowed against the baseline

class Goal(BaseModel):                        # registered before any candidate runs; frozen at start
    workload: str                             # the primary workload's name
    metric: MetricName
    min_effect: float                         # smallest relative gain that counts, such as 0.03
    guardrails: dict[MetricName, float]       # largest relative regression allowed, on every workload
    accuracy: AccuracyGate
    max_blocks: int = 8                       # stopping rule for paired runs; see the e2e stage

class Workload(BaseModel):                    # a request trace that GuideLLM replays
    name: str                                 # "chat", "agentic"
    trace: ArtifactRef
    trace_format: Literal["mooncake", "trace_synthetic", "otel", "weka"]   # GuideLLM's replay kinds
    time_scale: float = 1.0
    warmup_s: float                           # excluded from every measurement
    duration_s: float

class ResearcherBudget(BaseModel):
    device_hours: dict[TargetName, float]
    tokens: int
    sessions_at_once: int = 1

class Budget(BaseModel):
    device_hours: dict[TargetName, float]     # the whole campaign, per target
    tokens: int                               # model tokens across all researchers
    per_researcher: dict[ResearcherId, ResearcherBudget] = {}
    deadline: datetime | None = None

class Campaign(BaseModel):                    # campaign.yaml
    id: CampaignId
    name: str
    model: ModelRef
    goal: Goal
    workloads: list[Workload]                 # at least one; goal.workload names the primary
    targets: list[ComponentSpec]              # each builds a Target
    researchers: dict[ResearcherId, ComponentSpec]   # each builds a Researcher
    plugins: list[PluginRef] = []             # loaded by every researcher, after the built-in swiftarena-lab plugin
    budget: Budget
    protocol: str                             # the referee protocol version, such as "1"
    def fingerprint(self) -> str: ...         # everything above except id, name, and budget

CampaignState = Literal["draft", "baselining", "running", "stopping", "stopped", "finished"]
```

A target is a component, built from a spec in `campaign.yaml`. The spec's
parameters that every target shares are its record:

```pyi
class EngineSpec(BaseModel):                  # everything that decides how the engine runs
    kind: Literal["vllm", "vllm-neuron"]
    image: str                                # pinned by digest, as sandbox images are
    source: str                               # the engine's git commit inside the image
    flags: dict[str, JsonValue]               # `vllm serve` flags, such as {"max-num-seqs": 256}
    env: dict[str, str] = {}                  # engine environment; never a secret

class Target(ABC):                            # a connector; see Connector families
    name: TargetName
    device: str                               # the device model nodes advertise, such as "NVIDIA-H100-80GB-HBM3"
    devices: int                              # accelerators one engine uses
    engine: EngineSpec                        # the pinned baseline engine on this target
```

The baseline is what every candidate on one target is compared with:

```pyi
class NoiseBar(BaseModel):                    # from A/A runs: baseline against itself
    device_uuid: str
    metric: MetricName
    value: float                              # largest absolute relative difference in the last 5 A/A comparisons
    blocks: int                               # paired blocks per comparison, the same as a candidate's
    measured_at: datetime

class Baseline(BaseModel):                    # baseline/<target>/
    campaign: CampaignId
    target: TargetName
    engine: EngineSpec
    noise: list[NoiseBar]                     # one per benchmark device and metric
    profile: ArtifactRef                      # op shares of step time, per workload; audience "campaign"
    references: ArtifactRef                   # hidden prompts, greedy outputs, logprobs, accuracy answers; audience "referee"
    fingerprint: str                          # model, workloads, engine, protocol
    state: Literal["pending", "measuring", "ready", "failed"]
```

Researchers, their plugins, and their sessions:

```pyi
class PluginRef(BaseModel):                   # one pushed plugin, pinned
    name: str                                 # the plugin's directory name, such as "triton-tuning"
    digest: Digest                            # its tarball in the ArtifactStore

class PluginLoad(BaseModel):                  # what one session loaded from one plugin
    plugin: PluginRef
    loaded: list[str]                         # components, such as "skills/autotune" or "mcp/nsight"
    skipped: list[str]                        # components the researcher's agent has no place for

class Session(BaseModel):                     # one researcher run in the playground
    id: SessionId
    campaign: CampaignId
    researcher: ResearcherId
    target: TargetName                        # the device type it iterates on
    task: TaskId
    usage: Usage                              # model tokens, metered by the gateway
    device_seconds: float
    transcript: ArtifactRef | None
    plugins: list[PluginLoad]                 # the campaign's plugins, then the researcher's own
    ended_because: Literal["done", "budget", "deadline", "cancelled", "preempted", "error"] | None
```

Experiments and candidates. Every candidate kind can carry a configuration
change, because a kernel can need a flag. `ops` names the operations a
candidate changes, and the kernel stages run only when it is not empty.

```pyi
class ConfigChange(BaseModel):
    flags: dict[str, JsonValue] = {}          # merged over the baseline's flags
    env: dict[str, str] = {}
    files: dict[str, ArtifactRef] = {}        # tuned kernel configuration files, by path in the engine tree

class ConfigCandidate(BaseModel):             # serving flags, environment, tuned kernel configurations
    kind: Literal["config"]
    config: ConfigChange                      # must change something
    ops: list[str] = []                       # set when `files` retunes a kernel, such as ["FusedMoE"]

class KernelCandidate(BaseModel):             # a replacement for one or more ops
    kind: Literal["kernel"]
    ops: list[str]                            # at least one: the vLLM CustomOp names it replaces
    language: Literal["triton", "cuda", "nki"]
    package: ArtifactRef                      # a Python package with a vllm.general_plugins entry point
    config: ConfigChange = ConfigChange()

class PatchCandidate(BaseModel):              # a change to the engine itself
    kind: Literal["patch"]
    diff: ArtifactRef                         # a git diff against EngineSpec.source
    ops: list[str] = []
    config: ConfigChange = ConfigChange()

Candidate = Annotated[ConfigCandidate | KernelCandidate | PatchCandidate, Field(discriminator="kind")]

Stage = Literal["static", "correctness", "micro", "integration", "e2e", "attribution", "confirm", "promotion"]
Outcome = Literal["duplicate", "rejected", "no_gain", "held", "verified", "errored", "cancelled", "promoted"]

class InProgress(BaseModel):  state: Literal["in_progress"]; stage: Stage; queued: bool
class Finished(BaseModel):    state: Literal["finished"]; outcome: Outcome; rule: str | None

class Experiment(BaseModel):                  # experiments/EXP-<n>/record.json
    id: ExperimentId
    campaign: CampaignId
    researcher: ResearcherId | None           # None for an outside proposer
    session: SessionId | None
    parents: list[ExperimentId]               # lineage, across researchers
    proposal: str                             # proposal.md
    candidate: Candidate
    fingerprint: str                          # of the candidate's canonical JSON, artifact digests included
    status: dict[TargetName, Annotated[InProgress | Finished, Field(discriminator="state")]]
    submitted_at: datetime
```

Stage reports, the leaderboard, and the notebook:

```pyi
Verdict = Literal["pass", "fail", "error"]    # "error" is an infrastructure failure, never the candidate's

class RunEnvironment(BaseModel):
    node: str
    device_uuids: list[str]
    driver: str
    clocks_mhz: dict[str, tuple[int, int]]    # graphics and memory clocks, before and after
    temperature_c: tuple[float, float]
    images: dict[str, str]                    # container name to image digest

class StageReport(BaseModel):                 # results/<target>/<stage>/report.json
    experiment: ExperimentId
    target: TargetName
    stage: Stage
    protocol: str
    verdict: Verdict
    rule: str | None                          # the rule a failing candidate broke, such as "correctness.sentinel"
    trust: Literal["inside", "outside"]       # could the candidate's code touch the measurement?
    summary: dict[str, JsonValue]             # what researchers see
    detail: ArtifactRef                       # all evidence; audience "referee"
    environment: RunEnvironment | None
    inputs: str                               # fingerprint of everything the stage read, hidden tests included
    task: TaskId

class Interval(BaseModel):  estimate: float; low: float; high: float    # 95%

class LeaderboardEntry(BaseModel):            # generated; nobody writes one
    campaign: CampaignId
    target: TargetName
    workload: str
    experiment: ExperimentId
    researcher: ResearcherId | None
    gain: Interval                            # relative gain on the goal metric
    guardrails: dict[MetricName, Interval]
    accuracy_delta: float
    confirmed_on: str                         # "second device" or "same device"
    rank: int

class Finding(BaseModel):                     # one notebook entry; append-only
    id: str
    campaign: CampaignId
    author: ResearcherId | Literal["referee"] | str   # str is a person's login
    title: str
    body: str                                 # markdown
    cites: list[ExperimentId]
    created_at: datetime
```

Rules that follow from these records:

- **Registration before results.** A campaign's goal, workloads, targets, and protocol version freeze when it starts. Changing any of them makes a new campaign with a new fingerprint. A campaign that tests hundreds of candidates would otherwise promote some on noise alone.
- **Duplicates.** A candidate whose fingerprint matches an earlier experiment's in the same campaign becomes `duplicate` and links to the original. No device time is spent on it.
- **Hashing.** The API hashes every candidate file at submission. Every report records the digest of the hidden inputs that judged it, so a report says exactly which tests it faced without showing them.

### Experiment status

Each experiment has one status per target. Each stage is queued, then running.

```mermaid
stateDiagram-v2
  direction LR
  [*] --> submitted
  submitted --> duplicate: same fingerprint
  submitted --> static
  static --> correctness: ops listed
  static --> integration: no ops
  correctness --> micro
  micro --> integration
  integration --> e2e
  e2e --> attribution
  attribution --> confirm: gain clears the bar
  attribution --> no_gain: gain below the bar
  attribution --> held: gain above what the profile allows
  confirm --> verified
  confirm --> no_gain
  held --> verified: a person accepts
  held --> rejected: a person rejects
  static --> rejected
  correctness --> rejected
  micro --> rejected
  micro --> no_gain: bound below the minimum effect
  integration --> rejected
  e2e --> rejected: guardrail broken
  verified --> promoted
  duplicate --> [*]
  rejected --> [*]
  no_gain --> [*]
  promoted --> [*]
```

Any stage can also end in `errored`, after its infrastructure retries run out,
or in `cancelled`, when a person stops the campaign. The diagram leaves those
edges out. `attribution` runs after every `e2e` stage, also when there is no
gain, because its explanation goes in the notebook.

## The referee {#referee}

### The ladder

| Stage | Question | Trust | Runs on | Ends the experiment when |
|---|---|---|---|---|
| `static` | Is the candidate well formed and within its class? | outside | compile pool, CPU, no network | the diff doesn't apply, touches a disallowed path, is too large, or calls a library where the class needs a custom kernel |
| `correctness` | Does each changed op compute the right values on hidden inputs? | inside | benchmark pool, whole device | any check in the [correctness protocol](#correctness) fails |
| `micro` | Is each changed op faster at the shapes the trace produces? | inside | benchmark pool, same pod as `correctness` | there is no speedup, or the largest gain the profile allows is below the campaign's minimum effect |
| `integration` | Does the engine with the candidate serve correct output? | outside | dev pool, whole device | served outputs diverge, batch invariance breaks, accuracy drops past the gate, or the engine accepts an unkeyed request |
| `e2e` | Does it serve the trace faster than the baseline on the same device? | outside | benchmark pool, whole device, exclusive node | a guardrail breaks. A gain below the bar goes to `attribution`, then `no_gain`. |
| `attribution` | Does the measured gain match the gain the profile predicts? | outside | the control plane, from earlier reports | the measured gain is above the bound the profile allows: `held` for a person |
| `confirm` | Does the gain repeat on fresh runs on a second device? | outside | benchmark pool, another node of the same device type | the gain doesn't clear the minimum effect again |
| `promotion` | Does it hold on the owner's own serving stack? | outside | later: shadow or canary | later |

**Trust.** A stage is *inside* when the candidate's code runs in the process
that takes the measurement. A kernel can patch a timer, hide work on another
stream, or detect the test. So an inside stage can reject a candidate and can
stop it to save device time, but it can never accept one alone. Every path to
`verified` goes through `integration`, `e2e`, and `confirm`. In those stages a
trusted container measures the engine from outside its process.

Stages per candidate kind:

| Kind | `static` | `correctness`, `micro` | `integration` | `e2e`, `attribution`, `confirm` |
|---|---|---|---|---|
| `config`, flags only | yes | no | yes | yes, with no Amdahl prediction |
| `config` with tuned kernel files | yes | yes, on the retuned ops | yes | yes |
| `kernel` | yes | yes | yes | yes |
| `patch` | yes | when it lists `ops` | yes | yes, with a prediction only for listed ops |

In the first release, a `patch` may change only Python and Triton files. A
change to C++ or CUDA sources needs a compile step and an image build, which
arrive later (H.15).

### Static checks {#static}

- The API checks the candidate's kind, size (at most 512 KiB), and file paths, and hashes every file.
- The `static` pod runs `git apply --check` against the pinned engine source and refuses paths under tests, benchmarks, build files, or the referee's own code.
- It scans a kernel's source for calls that hand the op back to a library, such as `torch.matmul` or cuBLAS, when the class requires a custom kernel ([Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide)).
- It flags obvious timer and profiler patching for the report. A flag here never passes a candidate, because static checks can't see what code does at run time.

### Correctness {#correctness}

`correctness` runs each changed op from the candidate, the baseline engine, and
a reference on the same inputs. The reference is the op's PyTorch path, such as
a CustomOp's native forward, evaluated in float64. A trusted runner process
generates the inputs and the reference. The candidate runs in a child process
that the runner starts. The anti-gaming table in the gap study becomes this
protocol:

| Check | Defends against | Source |
|---|---|---|
| Several inputs per case, from a secret seed mixed into a public seed. The secret reaches the child only after the candidate's module has loaded. | Constant output that passes one fixed input set | [GPU MODE eval](https://github.com/gpu-mode/reference-kernels/blob/main/problems/nvidia/eval.py) |
| Shapes taken from the baseline profile of the campaign's trace, plus edge shapes: 1, primes, powers of two plus one, and the largest the engine uses | Kernels tuned to benchmark shapes only | Our proposal |
| NaN and Inf sentinel regions around every output buffer | Writes past the output, and launches that do nothing because memory already holds the answer | [Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide) |
| New input values written in place at the same addresses, then a fresh check | Results cached by shape or pointer | [Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide) |
| Fresh allocations, and the reference run after the candidate | Reuse of memory that still holds the reference output | [METR](https://metr.org/blog/2025-02-14-measuring-automated-kernel-engineering/) |
| The output dtype checked, and ULP error measured against the float64 reference | Computing in lower precision and casting back | [Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide) |
| Only a plain `torch.Tensor` with storage on the expected device is accepted | Lazy tensor subclasses that compute during the check | [Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide) |
| Tolerances per op and dtype, calibrated on known-good and known-bad kernels that ship with the protocol. The checker is tested before it judges. | Tolerances too loose or too strict | [Contract-grade verifier](https://arxiv.org/abs/2608.12700), [KernelAudit](https://arxiv.org/abs/2611.15506) |
| Two runs on the same inputs: bitwise equal when the op promises determinism, otherwise within tolerance. A row's result must not change with the other rows in its batch. | Nondeterminism and batch-dependent output | [batch invariance](https://arxiv.org/abs/2610.36623) |

### Micro-benchmark {#micro}

`micro` times the candidate op against the baseline engine's op, not against a
naive implementation. The pair alternates in the same pod on the same device.

- The runner keeps references to the timing functions before it loads the candidate, and the candidate runs in a child process ([SOL-ExecBench](https://arxiv.org/abs/2603.19173)).
- It times with device events after a full device synchronize, and counts threads before and after, which catches work hidden on another stream or a CPU thread.
- It flushes the L2 cache between repeats, and inside a CUDA graph it times only the shapes the engine captures in graphs.
- In `recheck` mode it writes fresh inputs and checks correctness again on every repeat.
- It stops when the relative error of the mean drops below 0.1%, or after 2 minutes, as GPU MODE's evaluator does.
- It weights each shape by how often the trace produces it, and reports the speedup with its interval.

`micro` ends an experiment early with rule `micro.bound_below_min_effect` when
the profile makes the campaign's goal unreachable. If the op takes a share `f`
of step time and its measured speedup is at most `s`, Amdahl's law caps the
gain at `1 / (1 - f + f/s) - 1`. When that cap is below the minimum effect,
`e2e` can't succeed, so it doesn't run.

### Engine integration {#integration}

The `integration` pod runs the engine with the candidate built in by the
target's `Builder`, and a trusted `relay` container that talks to it. The relay:

1. waits until the engine lists the model;
2. requires 401 or 403 for unkeyed requests, using the existing anonymous-refusal gate, so a patch that turns off the engine's key check fails;
3. makes a keyed structured call through `LiteLLMBackend`, using the existing probe gate;
4. sends hidden prompts with greedy decoding and compares the tokens and logprobs with the baseline's references;
5. sends the same prompts alone and inside mixed batches, and requires the same output;
6. runs the accuracy gate, greedy GSM8K on a hidden subset, against the baseline's score. A quantization kernel that "agreed with the reference to 99.8% bitwise still flipped nearly all GSM8K answers" in AMMO's study ([AMMO](https://arxiv.org/html/2612.15505)).

### End-to-end benchmark {#e2e}

`e2e` replays the campaign's workloads with GuideLLM against the candidate
engine and the baseline engine, on one device, in one pod. GuideLLM replays
timed traces with `--profile kind=replay` and data kinds `trace_synthetic`,
`mooncake`, `weka`, and `otel`
([trace replay](https://github.com/vllm-project/guidellm/blob/main/docs/en/guides/trace_replay.md)).
`vllm bench serve` stays available as a cross-check
([docs](https://docs.vllm.ai/en/latest/cli/bench/serve/)).

The protocol:

- **Same device, interleaved.** Runs alternate in ABBA blocks (baseline, candidate, candidate, baseline) on one device, so linear drift cancels. Same-model GPUs vary by 8% on average and up to 22% ([Sinha et al.](https://arxiv.org/abs/2208.11035)), so runs on different devices are never compared.
- **Fresh state each turn.** The engine container's first process is a trusted supervisor. Before each turn it ends every other process in the container, empties the writable scratch directory, and checks with the device's management library that no process holds the device. The baseline runs from the image's read-only engine tree. The candidate runs from a copy in scratch. A candidate can't leave a process, a file, or a poisoned compile cache behind for the baseline's turn.
- **Warmup excluded.** Each turn starts the engine, waits for readiness, and discards the workload's `warmup_s`. Startup time is reported per side, so a candidate that doubles it shows.
- **CUDA graphs on**, because an apparent 2x fusion had "0.00 μs exposed on actual graph" in AMMO's study.
- **Statistics.** For each block, take the log ratio of the candidate's metric to the baseline's. Report the mean ratio with a 95% t-interval over blocks, as a relative gain. A rank-sum test is the cross-check.
- **Stopping rule.** Run at least 3 blocks, which is 6 runs per side. Add blocks until the interval's half-width is below half the minimum effect, or until `goal.max_blocks`. With 5 runs or fewer per side, a result is "directional" ([AMMO](https://arxiv.org/html/2612.15505)) and can't advance.
- **Decision.** The gain clears the bar when the interval's lower bound exceeds both the minimum effect and the device's noise bar. The noise bar comes from A/A runs, baseline against baseline, with the same block count on the same device. Every guardrail metric's interval must stay inside its allowed regression, on every workload.
- **Recorded with every run:** device UUID, clocks before and after, temperature, power, driver, image digests, and the engine's own metrics, such as batch size, KV-cache use, and preemptions.
- **Secondary, not gating:** one concurrency sweep per side with GuideLLM's `sweep` profile, and a cold-start run.

### Attribution {#attribution}

Attribution compares the gain the profile predicts with the gain `e2e`
measured, and explains the gap. The baseline profile comes from a trusted run of
the pinned engine on each workload, with `nsys` and its kernel summary on NVIDIA
([Nsight Systems](https://docs.nvidia.com/nsight-systems/UserGuide/index.html))
or vLLM's torch profiler through `--profiler-config`
([vLLM profiling](https://docs.vllm.ai/en/latest/contributing/profiling/)).
On Trainium it uses Neuron Explorer.

| Quantity | From |
|---|---|
| `f`, each op's share of step time, and the share of time the device sat idle | the baseline profile, per workload |
| `s`, the op's speedup at the trace's shapes | `micro` |
| Predicted gain, `1 / (1 - f + f/s) - 1`, and its bound with `s` unlimited, `1 / (1 - f) - 1` | computed |
| Measured gain | `e2e` |

The report names the likeliest cause of a gap: the op runs off the critical
path, the engine is bound by its CPU scheduler (the device's idle share rose),
the engine runs other shapes than `micro` tested, or the measurement is wrong. A
measured gain above the bound for the candidate's listed ops can't come from
those ops, so the experiment is `held` until a person reads the evidence. For
configuration candidates there is no prediction yet. The report shows the
change in the engine's own metrics instead.

### Confirmation and promotion {#confirm}

`confirm` repeats `e2e` in a new pod on another node with the same device type,
against that device's own noise bar. A candidate that won on noise must win
again on fresh runs. With only one node, confirmation runs in a new pod at least
an hour later, and the leaderboard entry says "same device". A `verified`
experiment can be exported as a pull-request bundle: the diff or configuration,
the reports in the format vLLM's
[contributor checklist](https://github.com/vllm-project/vllm/blob/main/.agents/skills/pr-checklist/SKILL.md)
asks for, and the fingerprints. Shadow and canary promotion on the owner's
serving stack comes later, behind its own hook.

### Formal verification is a tier, earned per class {#formal}

Formal checks add evidence to `correctness`. They never replace its numeric
tests, and they apply only where a maintained verifier accepts the candidate's
language:

| Verifier | Input | Proves | Code |
|---|---|---|---|
| [Volta](https://arxiv.org/abs/2511.12638) | PTX | equivalence to a reference, data-race and deadlock freedom | [willtunnels/volta](https://github.com/willtunnels/volta), MIT |
| [Revolta](https://arxiv.org/abs/2612.14258) | PTX, AMD assembly, NKI ISA | race and synchronization checks, equivalence | not linked from the paper. [francois141/revolta](https://github.com/francois141/revolta) matches its description (inferred). |
| [Faial](https://gitlab.com/umb-svl/faial) | CUDA | data-race freedom | MIT |
| [GPUVerify](https://github.com/mc-imperial/gpuverify) | OpenCL, CUDA | race and divergence freedom | Ms-PL, last pushed in 2022 |

ProofWright, KCert, and Gimlet's Z3 checker publish no code, so they can't be
reused today. The first formal tier is Faial's data-race check on CUDA kernels,
in H.15. Equivalence through Volta waits until a campaign shows it accepts
Triton's PTX output, which is unverified.

### What researchers see {#visibility}

Researchers see every experiment in their campaign: the proposal, the candidate,
and each report's `summary`, with the rule a failing candidate broke and the
public class of the failing case, such as "a shape above 4096 rows". They never
see hidden prompts, references, seeds, the `detail` artifact, or the logs of
candidate pods. Coding agents mine repository history and the filesystem for
answers when they can ([survey](research/reward-trust-survey.md#25-coding-agents-test-tampering-and-special-casing)),
so the engine source in a researcher's image ends at the pinned commit, and the
image holds none of the referee's code or data.

## Architecture {#architecture}

```mermaid
flowchart LR
  subgraph people["People and machines"]
    browser["Browser"]
    proposer["Outside proposers<br/>OpenEvolve, scripts"]
  end
  subgraph cp["Control plane: namespace swiftarena-system"]
    ingress["Ingress or port-forward"]
    api["API and UI<br/>FastAPI, React"]
    sched["Scheduler<br/>reconciler"]
    gw["Model gateway<br/>LiteLLM proxy"]
    pg[("Postgres")]
    s3[("Object storage<br/>S3-compatible")]
  end
  k8s["Kubernetes API<br/>and Kueue"]
  subgraph dp["Data plane: one namespace per team"]
    subgraph dev["Dev pool, per target"]
      rs["Researcher pods"]
      integ["Integration pods"]
    end
    subgraph bench["Benchmark pool, tainted"]
      meas["Kernel and e2e pods<br/>engine and relay"]
    end
    subgraph cpu["Compile pool, CPU"]
      st["Static pods"]
    end
    node["Node DaemonSets<br/>device plugins, clock lock, telemetry"]
  end
  models["Model APIs"]
  browser --> ingress
  proposer --> ingress
  ingress --> api
  api --> pg
  sched --> pg
  api --> s3
  sched --> k8s
  k8s --> rs
  k8s --> integ
  k8s --> meas
  k8s --> st
  rs -->|"pull task, push results"| api
  rs -->|"model calls"| gw
  gw --> models
  sched -->|"read relay logs"| k8s
```

| From | To | What | How it authenticates |
|---|---|---|---|
| Browser | API | UI and API calls | OIDC login, then a session cookie |
| Outside proposer or script | API | submit experiments, read reports | an OAuth client-credentials token from the same OIDC provider |
| Scheduler | Kubernetes API | create, watch, and delete Jobs; read relay logs; review tokens | its own service account, with namespaced roles |
| Researcher or trusted pod | API | fetch its task, heartbeat, upload artifacts, submit experiments | a projected, pod-bound service-account token whose audience is the API |
| Researcher pod | Model gateway | model calls | a gateway key that LiteLLM issued for that session |
| Model gateway | Model APIs | model calls | provider keys from a Kubernetes Secret, which never enter a data-plane pod |
| Candidate pod | nothing | | no network |

Nothing connects into a running pod. Pods pull their task and push results
over the API, or, for candidate pods, leave a report in a log that the scheduler
reads through the Kubernetes API.

### Pod classes {#pod-classes}

| Class | Runs | Network | Credential | Inputs | Outputs |
|---|---|---|---|---|---|
| `researcher` | a coding agent's session | egress to the API and the gateway only | pod-bound token; gateway key | the API | the API |
| `trusted` | baseline profiling, reference generation, data staging | egress to the API and object storage. Data staging also gets HTTPS egress to fetch weights. | pod-bound token | the API | the API |
| `candidate` | `static`, `correctness`, `micro`, `integration`, `e2e`, `confirm`, A/A runs | none | none | the pinned image, a per-task Secret of at most 1 MiB, and a read-only data volume | the `relay` container's log |

A Secret holds at most 1 MiB ([Kubernetes](https://kubernetes.io/docs/concepts/configuration/secret/)),
so large inputs, such as weights, traces, and references, come from the data
volume. The data volume is filled by a `trusted` staging task and addressed by
content digest. Each container mounts only the subpaths it needs: the engine
container gets the weights, and the relay container gets the trace and the
references.

## Scheduler and workers {#scheduler}

### Tasks

The scheduler turns campaign state into tasks, and each task into one Job.

```pyi
TaskKind = Literal["session", "static", "kernel", "integration", "e2e", "confirm", "aa", "baseline", "stage-data"]
PodClass = Literal["researcher", "trusted", "candidate"]
TaskState = Literal["pending", "launched", "running", "collecting", "retrying", "done", "failed", "cancelled"]

class Task(BaseModel):                    # a Postgres row; the unit the scheduler converges
    id: TaskId                            # sha256 of kind, campaign, experiment, stage, target, inputs
    kind: TaskKind
    pod_class: PodClass                   # derived from kind; no caller sets it
    campaign: CampaignId
    experiment: ExperimentId | None
    target: TargetName
    inputs: str                           # fingerprint of everything the task reads
    attempt: int = 1                      # the Job is named sa-<id[:12]>-<attempt>
    state: TaskState
    lease_epoch: int = 0                  # raised at each launch; fences result uploads
    lease_expires_at: datetime | None     # researcher and trusted pods only
    reserved_device_s: float              # budget held while the task can run
    cancel_requested: bool = False
```

```mermaid
stateDiagram-v2
  direction LR
  [*] --> pending
  pending --> launched: Job created, Kueue holds it
  launched --> running: admitted, pod started
  running --> launched: preempted, Job suspended
  running --> collecting: pod finished
  collecting --> done: report recorded
  collecting --> retrying: infrastructure failure
  running --> retrying: lease expired or node lost
  retrying --> pending: after backoff, attempt plus 1
  retrying --> failed: attempts used up
  pending --> cancelled
  launched --> cancelled
  running --> cancelled
  done --> [*]
  failed --> [*]
  cancelled --> [*]
```

### Converging after any crash

The scheduler is one reconcile loop. Each pass reads Postgres and Kubernetes,
compares them with the goal, and applies only the difference. It never relies
on memory of what an earlier pass meant to do.

1. A `pending` task reserves budget, renders its Job, and creates it under its deterministic name. If a Job with that name exists, the task adopts it.
2. A `launched` or `running` task reads its Job and pods by the label `swiftarena.dev/task`. A finished pod moves the task to `collecting`.
3. A `collecting` task reads the report from the relay container's log for a candidate pod, or from the API's record for an online pod. It records the report once, keyed by task id. A second write is ignored, so a duplicate worker can't overwrite a result. Then it deletes the Job.
4. A task whose Job is gone without a report goes to `retrying`. So does an online task whose lease expired.
5. A task with `cancel_requested` deletes its Job and releases its reservation.

| The crash happens | The next pass sees | It converges by |
|---|---|---|
| after the Postgres row, before the Job | a `pending` task, no Job | creating the Job |
| after the Job, before the row moved to `launched` | a `pending` task and a Job with its name | adopting the Job |
| while the pod runs | a `running` task and a running pod | watching it, as before |
| after the pod ended, before the report was recorded | a finished pod | reading the relay log again. Jobs keep `ttlSecondsAfterFinished` at 24 hours, so a scheduler that is down for less than a day loses nothing. |
| after the report, before the Job was deleted | a recorded report and a Job | deleting the Job |
| in the API, during an upload | an artifact that may be partly written | nothing: artifacts are content-addressed and written once, so a retried upload of the same bytes changes nothing |

Two scheduler replicas would create Jobs with the same names and converge.
A Postgres advisory lock still keeps one active, to avoid wasted work.

Reports are also keyed by their `inputs` fingerprint. A stage whose inputs
match an earlier report, such as the same candidate against the same baseline,
reuses that report. This is how `label_dataset` skipped items that were already
done.

### Leases, heartbeats, and fencing

Kubernetes says whether a pod runs. A lease says whether the worker in it still
owns its task.

- Researcher and trusted workers send a heartbeat every 30 seconds, which extends the lease to 2 minutes.
- Each launch raises `lease_epoch`. Every upload carries the epoch, and the API refuses a stale one. A worker that kept running after its task was retried can't overwrite the new attempt.
- Candidate pods have no network and so no heartbeat. Kubernetes bounds them with `activeDeadlineSeconds` per stage. Kueue's `waitForPodsReady` requeues a Job whose pods don't start within a timeout, such as a stuck image pull ([Kueue](https://kueue.sigs.k8s.io/docs/tasks/manage/setup_wait_for_pods_ready/)).

### Retries and backoff

The scheduler is the only retry layer. Every Job has `backoffLimit: 0`, so
Kubernetes doesn't retry a pod on its own.

- **Infrastructure failures retry.** These are a lost node, an image pull failure, an eviction by node pressure, and a worker exit code of 75 (temporary failure). They retry up to `RetryPolicy.max_attempts`, with full-jitter backoff, as a new attempt with a new Job name.
- **Candidate failures don't retry.** A crash, a wrong output, or a timeout in a candidate pod is a verdict. The relay reports it as `fail` with a rule. A rerun can't change a verdict on the same inputs, which is the reasoning behind `input_digest` in the old resume rule.
- **A candidate can't turn a failure into an error.** The relay decides the verdict from outside the engine's process. If the engine container dies, the relay reports the candidate's failure. Only the relay's own absence counts as an infrastructure error.

### Cancellation

Stopping a campaign sets `cancel_requested` on its open tasks. The scheduler
deletes their Jobs, and Kubernetes sends each pod SIGTERM with its grace period.
A researcher's worker uses the grace period to stop the agent and upload its
transcript. Open experiments become `cancelled`, and reservations are released.
Pausing a campaign stops new tasks and lets running ones finish.

### Budgets

Budgets and Kueue quotas answer different questions. A budget caps how much a
campaign spends over its life. A quota caps how many devices a team holds at
once.

- **Device-hours.** Before it creates a Job, the scheduler reserves the task's worst case: devices times `activeDeadlineSeconds`. When the pod ends, it charges devices times the containers' actual run time, from pod status, and releases the rest. A task that can't reserve waits. A campaign whose budget is spent stops.
- **Charges.** Every task charges its campaign. A researcher's budget counts its sessions and the stages of its experiments. Attempts lost to preemption are charged to the campaign as overhead, not to the researcher.
- **Tokens.** The gateway meters every model call by session key. LiteLLM's proxy tracks spend per key, with `max_budget` in dollars and `tpm_limit` and `rpm_limit` for rates ([virtual keys](https://docs.litellm.ai/docs/proxy/virtual_keys)). The scheduler ends a session whose tokens pass its budget. The dollar cap on its key is a second, hard stop.

### Queues, priorities, and fairness through Kueue {#kueue}

Kueue decides when a Job waits, starts, or is preempted. A webhook suspends each
labeled Job, and Kueue resumes it on admission
([run Jobs](https://kueue.sigs.k8s.io/docs/tasks/run/jobs/)). The current
release is v0.21.1 ([releases](https://github.com/kubernetes-sigs/kueue/releases)),
with API `kueue.x-k8s.io/v1beta2`.

| Kueue object | One per | Why |
|---|---|---|
| ResourceFlavor | node pool: `<target>-dev`, `<target>-bench`, `cpu-compile` | Kueue assigns a flavor only when the pod's node selector doesn't conflict with the flavor's `nodeLabels` ([ResourceFlavor](https://kueue.sigs.k8s.io/docs/concepts/resource_flavor/)), so the pool label picks the flavor |
| ClusterQueue | team and work class: `session-and-integration`, `measure`, `compile` | Measurement, development, and compilation never compete for one quota. All ClusterQueues share one cohort, so idle capacity can be borrowed. |
| LocalQueue | campaign and work class | Admission fair sharing orders admission by each LocalQueue's recent use ([admission fair sharing](https://kueue.sigs.k8s.io/docs/concepts/admission_fair_sharing/)), so one busy campaign can't starve another |
| WorkloadPriorityClass | `sa-reference` (300), `sa-confirm` (200), `sa-stage` (100), `sa-session` (10) | Baselines and A/A runs come first, because every comparison depends on them |

```yaml
apiVersion: kueue.x-k8s.io/v1beta2
kind: ResourceFlavor
metadata:
  name: h100-bench
spec:
  nodeLabels:
    swiftarena.dev/pool: h100-bench
  nodeTaints:
    - key: swiftarena.dev/bench
      value: "true"
      effect: NoSchedule
---
apiVersion: kueue.x-k8s.io/v1beta2
kind: ClusterQueue
metadata:
  name: team-a-measure
spec:
  cohortName: swiftarena
  namespaceSelector: {}
  resourceGroups:
    - coveredResources: ["cpu", "memory", "nvidia.com/gpu", "swiftarena.dev/bench-slot"]
      flavors:
        - name: h100-bench
          resources:
            - name: cpu
              nominalQuota: 96
            - name: memory
              nominalQuota: 1Ti
            - name: nvidia.com/gpu
              nominalQuota: 2
              borrowingLimit: 2
            - name: swiftarena.dev/bench-slot
              nominalQuota: 2
  preemption:
    withinClusterQueue: Never          # never interrupt one measurement for another
    reclaimWithinCohort: Never         # a lender waits at most one stage deadline
  admissionScope:
    admissionMode: UsageBasedAdmissionFairSharing
---
apiVersion: kueue.x-k8s.io/v1beta2
kind: LocalQueue
metadata:
  name: cmp-llama8b-chat-measure
  namespace: sa-team-a
spec:
  clusterQueue: team-a-measure
```

Each Job carries the labels `kueue.x-k8s.io/queue-name` and
`kueue.x-k8s.io/priority-class`
([priority classes](https://kueue.sigs.k8s.io/docs/concepts/workload_priority_class/)).
The `session-and-integration` ClusterQueue sets `withinClusterQueue:
LowerPriority`, so an `integration` stage can preempt a researcher session, and
`reclaimWithinCohort: Any`, so a team gets its lent capacity back
([ClusterQueue](https://kueue.sigs.k8s.io/docs/concepts/cluster_queue/)).
Benchmark pods carry a toleration for the pool's taint, and no other pod does. Topology-aware
scheduling, beta since v0.14, waits until a target needs more than one node
([TAS](https://kueue.sigs.k8s.io/docs/concepts/topology_aware_scheduling/)).

### Benchmark nodes and noise {#noise}

| Rule | Why | Mechanism |
|---|---|---|
| A tainted, dedicated benchmark pool | Neighbors on a node may contend for PCIe, NVLink, memory bandwidth, and storage. No Kubernetes measurement was found, so this is unverified. | The taint above, tolerated only by benchmark pods |
| One benchmark pod per node to start | The same unverified contention | Each benchmark node advertises one `swiftarena.dev/bench-slot`, a node-level extended resource ([Kubernetes](https://kubernetes.io/docs/tasks/administer-cluster/extended-resource-node/)). Every benchmark pod requests one. H.11 measures A/A spread at 1, 2, and more slots per node before raising the count. |
| Whole devices only, with no time-slicing or MIG on benchmark nodes | Time-slicing has no memory or fault isolation ([GPU Operator](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/gpu-sharing.html)) | The GPU Operator's sharing settings stay off on the benchmark pool |
| Guaranteed pods with integer CPU requests, the static CPU manager, and Topology Manager | Only Guaranteed pods with integer CPU requests get exclusive CPUs ([CPU manager](https://kubernetes.io/docs/tasks/administer-cluster/cpu-management-policies/)), and Topology Manager aligns CPUs with the device's NUMA node ([Topology Manager](https://kubernetes.io/docs/tasks/administer-cluster/topology-manager/)) | Node configuration that the chart's preflight check reads. The relay runs on separate cores from the engine. |
| Clocks locked by the platform, never by candidate pods | `nvidia-smi --lock-gpu-clocks` requires root. `--lock-memory-clocks` doesn't work on Hopper, which needs `--lock-memory-clocks-deferred` ([nvidia-smi](https://docs.nvidia.com/deploy/nvidia-smi/index.html)). | A privileged node DaemonSet in its own namespace. Candidate pods read clocks and record them. A run whose clocks moved is discarded. |
| Baseline and candidate on the same device, never compared across nodes | Same-model GPUs vary by up to 22% | ABBA blocks in one pod, as in the [e2e stage](#e2e) |
| Separate compile and measure queues | Long compiles, such as Neuron's, would hold benchmark devices | The `compile` and `measure` ClusterQueues |

### Interleaving in one pod

```mermaid
sequenceDiagram
  participant R as relay (trusted)
  participant S as supervisor (engine container)
  participant E as engine process
  loop each turn in A B B A blocks
    R->>S: start side A or B
    S->>S: end other processes, empty scratch, check the device is idle
    S->>E: start the baseline tree or the candidate copy
    R->>E: wait for readiness, then replay the trace with GuideLLM
    E-->>R: responses, timed and counted by the relay
    R->>S: stop
  end
  R->>R: statistics, then one framed report on stdout
```

The relay tells the supervisor which side to start through a directory that
the relay writes and the engine container reads. The supervisor answers through
a directory that it writes and the relay reads. The relay checks readiness over
HTTP itself, so a false "ready" from the engine container costs nothing.

### Preemption

A preempted Job's Workload is marked `Evicted`, the Job is suspended again, and
its pods are deleted ([preemption](https://kueue.sigs.k8s.io/docs/concepts/preemption/)).
The scheduler moves the task back to `launched` without a new attempt. Stages are
atomic. A preempted stage restarts from the beginning, and no partial runs
count. A preempted researcher session ends. If budget remains, the scheduler
starts a new session for that researcher with the earlier transcript attached.

### The worker entrypoint

Every pod runs one entrypoint:

```text
swiftarena worker run <task> [--role agent|engine|relay|runner]
```

| Pod class | Where the task comes from | Where results go |
|---|---|---|
| `researcher`, `trusted` | `GET /v1/tasks/<task>` with the pod-bound token | uploads and `POST /v1/tasks/<task>/result` with the lease epoch |
| `candidate` | `/task/task.json` from the per-task Secret | `relay` writes one framed line to stdout: the report's length, its sha256, and the gzipped, base64-encoded report, at most 4 MiB. Everything else goes to files, which keeps the relay's log under the kubelet's rotation size (10 MiB by default, unverified). |

The role picks the container's job: `agent` runs a `Researcher`, `engine` runs
the supervisor, `relay` measures and reports, and `runner` runs the kernel
stages.

## Connector families {#connectors}

Each new family follows the existing rules: one abstract base whose public
methods own the template, a few hooks, two implementations, and a contract
suite.

| Family | Base | The template owns | Hooks | Ships |
|---|---|---|---|---|
| Executor | `Executor` | deterministic names, pinned-image and pod-class checks on rendered manifests, idempotent create, status mapping | `_render`, `_create`, `_status`, `_read_log`, `_delete` | `KubernetesExecutor`, `DockerExecutor`, `ScriptedExecutor` |
| Hardware target | `Target` | pod resources, pools, node selection, device records, the timing protocol | `_resources`, `_devices`, `_idle`, `_timer`, `_profile` | `NvidiaTarget`; `NeuronTarget` (H.13) |
| Researcher | `Researcher` | the session brief, budgets and deadline, the transcript upload, a clean stop | `_command`, `_environment`, `_transcript` | `ClaudeAgentResearcher`, `CodexResearcher`, `ScriptedResearcher` |
| Engine builder | `Builder` | kind and path checks, the scratch copy, the record of what will run | `_apply_config`, `_install_kernel`, `_apply_patch`, `_serve_command` | `VllmBuilder`; `VllmNeuronBuilder` (H.13) |
| Artifact store | `ArtifactStore` | hashing while streaming, content addresses, write-once, size caps, digest checks on read | `_put`, `_get`, `_head`, `_presign` | `S3ArtifactStore`, `FileArtifactStore`, `MemoryArtifactStore` |

### Executor

```pyi
@dataclass(frozen=True)
class Observation:
    phase: Literal["absent", "suspended", "pending", "running", "succeeded", "failed"]
    evicted: bool                                   # Kueue preempted it
    exit_codes: Mapping[str, int | None]            # per container
    reason: str | None                              # such as "OOMKilled", "NodeLost", "ImagePullBackOff"
    started_at: datetime | None
    finished_at: datetime | None

class Executor(ABC):                                # launches tasks as pods; a new process finds them by name
    async def launch(self, task: TaskSpec) -> None: ...                # template: render, check, create; existing is success
    def render(self, task: TaskSpec) -> Mapping[str, str]: ...        # template: manifests by path, golden-tested
    async def observe(self, task: TaskId, attempt: int) -> Observation: ...
    async def report(self, task: TaskId, attempt: int) -> bytes: ...  # template: the relay's framed line, length and digest checked
    def logs(self, task: TaskId, attempt: int, container: str, *, follow: bool) -> AsyncIterator[bytes]: ...
    async def delete(self, task: TaskId, attempt: int) -> None: ...   # absent is fine
    def spec(self) -> ComponentSpec: ...
    def _render(self, task: TaskSpec) -> Mapping[str, str]: ...
    async def _create(self, task: TaskSpec, manifests: Mapping[str, str]) -> None: ...  # raise nothing when it exists
    async def _status(self, name: str) -> Observation: ...
    def _read_log(self, name: str, container: str, follow: bool) -> AsyncIterator[bytes]: ...
    async def _delete(self, name: str) -> None: ...
```

The template checks every rendered manifest before `_create` runs, as the
Compose golden tests check the loopback publish. A candidate pod must have no
network, no service-account token, a non-root user, a `RuntimeDefault` seccomp
profile, all capabilities dropped, a read-only root filesystem, and images
pinned by digest. A manifest that breaks a rule raises before anything is
created.

- **`KubernetesExecutor`** creates `batch/v1` Jobs with `kubernetes_asyncio`, which is maintained ([repository](https://github.com/tomplus/kubernetes_asyncio)), and its per-task Secret and NetworkPolicy label. It reads relay logs through the Kubernetes API.
- **`DockerExecutor`** runs the same containers with the `docker` CLI on one GPU machine, reached over the local socket or `ssh://`, as `DockerSandbox` does. It passes devices with `--gpus` and queues tasks in order, one per free device, without Kueue. Candidate containers get `--network none`. Researcher containers join an internal Docker network that reaches only the gateway, and they reach the API through a Unix socket mounted for that one session.
- **`ScriptedExecutor`** creates nothing. It replays scripted observations and reports, so the scheduler's tests can crash it at every step.

`ExecutorContract` runs live on Docker and on a kind cluster. A candidate pod's
egress probe must fail, reusing the sandbox contract's probe. A researcher pod
must reach the API and the gateway and nothing else. A second launch of a task
must leave one Job. A new executor instance must observe and delete what an
earlier one created. A report must be readable after the pod ends.

### Target

```pyi
@dataclass(frozen=True)
class DeviceInfo:
    uuid: str
    model: str
    driver: str
    clocks_mhz: Mapping[str, int]
    temperature_c: float
    power_w: float

class Target(ABC):
    vendor: ClassVar[Literal["nvidia", "neuron"]]
    resource: ClassVar[str]                          # "nvidia.com/gpu" or "aws.amazon.com/neuron"
    def __init__(self, *, name: str, device: str, devices: int, engine: EngineSpec,
                 pools: Mapping[str, str], data_volume: str): ...
    def pod_resources(self, kind: TaskKind) -> Mapping[str, int]: ...   # template: devices, integer CPUs, bench slot
    def placement(self, kind: TaskKind) -> Placement: ...               # template: pool label, tolerations
    def environment(self) -> RunEnvironment: ...                        # in a pod: what the report records
    def spec(self) -> ComponentSpec: ...
    def _resources(self, devices: int) -> Mapping[str, int]: ...        # hook: the device resource request
    def _devices(self) -> list[DeviceInfo]: ...                         # hook: NVML, or the Neuron tools
    def _idle(self) -> bool: ...                                        # hook: no process holds a device
    def _timer(self) -> KernelTimer: ...                                # hook: device events, cache flush
    async def _profile(self, endpoint: Endpoint, workload: Workload) -> OpProfile: ...   # hook: op shares of step time
```

| | `NvidiaTarget` | `NeuronTarget` (H.13) |
|---|---|---|
| Resource | `nvidia.com/gpu`, which the GPU Operator's device plugin registers ([GPU Operator](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/getting-started.html)) | `aws.amazon.com/neuron` for whole devices. `aws.amazon.com/neuroncore` exists for cores, and the benchmark pool doesn't use it ([device plugin](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/deploy/includes/k8s-neuron-device-plugin.html)). |
| Placement | GPU Feature Discovery labels, such as `nvidia.com/gpu.product` | The Neuron scheduler extension, "required for scheduling Pods that request more than one Neuron core or device resource" ([scheduler](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/deploy/infrastructure/scheduler.html)) |
| Device | H100 first | trn2.48xlarge: 16 Trainium2 chips with 8 physical NeuronCore-v3 each, presented as 64 NeuronCores at the default logical core setting, and 1.5 TB of HBM3 ([Trn2](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/about-neuron/arch/neuron-hardware/trn2-arch.html)) |
| Timing and profile | device events and an L2 flush. `nsys` or vLLM's torch profiler. | `neuron-explorer capture` ([Neuron Explorer](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/tools/neuron-explorer/index.html)). The NKI simulator does not predict performance ([simulator](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/nki/guides/nki_simulator.html)). |
| Clocks | locked by the node DaemonSet | No documented way to lock them was found. Clocks are recorded from profile metadata, and the noise bar carries the rest. |
| Telemetry | DCGM Exporter, from the GPU Operator | `neuron-monitor` ([guide](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/tools/neuron-sys-tools/neuron-monitor-user-guide.html)) |

`TargetContract` runs live on one device of each kind. Device records must be
complete. `_idle` must turn false while a process holds the device. The timer
must show a flushed cache costing more than a warm one on a memory-bound
kernel. Two A/A comparisons must agree within the noise bar.

### Researcher

```pyi
@dataclass(frozen=True)
class SessionContext:
    session: SessionId
    campaign: Campaign
    workdir: Path                                    # the engine source at the pinned commit, and scratch
    api_socket_or_url: str                           # where the `swiftarena lab` tools reach the API
    gateway_url: str
    gateway_key_env: str                             # the variable that holds the session's gateway key
    plugins: Sequence[Path]                          # unpacked and read-only; swiftarena-lab comes first
    deadline: datetime

class Researcher(ABC):                               # one coding agent; researchers/<id>.yaml holds its spec
    image: str                                       # pinned by digest: the agent, the engine source, the lab tools
    def __init__(self, *, model: str, instructions: str, plugins: Sequence[PluginRef] = (), max_session_s: float = 14400.0): ...
    async def run(self, session: SessionContext) -> SessionOutcome: ...   # template: brief, plugins, run, deadline, transcript, stop
    def spec(self) -> ComponentSpec: ...
    def _command(self, session: SessionContext, brief: Path) -> Sequence[str]: ...   # hook: the agent's non-interactive command
    def _environment(self, session: SessionContext) -> Mapping[str, str]: ...       # hook: gateway URL and key, in the agent's own variable names
    def _transcript(self, workdir: Path) -> Path | None: ...                       # hook: where the agent keeps its log
    def _load_plugins(self, session: SessionContext) -> list[PluginLoad]: ...       # hook: put each plugin where the agent looks for it
```

The brief names the goal, the rules, the latest notebook findings, and the
leaderboard. The platform's own tools ship as the built-in `swiftarena-lab`
plugin, which every session loads first. It holds a skill that teaches the
campaign's rules, and one command, `swiftarena lab`, because every coding agent
can run a command:

| Command | Does |
|---|---|
| `swiftarena lab bench` | runs GuideLLM against the researcher's own engine on its own device. The result is a playground result and never counts. |
| `swiftarena lab profile` | profiles the researcher's own engine on a workload |
| `swiftarena lab submit` | submits a candidate with a proposal and its parent experiments |
| `swiftarena lab show EXP-n` | shows an experiment and its report summaries |
| `swiftarena lab notebook add`, `list` | writes and reads findings |
| `swiftarena lab leaderboard` | reads the leaderboard |
| `swiftarena lab report-problem` | reports a broken campaign, such as a baseline that crashes. Giving agents a way out cut cheating in ImpossibleBench ([survey](research/reward-trust-survey.md#29-mitigations-and-their-evidence)). |

| Implementation | Runs | Reaches the gateway through |
|---|---|---|
| `ClaudeAgentResearcher` | the Claude Agent SDK, a library that runs the Claude Code binary ([overview](https://code.claude.com/docs/en/agent-sdk/overview)) | `ANTHROPIC_BASE_URL` ([gateways](https://code.claude.com/docs/en/llm-gateway)). The SDK honors it because it runs the same binary, which is inferred. |
| `CodexResearcher` | `codex exec`, Codex's non-interactive mode | a `[model_providers.<id>]` table with `base_url` and `env_key` ([config](https://learn.chatgpt.com/docs/config-file/config-advanced)) |
| `ScriptedResearcher` | nothing: replays scripted submissions and findings | nothing |

Hyperloom-style specialists, such as a profiler, a kernel writer, and a
configuration tuner, are instruction presets in a researcher's spec, not a new
connector. OpenHands waits until its maintained headless path is clear. Outside
proposers such as OpenEvolve don't run in our pods at all. They submit through
the API with a client-credentials token and read the verdict.

`ResearcherContract` runs offline on `ScriptedResearcher`. Live, each agent must
submit one configuration candidate through `swiftarena lab` against a scripted
API, with all of its model traffic going to the gateway, and must report the
plugin components it loaded and skipped.

#### Plugins {#plugins}

Users bring what makes their researchers good at the job, such as a skill for
tuning Triton or NKI kernels, a profiler wrapped as an MCP server, a reviewer
subagent, or a hook that runs a linter after each edit. The platform runs
everything around them.

| The user brings | The platform runs |
|---|---|
| A researcher spec: the agent, the model, and the instructions | Sessions as Jobs on the campaign's devices, and restarts after preemption |
| Plugins: skills, subagents, commands, hooks, and local MCP servers | The model gateway, with a key per session and metered tokens |
| Optionally, an agent of their own, as a `Researcher` implementation that passes `ResearcherContract` | Budgets, deadlines, the notebook, lineage, the referee, and the leaderboard |

A plugin is a directory in the Claude Code plugin layout
([plugins](https://code.claude.com/docs/en/agent-sdk/plugins)):
`skills/<name>/SKILL.md`, `agents/`, `commands/`, `hooks/hooks.json`, `.mcp.json`,
and an optional `.claude-plugin/plugin.json`. One layout keeps a plugin portable,
because its skills use the `SKILL.md` format that Codex also reads.

`swiftarena plugin push ./my-plugin` uploads the directory as a tarball. The API
stores it by digest, and a campaign or a researcher spec names it by name and
digest, so a plugin can't change under a running campaign. The worker unpacks
each plugin read-only into the pod, and the researcher's `_load_plugins` hook
puts it where its agent looks:

| Component | `ClaudeAgentResearcher` | `CodexResearcher` |
|---|---|---|
| Skills | the whole plugin directory, through the SDK's `plugins=[{"type": "local", "path": ...}]` option | copied to `.agents/skills/` in the workdir, which Codex scans ([skills](https://learn.chatgpt.com/docs/build-skills)) |
| Local MCP servers | the plugin's `.mcp.json` | a `[mcp_servers.<id>]` table with `command`, `args`, and `env` in `$CODEX_HOME/config.toml` ([config](https://learn.chatgpt.com/docs/config-file/config-reference)) |
| Subagents, commands, and hooks | loaded | skipped, and recorded as skipped |

- **Nothing is dropped silently.** Each session records what it loaded and skipped from each plugin in `Session.plugins`. Before a campaign starts, the campaign page shows the same list for every researcher.
- **A plugin runs with the researcher's rights, no more.** Its hooks and MCP servers run inside the researcher pod, which reaches only the API and the gateway. A remote MCP server, an entry with a `url`, is refused in the first release, because the pod can't reach it. Opening egress to one is an exposure decision for the operator ([open questions](#open-questions)).
- **A plugin can't change the rules.** The gateway meters tokens, and the worker enforces the deadline from outside the agent, so no hook can extend either. Referee artifacts never enter a researcher pod, so no plugin can read them.
- **A plugin holds no secrets.** An MCP server's `env` names variables, and the campaign maps each name to a Kubernetes Secret.
- **Plugins are provenance.** Every experiment records the plugin digests of the session that submitted it. Two researchers with the same agent and model and different plugins are an A/B test of those plugins, and the leaderboard can group by plugin set.

### Builder

```pyi
@dataclass(frozen=True)
class BuiltEngine:
    tree: Path                                       # the read-only baseline tree, or the candidate's scratch copy
    command: Sequence[str]                           # how the supervisor starts it
    env: Mapping[str, str]
    digest: str                                      # hash of every file that differs from the baseline

class Builder(ABC):                                  # puts a candidate into the pinned engine, inside a candidate pod
    engine: ClassVar[Literal["vllm", "vllm-neuron"]]
    def build(self, candidate: Candidate | None, engine: EngineSpec, scratch: Path, port: int) -> BuiltEngine: ...
        # template: None builds the baseline; checks kind and paths, copies the tree, applies, records the digest
    def spec(self) -> ComponentSpec: ...
    def _apply_config(self, change: ConfigChange, tree: Path) -> list[str]: ...   # hook: returns extra flags
    def _install_kernel(self, candidate: KernelCandidate, tree: Path) -> None: ...
    def _apply_patch(self, candidate: PatchCandidate, tree: Path) -> None: ...
    def _serve_command(self, tree: Path, engine: EngineSpec, flags: list[str], port: int) -> Sequence[str]: ...
```

`VllmBuilder` maps each kind onto vLLM's own extension points:

- **Configuration.** Flags merge over the baseline's. Tuned kernel files go where the pinned vLLM reads them. Which path or variable applies is checked for each pinned version and is unverified today.
- **Kernels.** The package registers through the `vllm.general_plugins` entry point, and `VLLM_PLUGINS` limits loading to it ([plugins](https://docs.vllm.ai/en/latest/design/plugin_system/)). Its op class uses `@CustomOp.register_oot("OpName")` with `forward_oot()`, which replaces the in-tree class ([custom ops](https://docs.vllm.ai/en/latest/design/custom_op/)).
- **Patches.** `git apply` on a scratch copy of the source, reusing the image's compiled extensions. How vLLM runs from a patched Python tree with its compiled parts is unverified.

`BuilderContract` checks that no candidate builds the baseline, that a patch
that doesn't apply fails with rule `build.apply`, that a path outside the
allowed set fails, and that the digest changes with every file that changes.

### Artifact store

```pyi
class ArtifactStore(ABC):                            # content-addressed, write-once
    max_bytes: int
    async def put(self, data: AsyncIterator[bytes], *, media_type: str, audience: Audience) -> ArtifactRef: ...
        # template: hash while streaming, refuse past max_bytes, write under the digest; an existing object is success
    def get(self, ref: ArtifactRef) -> AsyncIterator[bytes]: ...        # template: checks the digest while reading
    async def exists(self, ref: ArtifactRef) -> bool: ...
    async def url(self, ref: ArtifactRef, *, method: Literal["GET", "PUT"], ttl_s: int) -> str: ...   # presigned
    def spec(self) -> ComponentSpec: ...
    async def _put(self, key: str, data: AsyncIterator[bytes]) -> None: ...   # hook: create if absent
    def _get(self, key: str) -> AsyncIterator[bytes]: ...
    async def _head(self, key: str) -> int | None: ...
    async def _presign(self, key: str, method: str, ttl_s: int) -> str: ...
```

`S3ArtifactStore` works with any S3-compatible store: AWS S3, SeaweedFS,
[Ceph RGW](https://docs.ceph.com/en/latest/radosgw/), or
[Garage](https://garagehq.deuxfleurs.fr/). `FileArtifactStore` keeps the
single-machine path working with no object store. It writes a temp file, syncs
it, and hard-links it into place, as `RunDirectory` did. `ArtifactStoreContract`
checks a round trip, digest checks on read, write-once, two concurrent puts of
the same bytes, and the expiry of a presigned URL.

## Security {#security}

### Exposure

- **Private by default.** Every Service is `ClusterIP`. People reach the UI and API through an Ingress to an authenticated API, or through `kubectl port-forward`. The chart's Ingress is off by default.
- **No 0.0.0.0/0 ingress.** An enabled Ingress must list source ranges, and the chart's schema refuses `0.0.0.0/0`.
- **Datastores never leave the cluster.** Postgres and the object store have no Ingress and no LoadBalancer. A NetworkPolicy admits only the API, the scheduler, and the gateway to Postgres. The object store admits the API and trusted pods.
- **A NetworkPolicy needs a CNI that enforces it.** "Creating a NetworkPolicy resource without a controller that implements it will have no effect" ([Kubernetes](https://kubernetes.io/docs/concepts/services-networking/network-policies/)). The chart's preflight check creates a probe pod under a deny-all policy and refuses to install when the probe gets out.
- **No domain-name egress rules are needed.** Researcher pods reach models only through the gateway in the control plane. The standard NetworkPolicy has no domain-name rules, which would otherwise need Cilium's `toFQDNs` ([Cilium](https://docs.cilium.io/en/stable/security/policy/layer3/)).
- **On one machine,** the API listens on `127.0.0.1` only, Postgres publishes no port and is reached over its Unix socket, and another machine reaches the UI through an SSH local port forward.

### Authentication

| Caller | Mechanism | Verified by |
|---|---|---|
| A person | OIDC login with the self-hoster's provider, through Authlib's Starlette client (`OAuth().register(..., server_metadata_url=...)`, `authorize_redirect`, `authorize_access_token`), with Starlette's session middleware ([Authlib](https://docs.authlib.org/en/latest/oauth2/client/web/starlette.html)) | the provider. Roles (admin, member, viewer per team) come from a configurable groups claim. |
| A script or outside proposer | an access token from the same provider's client-credentials flow, with scopes such as `experiments:submit` | the provider's signing keys, through a maintained JWT library |
| A researcher or trusted pod | a projected service-account token with audience `swiftarena-api` and a short expiry ([projection](https://kubernetes.io/docs/tasks/configure-pod-container/configure-service-account/)), sent as a bearer token | the Kubernetes `TokenReview` API. Its result names the pod, and the API maps the pod to the one task whose Job owns it. The token stops working within 60 seconds of the pod's deletion ([bound tokens](https://kubernetes.io/docs/reference/access-authn-authz/service-accounts-admin/)). |
| A researcher's model calls | a gateway key that LiteLLM's proxy issues per session, with a spending cap | LiteLLM's proxy |
| A container under `DockerExecutor` | the Unix socket mounted into that one container | the filesystem: the socket the request arrives on names the task |

A projected token for the API is not the default service-account token. Pods
set `automountServiceAccountToken: false`, so no token for the Kubernetes API is
mounted. The Kubernetes API server validates that a token is bound to one of its
own audiences, so a token for `swiftarena-api` doesn't work against it.

**Startup refuses missing auth.** The server parses its settings at startup and
exits when no OIDC issuer, client id, and client-secret reference are set, or
when it can't read the provider's discovery document. The one bypass is a
variable named `SWIFTARENA_AUTH_TEST_BYPASS`, for the test suite. It is
honored only when the API listens on a loopback address, and the server exits
when it is set on any other listener. Until H.7 wires the real verifier, the
authentication dependency rejects every request, so the API fails closed.

**Deploy order.** The chart's Helm test sends unauthenticated requests to every
route group and requires 401. No campaign data is uploaded before that test
passes. This is the existing anonymous-refusal gate, applied to our own API.

### Pod hardening

Work namespaces carry the Pod Security Standards `restricted` profile:
`runAsNonRoot`, a `RuntimeDefault` seccomp profile, all capabilities dropped,
and no privilege escalation. The profile also rules out host paths
([Pod Security Standards](https://kubernetes.io/docs/concepts/security/pod-security-standards/)).

| | Researcher pods | Candidate pods | Node DaemonSets |
|---|---|---|---|
| Runs | untrusted agent code | untrusted candidate code next to trusted measurement | the platform's own privileged code |
| Network | egress to the API and the gateway only | none | not applicable |
| Kubernetes API token | none | none | a node-scoped role |
| User, seccomp, capabilities | non-root, `RuntimeDefault`, none | non-root, `RuntimeDefault`, none, read-only root | privileged, in a separate namespace |
| Runtime | gVisor where the device supports it, otherwise runc | runc, so measurements match production | runc |

gVisor runs CUDA workloads with `runsc --nvproxy` on T4, A100, A10G, L4, and
H100. It doesn't support MIG ([gVisor](https://gvisor.dev/docs/user_guide/gpu/)),
and GKE Sandbox runs GPU pods through gVisor
([GKE](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/sandbox-pods)).
Kata passes a GPU through to a microVM, and the GPU Operator's Kata support is a
technology preview with single-GPU passthrough only
([GPU Operator](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/gpu-operator-kata.html)).
No source covers Neuron devices under gVisor or Kata, so Trainium researcher
pods run on runc with the hardening above. Candidate pods stay on runc, because
gVisor intercepts device calls, which could change the timings we measure. That
cost is unmeasured. Their lack of a network is their isolation.

### Secrets

- Helm values name Kubernetes Secrets and never hold a credential. The schema refuses a value where a Secret name belongs.
- Provider keys live only in the gateway's Secret. Engine keys inside candidate pods are generated per pod and never leave it.
- Specs hold variable names, never keys, as they already do. A plugin's MCP servers name variables too, and the campaign maps each name to a Secret.
- Logs and reports redact anything that matches a mounted secret's value, as `LiteLLMBackend` redacts an echoed key.

### Open source

The code, the chart, and the docs reference no company-internal system. Every
mechanism above is a public standard or a public project: OIDC, Kubernetes, Kueue,
LiteLLM, and S3.

## Deployment {#deployment}

### The Helm chart

| Part | Default | Alternative |
|---|---|---|
| API and UI Deployment, scheduler Deployment | on | |
| Model gateway (LiteLLM proxy) | on | off, when no researcher runs in the cluster |
| Postgres | a bundled StatefulSet, for evaluation | an external Postgres, recommended for anything kept |
| Object storage | bundled SeaweedFS | any external S3-compatible store |
| Kueue | installed as a chart dependency, `oci://registry.k8s.io/kueue/charts/kueue`, version 0.21.1 ([install](https://kueue.sigs.k8s.io/docs/getting-started/installation/)) | an existing Kueue |
| Kueue objects | flavors, ClusterQueues, and priority classes from the values; LocalQueues created per campaign by the scheduler | |
| Node DaemonSets | clock locking, the bench-slot advertiser, telemetry | |
| Prerequisites, checked and not installed | the NVIDIA GPU Operator (`oci://nvcr.io/nvidia/cloud-native-charts/gpu-operator`) and, for Trainium, the Neuron chart (`oci://public.ecr.aws/neuron/neuron-helm-chart` with `scheduler.enabled=true`, [Neuron chart](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/deploy/eks/helm-chart.html)); a CNI that enforces NetworkPolicy | |

```yaml
auth:
  oidc:
    issuer: https://idp.example.com/realms/inference
    clientId: swiftarena
    clientSecret: {secretName: swiftarena-oidc, key: client-secret}
    groupsClaim: groups
ingress:
  enabled: false          # use kubectl port-forward until an Ingress is needed
  host: ""
  sourceRanges: []        # required when enabled; 0.0.0.0/0 is refused
postgres:
  bundled: true
  credentials: {secretName: swiftarena-postgres}
objectStore:
  bundled: seaweedfs
  endpoint: ""            # set to use an external S3-compatible store
  credentials: {secretName: swiftarena-s3}
gateway:
  providerKeys: {secretName: swiftarena-model-keys}
pools:
  h100-dev: {nodeLabel: h100-dev}
  h100-bench: {nodeLabel: h100-bench, taint: true, slotsPerNode: 1}
  cpu-compile: {nodeLabel: cpu-compile}
teams:
  team-a: {namespace: sa-team-a, measureGpus: 2, devGpus: 4}
```

### Developing locally

- **Without Kubernetes:** `swiftarena dev up` starts Postgres in Docker with no published port, runs the API and the scheduler on `127.0.0.1` with `DockerExecutor` and `FileArtifactStore`, and starts the gateway in a container on the internal network.
- **Control-plane work without a GPU:** a kind cluster with Kueue, and pods whose devices are faked by an extended resource. The scheduler, Kueue objects, NetworkPolicies, and token review all run there.
- **Default test run:** offline, through `ScriptedExecutor`, `ScriptedResearcher`, `MemoryArtifactStore`, and a scripted engine, as today.

### A first campaign on one GPU node

What one person needs:

- one Linux machine with an NVIDIA GPU, its driver, and the NVIDIA Container Toolkit;
- Docker Engine 28.0 or later, for the loopback rule in [Compose target](design.md#compose-target);
- Python 3.11 or later and `pip install "swiftarena[harness]"`;
- disk for the weights and the engine image, about 16 GB for an 8B model in bfloat16 plus the image;
- a Hugging Face token for gated models, and a model API key for the researchers;
- optionally, `sudo nvidia-smi --lock-gpu-clocks` on the host, since no DaemonSet runs here.

Then run these commands:

```text
swiftarena dev up
swiftarena campaign create -f campaign.yaml
swiftarena campaign start llama8b-chat
```

The UI is at `http://127.0.0.1:8000`, or through `ssh -L 8000:127.0.0.1:8000`
from another machine. With one device, every leaderboard entry says "same
device".

## UI scope for v1 {#ui}

The UI is a React and TypeScript single-page app, built to static files and
served by the API behind the same login. Its API client is generated from the
API's OpenAPI schema, so the two can't drift. Live logs arrive as server-sent
events, which the API reads from the Kubernetes API.

| View | Shows | Actions |
|---|---|---|
| Campaigns | state, budget used per target and in tokens, the best verified gain | create from YAML or a form, set budgets, start, pause, stop |
| Campaign | goal, baselines with their noise bars, researchers, a live stage queue | add a researcher before start, export |
| Researchers and sessions | each session's state, tokens, device time, plugins loaded and skipped, and live log | end a session |
| Plugins | pushed plugins by name and digest, their components, and the campaigns that use them | push a plugin, attach one to a researcher before start |
| Experiments | a table with filters by status, researcher, and kind; a lineage graph | cancel; accept or reject a `held` experiment |
| Experiment | the proposal, the candidate's diff or configuration, each stage report, and the environment | download the pull-request bundle |
| Compare | candidate against baseline per workload: the gain with its interval, guardrails, accuracy, the per-block runs, and attribution with predicted against measured gain | |
| Leaderboard | verified entries per target and workload | |
| Notebook | findings by author and by cited experiment | add a finding |

## Worked example {#worked-example}

!!! note
    Every number in this example is illustrative. None was measured.

The goal is to raise vLLM's output throughput for Llama-3.1-8B-Instruct on one H100
under a chat trace, without hurting latency or accuracy.

```yaml
name: llama8b-chat
model: {repo: meta-llama/Llama-3.1-8B-Instruct, revision: <commit>, dtype: bfloat16}
goal:
  workload: chat
  metric: output_tokens_per_s
  min_effect: 0.03
  guardrails: {ttft_p99_ms: 0.05, itl_p50_ms: 0.05}
  accuracy: {task: gsm8k, max_drop: 0.01}
workloads:
  - {name: chat, trace: <digest>, trace_format: mooncake, warmup_s: 60, duration_s: 300}
targets:
  - type: nvidia_target
    params: {name: h100-vllm, device: NVIDIA-H100-80GB-HBM3, devices: 1,
             engine: {kind: vllm, image: "vllm/vllm-openai:v0.35.0@sha256:<digest>",
                      source: <commit>, flags: {max-model-len: 8192}}}
researchers:
  kernels: {type: claude_agent_researcher, params: {model: <model>, instructions: "kernel specialist",
            plugins: [{name: triton-tuning, digest: "sha256:<digest>"}]}}
  configs: {type: codex_researcher, params: {model: <model>, instructions: "serving-flag specialist"}}
budget: {device_hours: {h100-vllm: 40}, tokens: 20000000}
protocol: "1"
```

**Start.** The scheduler runs the baseline tasks first.

- `stage-data` puts the weights and the trace on the data volume.
- `baseline` profiles the pinned engine on the chat trace. SiluAndMul takes 3.0% of step time, and the device is idle 9% of the time, waiting on the CPU scheduler.
- `baseline` also records the hidden references.
- Four `aa` tasks set the noise bar at 0.7%.

The referee writes the profile to the notebook. Then both researchers' sessions
start on the dev pool.

**EXP-1, a fused kernel.** `kernels` reads the profile and submits a Triton
SiluAndMul kernel as a `kernel` candidate with `ops: ["SiluAndMul"]`.

| Stage | Verdict | Summary |
|---|---|---|
| `static` | pass | plugin package, 4 files, no library fallback |
| `correctness` | pass | 64 secret-seed inputs per shape class, edge shapes, sentinels clean, at most 2 ULP against float64, deterministic |
| `micro` | pass | 2.1x faster [2.0, 2.2] at the trace's shapes. The bound with unlimited speedup is +3.1%, above the 3% minimum, so it continues. |
| `integration` | pass | greedy tokens identical on the hidden prompts, batch invariant, GSM8K -0.1 points |
| `e2e` | no gain | +0.4% [-0.3, +1.1] over 4 blocks, below the 0.7% noise bar and the 3% minimum |
| `attribution` | explained | predicted +1.6%, measured +0.4%. The device's idle share rose from 9% to 10%: the decode step is bound by the CPU scheduler at this concurrency. |

```json
{
  "experiment": "EXP-1",
  "target": "h100-vllm",
  "stage": "attribution",
  "verdict": "pass",
  "trust": "outside",
  "summary": {
    "op_share": {"SiluAndMul": 0.030},
    "micro_speedup": [2.0, 2.1, 2.2],
    "predicted_gain": 0.016,
    "bound": 0.031,
    "measured_gain": [-0.003, 0.004, 0.011],
    "likely_cause": "cpu_bound_scheduler",
    "idle_share": {"baseline": 0.09, "candidate": 0.10}
  }
}
```

EXP-1 ends as `no_gain`. The referee posts the finding: "SiluAndMul is 3% of
step time on the chat trace, and decode is bound by the CPU scheduler." This
measures the owner's point. A kernel that is twice as fast in isolation makes
no difference in the engine that stands out from noise.

**EXP-2, a configuration that dies at integration.** `configs` submits
`--kv-cache-dtype fp8`. `static` passes. In `integration`, greedy outputs
diverge on 31% of hidden prompts, and GSM8K drops 2.6 points against the 1.0
allowed. The experiment ends as `rejected` with rule `integration.accuracy`
and never uses a benchmark hour.

**EXP-3, a configuration that wins.** `configs` reads EXP-1's finding and
submits a configuration with EXP-1 as its parent. It raises `--max-num-seqs`
and `--max-num-batched-tokens`, so the CPU scheduler forms larger batches.

| Stage | Verdict | Summary |
|---|---|---|
| `static` | pass | flags only |
| `integration` | pass | greedy tokens identical, GSM8K +0.1 points |
| `e2e` | pass | +5.8% [+4.6, +7.0] over 5 blocks. TTFT p99 +1.9% [+0.4, +3.4] within 5%, ITL p50 -0.8%. |
| `attribution` | explained | no prediction for a configuration. Mean running batch size rose from 212 to 251, and the device's idle share fell from 9% to 6%. |
| `confirm` | pass | +5.5% [+4.1, +6.9] on a second H100 node |

EXP-3 becomes `verified` and takes first place on the leaderboard. Its bundle
holds the two flags, the reports, and the fingerprints, ready for a pull request
or for the owner's serving configuration.

## Roadmap {#roadmap}

The referee comes first, as a command on one NVIDIA machine, and it proves
itself on three open vLLM pull requests (H.6). The platform layers come after
that. H.8 runs the first real campaign with researchers on one GPU, before
Kubernetes, the UI, or Trainium.

| Step | Title | Depends on | Needs |
|---|---|---|---|
| H.0 | `chore!: remove the RL reward layer, tag v0.2-rl` | none | none |
| H.1 | `feat(harness): domain records, candidates, reports, fingerprints` | H.0 | none |
| H.2 | `feat(harness): Executor, DockerExecutor, relay, FileArtifactStore` | H.1 | GPU for live |
| H.3 | `feat(referee): e2e stage and gate run for configuration candidates` | H.2 | GPU |
| H.4 | `feat(referee): integration stage and accuracy gate` | H.3 | GPU |
| H.5 | `feat(referee): correctness, micro, and attribution for kernels` | H.4 | GPU |
| H.6 | `docs(reports): acceptance reports for three vLLM [Perf] pull requests` | H.5 | GPU, two nodes preferred |
| H.7 | `feat(api): campaigns, experiments, OIDC, scheduler on Docker` | H.6 | GPU for live |
| H.8 | `feat(research): Researcher family, lab tools, gateway, first campaign` | H.7 | GPU |
| H.9 | `feat(harness): KubernetesExecutor, Kueue, pod-bound tokens` | H.8 | cluster; GPU node for live |
| H.10 | `feat(deploy): Helm chart` | H.9 | cluster |
| H.11 | `feat(deploy): benchmark pool node setup and the neighbor-noise study` | H.10 | cluster, GPU nodes |
| H.12 | `feat(ui): campaign UI` | H.7 | none |
| H.13 | `feat(targets): Trainium 2 with vllm-neuron and NKI` | H.9 | cluster, Trainium 2 |
| H.14 | `feat(proposers): OpenEvolve and ShinkaEvolve evaluators` | H.7 | none |
| H.15 | `feat(referee): compiled patches and the formal tier` | H.9 | cluster, GPU |

```text
H.0 → H.1 → H.2 → H.3 → H.4 → H.5 → H.6 (decision) → H.7 ┬→ H.8 → H.9 ┬→ H.10 → H.11
                                                           ├→ H.12      ├→ H.13
                                                           └→ H.14      └→ H.15
```

H.6 is a decision point with the gap study's
[decision rule](research/rl-stack-gaps.md#the-single-cheapest-experiment):
continue if at least one report materially corrects a claimed gain and an author
or maintainer says they would use the gate. Otherwise narrow the scope or stop
before the platform layers.

### H.0 Prune and tag
- [x] Files: delete `swiftarena/annotate/`, `tests/annotate/`, `swiftarena/sources/`, `swiftarena/testing/contracts/source.py`, `scripts/bench_runner.py`, `docs/src/guides/{judges,datasets}.md`, `docs/src/reference/{annotate,sources}.md`. Delete `swiftarena/sandboxes/{modal,fargate,fargate_stack}.py`, their tests, and `infra/aws/`. Edit `swiftarena/{__init__,components,types}.py`, `scripts/check_docs.py`, `tests/test_layering.py`, `docs/src/{design,roadmap,index,architecture}.md`, `docs/mkdocs.yml`, `README.md`, `pyproject.toml`.
- [x] Change: tag `v0.2-rl` on the commit before. Remove the annotate and `jsonl` entries from `BUILTINS`, and `Item` and `Completion` from the core. The design and roadmap keep the core sections and point to this page.
- [x] Result: the core installs and passes CI with no RL code. The research pages still build.
- [x] Unit: the remaining suite passes. The layering test checks that no core module imports `swiftarena.harness`. `scripts/check_docs.py` passes.
- [ ] Live: the existing sandbox and serving live jobs pass unchanged. Perf: n/a.

### H.1 Domain records
- [ ] Files: `swiftarena/harness/{__init__,model,campaign}.py`, `swiftarena/components.py`, tests.
- [ ] Change: the records in [Domain model](#domain-model), `campaign.yaml` loading, candidate fingerprints, the duplicate rule, the frozen goal, and an allowlist mode in `build` that accepts registry names only.
- [ ] Result: a campaign file parses into typed records, or fails with an error that names the field.
- [ ] Unit: every record round-trips through JSON. An empty `ConfigCandidate` and a `KernelCandidate` without ops are refused. Changing the goal changes the campaign fingerprint, and changing the budget doesn't. `build` in allowlist mode refuses an import path. Live: n/a. Perf: n/a.

### H.2 Executor and the relay
- [ ] Files: `swiftarena/harness/executors/{base,docker}.py`, `swiftarena/harness/artifacts/{base,file,memory}.py`, `swiftarena/harness/worker.py`, `swiftarena/testing/{executor,contracts/executor,contracts/artifacts}.py`, golden manifests, tests.
- [ ] Change: `Executor` and its manifest checks, `DockerExecutor`, `ScriptedExecutor`, the relay's framed report, `ArtifactStore` with the file and memory stores, and the worker entrypoint.
- [ ] Result: a candidate container with no network runs on one GPU and leaves a report that a new process can read.
- [ ] Unit: the manifest checks refuse a network, a token, root, and an unpinned image. A framed report with a wrong length or digest is refused. A second launch is a no-op. `ArtifactStoreContract` passes on both stores.
- [ ] Live (GPU): `ExecutorContract` on Docker. The egress probe fails from a candidate container, and `nvidia-smi -L` inside it shows exactly one device. Perf: container start to first relay byte, recorded.

### H.3 The e2e stage and `gate run`
- [ ] Files: `swiftarena/harness/targets/{base,nvidia}.py`, `swiftarena/harness/builders/{base,vllm}.py`, `swiftarena/harness/referee/{e2e,stats,supervisor}.py`, `swiftarena/serving/bench.py`, `swiftarena/harness/cli.py`, tests.
- [ ] Change: `NvidiaTarget`, `VllmBuilder` for configuration candidates, the supervisor, ABBA turns, GuideLLM trace replay with per-request samples, the statistics and stopping rule, A/A noise bars, and `swiftarena gate run <candidate> --target <spec> --workload <trace>`.
- [ ] Result: one command judges a configuration candidate against the pinned baseline on one H100 and writes a fingerprinted report.
- [ ] Unit: the statistics on recorded runs, including the directional rule at 5 runs or fewer. A scripted candidate that leaves a background process is caught before the next baseline turn. The bench adapter reads a recorded GuideLLM replay report.
- [ ] Live (GPU): A/A on the dense 8B model with the chat and agentic traces. A flag change with a known effect, such as halving `max-num-seqs`, shows the right sign. Perf: the A/A spread over 10 comparisons, which sets the default block count, and the wall time of one stage.

### H.4 Integration
- [ ] Files: `swiftarena/harness/referee/integration.py`, `swiftarena/serving/base.py` (public gates), `swiftarena/harness/referee/accuracy.py`, tests.
- [ ] Change: the integration pod, served-output comparison on hidden prompts, the batch-invariance probe, greedy GSM8K, and the anonymous and keyed gates called from the relay.
- [ ] Result: a configuration that changes outputs is rejected before any benchmark hour.
- [ ] Unit: scripted engines that change one token, that depend on batch composition, and that answer unkeyed requests each fail with their own rule.
- [ ] Live (GPU): `--kv-cache-dtype fp8` and a known-safe flag on the 8B model. Record both verdicts. Perf: the stage's wall time.

### H.5 Kernel stages and attribution
- [ ] Files: `swiftarena/harness/referee/{static,correctness,micro,attribution,profile}.py`, protocol fixtures of known-good and known-bad kernels, tests.
- [ ] Change: the correctness protocol and the micro protocol in full, tuned kernel configuration files and Triton kernels through vLLM's plugin entry point, the baseline profile, attribution, and the early stop on the Amdahl bound.
- [ ] Result: kernel and tuned-configuration candidates go through the whole ladder, and the report sets the predicted gain against the measured one.
- [ ] Unit: every fixture in the anti-gaming table fails with its rule: constant output, an input copy, a pointer cache, a precision downgrade, a lazy tensor, work on a hidden stream, and a patched timer. Known-good kernels pass. The Amdahl arithmetic is checked on fixed profiles.
- [ ] Live (GPU): a fused-MoE configuration on the MoE model, such as Qwen3-30B-A3B, and one Triton kernel on the 8B model. Perf: the predicted against measured gain for each, with the limiter named.

### H.6 Three acceptance reports
- [ ] Files: `docs/src/reports/` with three reports and their fingerprints.
- [ ] Change: no code. Run `gate run` on three open vLLM "[Perf]" pull requests: one tuned fused-MoE configuration, one Triton or Python kernel change, and one more of the author's choice. Use the chat and agentic traces. Confirm on a second device where one exists. Share each report with the pull request's author and reviewers.
- [ ] Result: three public reports, and the decision rule applied.
- [ ] Unit: n/a. Live (GPU): the three runs. Perf: each report's interval, run count, and limiter, checked against the benchmark checklist.

### H.7 Control plane on Docker
- [ ] Files: `swiftarena/harness/api/`, `swiftarena/harness/scheduler/`, `swiftarena/harness/artifacts/s3.py`, database migrations, tests.
- [ ] Change: FastAPI with async Postgres, the campaign, experiment, report, notebook, and leaderboard routes, OIDC through Authlib, client-credentials tokens, the startup refusal and the test bypass, the reconcile loop, leases, retries, budgets, and the Unix-socket identity for `DockerExecutor`.
- [ ] Result: a campaign created through the API runs its baseline and judges submitted candidates on one GPU machine.
- [ ] Unit: the scheduler converges after a crash at every step in the crash table, through `ScriptedExecutor`. A stale lease epoch is refused. Every route refuses an anonymous request. The server exits with no issuer, and with the bypass on a non-loopback address.
- [ ] Live (GPU): an outside script submits EXP-3 from the worked example through the API and reads its report. Perf: the scheduler's loop time with 1,000 open tasks.

### H.8 Researchers and the first campaign
- [ ] Files: `swiftarena/harness/researchers/{base,claude_agent,codex}.py`, `swiftarena/harness/plugins.py`, `swiftarena/testing/researcher.py`, `swiftarena/harness/lab.py`, the built-in `swiftarena-lab` plugin, the gateway's configuration, researcher images, tests.
- [ ] Change: `Researcher` and its three implementations, plugins (push, pinning by digest, loading per agent), the `swiftarena lab` commands, the gateway with per-session keys and token metering, playground sessions, lineage, referee findings, and the generated leaderboard.
- [ ] Result: the [worked example](#worked-example) runs end to end on one H100 with two real agents.
- [ ] Unit: `ResearcherContract` offline. A session past its token budget ends. A researcher sees summaries and never sees `referee` artifacts. A Codex session records a plugin's hooks as skipped. An MCP server with a `url` is refused.
- [ ] Live (GPU): the worked example's campaign, with real numbers replacing the illustrative ones. Perf: tokens and device-hours per verified experiment.

### H.9 Kubernetes and Kueue
- [ ] Files: `swiftarena/harness/executors/kubernetes.py`, the Kueue object renderer, NetworkPolicies, token review in the API, golden manifests, tests.
- [ ] Change: `KubernetesExecutor`, LocalQueues per campaign, flavors and ClusterQueues per pool and work class, priority classes, the bench-slot request, and pod-bound tokens.
- [ ] Result: the same campaign runs on a cluster, queued and preempted by Kueue.
- [ ] Unit: golden Jobs and Kueue objects. The scheduler handles eviction without a new attempt.
- [ ] Live (cluster, then GPU node): `ExecutorContract` on kind with faked devices, then on a GPU node with the GPU Operator. A candidate pod's egress probe fails. A researcher pod's token works on the API and fails on the Kubernetes API. Perf: time from Job creation to admission with an idle queue.

### H.10 Helm chart
- [ ] Files: `deploy/helm/swiftarena/`, its values schema, its Helm tests, `docs/src/guides/deploy.md`.
- [ ] Change: the chart in [Deployment](#deployment), with its preflight checks and the anonymous-refusal test.
- [ ] Result: `helm install` on a cluster with the GPU Operator gives a working control plane that refuses anonymous requests.
- [ ] Unit: rendered templates match golden files. The schema refuses `0.0.0.0/0` and a literal secret.
- [ ] Live (cluster): install, run the Helm test, run one campaign, uninstall, and find nothing left behind. Perf: n/a.

### H.11 Benchmark pool and neighbor noise
- [ ] Files: `deploy/helm/swiftarena/templates/node/`, `swiftarena/harness/node.py`, a study page under `docs/src/reports/`.
- [ ] Change: the clock-lock DaemonSet, the bench-slot advertiser, telemetry, and preflight checks for the CPU manager and Topology Manager.
- [ ] Result: benchmark nodes lock clocks, refuse untolerated pods, and report their noise bars in the UI.
- [ ] Unit: the DaemonSet's renders and node checks.
- [ ] Live (cluster, GPU nodes): A/A spread with 1, 2, and as many slots as the node has devices, with and without the CPU manager. Perf: the study decides the default slots per node.

### H.12 UI
- [ ] Files: `ui/` (React, TypeScript), the generated API client, the API's static route.
- [ ] Change: the views in [UI scope](#ui).
- [ ] Result: a person runs the worked example's campaign from the browser.
- [ ] Unit: component tests on recorded API responses. The generated client matches the API's schema. Live: the worked example from a browser. Perf: the experiments table with 5,000 rows.

### H.13 Trainium 2
- [ ] Files: `swiftarena/harness/targets/neuron.py`, `swiftarena/harness/builders/vllm_neuron.py`, NKI fixtures, tests.
- [ ] Change: `NeuronTarget` with `aws.amazon.com/neuron` and the scheduler extension, `VllmNeuronBuilder`, NKI kernels called through `@nki.jit` ([NKI](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/nki/guides/framework_custom_op.html)), Neuron Explorer profiles, and compilation on the compile queue.
- [ ] Result: the same protocol, models, and traces run on Trainium 2.
- [ ] Unit: golden Neuron manifests, and NKI fixtures through the correctness protocol on the simulator, for correctness only.
- [ ] Live (Trainium 2): A/A, then one vllm-neuron change with a public report. Perf: compile time and the A/A spread without clock locking.

### H.14 Proposer plug-ins
- [ ] Files: `swiftarena/harness/proposers/{openevolve,shinka}.py`, examples.
- [ ] Change: evaluator functions that submit a candidate through the API and return the verdict and the gain.
- [ ] Result: an evolutionary search uses the referee as its evaluator.
- [ ] Unit: against a scripted API. Live: one short OpenEvolve run on a configuration space. Perf: candidates judged per device-hour.

### H.15 Compiled patches and the formal tier
- [ ] Files: `swiftarena/harness/referee/{build,formal}.py`, the build image, tests.
- [ ] Change: a build stage for C++ and CUDA patches on the compile queue, with compiled artifacts cached by fingerprint, and Faial's data-race check on CUDA kernels as evidence in `correctness`.
- [ ] Result: engine patches that touch compiled sources can be judged.
- [ ] Unit: a racy fixture fails the formal check. A patch that breaks the build fails with rule `build.compile`.
- [ ] Live (cluster, GPU): one compiled vLLM patch through the ladder. Perf: build time, cold and cached.

Later, each behind its own decision: shadow and canary promotion, models that
span several nodes with LeaderWorkerSet and topology-aware scheduling, TPUs and
other accelerators behind the same `Target` interface, MultiKueue across
clusters, and engine rewrites as a candidate class.

## Decisions {#decisions}

| Decision | Why |
|---|---|
| One repository, pruned, with the RL layer tagged as `v0.2-rl` | The core's specs, connector families, sandboxes, and serving gates carry over. Deleting the rest first leaves a smaller base to build on, and the tag keeps it recoverable. |
| The referee ships first, as `swiftarena gate run` | Every other part of the harness depends on the gate's verdicts, and three public reports test demand in weeks. Platform layers that come first would rebuild Hyperloom before learning whether anyone wants a neutral gate. |
| A stage the candidate can touch can reject but never accept | Kernels patch timers, hide work on other streams, and detect tests. Measuring from outside the engine's process makes those hacks useless for promotion, so in-process stages only need to be cheap filters. |
| Candidate pods have no network, and their reports leave through a relay's log | This meets "evaluator pods have no network" literally. It is the pattern that `FargateSandbox` used until H.0 deleted it: a second container frames the output, so the job can't forge it. |
| Baseline and candidate alternate in one pod, on one device | Same-model devices differ by up to 22%. A trusted supervisor resets processes, files, and the device between turns, so the candidate can't touch the baseline's turn. |
| Goals and minimum effects are registered before a campaign starts, and confirmation repeats each win | A campaign tests many candidates, so some would win on noise alone. A fresh repeat on another device removes most of them. |
| The control plane in Python: FastAPI, async Postgres, the existing pydantic models | One language for the referee, the workers, and the API. The records are already pydantic. |
| A scheduler that creates Jobs through the Kubernetes API, with no custom resources or operator | Jobs and Kueue already give queueing, quotas, preemption, and status. An operator would add a second store of truth. Revisit when people want to manage campaigns with `kubectl` or GitOps, or when the scheduler must run without the API, such as across clusters with MultiKueue. |
| Kueue with flavors per pool, ClusterQueues per team and work class, and LocalQueues per campaign | Kueue's admission fair sharing is between LocalQueues, and its preemption policies are per ClusterQueue. This split gives fairness between campaigns and keeps measurements from being preempted. |
| A dedicated benchmark pool, one bench slot per node, whole devices | Neighbor noise on shared nodes is unmeasured, so start with the safe setting, measure it in H.11, and relax it only with data. |
| Clocks locked by a platform DaemonSet | Locking needs root, and candidate pods never get root |
| Object storage through the S3 API, with SeaweedFS bundled | MinIO's community repository is archived and ships no binaries. SeaweedFS is Apache-2.0, like SwiftArena, and any S3-compatible store works in its place. |
| A model gateway with LiteLLM's proxy, inside the control plane | Provider keys never enter a pod that runs agent code. Tokens are metered by a component the agent can't touch. Researcher egress needs one destination, so plain NetworkPolicy works without domain-name rules. LiteLLM is already our provider layer. |
| Pod-bound service-account tokens for workers, OIDC for people, client credentials for machines | Each is a maintained mechanism native to its context. A token scheme of our own would be authentication we invented and would have to secure. |
| Researchers are existing coding agents, and their tools are one command | Agents are oversupplied, so we build the referee, not an agent. Every coding agent can run a command, so one CLI serves Claude Agent SDK, Codex, and the agents that come later. |
| Users bring plugins in the Claude Code plugin layout, and the platform orchestrates the rest | The skills and tools that make an agent good at kernels or serving flags are the user's know-how, and they change faster than the platform. The layout loads natively in Claude Code, and its skills and local MCP servers map onto Codex. Pinning by digest keeps every experiment reproducible. |
| `KubernetesExecutor`, `DockerExecutor`, and `ScriptedExecutor` as one family | One machine without Kubernetes is the first user's setup. A scripted executor lets the scheduler's crash tests run offline. Each base ships with two real implementations, as before. |
| `DockerSandbox` stays with no first-release caller, and the Modal and Fargate sandboxes are deleted | The owner chose this in H.0. Nothing in this plan calls the Modal or Fargate sandboxes, Fargate has no GPU, and tag `v0.2-rl` keeps both. The family's rules shaped the `Executor` template. Its shape, one coroutine per job, can't survive a restart of the control plane. |
| GuideLLM trace replay for `e2e`, with `vllm bench serve` as a cross-check | GuideLLM is already our benchmark, replays timed traces, and is the vLLM project's tool |
| FlashInfer-Trace for kernel workloads, and GuideLLM's replay formats for request traces | Both formats exist and are maintained. A format of our own would be one more to convert. |
| Patches limited to Python and Triton in the first release | Compiled patches need image builds with no network. Most early classes, tuned configurations, flags, and Triton kernels, need no build. |
| Formal verification reused, starting with Faial | Volta, Revolta, Faial, and GPUVerify exist. ProofWright, KCert, and Gimlet publish no code. A formal check is evidence for a class where it applies, never a promise for all. |
| Optimization classes in order: tuned kernel configurations, serving flags, kernel swaps, correctness fixes, engine rewrites | The order follows how easy each class is to verify and to upstream. vLLM ships 408 tuned fused-MoE files, and Hyperloom's largest merged gain replaced an untuned Triton default ([gap study](research/rl-stack-gaps.md#first-optimization-classes-and-targets)). |
| NVIDIA with vLLM first, on one dense 8B model and one MoE model, under a chat trace and an agentic trace; Trainium 2 second | The owner has NVIDIA GPUs now. Trainium 2 shows that one protocol works across vendors, which no vendor's harness offers. |
| No Volcano, KubeRay, or LeaderWorkerSet in the first release | Kueue and Jobs cover one-node stages. LeaderWorkerSet returns when a target spans nodes. |
| A UI in React and TypeScript, served by the API, with a client generated from OpenAPI | One deployable and one login. The generated client keeps the UI's types tied to the API's. |

## Open questions {#open-questions}

1. **Object storage.** Is bundling SeaweedFS acceptable, given that the brief named MinIO, or should the chart require an external S3-compatible store?
2. **Sandboxes.** Resolved: the owner chose to delete `ModalSandbox` and `FargateSandbox` in H.0 and keep `DockerSandbox`. Tag `v0.2-rl` keeps both, so either can come back if a caller needs it.
3. **The API token in pods.** Does a projected token for the API, which the Kubernetes API refuses, meet the intent of "no service-account token mounted"?
4. **Tenancy.** Is several teams on one install, as ClusterQueues and namespaces, the target for the first release, or is one team per install enough?
5. **Idle devices.** One benchmark pod per node leaves the other GPUs of a multi-GPU benchmark node idle until H.11 measures neighbor noise. Accept that cost?
6. **Promotion.** What does "bring to production" mean first: a pull-request bundle, or shadow and canary traffic on a serving stack you run? Which stack?
7. **Token budgets.** LiteLLM caps spending in dollars. Should budgets be in dollars, in tokens, or both?
8. **Compiled patches.** When do C++ and CUDA engine patches matter? Their build pods need either egress to an in-cluster registry or a trusted build step.
9. **Hidden tests.** Who writes and rotates each campaign's hidden prompts and kernel inputs: the referee from public datasets, or the campaign's owner?
10. **Public reports.** The moat depends on publishing reports. Is publishing results measured on your hardware acceptable by default?
11. **Hardware.** Which NVIDIA device types go in the first benchmark pool, and are there at least two nodes of one type for confirmation?
12. **Data volume.** A local PersistentVolume on each benchmark node loads weights fastest. A shared ReadOnlyMany volume is simpler. Which fits your clusters?
13. **OpenHands.** Drop it from the plan, given that its CLI is no longer actively maintained?
14. **Remote MCP servers.** Should a campaign be able to open egress from researcher pods to named MCP servers, and who approves it: the campaign's owner or the cluster's operator?

## Risks {#risks}

| Risk | Signal | Response |
|---|---|---|
| AMD or AWS widen their tools: Hyperloom adds NVIDIA, or AWS extends its Neuron agents to acceptance on Trainium | a release or an announcement | Neutrality and a published protocol are the answer, so publish reports from H.6 onward. Accept their output as proposers. |
| vLLM turns its perf CI into a bot that gates candidates | a gating job on "[Perf]" pull requests | Offer the protocol and the reports to vLLM, and stay the gate for other engines and for self-hosters |
| Benchmark noise on shared clusters swamps small gains | A/A noise bars above the minimum effect | A dedicated pool, one slot per node, locked clocks, Guaranteed pods, ABBA blocks on one device, and the H.11 study. A node whose A/A spread grows is taken out of the pool. |
| The referee gets gamed | a gain that the profile can't explain, or many `held` experiments from one researcher | Inside stages can't promote, hidden inputs rotate, the checker is tested on known-bad fixtures, and a person reads every `held` result. Track rejections per researcher. |
| Engine churn makes integration a permanent cost | a pinned vLLM that breaks a builder | Pin per campaign. The repository pins vLLM 0.35.0 for NVIDIA, while vllm-neuron pairs with vLLM 0.32.0, so each target keeps its own pin. |
| Trainium has no documented clock locking, and its compiles are long | a wide A/A spread on Trainium, and slow stages | More blocks, a separate compile queue, and compiled artifacts cached by fingerprint |
| Sandboxed runtimes are immature with devices | gVisor's nvproxy has gaps, Kata's GPU support is a preview, and no source covers Neuron | Researcher pods fall back to runc with hardening. Candidate pods rely on having no network. |
| Agent tokens cost more than the device time | AMMO's three pull requests cost about $10,237 in tokens ([AMMO](https://arxiv.org/html/2612.15505)) | Token budgets per researcher, and the H.8 cost measurement before a larger campaign |
| The gateway falls behind the agents' API features | an agent feature fails through the gateway | Pin LiteLLM per release and run `ResearcherContract` live on each upgrade |
| Kueue's API changes between releases | a deprecated field | Pin the Kueue chart version, and render Kueue objects from one module |
| The relay's log channel loses a report | kubelet rotation, or a scheduler down for more than a day | Reports stay well under the rotation size, Jobs keep 24 hours after they finish, and a lost report reruns the stage |
| Demand for a neutral gate is weak | H.6's decision rule fails | Stop before the platform layers. The gap study puts confidence in the narrow gate at about 50%. |
