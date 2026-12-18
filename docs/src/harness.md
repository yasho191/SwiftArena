# Harness design

!!! warning "Status: approved, being built"
    This page is SwiftArena's new direction, and the owner approved it. H.0, H.1,
    and H.2 are done. Nothing after H.2 is built yet. Outside facts link to pages
    opened on 2026-12-15 and 2026-12-16. A claim marked "unverified" was not
    checked against a source. Numbers in the [worked example](#worked-example)
    are illustrative, not measured.

SwiftArena is a self-hostable harness for inference optimization research. AI
researchers propose optimizations, the harness runs them as experiments on real
hardware, and verified wins move toward production. It runs on Amazon EKS as a
control plane and a data plane. The control plane is the API and UI, the
scheduler, the evaluator service, the model gateway, and the stores: one
DynamoDB table and one S3 bucket. Models come from Amazon Bedrock. The data plane is researcher sessions and stage
pods on EC2 GPU and Trainium nodes. The first releases run on AWS only. Other
clouds and on-premises clusters come later, behind the same connector families.
The [architecture](architecture.md) shows it in diagrams.

An experiment's life is one path. A researcher proposes it, the scheduler
creates a model deployment and an evaluator for each stage, the evaluator
benchmarks the model and uploads its report to S3, and the report's arrival
completes the stage ([lifecycle](#lifecycle)).

The harness has four parts that work together: campaigns that
fix what is being optimized, researchers that propose changes, a scheduler and
workers that run experiments on real hardware, and the evaluators, which decide what
counts. The evaluators are built first, because every other part depends on
trusting their verdicts.

The plan is to build the gate first and keep the control plane thin. The
existing [design](design.md) describes the core that this design reuses.

## Summary

1. **The evaluators come first, as a command.** `swiftarena gate run` judges one candidate on one NVIDIA machine. It is validated on three open vLLM "[Perf]" pull requests before any scheduler, Kueue, UI, or Helm work starts.
2. **The evaluators run a ladder of stages with early exit:** `static`, `correctness`, `micro`, `integration`, `e2e`, `attribution`, and `confirm`. `promotion` comes later. A stage whose measurement the candidate can tamper with can reject a candidate, but it can never accept one.
3. **Every task ends by writing one report object to S3.** For an engine stage, a trusted evaluator pod measures the model deployment and uploads its report through a presigned URL that the API issues for exactly that key. An S3 event reaches the scheduler through SQS, and listing finds any event that goes missing. Pods that run candidate code have no egress and hold no credentials ([results in S3](#results)).
4. **The evaluators measure two axes, accuracy and performance, on datasets each campaign selects.** It runs as benchmark pods, verifies only when both axes pass, and ships default datasets for generic optimizations ([datasets](#datasets), [two axes](#two-axes)).
5. **Baseline and candidate alternate on the same device, in one model deployment, on a tainted benchmark node.** Each engine stage is one JobSet of two pods, the engine and its evaluator, which Kueue admits as one workload. Nothing compares runs across nodes.
6. **Researchers are existing coding agents, and users bring their own plugins.** A plugin is a directory in the Claude Code plugin layout, holding skills, subagents, commands, hooks, and local MCP servers. Each `Researcher` loads it through its agent's own mechanism. SwiftArena ships one optimization plugin of its own, the SwiftArena harness plugin, which campaigns opt into and which is on by default for campaigns on the default datasets. The platform orchestrates everything else: sessions on devices, budgets and deadlines, the model gateway to Amazon Bedrock that meters every call, verification, and the leaderboard. Researchers collaborate through a shared notebook, experiment lineage, and a leaderboard that the evaluators generate.
7. **No new authentication is invented.** People log in through OIDC, from Amazon Cognito or the owner's own provider. Machines use client-credential tokens from the same provider. Worker pods prove who they are with Kubernetes pod-bound service-account tokens. Control-plane components reach AWS through EKS Pod Identity, and data-plane pods hold no AWS credentials.
8. **AWS first.** EKS, S3, SQS, DynamoDB, Bedrock, ECR, and EC2 P5, P5e, P5en, P6-B200, G6e, and Trn2 instances, deployed with Terraform and one Helm chart. One EC2 GPU instance runs the same evaluators without Kubernetes.
9. **The repository is pruned.** `swiftarena.annotate`, the RL reward docs, and the Modal and Fargate sandboxes are deleted, and the commit before the prune is tagged. Specs, connector families, retries, `DockerSandbox`, and the serving gates stay. The model backends go too: the gates call the engine over HTTP, and [AIPerf](https://github.com/ai-dynamo/aiperf) runs the benchmarks and the accuracy evals.

!!! note "What the fact check changed in the brief"
    - **MinIO.** The MinIO community repository is archived, says "THIS REPOSITORY IS NO LONGER MAINTAINED", and no longer ships binaries ([minio/minio](https://github.com/minio/minio)). The first releases use Amazon S3 and bundle no object store.
    - **Strands Agents SDK.** `strands-agents/sdk-python` now redirects to [strands-agents/harness-sdk](https://github.com/strands-agents/harness-sdk), a monorepo whose Python SDK lives under `strands-py/`.
    - **Neuron resources.** The device plugin registers two resources, `aws.amazon.com/neuron` for whole devices and `aws.amazon.com/neuroncore` for cores ([device plugin](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/deploy/includes/k8s-neuron-device-plugin.html)). `aws.amazon.com/neurondevice` is not one of them.
    - **vLLM on Neuron.** [vllm-neuron](https://github.com/vllm-project/vllm-neuron) no longer depends on NxD Inference, from its 0.21.0 release. Its latest release pairs with vLLM 0.32.0 and Neuron 2.34.
    - **Neuron profiler.** `neuron-profile` is retired from Neuron 2.30. Neuron Explorer replaces it ([Neuron Explorer](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/tools/neuron-explorer/index.html)).
    - **OpenHands.** Its docs say "The OpenHands CLI is no longer actively maintained" ([headless mode](https://docs.openhands.dev/usage/how-to/headless-mode)). It moves out of the first set of researchers.
    - **Hyperloom does run on Kubernetes**, as one Job and one pod per session, without a Helm chart ([operations](https://github.com/AMD-AGI/Hyperloom/blob/main/docs/reference/operations.md)).

## What we build and what we don't {#scope}

| Build | Reuse | Don't build |
|---|---|---|
| The evaluators: a versioned protocol of stages, each with a written procedure and a report | AIPerf for serving benchmarks and accuracy evals, vLLM for the engine, Kueue for queues, JobSet for an engine and its evaluator, DynamoDB for state, Amazon Bedrock for the researchers' models | Agents of our own. Existing coding agents and evolutionary searches are the proposers. |
| The campaign model: goals registered before any candidate runs, budgets, lineage, the notebook, and the leaderboard | The anti-cheat checks of KernelBench, robust-kbench, and GPU MODE's evaluator | A formal verifier. Volta and Faial are called where they apply. |
| A scheduler that turns campaigns into JobSets and Jobs, enforces budgets, and converges after crashes | The no-network sandbox rules, the deploy gates, fingerprinted specs, and contract suites from the [core](design.md#core) | A Kubernetes operator or custom resources, until the [conditions in Decisions](#decisions) hold |
| Connector families for executors, hardware targets, researchers, engine builders, artifact stores, and state stores | FlashInfer-Bench's trace format for kernel workloads, and AIPerf's seeded synthetic traffic for request workloads | Volcano, KubeRay, or LeaderWorkerSet in the first release |
| A Helm chart, Terraform for the AWS side, and a single-machine path | The NVIDIA GPU Operator and the Neuron device plugin, as prerequisites. The community terraform-aws-modules for the AWS side. | Engine rewrites as a candidate class, before the simpler classes work |
| The SwiftArena harness plugin: skills and tools that researchers use to optimize | Strands Box for per-action policy inside researcher pods, behind a flag | Support for other clouds and on-premises clusters, in the first releases |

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
and shared by several teams on one cluster, with evaluators whose rules are published, and never
change once a campaign names them.
The code is not the moat, because AMD, AWS, or vLLM could write it. Neutrality,
a protocol that reviewers learn to trust, and a record of public reports on real
pull requests are the moat. Defensibility is this direction's weak point, so
the roadmap puts public reports before platform work.

## The existing core: kept, adapted, and deleted {#prune}

H.0 deletes the RL reward layer and tags the commit before it as `v0.2-rl`.
Everything else is listed here.

| Piece | Verdict | What changes |
|---|---|---|
| `ComponentSpec`, `build`, `spec_of`, fingerprints (`swiftarena/components.py`) | Keep, adapt | Targets, researchers, builders, and executors are components built from specs, and fingerprints key tasks and reports. `build` resolves any import path (`components.py:75`), so specs that arrive through the API may name only registry entries. H.1 added that mode, `build(spec, registry_only=True)`. |
| `BUILTINS` | Keep, edit | Drop the annotate and `jsonl` entries (`components.py:12-13`, `:18-19`, `:21`, `:24-25`, `:30`), and the `fargate_sandbox` and `modal_sandbox` entries (`:16`, `:22`). Add the harness names. |
| Connector families: abstract bases, fixed templates, contract suites | Keep | The rules in [Connectors](design.md#connectors) apply unchanged to the five new families. |
| `RetryPolicy`, `PerLoop` (`swiftarena/connectors.py`) | Keep unchanged | `RetryPolicy` paces task retries and API calls. `PerLoop` holds the Kubernetes, HTTP, S3, and SQS clients in the control plane, and the HTTP client in workers. |
| Error tree (`swiftarena/errors.py`) | Keep | Sandbox errors stay. The backend errors went with the backends. Task errors join the tree in H.1. |
| `swiftarena/types.py` | Keep | Only `JsonDict` is left. `Usage`, `Message`, `TextPart`, and `Output` went with the backends, and `Item` and `Completion` with the sources and annotate. A `Session` records its own token counts (H.1). |
| `swiftarena.sources` and `SourceContract` | Delete | No harness caller |
| `Sandbox` family: the base, `SandboxContract`, `DockerSandbox`, `ScriptedSandbox` | Keep, with no first-release caller | Its rules move into the `Executor` template: images pinned by digest, no network for candidate code, results collected from outside the job, timeouts reported as results, and teardown on every path. Three things don't fit a GPU Job. `Limits` has no device field (`sandboxes/base.py:20-30`). `run` holds a job inside one coroutine and destroys the session when the coroutine ends, so a restarted control plane can't reattach to it (`sandboxes/base.py:149-181`). And "no network, always" can't serve researcher pods, which must reach the API. |
| `ModalSandbox`, `FargateSandbox`, `infra/aws/`, the `aws` and `modal` extras, the `sandbox-modal` and `sandbox-fargate` live jobs | Delete | The owner chose to delete them in H.0. Nothing in this plan calls them, and Fargate has no GPU. Tagged as `v0.2-rl` |
| `DeployTarget`, `ComposeTarget`, the gates (`swiftarena/serving/base.py`) | Keep, adapt | `probe`, the keyed structured call, is already public (`serving/base.py:257`), and the `integration` stage's evaluator calls it against the engine pod. The anonymous-refusal check is still private (`serving/base.py:223`) and becomes public the same way. `deploy` isn't used by the evaluators, because the executor owns the engine's pod. `ComposeTarget` keeps serving models locally. |
| `ModelEntry`, `infra/models.yaml` | Keep for Compose, not used by the evaluators | `Engine` allows only `vllm` and `ollama`, and `ModelEntry` names a GPU as a string, with no engine pin, no serving flags, and no Neuron device (`serving/records.py`). The evaluators use the campaign's `Target` and its `Engine` instead. The 80% bench floor compares against a recorded number, not a paired baseline (`serving/base.py:36`, `:322-353`). |
| `bench`, the AIPerf adapter (`swiftarena/serving/bench.py`) | Adapt to the campaign's workload | Keep the child process, the process-group stop, the key passed in the environment, and export parsing (`bench.py:42-81`, `:173-187`). Replace the fixed 8-request synthetic workload (`bench.py:20-24`, `:99-135`) with the campaign's input and output lengths at each load point the goal asks for. Return per-request samples from `profile_export.jsonl`, not only the summary's mean throughput and median latencies (`bench.py:28-35`). The config follows AIPerf 0.15.0, the current release ([PyPI](https://pypi.org/project/aiperf/)). |
| `LiteLLMBackend`, LiteLLM, the provider contract suite | Delete | The contract gate's one structured call is now `probe`, a single HTTP request, and the `integration` stage calls the same function. Researchers reach models through the [gateway](#gateway), so nothing else calls a hosted model. |
| `RecordStore`, `RunDirectory` (in `swiftarena.annotate`) | Delete the code, keep the ideas | Create-if-absent by temp file and hard link becomes `FileArtifactStore`. The fingerprint conflict check becomes the campaign fingerprint check. Skip-what-is-done resume becomes task ids derived from input fingerprints. DynamoDB's conditional writes replace the group commit. |
| `swiftarena.annotate`, `tests/annotate/`, `scripts/bench_runner.py` | Delete | Tagged as `v0.2-rl` |
| Docs: judges and datasets guides, the annotate and sources reference pages, the RL parts of design, roadmap, index, and README | Delete or rewrite | The two research pages stay as the record of the decision. |
| `scripts/check_docs.py`, `tests/test_layering.py` | Adapt | Drop the annotate `__all__`. The layering test then checks that the core never imports the packages above it, and that those packages import only packages ranked below them. |

## Domain model {#domain-model}

### The campaign layout

A campaign's data lives in S3, under `campaigns/<campaign>/`. That prefix is the
campaign's shared space: people, researchers, and the evaluators all read the
same tree, and every result lands there as it happens. What researchers must
not see lives under `evaluators/<campaign>/`. DynamoDB holds only the state that
coordinates work: tasks, leases, budget counters, experiment numbers, session
keys, and the scheduler's lock ([state](#state)).

```text
campaigns/<campaign>/            the shared space: everyone in the campaign reads it
  campaign.yaml                  model, goal (the SLO), workload, hardware, engine, researchers, evaluator, budget
  baseline/<target>/             pinned engine, noise bar, profile
  datasets/<name>.yaml           each selected dataset, pinned, and its dev split
  researchers/<id>.yaml          one Researcher spec each
  experiments/EXP-<n>/
    record.json                  the candidate, lineage, and fingerprints, written once at submission
    proposal.md                  the hypothesis and the predicted gain
    verdicts/<target>.json       the outcome on one target, written once by the evaluator service
  fingerprints/<fingerprint>     the experiment that first submitted a candidate, for the duplicate rule
  results/<experiment>/<target>/<stage>/<task>/<epoch>/report.json   every stage report
  notebook/<time>-<id>.md        findings from researchers, people, and the evaluators
  leaderboard.json               generated from verdicts only
  playground/<researcher>/       scratch results from sessions; they never count
evaluators/<campaign>/              evaluator-only
  evaluator/                     held-out splits, hidden prompts, references, and seeds
  evidence/<experiment>/<target>/<stage>/<task>/<epoch>/<name>       each report's detail
artifacts/sha256/<hex>           content-addressed candidate files and plugins, shared across campaigns
weights/                         staged model weights
```

| Path | Written by | Read by |
|---|---|---|
| `campaign.yaml`, `researchers/`, `datasets/` | People, through the API. The evaluators write the dev splits. | Everyone in the campaign |
| `baseline/<target>/` | The evaluators | Everyone in the campaign |
| `experiments/`, `fingerprints/` | The API at submission; the evaluator service writes verdicts | Everyone in the campaign |
| `results/` | Stage tasks, through upload URLs or the task socket | Everyone in the campaign. A report holds its stage's `summary`; its `detail` is evidence. |
| `notebook/` | Researchers, people, and the evaluators, through the API | Everyone in the campaign |
| `leaderboard.json` | The evaluator service, after each verdict | Everyone in the campaign |
| `playground/` | The researcher's own session | That researcher and people |
| `evaluators/` | The evaluator service and evaluator pods | The evaluator service and evaluator pods only |
| `artifacts/` | The API, by content digest | Everyone whose campaign cites the digest |

- **The tree is append-only.** Every object is created with `If-None-Match: *`, so it is written once and a repeat gets 412 ([conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)). The two exceptions, `campaign.yaml` and `leaderboard.json`, each have one writer, which replaces them with `If-Match` on the ETag it read, so a concurrent writer fails instead of overwriting.
- **The duplicate rule is a create.** At submission the API creates `fingerprints/<fingerprint>` holding the new experiment's id. A 412 means an earlier experiment holds that fingerprint, and the object names it.
- **Status comes from tasks and verdicts.** An experiment's progress is its open tasks in DynamoDB, and its outcome is its verdict object. The API joins the two.
- **Who reads what.** People read the tree with their own IAM role, which grants `s3:GetObject` on their team's campaigns. Researcher pods hold no AWS credentials, so they read through the API, which serves the tree's read routes and never `evaluators/`. The bucket policy denies `evaluators/*` to every role but the evaluator service's, the API's, and the scheduler's.
- **Hidden means the test material.** The leaderboard, verdicts, and report summaries are shared. The held-out splits, references, probes, and each report's detail are not: a researcher that could read them could special-case them, and the verdicts would mean nothing ([visibility](#visibility)).

`swiftarena campaign export` copies `campaigns/<campaign>/` to a directory, so a
campaign can be read and audited without the platform. Locally,
`FileArtifactStore` keeps the same layout in a directory.

### Datasets {#datasets}

Every campaign fixes, before it starts, what the evaluators measure every
candidate on:

| Kind | Feeds | Examples |
|---|---|---|
| Accuracy evals, from datasets | the accuracy axis: does the engine still answer correctly? | GSM8K, MMLU-Pro, MATH-500, or the owner's own labeled set |
| The workload | the performance axis: requests of a fixed input and output length, which AIPerf generates at each load point the goal asks for | 1,024 input and 256 output tokens |

A dataset is a Hugging Face dataset at a pinned commit, as the model is a
Hugging Face model at one. An owner's private eval is a private Hugging Face
dataset, which the staging task fetches with the deployment's Hugging Face
token. Uploads and other sources come later.

**A campaign names one evaluator.** An evaluator has a name and two parts:
`accuracy`, a dataset and the most a candidate's score may drop below the
baseline's, and `perf`, the least a candidate must gain for its optimization to
count. Anyone may create one through the API (`POST /v1/evaluators`), but an
evaluator never changes once made, so a campaign's rules can't change under it;
to change the rules, create another. One that no campaign names may be deleted.
The built-in `default` judges GSM8K within 2 points and needs a 3% gain; a campaign
that names no evaluator gets it.

The dataset is one of AIPerf's accuracy benchmarks. Each fixes its Hugging Face
dataset, split, prompt, few-shot count, and grader, so scores stay comparable with
the published references, as lm-evaluation-harness tasks do. An evaluator can't
bring its own dataset or change a benchmark's settings. AIPerf's `aime`, `aime24`,
`aime25`, and `gpqa_diamond` are left out: with 30 to 198 problems, they can't
detect a one-point drop. So is `lcb_codegeneration`, which runs its dataset's
loading script and the model's code. The choices:

| Benchmark | What it catches | Source and license |
|---|---|---|
| `gsm8k`, 1,319 problems, the default | Multi-step arithmetic flips on small numeric errors. A kernel that "agreed with the reference to 99.8% bitwise still flipped nearly all GSM8K answers" ([AMMO](https://arxiv.org/html/2612.15505)). | [`openai/gsm8k`](https://huggingface.co/datasets/openai/gsm8k), MIT |
| `mmlu_pro`, 12,032 problems | Questions across 14 subjects with up to 10 options, answered with chain of thought, so it reaches knowledge and reasoning beyond arithmetic ([AIPerf](https://github.com/ai-dynamo/aiperf/blob/main/docs/accuracy/accuracy-benchmarking.md#mmlu-pro)) | [`TIGER-Lab/MMLU-Pro`](https://huggingface.co/datasets/TIGER-Lab/MMLU-Pro), MIT |
| `math_500`, 500 problems | Competition math with long worked solutions, so errors that grow with output length show | [`HuggingFaceH4/MATH-500`](https://huggingface.co/datasets/HuggingFaceH4/MATH-500). Its card names no license. It is a subset of MATH from [openai/prm800k](https://github.com/openai/prm800k), which is MIT, as is [MATH](https://github.com/hendrycks/math). |
| `mmlu`, 14,042 problems | Knowledge across 57 subjects, answered with one letter | [`lighteval/mmlu`](https://huggingface.co/datasets/lighteval/mmlu), MIT |
| `hellaswag`, 10,042 problems | Commonsense sentence completion | [`Rowan/hellaswag`](https://huggingface.co/datasets/Rowan/hellaswag). Neither its card nor [its repository](https://github.com/rowanz/hellaswag) names a license. |
| `bigbench`, 27 BIG-Bench Hard subtasks | Multi-step reasoning across varied formats | [`lukaemon/bbh`](https://huggingface.co/datasets/lukaemon/bbh). Its card names no license; [BIG-Bench Hard](https://github.com/suzgunmirac/BIG-Bench-Hard) is MIT. |

The workload has no default: every campaign names its input and output
lengths, and how many requests each load point measures. The load comes from
the goal: a concurrency sweep, read against the SLOs of a latency goal or for
the peak of a throughput goal ([e2e](#e2e)). AIPerf generates
the prompts, sampled from a Shakespeare corpus to the input length
([synthetic data](https://github.com/ai-dynamo/aiperf/blob/main/docs/tutorials/synthetic-dataset.md)),
with `--isl` and `--osl` and no spread, so every request has exactly those
lengths, `--concurrency` or `--request-rate` for the load, and `--request-count` for each point. The workload's
seed goes to `--random-seed`, which makes "synthetic prompts, sampling,
delays, and other random operations reproducible across runs"
([CLI](https://github.com/ai-dynamo/aiperf/blob/main/docs/cli-options.md)), so
both sides of a comparison get the same traffic. A campaign that needs another
traffic shape, such as long prompts with short answers, runs as another
campaign.

There is no default long-context accuracy eval. AIPerf has no long-context
benchmark and no IFEval, so RULER and IFEval left the set when AIPerf replaced
lm-evaluation-harness ([open questions](#open-questions)).

**Dev and held-out splits.** At campaign start the evaluators split each accuracy
eval with a secret seed. Researchers can read and run the dev split in the
playground with `swiftarena lab eval`. Verdicts use only the held-out split,
which lives under `evaluator/` with audience `evaluator` and never changes during
the campaign, so every experiment is judged on the same items.

**Public datasets are public.** A researcher's model has probably seen GSM8K,
and a candidate could special-case prompts it recognizes. So a score is bounded
from both sides: one that drops more than its evaluator's `max_drop` fails, and one
significantly above the baseline's, beyond the baseline's own A/A spread, is
`held` for a person, since an engine change that makes a model know more is
more likely gaming than a gain. Fidelity probes mixed into the performance
replay keep the engine from telling evaluation traffic apart ([two axes](#two-axes)).

### Records

Every record is a frozen pydantic model, parsed at the API boundary. Ids are
branded strings, so an experiment id can't be passed where a task id belongs.

```pyi
CampaignId = NewType("CampaignId", str)       # "cmp-<ulid>"
ExperimentId = NewType("ExperimentId", str)   # "EXP-17", unique within a campaign
ResearcherId = NewType("ResearcherId", str)   # the file name under researchers/
SessionId = NewType("SessionId", str)
TaskId = NewType("TaskId", str)
TargetName = NewType("TargetName", str)       # the hardware's name, such as "h100"
Digest = NewType("Digest", str)               # "sha256:<64 hex digits>"

Audience = Literal["campaign", "evaluator"]     # "evaluator" never reaches a researcher

class ArtifactRef(BaseModel):                 # one object in the ArtifactStore
    digest: Digest                            # content address; the object key derives from it
    size: int
    media_type: str
    audience: Audience
    key: str | None = None                    # set for a task's evidence, under evaluators/<campaign>/evidence/; see Results in S3

class ModelRef(BaseModel):                    # served in the precision its weights are stored in
    repo: str                                 # Hugging Face repo, such as "meta-llama/Llama-3.1-8B-Instruct"
    revision: str                             # a commit hash, never a branch

LatencyMetric = Literal["ttft_p50_ms", "ttft_p99_ms", "itl_p50_ms", "itl_p99_ms", "latency_p99_ms"]

class HuggingFaceDataset(BaseModel):          # a Hugging Face dataset, pinned; its card records its license
    source: Literal["huggingface"] = "huggingface"
    repo: str                                 # "openai/gsm8k"; owner/name
    revision: str                             # a commit hash, never a branch

DatasetRef = HuggingFaceDataset               # later a union chosen by `source`; a missing source stays "huggingface"

class Split(BaseModel):                       # fixed at campaign start
    seed_digest: Digest                       # the secret seed's hash; the seed is evaluator-only
    dev: ArtifactRef                          # audience "campaign"
    held_out: ArtifactRef                     # audience "evaluator"; verdicts use only this

class AccuracyEval(BaseModel):                # one eval, as the evaluators run it through AIPerf's accuracy mode
    dataset: DatasetRef
    benchmark: str                            # the AIPerf benchmark, such as "gsm8k", "mmlu_pro", or "math_500"
    split: Split | None = None                # set when the campaign starts

class LatencyGoal(BaseModel):                 # online serving: keep latency within these; serve as much as possible
    kind: Literal["latency"]
    slos: dict[LatencyMetric, float]          # at least one, in ms, such as {"ttft_p99_ms": 500, "itl_p99_ms": 50}
    concurrencies: list[int] = [1, 2, 4, 8, 16, 32, 64, 128, 256]   # the sweep's levels, rising
    # measured: capacity, the throughput where the first SLO breaks

class ThroughputGoal(BaseModel):              # offline or batch serving: as many output tokens per second as possible
    kind: Literal["throughput"]
    concurrencies: list[int] = [1, 2, 4, 8, 16, 32, 64, 128, 256]   # the sweep's levels, rising
    # measured: the peak output tokens per second across the sweep; latency doesn't count

Goal = LatencyGoal | ThroughputGoal           # the campaign's goal, chosen by `kind`; both rank by $ per 1M output tokens

AccuracyDataset = Literal["gsm8k", "math_500", "mmlu", "mmlu_pro", "hellaswag", "bigbench"]

class AccuracyRule(BaseModel):
    dataset: AccuracyDataset                  # the AIPerf benchmark every candidate runs
    max_drop: float                           # absolute: 0.01 lets a candidate score 1 point below the baseline

class PerfRule(BaseModel):
    min_effect: float                         # relative: 0.03 needs a gain of at least 3% over the baseline

class Evaluator(BaseModel):                   # POST /v1/evaluators; never changes once made
    name: str                                 # unique, such as "default" or "strict"
    accuracy: AccuracyRule
    perf: PerfRule

MAX_BLOCKS = 8                                # paired runs stop by this many ABBA blocks, for every evaluator

class Workload(BaseModel):                    # the shape of every request; the goal decides the load
    input_tokens: int                         # every prompt's length, --isl
    output_tokens: int                        # every response's length, --osl
    seed: int = 0                             # --random-seed, the same prompts for both sides
    warmup_requests: int = 100                # run before each load point, measured by nothing
    requests_per_point: int = 1000            # at least 100: each load point's measured requests

AcceleratorType = Literal["A10G", "L4", "L40S", "A100", "H100", "H200", "B200", "Trainium", "Trainium2", "Inferentia2"]

class Hardware(BaseModel):                    # what candidates run on; every candidate uses the same
    accelerator: AcceleratorType              # "H100"; names the maker, and labels report keys and the leaderboard as "h100"
    instance: str                             # the EC2 instance type, such as "p5.48xlarge"; its family must carry that maker
    accelerators: int = 1                     # how many of the instance's accelerators one engine uses
    usd_per_hour: Decimal                     # what those accelerators cost: instance price x accelerators / instance total

class Engine(BaseModel):                      # the pinned baseline, run at its own defaults
    kind: Literal["vllm", "vllm-neuron"]      # vllm on NVIDIA accelerators, vllm-neuron on Neuron ones
    image: str                                # pinned by digest, from any registry, such as Docker Hub or ECR
    # no flags and no environment: candidates change those; the baseline is the engine as released.
    # Its source commit is read from the image when the baseline is measured: Baseline.engine_commit

class Researcher(BaseModel):                  # one coding agent; its id is researcher-<n>, in list order
    agent: Literal["claude-code", "codex"]
    model: str                                # a Bedrock model id or inference profile the gateway allows
    instructions: str                         # what it is responsible for, such as "owns the MoE kernels"
    usd: Decimal                              # what its sessions may spend on models; required

class Budget(BaseModel):                      # model spend has no campaign total: each researcher has its cap
    device_hours: float                       # the whole campaign, on its one target
    deadline: datetime | None = None

PluginChoice = PluginRef | Literal["swiftarena", "none"]

class Campaign(BaseModel):                    # campaign.yaml, with its id
    id: CampaignId
    team: TeamId                              # owns the campaign; roles and access hang on it
    name: str
    model: ModelRef
    goal: Goal
    workload: Workload                        # one per campaign
    hardware: Hardware                        # one per campaign
    engine: Engine                            # one per campaign
    researchers: list[Researcher] = []        # empty when only outside proposers submit
    plugin: PluginChoice = "swiftarena"       # loaded by every researcher, after the built-in swiftarena-lab tools
    evaluator: str = "default"                # the name of the evaluator that judges it
    budget: Budget
    def fingerprint(self) -> str: ...         # everything above except id, team, name, and budget

CampaignState = Literal["draft", "baselining", "running", "paused", "stopping", "stopped", "finished"]
```

`evaluator` must name an evaluator that exists, and it is frozen with the rest of
the fingerprint when the campaign starts. Every stage report records the whole
evaluator that judged it.

A campaign has one piece of hardware and one baseline engine. The `Target`
connector (H.3) is built from the two records, and gives them device
resources, pools, and timing.

The baseline is what every candidate on one target is compared with:

```pyi
class NoiseBar(BaseModel):                    # from A/A runs: the baseline's capacity against itself
    device_uuid: str
    value: float                              # largest absolute relative difference in the last 5 A/A comparisons
    blocks: int                               # paired blocks per comparison, the same as a candidate's
    measured_at: datetime

class Baseline(BaseModel):                    # baseline/<target>/
    campaign: CampaignId
    target: TargetName
    engine: Engine
    engine_commit: str                        # the engine's git commit, read from the image; patches apply against it
    noise: list[NoiseBar]                     # one per benchmark device and metric
    profile: ArtifactRef                      # op shares of step time, per workload; audience "campaign"
    references: ArtifactRef                   # held-out prompts, greedy outputs, logprobs, eval scores; audience "evaluator"
    accuracy_noise: dict[str, float]          # per eval, from A/A runs: the baseline's disagreement with itself
    fingerprint: str                          # model, workload, engine, evaluator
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
    input_tokens: int                         # Bedrock's token counts, summed by the gateway
    output_tokens: int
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
    flags: dict[str, JsonValue] = {}          # over the engine's defaults; the baseline sets none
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
    diff: ArtifactRef                         # a git diff against the baseline's engine_commit
    ops: list[str] = []
    config: ConfigChange = ConfigChange()

Candidate = Annotated[ConfigCandidate | KernelCandidate | PatchCandidate, Field(discriminator="kind")]

Stage = Literal["static", "correctness", "micro", "integration", "e2e", "attribution", "confirm", "promotion"]
Outcome = Literal["duplicate", "rejected", "no_gain", "held", "verified", "errored", "cancelled", "promoted"]

class InProgress(BaseModel):  state: Literal["in_progress"]; stage: Stage; queued: bool
class Finished(BaseModel):    state: Literal["finished"]; outcome: Outcome; rule: str | None
                              original: ExperimentId | None = None   # set exactly for a duplicate: what it repeats

class Experiment(BaseModel):                  # experiments/EXP-<n>/record.json
    id: ExperimentId
    campaign: CampaignId
    researcher: ResearcherId | None           # None for an outside proposer
    session: SessionId | None
    parents: list[ExperimentId]               # lineage, across researchers
    proposal: str                             # proposal.md
    candidate: Candidate
    fingerprint: str                          # of the candidate's canonical JSON, artifact digests included
    status: Annotated[InProgress | Finished, Field(discriminator="state")]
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
    images: dict[str, str]                    # pod role and container name, such as "engine/engine", to image digest

class StageReport(BaseModel):                 # campaigns/<campaign>/results/<experiment>/<target>/<stage>/<task>/<epoch>/report.json
    experiment: ExperimentId
    target: TargetName
    stage: Stage
    evaluator: Evaluator                      # the evaluator that judged it, whole
    verdict: Verdict
    rule: str | None                          # the rule a failing candidate broke, such as "correctness.sentinel"
    trust: Literal["inside", "outside"]       # could the candidate's code touch the measurement?
    summary: dict[str, JsonValue]             # what researchers see
    detail: ArtifactRef                       # all evidence, under the task's evaluator-only evidence/ prefix; audience "evaluator"
    environment: RunEnvironment | None
    inputs: str                               # fingerprint of everything the stage read, hidden tests included
    task: TaskId

class Interval(BaseModel):  estimate: float; low: float; high: float    # 95%

class LeaderboardEntry(BaseModel):            # generated; nobody writes one
    campaign: CampaignId
    experiment: ExperimentId
    researcher: ResearcherId | None
    gain: Interval                            # relative improvement in throughput over the baseline
    output_tokens_per_s: Interval             # capacity within the SLOs, or the peak for a throughput goal
    usd_per_million_tokens: Interval          # hardware.usd_per_hour over that throughput; ranks the board, lowest first
    accuracy: dict[str, Interval]             # per eval: candidate minus baseline, on the held-out split
    confirmed_on: Literal["second device", "same device"]
    rank: int

class Finding(BaseModel):                     # one notebook entry; append-only
    id: str
    campaign: CampaignId
    author: ResearcherId | Literal["evaluator"] | str   # str is a person's login
    title: str
    body: str                                 # markdown
    cites: list[ExperimentId]
    created_at: datetime
```

Rules that follow from these records:

- **Registration before results.** A campaign's goal, workload, target, researchers, plugin, and evaluator freeze when it starts. Changing any of them makes a new campaign with a new fingerprint. A campaign that tests hundreds of candidates would otherwise promote some on noise alone.
- **Duplicates.** A candidate whose fingerprint matches an earlier experiment's in the same campaign becomes `duplicate`, and `Finished.original` names the first experiment with that fingerprint. No device time is spent on it.
- **Hashing.** The API hashes every candidate file at submission. Every report records the digest of the hidden inputs that judged it, so a report says exactly which tests it faced without showing them.

### Experiment status

Each experiment has one status, on its campaign's one target. Each stage is queued, then running.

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
  e2e --> rejected: an eval fails its mode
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

## The evaluators {#evaluators}

### Two axes: accuracy and performance {#two-axes}

The evaluators run as benchmark pods. Each engine stage deploys the model in an
`engine` pod, and a trusted `evaluator` pod on the same node drives the engine
and measures it. The evaluator service in the control plane holds the hidden data,
asks the scheduler for pods, and turns their reports into verdicts, because
`attribution` and `confirm` compare reports from different pods. Every measurement belongs to one of two axes, and a candidate is
`verified` only when both pass.

| Level | Accuracy: is the output still right? | Performance: is it faster? |
|---|---|---|
| Op | `correctness`: values against a float64 reference on hidden inputs | `micro`: interleaved timing at the trace's shapes |
| Engine | `integration`: greedy tokens and top-k logprobs against the baseline engine on held-out prompts, alone and in mixed batches, and a quick screen of each eval | none |
| Serving | `e2e`: every accuracy eval on its held-out split, and fidelity probes inside the replay | `e2e`: a concurrency sweep on the campaign's workload: capacity within a latency goal's SLOs, or a throughput goal's peak output tokens per second |
| Repeat | `confirm`: the evals again, on a second device | `confirm`: the replay again, on a second device |

The campaign's accuracy eval is judged by its evaluator's `accuracy`:

- **Non-inferiority.** The lower bound of the paired 95% interval of candidate minus baseline must stay above `-max_drop`, 2 points for the default evaluator, whose GSM8K is too small to resolve one. So a change that trades accuracy for speed on purpose, such as quantization or an fp8 KV cache, can win if it stays within the margin.
- **No unexplained gain.** A score significantly above the baseline's, beyond its A/A spread, holds the experiment for a person ([public datasets](#datasets)).
- **Fidelity is reported, not gating.** How often greedy outputs agree with the baseline's goes in every report, with the baseline's own A/A agreement beside it.

The accuracy statistics mirror the performance ones:

- **Paired by item.** Both sides answer the same held-out items. The interval comes from a paired bootstrap over items, and McNemar's exact test is the cross-check.
- **Noise from A/A runs.** The baseline against itself sets each eval's noise bar, as it does for performance.
- **Enough items.** The held-out split must be large enough that the interval's half-width is below half of `max_drop`. An evaluator whose dataset is too small to detect its own `max_drop` is refused when it is created; the thresholds come from the A/A runs in H.4.
- **One engine for both axes.** In each `e2e` turn the same engine process serves the evals and then the replay, so a candidate can't be fast for one and correct for the other.
- **Fidelity probes.** During each workload run, held-out prompts with greedy decoding make up about 1% of the requests, and their answers are compared with the baseline's turn. The whole run is at temperature 0, so a probe's sampling settings match the traffic around it, and the engine can't tell evaluation traffic from benchmark traffic. Mixing them in means the evaluator writes the workload as an AIPerf input file, fixed-length prompts generated from the seed with the probes among them, instead of AIPerf's own synthetic mode. Probes are then the only requests not at the workload's lengths. Whether an input file keeps the concurrency or rate and the fixed output length as the synthetic mode does is unverified and checked in H.4. This is our proposal.

The evals run through AIPerf's accuracy mode. `aiperf profile
--accuracy-benchmark <name>` sends the benchmark's prompts to the engine's chat
endpoint and grades every answer, alongside the performance profiling of the
same requests
([accuracy benchmarking](https://github.com/ai-dynamo/aiperf/blob/main/docs/accuracy/accuracy-benchmarking.md)).
Its choices include `gsm8k`, `mmlu_pro`, `math_500`, `gpqa_diamond`, `aime24`,
`mmlu`, `hellaswag`, `bigbench`, and `lcb_codegeneration`. Each graded answer
is one line of `accuracy_export.jsonl`, with the problem's stable
`conversation_id`, `passed`, `unparsed`, and the expected and extracted
answers, and `accuracy_results.csv` sums them per task. The evaluators join the
two sides' lines on `conversation_id`, so the paired bootstrap and McNemar's
test run per item, not on summary rates. Greedy decoding is set with
`--extra-inputs '{"temperature": 0}'`, because "most LLM servers default to
`temperature=1.0` when not specified". The eval runs also record each
request's latency, but the performance axis comes only from the workload
replays, because eval prompts aren't the campaign's traffic.

AIPerf's built-in benchmarks fetch their dataset from Hugging Face, and a
benchmark loader takes no revision and no list of items: its interface is
`load_problems(tasks, n_shots, enable_cot)`
([accuracy internals](https://github.com/ai-dynamo/aiperf/blob/main/docs/accuracy/accuracy_stubs.md)).
AIPerf's plugin system has `accuracy_benchmark` and `accuracy_grader`
categories ([plugins](https://github.com/ai-dynamo/aiperf/blob/main/docs/plugins/plugin-system.md)),
so the evaluators register each eval as a benchmark plugin of its own that loads
the pinned revision's split and grades with the built-in benchmark's grader. An
owner's private eval is a plugin of the same kind. Whether a plugin can reuse
a built-in benchmark's prompts exactly is checked in H.4.

### The ladder

| Stage | Question | Trust | Runs on | Ends the experiment when |
|---|---|---|---|---|
| `static` | Is the candidate well formed and within its class? | outside | compile pool, CPU, a `trusted` pod that runs no candidate code | the diff doesn't apply, touches a disallowed path, is too large, or calls a library where the class needs a custom kernel |
| `correctness` | Does each changed op compute the right values on hidden inputs? | inside | benchmark pool, whole device, a kernel pod with no network | any check in the [correctness protocol](#correctness) fails |
| `micro` | Is each changed op faster at the shapes the trace produces? | inside | benchmark pool, the same kernel pod as `correctness` | there is no speedup, or the largest gain the profile allows is below the campaign's minimum effect |
| `integration` | Does the engine with the candidate serve correct output? | outside | dev pool, whole device, an engine pod and its evaluator | batch invariance breaks, the eval's screen drops past the evaluator's `max_drop`, or the engine accepts an unkeyed request. How far served outputs diverge from the baseline's is reported. |
| `e2e` | Does it serve more requests within the SLOs on the workload, and stay as accurate on every eval, against the baseline on the same device? | outside | benchmark pool, whole device, exclusive node, an engine pod and its evaluator | an eval fails its mode. A capacity gain below the bar goes to `attribution`, then `no_gain`. |
| `attribution` | Does the measured gain match the gain the profile predicts? | outside | the evaluator service in the control plane, from earlier reports | the measured gain is above the bound the profile allows: `held` for a person |
| `confirm` | Do the gain and the accuracy repeat on fresh runs on a second device? | outside | benchmark pool, another node of the same device type, an engine pod and its evaluator | the gain doesn't clear the minimum effect again, or an eval fails |
| `promotion` | Does it hold on the owner's own serving stack? | outside | later: shadow or canary | later |

**Trust.** A stage is *inside* when the candidate's code runs in the process
that takes the measurement. A kernel can patch a timer, hide work on another
stream, or detect the test. So an inside stage can reject a candidate and can
stop it to save device time, but it can never accept one alone. Every path to
`verified` goes through `integration`, `e2e`, and `confirm`. In those stages a
trusted evaluator pod measures the engine from outside its process and its pod.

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
- The `static` pod runs `git apply --check` against the pinned engine source and refuses paths under tests, benchmarks, build files, or the evaluators' own code.
- It scans a kernel's source for calls that hand the op back to a library, such as `torch.matmul` or cuBLAS, when the class requires a custom kernel ([Wafer](https://www.wafer.ai/blog/reward-hacks-field-guide)).
- It flags obvious timer and profiler patching for the report. A flag here never passes a candidate, because static checks can't see what code does at run time.

### Correctness {#correctness}

`correctness` runs each changed op from the candidate, the baseline engine, and
a reference on the same inputs. The reference is the op's PyTorch path, such as
a CustomOp's native forward, evaluated in float64. A trusted runner process in
the kernel pod generates the inputs and the reference. The candidate runs in a
child process that the runner starts. The known ways a kernel games a benchmark become this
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

The `integration` stage's engine pod runs the engine with the candidate built in
by the target's `Builder`, and its evaluator pod talks to it over the engine
port. The evaluator:

1. waits until the engine lists the model;
2. requires 401 or 403 for unkeyed requests, using the existing anonymous-refusal gate, so a patch that turns off the engine's key check fails;
3. makes one keyed structured call with `probe`, the deploy gate's HTTP request;
4. sends hidden prompts with greedy decoding through AIPerf, as a `single_turn` input file with `--export-level raw`, which writes each response's text to `outputs.json` and the full request and response records to `profile_export_raw.jsonl` ([profile exports](https://github.com/ai-dynamo/aiperf/blob/main/docs/tutorials/working-with-profile-exports.md)), and compares the outputs and their top-k logprobs, requested through `--extra-inputs`, with the baseline's references, for the report: the agreement rate is fidelity, beside the baseline's own A/A agreement. AIPerf's docs don't mention logprobs, so whether the raw records keep them is unverified and checked in H.4;
5. sends the same prompts alone and inside mixed batches, and requires the same output;
6. screens each accuracy eval on 200 held-out items against the baseline's score. The screen can only reject, so a drop far past the margin ends the experiment before it uses a benchmark hour. The full evals run in `e2e`.

### End-to-end benchmark {#e2e}

`e2e` measures both axes on one engine pod, on one device. Each turn runs the
campaign's accuracy evals on their held-out splits, then load-tests the side
on the workload with AIPerf, against the candidate engine and the baseline
engine in turn. Every load point runs the workload's `warmup_requests`, which
no measurement uses, then its `requests_per_point`, so each percentile rests on
as many requests at every load. Every turn sweeps the goal's `concurrencies`,
the requests kept in flight, lowest first, and records throughput and every
latency metric at each level. What it reads off the sweep follows the goal:

- **A latency goal: capacity within the SLOs.** Capacity is the throughput at which the first SLO breaks, interpolated between the last level that meets every SLO and the first that doesn't, so it moves continuously, not in the grid's doubling steps. A sweep whose lowest level breaks an SLO, or whose highest meets them all, can't place the knee: the baseline's check fails it before any candidate runs, and the campaign needs another grid. The whole throughput-latency curve goes in the report, for both sides.
- **A throughput goal: the peak.** Throughput is the highest output tokens per second at any level, whatever the latency there. A sweep whose highest level is still its peak may not have found it: the baseline's check fails it before any candidate runs, and the campaign needs higher levels. Any request that fails, at any level, fails the side.

Both goals rank by cost per 1M output tokens: `hardware.usd_per_hour` over the throughput the turn read off.

AIPerf writes one line per request to
`profile_export.jsonl`, with its time to first token, inter-token latency,
latency, and token counts
([profile exports](https://github.com/ai-dynamo/aiperf/blob/main/docs/tutorials/working-with-profile-exports.md#per-request-records-jsonl)).
The SLO checks start from those lines, after the warmup's are dropped.
`vllm bench serve` stays available as a cross-check on the first runs, so a
measurement bug in one client shows as a disagreement with the other
([docs](https://docs.vllm.ai/en/latest/cli/bench/serve/)).

The protocol:

- **Same device, interleaved.** Runs alternate in ABBA blocks (baseline, candidate, candidate, baseline) on one device, so linear drift cancels. Same-model GPUs vary by 8% on average and up to 22% ([Sinha et al.](https://arxiv.org/abs/2208.11035)), so runs on different devices are never compared.
- **Fresh state each turn.** The engine container's first process is a trusted supervisor, and the candidate's engine process runs as a non-root user that can't bind the supervisor's control port ([interleaving](#interleaving)). Before each turn the supervisor ends every other process in the container, empties the writable scratch directory, and checks with the device's management library that no process holds the device. The baseline runs from the image's read-only engine tree. The candidate runs from a copy in scratch. A candidate can't leave a process, a file, or a poisoned compile cache behind for the baseline's turn.
- **Warmup excluded.** Each turn starts the engine, waits for readiness, and discards each load point's `warmup_requests`. Startup time is reported per side, so a candidate that doubles it shows.
- **CUDA graphs on**, because an apparent 2x fusion had "0.00 μs exposed on actual graph" in AMMO's study.
- **Statistics.** For each block, take the log ratio of the candidate's capacity to the baseline's. Report the mean ratio with a 95% t-interval over blocks, as a relative gain. A rank-sum test is the cross-check.
- **Stopping rule.** Run at least 3 blocks, which is 6 runs per side. Add blocks until the interval's half-width is below half the evaluator's `min_effect`, or until `MAX_BLOCKS`. With 5 runs or fewer per side, a result is "directional" ([AMMO](https://arxiv.org/html/2612.15505)) and can't advance.
- **Decision.** The gain clears the bar when the interval's lower bound exceeds both the evaluator's `min_effect` and the device's noise bar. The noise bar comes from A/A runs, baseline against baseline, with the same block count on the same device. The SLOs need no separate check: a capacity is by definition a rate at which every SLO holds.
- **Recorded with every run:** device UUID, clocks before and after, temperature, power, driver, image digests, and the engine's own metrics, such as batch size, KV-cache use, and preemptions.
- **Secondary, not gating:** the latency percentiles at the baseline's capacity for both sides, and a cold-start run.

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
| [Lachesis](https://p-b-p-b.github.io/blog/2026/lachesis-part-1/) | PTX, including Blackwell's TMA, mbarriers, clusters, and dense `tcgen05` MMAs | no race, fault, or hang, and an error bound against exact arithmetic, for every launch a kernel's contract admits | [builtin-pb/lachesis](https://github.com/builtin-pb/lachesis), Apache-2.0 |

ProofWright, KCert, and Gimlet's Z3 checker publish no code, so they can't be
reused today. The first formal tier is Faial's data-race check on CUDA kernels,
in H.15. Equivalence through Volta waits until a campaign shows it accepts
Triton's PTX output, which is unverified.

Lachesis proves kernels by hand. Each proof is written in Lean for one build
of one kernel, as an invariant on each line of its PTX, so a rebuild that
changes the PTX needs the proof repaired. The FlashAttention-4 proof is 321
files and about 34,000 lines, on top of about 69,000 lines of lemmas the
kernel proofs share. Its checker,
`evtchk`, searches small litmus tests; given a kernel's PTX it only decodes it,
reporting whether the model covers it. It refuses `wgmma`, function calls, and
sparse and block-scaled `tcgen05` MMAs, so Hopper's tensor-core kernels and the
MXFP8 and NVFP4 kernels are out of scope. So Lachesis can't judge an arbitrary
candidate, but a candidate can carry its own proof. Then `correctness` builds
the proof against a theorem statement the evaluators fix: `Prog.Safe` and a
realizable run for the PTX that the candidate's build produced, under the
contract and bound of the op it replaces. It also runs `#print axioms` and
accepts only Lean's standard axioms and those `native_decide` adds. Lean, not
the candidate's process, judges the proof, so unlike the numeric tests, a
passing proof is evidence the candidate can't forge. It runs
on the compile pool, needs 64 GB of memory, and the build takes about half an
hour ([Lachesis](https://github.com/builtin-pb/lachesis/blob/main/DETAILS.md)).

### What researchers see {#visibility}

Researchers see every experiment in their campaign: the proposal, the candidate,
and each report's `summary`, with the rule a failing candidate broke and the
public class of the failing case, such as "a shape above 4096 rows". They never
see hidden prompts, references, seeds, the `detail` artifact, or the logs of
candidate pods. Coding agents mine repository history and the filesystem for
answers when they can ([METR](https://metr.org/blog/2025-06-05-recent-reward-hacking/)),
so the engine source in a researcher's image ends at the pinned commit, and the
image holds none of the evaluators' code or data.

## Architecture {#architecture}

```mermaid
flowchart LR
  subgraph people["People and machines"]
    browser["Browser"]
    proposer["Outside proposers<br/>OpenEvolve, scripts"]
  end
  subgraph vpc["One AWS account and VPC, private subnets"]
    alb["Internal ALB<br/>or a port forward"]
    subgraph cp["Control plane: namespace swiftarena-system"]
      api["API and UI<br/>FastAPI, React"]
      sched["Scheduler<br/>reconciler, collector"]
      ref["Evaluator service"]
      gw["Model gateway<br/>Bedrock pass-through, metering"]
    end
    k8s["EKS API<br/>Kueue and JobSet"]
    subgraph dp["Data plane: one namespace per team"]
      subgraph dev["Dev pool, GPU"]
        rs["Researcher pods"]
        integ["integration JobSets<br/>engine and evaluator"]
      end
      subgraph bench["Benchmark pool, GPU, tainted"]
        meas["e2e and confirm JobSets<br/>engine and evaluator"]
        kern["Kernel pods<br/>runner and candidate"]
      end
      subgraph cpu["Compile pool, CPU"]
        st["Static pods"]
      end
    end
    ddb[("DynamoDB table<br/>campaigns, tasks, sessions")]
    s3[("S3 bucket<br/>results, evidence, artifacts")]
    sqs[["SQS queue<br/>report events"]]
  end
  models["Amazon Bedrock"]
  browser --> alb
  proposer --> alb
  alb --> api
  api --> ddb
  sched --> ddb
  ref --> ddb
  gw -->|"reserve and charge tokens"| ddb
  api -->|"artifacts"| s3
  sched --> k8s
  k8s --> rs
  k8s --> integ
  k8s --> meas
  k8s --> kern
  k8s --> st
  rs -->|"pull task, submit"| api
  rs -->|"model calls"| gw
  gw --> models
  integ -->|"PUT report"| s3
  meas -->|"PUT report"| s3
  st -->|"PUT report"| s3
  s3 -->|"ObjectCreated"| sqs
  sqs --> sched
  sched -->|"read runner logs"| k8s
  ref -->|"read reports"| s3
```

| From | To | What | How it authenticates |
|---|---|---|---|
| Browser | API | UI and API calls | OIDC login with Amazon Cognito or the owner's own provider, then a session cookie |
| Outside proposer or script | API | submit experiments, read reports | an OAuth client-credentials token from the same provider. A Cognito app client works. |
| Scheduler | EKS API | create, watch, and delete JobSets and Jobs; read kernel pods' runner logs; review tokens | its own service account, with namespaced roles |
| API, scheduler, evaluator service, staging task, gateway | S3, SQS, KMS, DynamoDB, Secrets Manager, Bedrock | what each one's role allows ([AWS roles](#aws-roles)) | EKS Pod Identity: one IAM role per service account |
| Researcher or trusted pod, the evaluator included | API | fetch its task, heartbeat, ask for an upload URL, submit experiments | a projected, pod-bound service-account token whose audience is the API |
| Evaluator or other trusted pod | S3, through the VPC's gateway endpoint | PUT one report or evidence object | the presigned URL's signature. The pod holds no AWS credential. |
| Evaluator | its own engine pod | the engine port and the supervisor's control port | NetworkPolicy admits only that evaluator. Engine requests carry the task's engine key. |
| Researcher pod | Model gateway | model calls, in Bedrock's own request format | a session key that the API issued for that session, sent as a bearer token ([gateway](#gateway)) |
| Model gateway | Amazon Bedrock, through its VPC interface endpoint | the same calls, signed again | the gateway's own role. No provider key exists anywhere. |
| S3 | SQS | one event per new report | the queue's access policy, which admits only this bucket |
| Engine pod, kernel pod | nothing | | no egress. A kernel pod has no network at all. |

One connection goes into a running pod: an evaluator's, into its own engine
pod. Every other pod pulls its task from the API and pushes its report to S3
through a presigned URL. A kernel pod has no network, so it leaves its report in
its runner's log, and the scheduler's collector uploads it the same way.

### The experiment lifecycle {#lifecycle}

The owner's words set the path: the agent proposes an experiment, the
experiment gets scheduled, the scheduler creates a model deployment, the
evaluator benchmarks the model and reports back the results, and the results
arriving in blob storage mark the experiment's progress. For one engine stage:

1. A researcher, or an outside proposer, submits a candidate through the API. The API hashes the files, stores them under `artifacts/`, and writes the experiment's `record.json` into the campaign's S3 tree.
2. The scheduler creates the stage's task and renders it as one JobSet with two replicated jobs: `engine`, the model deployment, and `evaluator` ([one JobSet per engine stage](#jobset)). Kueue admits the JobSet as one workload.
3. The engine pod starts the supervisor on the device. The evaluator pod starts on the same node and runs the stage against the engine: ABBA turns, accuracy evals, AIPerf replays, fidelity probes, and the security gates.
4. The evaluator asks the API for a presigned PUT URL for the stage's report key, with its pod-bound token and its lease epoch. It uploads `report.json`, and any large evidence under the evaluators' `evidence/` prefix, with `If-None-Match: *`.
5. S3 sends an `ObjectCreated` event to an SQS queue. The scheduler receives it, records the report once, marks the task `done`, and deletes the JobSet.
6. The evaluator service reads the report, turns it into the stage's verdict, and asks for the next stage or finishes the experiment.

```mermaid
sequenceDiagram
  participant R as Researcher
  participant A as API
  participant S as Scheduler
  participant K as EKS and Kueue
  participant E as engine pod
  participant V as evaluator pod
  participant B as S3
  participant Q as SQS
  participant F as Evaluator service
  R->>A: submit a candidate
  A->>S: experiment recorded in DynamoDB
  S->>K: one JobSet, engine and evaluator
  K->>E: admit, start the model deployment
  K->>V: start on the same node
  V->>E: baseline and candidate turns, both axes
  V->>A: upload URL for the report key, with the lease epoch
  A-->>V: presigned PUT, valid 15 minutes
  V->>B: PUT report.json, If-None-Match *
  B->>Q: ObjectCreated
  Q->>S: event
  S->>S: record once, task done, delete the JobSet
  F->>B: read the report
  F->>S: verdict, then the next stage
```

Every other task kind completes the same way. A `static`, `baseline`, or
`stage-data` pod uploads its own report. A kernel pod prints its report as one
framed stdout line, and the scheduler's collector reads the line through the
Kubernetes API and uploads it under the same key layout, through a presigned
URL from the API like any other uploader. A researcher session uploads a session
report when it ends. Every task, of every kind, is done when its report object
exists.

### Pod classes {#pod-classes}

| Class | Runs | Network | Credential | Inputs | Outputs |
|---|---|---|---|---|---|
| `researcher` | a coding agent's session | egress to the API and the gateway only | pod-bound token; gateway key | the API | the API, and a session report through a presigned PUT |
| `trusted` | the evaluator, `static`, baseline profiling, reference generation, data staging | egress to the API and S3 only. The evaluator also reaches its engine pod, and data staging also gets HTTPS egress to fetch weights. | pod-bound token. No AWS credential, except the staging task's role. | the API, and read-only subpaths of the data volume | a report object in S3, through a presigned PUT |
| `candidate` | the engine pod and the kernel pod | engine pod: no egress, and ingress only from its evaluator. Kernel pod: none. | none | the pinned image, a per-task Secret of at most 1 MiB, and a read-only data volume | engine pod: none, since its evaluator measures it. Kernel pod: the runner's framed stdout line. |

| Pod | Class | Task kinds | Where it runs | What runs in it |
|---|---|---|---|---|
| engine | `candidate` | `integration`, `e2e`, `confirm`, `aa` | the dev pool for `integration`, the benchmark pool otherwise, on whole GPUs | the supervisor as PID 1, which alternates baseline and candidate engine processes |
| evaluator | `trusted` | the same | its engine's node, by pod affinity, on CPU cores the engine doesn't use | AIPerf for the evals and the replays, the fidelity probes, the security gates, and the statistics |
| kernel | `candidate` | `kernel`: `correctness`, then `micro` | the benchmark pool, whole GPUs | the trusted runner and the candidate's child process |
| static | `trusted` | `static` | the compile pool, CPU | `git apply --check` and the source scans |
| baseline, staging | `trusted` | `baseline`, `stage-data` | the benchmark pool for `baseline`; the data volume's nodes for `stage-data` | the pinned engine and its profiler; the weight and trace copy |
| researcher | `researcher` | `session` | the dev pool, whole GPUs | the coding agent, inside Strands Box when its flag is on ([Box](#box)) |

A Secret holds at most 1 MiB ([Kubernetes](https://kubernetes.io/docs/concepts/configuration/secret/)),
so large inputs, such as weights, traces, and references, come from the data
volume. The data volume is filled by a `trusted` staging task and addressed by
content digest. Each pod mounts only the subpaths it needs: the engine pod gets
the weights, and the evaluator gets the trace and the references. The staging
task is platform code, not a team's workload. It runs in the control plane's
namespace under its own service account, and it is the one task pod with an AWS
role, which reads the bucket's `weights/` prefix.

## Scheduler and workers {#scheduler}

### Tasks

The scheduler turns campaign state into tasks. It renders an engine stage's
task as one JobSet and every other task as one Job.

```pyi
TaskKind = Literal["session", "static", "kernel", "integration", "e2e", "confirm", "aa", "baseline", "stage-data"]
PodClass = Literal["researcher", "trusted", "candidate"]
PodName = Literal["researcher", "engine", "evaluator", "kernel", "static", "baseline", "staging"]
TaskState = Literal["pending", "launched", "running", "collecting", "retrying", "done", "failed", "cancelled"]

class Task(BaseModel):                    # a DynamoDB item; the unit the scheduler converges
    id: TaskId                            # sha256 of kind, campaign, experiment, stage, target, inputs
    kind: TaskKind
    pods: Mapping[PodName, PodClass]      # derived from kind; no caller sets it
    campaign: CampaignId
    experiment: ExperimentId | None
    target: TargetName
    inputs: str                           # fingerprint of everything the task reads
    attempt: int = 1                      # the JobSet or Job is named sa-<id[:12]>-<attempt>
    state: TaskState
    lease_epoch: int = 0                  # raised at each launch; part of the report key, so it fences uploads
    lease_expires_at: datetime | None     # researcher and trusted pods only, evaluators included
    reserved_device_s: float              # budget held while the task can run
    cancel_requested: bool = False

    def report_key(self) -> ReportKey: ...   # where this attempt's report lands
```

An engine stage's task has two pods, `{"engine": "candidate", "evaluator":
"trusted"}`. A `kernel` task has one `candidate` pod, and every other kind has
one pod of its own class, as in [pod classes](#pod-classes).

```mermaid
stateDiagram-v2
  direction LR
  [*] --> pending
  pending --> launched: JobSet or Job created, Kueue holds it
  launched --> running: admitted, pods started
  running --> launched: preempted, suspended
  running --> done: report object recorded
  running --> collecting: pods ended, no report seen
  collecting --> done: report found and recorded
  collecting --> retrying: no report, infrastructure failure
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

### Results in S3 {#results}

Every task ends with one report object in the bucket. Its key names the task
and the lease epoch of the attempt that wrote it:

```text
campaigns/<campaign>/results/<experiment>/<target>/<stage>/<task>/<epoch>/report.json
evaluators/<campaign>/evidence/<experiment>/<target>/<stage>/<task>/<epoch>/<name>
```

```pyi
class ReportKey(BaseModel):               # one attempt's place in the bucket; frozen
    campaign: CampaignId
    experiment: ExperimentId | Literal["campaign"]   # "campaign" for tasks of no experiment, such as baselines and sessions
    target: TargetName
    stage: Stage | TaskKind               # the task kind for tasks outside the ladder
    task: TaskId
    epoch: int

    def report(self) -> str: ...          # the report's key in the campaign's shared tree
    def evidence(self, name: str) -> str: ...      # a key under the campaign's evaluator-only evidence/ prefix
    @classmethod
    def parse(cls, key: str) -> ReportKey: ...     # raises on any other layout
```

- **Uploads go through presigned URLs.** A pod asks `POST /v1/tasks/<task>/uploads` for one object name, with its pod-bound token and its lease epoch. The API refuses an epoch that isn't the task's current one. Otherwise it signs a PUT for that one key with its own role, valid for 15 minutes. A presigned URL carries the signer's permissions and works for anyone who holds it until it expires ([S3](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html)), so the API signs one key per request and logs each one. An upload that finds its URL expired asks for a new one. Data-plane pods hold no AWS credentials.
- **Writes are create-only.** Every upload sends `If-None-Match: *`. S3 then answers 412 when the key exists, and of two concurrent writes the first wins ([conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)). The bucket policy denies a PutObject under `campaigns/` and `evaluators/` that lacks the header, through the `s3:if-none-match` condition key ([enforcing conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes-enforce.html)). An uploader that gets 412 has already written its object, so it treats the upload as done.
- **A task is done when its report object for the current epoch exists.** The bucket sends `s3:ObjectCreated:*` events for keys under `campaigns/` that end in `/report.json` to one SQS standard queue. Only stage reports end that way. S3 filters notifications by key prefix and suffix ([filtering](https://docs.aws.amazon.com/AmazonS3/latest/userguide/notification-how-to-filtering.html)) and delivers to standard queues, not FIFO queues ([event notifications](https://docs.aws.amazon.com/AmazonS3/latest/userguide/EventNotifications.html)). For each event the scheduler parses the key, reads and checks the report, records it once by task id, marks the task `done`, and only then deletes the message.
- **Events arrive at least once, and some arrive late.** S3 event notifications are "designed to be delivered at least once", typically in seconds, and "can sometimes take a minute or longer" ([event notifications](https://docs.aws.amazon.com/AmazonS3/latest/userguide/EventNotifications.html)). A message that the scheduler received and didn't delete becomes visible again after the queue's visibility timeout ([SQS](https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/sqs-visibility-timeout.html)). So the scheduler is idempotent per key: a repeated event finds the report recorded and changes nothing. It also lists the prefixes of its open tasks when it starts and every 5 minutes, and a task whose pods ended reads its own key before anything else. S3 reads and lists are strongly consistent after a successful PUT ([consistency](https://docs.aws.amazon.com/AmazonS3/latest/userguide/Welcome.html#ConsistencyModel)), so a lost or late event delays a task and never loses it.
- **Stale epochs are ignored and expire.** A worker that kept running after its task was retried can't get a URL for the new epoch. What it wrote under its old epoch is never recorded. The scheduler tags such objects `swiftarena.dev/stale=true`, and a lifecycle rule filtered on that tag expires them after 7 days ([lifecycle filters](https://docs.aws.amazon.com/AmazonS3/latest/userguide/intro-lifecycle-filters.html)). The bucket is versioned, so expiry adds a delete marker, and a `NoncurrentVersionExpiration` action removes the old version later ([lifecycle examples](https://docs.aws.amazon.com/AmazonS3/latest/userguide/lifecycle-configuration-examples.html)).
- **A report holds at most 4 MiB.** The scheduler reads the size before the body and fails the task as an infrastructure error past the cap. Large evidence, such as per-request samples and profiles, goes under the evaluators' `evidence/` prefix, which the evaluator service reads when a stage needs it.

Locally, `FileArtifactStore` stands in for the bucket, with the same keys.
Under `DockerExecutor` a trusted container has no upload URL: it sends
`PUT /v1/tasks/<task>/objects/<name>?epoch=<n>` over its task socket, and the
API writes the object itself, create-only, and tells the scheduler in the same
process, which takes the place of the event.

### State in DynamoDB {#state}

The state that coordinates work lives in one DynamoDB table, in on-demand
mode. The campaign's data is not here; it is the S3 tree ([layout](#the-campaign-layout)).
Every write that moves a task, reserves budget, or records a report is
conditional, so two writers that race can't both succeed, and a retried write
changes nothing.

| Item | Partition key | Sort key | Written by |
|---|---|---|---|
| Campaign state and budget counters | `CAMPAIGN#<id>` | `STATE`, `BUDGET` | the API; the scheduler reserves and charges |
| The next experiment number | `CAMPAIGN#<id>` | `EXPCOUNTER` | the API, with a conditional `ADD` |
| Task | `CAMPAIGN#<id>` | `TASK#<id>` | the scheduler |
| Model session | `SESSION#<key hash>` | `META` | the API creates it; the gateway reserves and charges tokens |
| Scheduler lock | `LOCK#scheduler` | `META` | the scheduler |

- **Creates are conditional.** A task's id comes from its inputs, and it is created with `attribute_not_exists`, so a retried create finds the task and changes nothing. A condition is checked against the one item the key names ([condition expressions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Expressions.ConditionExpressions.html)).
- **Moves and fences are conditional.** A task moves from one state to the next only if it is still in the state and lease epoch the scheduler read. Recording a report requires the report's epoch to equal the task's, so a stale worker's report is never recorded.
- **Budgets can't go negative.** A condition can compare an attribute with a value but can't add two attributes, while an update expression can subtract ([conditional updates](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Expressions.ConditionExpressions.html#Expressions.ConditionExpressions.SimpleComparisons)). So a budget item keeps `remaining`, and a reservation is `SET remaining = remaining - :n` under the condition `remaining >= :n`. Charging the actual use returns the rest.
- **What must change together, changes in one transaction.** Launching a task reserves budget and moves the task together, with `TransactWriteItems`. A submission writes S3 objects first, then the scheduler creates the experiment's first tasks for any `record.json` that has none; their ids come from their inputs, so a repeat changes nothing. It holds up to 100 actions and 4 MB, is all or nothing, and is idempotent for 10 minutes by client token ([transactions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html)).
- **Open tasks have their own index.** A sparse global secondary index holds only tasks that aren't `done`, `failed`, or `cancelled`, so each pass reads the open work without scanning. A GSI is updated after the write, not with it ([transactions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html)), so the scheduler reads each task again with a strongly consistent `GetItem` before it acts, and the conditional write catches any race left.
- **Items stay small.** An item holds at most 400 KB ([transactions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/transaction-apis.html)). Items hold S3 keys, never campaign data.

### Converging after any crash

The scheduler is one reconcile loop. Each pass reads DynamoDB, Kubernetes, and
the queue, compares them with the goal, and applies only the difference. It
never relies on memory of what an earlier pass meant to do.

1. A `pending` task reserves budget, renders its JobSet or Job, and creates it under its deterministic name. If one with that name exists, the task adopts it.
2. A `launched` or `running` task reads its JobSet or Job, and its pods, by the label `swiftarena.dev/task`. Its report object, seen by event or by listing, makes it `done`. Pods that ended with no report seen move it to `collecting`.
3. A `collecting` task reads its own report key. For a `kernel` task, the collector first reads the runner's framed line from the pod's log through the Kubernetes API and uploads it. The report is recorded once, by task id, so a repeated event or a second collector changes nothing. Then the scheduler deletes the JobSet or Job.
4. A task whose pods ended with no report goes to `retrying`. So does a task whose lease expired.
5. A task with `cancel_requested` deletes its JobSet or Job and releases its reservation.

| The crash happens | The next pass sees | It converges by |
|---|---|---|
| after the task item, before the JobSet | a `pending` task, nothing in Kubernetes | creating the JobSet |
| after the JobSet, before the item moved to `launched` | a `pending` task and a JobSet with its name | adopting the JobSet |
| while the pods run | a `running` task and running pods | watching them, as before |
| after the report object, before the scheduler recorded it | an unrecorded key | the SQS message, which comes back because it wasn't deleted, or the listing at start |
| after a kernel pod ended, before the collector uploaded its line | a finished kernel pod and no report object | reading the runner's line again. Kernel Jobs keep `ttlSecondsAfterFinished` at 24 hours, so a scheduler that is down for less than a day loses nothing. |
| during an upload | no object, or the whole object | the uploader retrying. "Amazon S3 never adds partial objects" ([PutObject](https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html)), and `If-None-Match: *` turns a repeat into a 412. |
| after the report was recorded, before the JobSet was deleted | a `done` task and a JobSet | deleting the JobSet |
| in the API, during an artifact upload | no artifact object | the client retrying: artifacts are content-addressed and written once, so a retried upload of the same bytes writes the same key |

Two scheduler replicas would create JobSets and Jobs with the same names and
converge. A lock item, taken with a conditional write and renewed every 10
seconds, still keeps one active, to avoid wasted work.

Reports are also keyed by their `inputs` fingerprint. A stage whose inputs
match an earlier report, such as the same candidate against the same baseline,
reuses that report. This is how `label_dataset` skipped items that were already
done.

### Leases, heartbeats, and fencing

Kubernetes says whether a pod runs. A lease says whether the worker in it still
owns its task.

- Researcher and trusted workers, evaluators included, send a heartbeat every 30 seconds, which extends the lease to 2 minutes.
- Each launch raises `lease_epoch`, and the epoch is part of the report key. The API signs upload URLs only for the current epoch, so a worker that kept running after its task was retried can't write into the new attempt's keys.
- Engine and kernel pods send no heartbeat: an engine pod has no egress, and a kernel pod has no network. The evaluator heartbeats for its engine stage, and each JobSet and kernel Job has an `activeDeadlineSeconds` per stage. Kueue's `waitForPodsReady` requeues a workload whose pods don't start within a timeout, such as a stuck image pull ([Kueue](https://kueue.sigs.k8s.io/docs/tasks/manage/setup_wait_for_pods_ready/)).

### Retries and backoff

The scheduler is the only retry layer. Every Job has `backoffLimit: 0` and pods
with `restartPolicy: Never`, and every JobSet has `failurePolicy.maxRestarts:
0`, so neither Kubernetes nor the JobSet controller retries a pod on its own.
JobSet defaults a pod's `restartPolicy` to `OnFailure`, so the templates set it
([JobSet](https://jobset.sigs.k8s.io/docs/concepts/)).

- **Infrastructure failures retry.** These are a lost node, an image pull failure, an eviction by node pressure, and a worker exit code of 75 (temporary failure). An engine pod that was evicted or lost its node counts here, whatever its evaluator reported. They retry up to `RetryPolicy.max_attempts`, with full-jitter backoff, as a new attempt with a new name and a new epoch.
- **Candidate failures don't retry.** A crash, a wrong output, or a timeout in the candidate's code is a verdict. The evaluator, or the kernel pod's runner, reports it as `fail` with a rule. A rerun can't change a verdict on the same inputs, which is the reasoning behind `input_digest` in the old resume rule.
- **A candidate can't turn a failure into an error.** The evaluator decides the verdict from outside the engine's pod. When a candidate's engine process dies, the supervisor tells the evaluator. When the engine pod itself dies, the control connection drops without the supervisor's stop notice, and the evaluator reports `fail` with rule `engine.lost`, in its termination grace period if the JobSet is already ending. Only the evaluator's own absence, or an infrastructure failure of the engine pod, counts as an error. In a kernel pod, the runner stands outside the candidate's child process in the same way.

### Cancellation

Stopping a campaign sets `cancel_requested` on its open tasks. The scheduler
deletes their JobSets and Jobs, and Kubernetes sends each pod SIGTERM with its
grace period. A researcher's worker uses the grace period to stop the agent and
upload its transcript. Open experiments become `cancelled`, and reservations
are released. Pausing a campaign stops new tasks and lets running ones finish.

### Budgets

Budgets and Kueue quotas answer different questions. A budget caps how much a
campaign spends over its life. A quota caps how many devices a team holds at
once.

- **Device-hours.** Before it creates a JobSet or Job, the scheduler reserves the task's worst case: devices times `activeDeadlineSeconds`. When the pods end, it charges devices times the containers' actual run time, from pod status, and releases the rest. A task that can't reserve waits. A campaign whose budget is spent stops.
- **Charges.** Every task charges its campaign's device hours, preempted attempts included. Researchers have no device-hour budget of their own. Attempts lost to preemption are charged to the campaign as overhead, not to the researcher.
- **Model spend.** The gateway prices every model call from the token counts Bedrock returns and the campaign's price snapshot, charges the session's researcher in USD, and refuses a call once the researcher's cap is spent ([gateway](#gateway)).

### Queues, priorities, and fairness through Kueue {#kueue}

Kueue decides when a JobSet or Job waits, starts, or is preempted. A webhook
suspends each labeled Job, and Kueue resumes it on admission
([run Jobs](https://kueue.sigs.k8s.io/docs/tasks/run/jobs/)). A JobSet is one
workload, with one pod set per replicated job, and the workload is Kueue's unit
of admission ([run JobSets](https://kueue.sigs.k8s.io/docs/tasks/run/jobsets/),
[workloads](https://kueue.sigs.k8s.io/docs/concepts/workload/)). An engine and
its evaluator are admitted together or not at all. The current release is
v0.21.1 ([releases](https://github.com/kubernetes-sigs/kueue/releases)), with
API `kueue.x-k8s.io/v1beta2`.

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

Each JobSet and Job carries the labels `kueue.x-k8s.io/queue-name` and
`kueue.x-k8s.io/priority-class` in its own metadata
([priority classes](https://kueue.sigs.k8s.io/docs/concepts/workload_priority_class/)).
The `session-and-integration` ClusterQueue sets `withinClusterQueue:
LowerPriority`, so an `integration` stage can preempt a researcher session, and
`reclaimWithinCohort: Any`, so a team gets its lent capacity back
([ClusterQueue](https://kueue.sigs.k8s.io/docs/concepts/cluster_queue/)).
The engine, evaluator, and kernel pods of benchmark stages carry a toleration
for the pool's taint, and no other pod does. Topology-aware
scheduling, beta since v0.14, waits until a target needs more than one node
([TAS](https://kueue.sigs.k8s.io/docs/concepts/topology_aware_scheduling/)).

### One JobSet per engine stage {#jobset}

An engine stage's JobSet has two replicated jobs of one pod each. The `engine`
job is the model deployment. The `evaluator` job measures it from its own pod on
the same node. The API is `jobset.x-k8s.io/v1alpha2`, and the current release
is v0.13.1 ([releases](https://github.com/kubernetes-sigs/jobset/releases)).

```yaml
apiVersion: jobset.x-k8s.io/v1alpha2
kind: JobSet
metadata:
  name: sa-3f9c2a7b1e04-1
  namespace: sa-team-a
  labels:
    swiftarena.dev/task: 3f9c2a7b1e04
    kueue.x-k8s.io/queue-name: cmp-llama8b-chat-measure
    kueue.x-k8s.io/priority-class: sa-stage
spec:
  activeDeadlineSeconds: 5400
  successPolicy:
    operator: All
    targetReplicatedJobs: [evaluator]   # the evaluator's exit ends the stage
  failurePolicy:
    maxRestarts: 0                       # the scheduler is the only retry layer
  replicatedJobs:
    - name: engine
      replicas: 1
      template:
        spec:
          backoffLimit: 0
          template:
            metadata:
              labels: {swiftarena.dev/task: 3f9c2a7b1e04, swiftarena.dev/role: engine}
              annotations: {karpenter.sh/do-not-disrupt: "true"}
            spec:
              restartPolicy: Never
              automountServiceAccountToken: false
              nodeSelector: {swiftarena.dev/pool: h100-bench}
              tolerations: [{key: swiftarena.dev/bench, value: "true", effect: NoSchedule}]
              containers:
                - name: engine
                  image: <account>.dkr.ecr.<region>.amazonaws.com/swiftarena/engine@sha256:<digest>
                  args: [worker, run, 3f9c2a7b1e04, --role, engine]
                  resources:
                    limits: {nvidia.com/gpu: 1, swiftarena.dev/bench-slot: 1, cpu: "16", memory: 200Gi}
    - name: evaluator
      replicas: 1
      template:
        spec:
          backoffLimit: 0
          template:
            metadata:
              labels: {swiftarena.dev/task: 3f9c2a7b1e04, swiftarena.dev/role: evaluator}
            spec:
              restartPolicy: Never
              nodeSelector: {swiftarena.dev/pool: h100-bench}
              tolerations: [{key: swiftarena.dev/bench, value: "true", effect: NoSchedule}]
              affinity:
                podAffinity:
                  requiredDuringSchedulingIgnoredDuringExecution:
                    - labelSelector:
                        matchLabels: {swiftarena.dev/task: 3f9c2a7b1e04, swiftarena.dev/role: engine}
                      topologyKey: kubernetes.io/hostname
              containers:
                - name: evaluator
                  image: <account>.dkr.ecr.<region>.amazonaws.com/swiftarena/evaluator@sha256:<digest>
                  args: [worker, run, 3f9c2a7b1e04, --role, evaluator]
                  resources:
                    limits: {cpu: "8", memory: 32Gi}
```

- **The evaluator's exit ends the stage.** The success policy completes the JobSet when the evaluator's job completes, and the controller then deletes the engine's job ([success policy example](https://github.com/kubernetes-sigs/jobset/blob/main/site/static/examples/simple/success-policy.yaml)). A failed engine job fails the JobSet, because `maxRestarts` is 0, and a finished JobSet's active jobs are deleted ([failure policy](https://github.com/kubernetes-sigs/jobset/blob/main/site/content/en/docs/tasks/failure_policy.md), [controller](https://github.com/kubernetes-sigs/jobset/blob/main/pkg/controllers/jobset_controller.go)). The evaluator then gets SIGTERM, and it has already seen the control connection drop, so it uploads `engine.lost` in its grace period.
- **One deadline for both pods.** The JobSet's `activeDeadlineSeconds` fails it and deletes its jobs when the stage runs too long, and the clock doesn't run while Kueue holds the JobSet suspended ([JobSet](https://jobset.sigs.k8s.io/docs/concepts/)).
- **The evaluator waits for its engine.** Its required pod affinity selects the engine pod of its own task on the same hostname. The evaluator doesn't match its own term, so it stays pending until the engine pod is placed.
- **The evaluator gets its own cores.** Both pods are Guaranteed, with integer CPU requests, so the static CPU manager gives each one exclusive cores ([noise](#noise)). Only the engine pod requests the bench slot.
- **Two NetworkPolicies per task.** One selects the engine pod: no egress, and ingress only from this task's evaluator on the engine port and the control port. The other selects the evaluator: egress only to its engine pod on those ports, to the API, to cluster DNS, and to S3's address ranges on port 443. Both carry an owner reference to the JobSet, so the garbage collector deletes them with it ([garbage collection](https://kubernetes.io/docs/concepts/architecture/garbage-collection/)).
- **Engine and evaluator are separate jobs, with separate names.** The VPC CNI shares policy rules among pods on one node, in one namespace, whose names match before the last hyphen ([VPC CNI](https://docs.aws.amazon.com/eks/latest/userguide/cni-network-policy.html)). The jobs are named `<jobset>-engine-0` and `<jobset>-evaluator-0`, so the two pods never share rules.

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: sa-3f9c2a7b1e04-1-engine
  namespace: sa-team-a
  ownerReferences:
    - {apiVersion: jobset.x-k8s.io/v1alpha2, kind: JobSet, name: sa-3f9c2a7b1e04-1, uid: <uid>}
spec:
  podSelector:
    matchLabels: {swiftarena.dev/task: 3f9c2a7b1e04, swiftarena.dev/role: engine}
  policyTypes: [Ingress, Egress]
  ingress:
    - from:
        - podSelector:
            matchLabels: {swiftarena.dev/task: 3f9c2a7b1e04, swiftarena.dev/role: evaluator}
      ports: [{port: 8000}, {port: 8001}]   # the engine port and the supervisor's control port
  egress: []
```

A NetworkPolicy can't name a VPC endpoint. The evaluator's S3 rule is an
`ipBlock` for each CIDR in the region's S3 prefix list, which AWS publishes for
the gateway endpoint ([gateway endpoints](https://docs.aws.amazon.com/vpc/latest/privatelink/vpc-endpoints-s3.html)).
Terraform reads the list and passes it to the chart, and the bucket policy still
refuses data-plane requests that don't come through the endpoint.

`static`, `baseline`, `stage-data`, `kernel`, and `session` tasks stay plain
`batch/v1` Jobs of one pod.

### Benchmark nodes and noise {#noise}

| Rule | Why | Mechanism |
|---|---|---|
| A tainted, dedicated benchmark pool | Neighbors on a node may contend for PCIe, NVLink, memory bandwidth, and storage. No Kubernetes measurement was found, so this is unverified. | The taint above, tolerated only by the pods of benchmark stages |
| One measured pod per node to start | The same unverified contention | Each benchmark node advertises one `swiftarena.dev/bench-slot`, a node-level extended resource ([Kubernetes](https://kubernetes.io/docs/tasks/administer-cluster/extended-resource-node/)). Every engine and kernel pod requests one. An evaluator requests none and joins its engine by pod affinity. H.11 measures A/A spread at 1, 2, and more slots per node before raising the count. |
| Whole devices only, with no time-slicing or MIG on benchmark nodes | Time-slicing has no memory or fault isolation ([GPU Operator](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/gpu-sharing.html)) | The GPU Operator's sharing settings stay off on the benchmark pool |
| Guaranteed pods with integer CPU requests, the static CPU manager, and Topology Manager | Only Guaranteed pods with integer CPU requests get exclusive CPUs ([CPU manager](https://kubernetes.io/docs/tasks/administer-cluster/cpu-management-policies/)), and Topology Manager aligns CPUs with the device's NUMA node ([Topology Manager](https://kubernetes.io/docs/tasks/administer-cluster/topology-manager/)) | Node configuration that the chart's preflight check reads. The evaluator pod is Guaranteed too, so it runs on cores the engine doesn't use. |
| No consolidation under a running measurement | Karpenter consolidation would end a stage halfway | Engine and kernel pods carry `karpenter.sh/do-not-disrupt: "true"`, which keeps Karpenter from consolidating their node, though not from forceful methods such as expiration ([Karpenter](https://karpenter.sh/docs/concepts/disruption/)) |
| Clocks locked by the platform, never by candidate pods | `nvidia-smi --lock-gpu-clocks` requires root. `--lock-memory-clocks` doesn't work on Hopper, which needs `--lock-memory-clocks-deferred` ([nvidia-smi](https://docs.nvidia.com/deploy/nvidia-smi/index.html)). | A privileged node DaemonSet in its own namespace. Candidate pods read clocks and record them. A run whose clocks moved is discarded. |
| Baseline and candidate on the same device, never compared across nodes | Same-model GPUs vary by up to 22% | ABBA blocks in one engine pod, as in the [e2e stage](#e2e) |
| Separate compile and measure queues | Long compiles, such as Neuron's, would hold benchmark devices | The `compile` and `measure` ClusterQueues |

### Interleaving in one pod {#interleaving}

```mermaid
sequenceDiagram
  participant V as evaluator (trusted pod)
  participant S as supervisor (engine pod, PID 1)
  participant E as engine process
  loop each turn in A B B A blocks
    V->>S: start side A or B, over the control port
    S->>S: end other processes, empty scratch, check the device is idle
    S->>E: start the baseline tree or the candidate copy
    V->>E: wait for readiness, then replay the trace with AIPerf
    E-->>V: responses, timed and counted by the evaluator
    V->>S: stop
  end
  V->>V: statistics, then report.json to S3 through a presigned PUT
```

The evaluator drives the supervisor over the control port. No directory is
shared between the two pods. Three rules keep a candidate from speaking for
the supervisor:

- The supervisor runs as PID 1 and holds the control port without `SO_REUSEPORT`, so the engine processes it starts, which run as non-root, can't bind the port. The container ends when PID 1 ends, so no process outlives the supervisor to take the port.
- The supervisor refuses connections from loopback and from the pod's own addresses, and the engine pod's NetworkPolicy admits only the evaluator.
- The supervisor announces every orderly stop, its own SIGTERM included. A connection that drops without that notice means the engine pod died.

The evaluator checks readiness over HTTP itself, so a false "ready" from the
engine pod costs nothing.

### Preemption

A preempted JobSet's or Job's workload is marked `Evicted`, the JobSet or Job
is suspended again, and its pods are deleted
([preemption](https://kueue.sigs.k8s.io/docs/concepts/preemption/)). The
scheduler moves the task back to `launched` without a new attempt, and the
epoch stays. Stages are atomic. A preempted stage restarts from the beginning,
and no partial runs count. A report that landed before the eviction still
completes the task, and the rerun's upload gets 412. A preempted researcher
session ends. If budget remains, the scheduler starts a new session for that
researcher with the earlier transcript attached.

### The worker entrypoint

Every pod runs one entrypoint:

```text
swiftarena worker run <task> [--role agent|engine|evaluator|runner]
```

| Role | Pod | Where the task comes from | Where results go |
|---|---|---|---|
| `agent` | researcher | `GET /v1/tasks/<task>` with the pod-bound token | experiments through the API, and a session report through a presigned PUT |
| `evaluator` | evaluator | the same | `report.json` and evidence through presigned PUTs |
| none | static, baseline, staging | the same | the same |
| `engine` | engine | `/task/task.json` from the per-task Secret | nothing: the supervisor answers its evaluator over the control port |
| `runner` | kernel | `/task/task.json` from the per-task Secret | one framed line on stdout: the report's length, its sha256, and the gzipped, base64-encoded report, at most 4 MiB. Everything else goes to files, which keeps the runner's log under the kubelet's rotation size (10 MiB by default, unverified). |

The role picks the container's job: `agent` runs a `Researcher`, `engine` runs
the supervisor, `evaluator` drives the engine and measures it, and `runner` runs
the kernel stages. A trusted pod with no role runs its task kind's own code.

## Connector families {#connectors}

Each new family follows the existing rules: one abstract base whose public
methods own the template, a few hooks, two implementations, and a contract
suite.

| Family | Base | The template owns | Hooks | Ships |
|---|---|---|---|---|
| Executor | `Executor` | deterministic names, pinned-image and pod-class checks on rendered manifests, idempotent create, status mapping | `_render`, `_create`, `_status`, `_read_log`, `_delete` | `KubernetesExecutor`, `DockerExecutor`, `ScriptedExecutor` |
| Hardware target | `Target` | pod resources, pools, node selection, device records, the timing protocol | `_resources`, `_devices`, `_idle`, `_timer`, `_profile` | `NvidiaTarget`; `NeuronTarget` (H.13) |
| Researcher | `Researcher` | the session brief, budgets and deadline, the transcript upload, a clean stop | `_command`, `_environment`, `_transcript` | `ClaudeAgentResearcher`, `CodexResearcher`, `ScriptedResearcher`; `StrandsResearcher` (later, H.17) |
| Engine builder | `Builder` | kind and path checks, the scratch copy, the record of what will run | `_apply_config`, `_install_kernel`, `_apply_patch`, `_serve_command` | `VllmBuilder`; `VllmNeuronBuilder` (H.13) |
| Artifact store | `ArtifactStore` | hashing while streaming, content addresses, write-once, size caps, digest checks on read, upload URLs for one key | `_put`, `_get`, `_head`, `_list`, `_presign` | `S3ArtifactStore`, `FileArtifactStore` |
| State store | `StateStore` | records to items and back, conditional creates and moves, epoch fencing, reservations that can't go negative, the open-task index | `_get`, `_put_if_absent`, `_update_if`, `_transact`, `_query` | `DynamoStateStore`, `MemoryStateStore` |

### Executor

```pyi
class Container(BaseModel):                         # one pod's container
    image: str                                      # pinned by digest
    command: list[str]
    env: dict[str, str] = {}
    devices: int = 0                                # whole accelerators
    cpus: float = 1.0
    memory_mb: int = 4096
    shm_mb: int = 64
    data: dict[str, str] = {}                       # mount path to a read-only subpath of the data volume

class TaskSpec(BaseModel):                          # what an executor launches for one attempt
    key: ReportKey                                  # campaign, experiment, target, stage, task, lease epoch
    kind: TaskKind
    attempt: int
    pods: dict[PodName, Container]                  # exactly the pods of its kind; each pod's class follows from the kind
    deadline_s: int
    secret: dict[str, JsonValue] = {}               # what the per-task Secret carries, such as the engine's command

@dataclass(frozen=True)
class PodFacts:                                     # what a rendered manifest gives one pod, read back from the manifest
    image: str
    user: str | None
    privileged: bool
    capabilities_dropped: bool
    no_new_privileges: bool
    seccomp: str
    read_only_root: bool
    network: bool
    egress: bool                                    # can reach anything beyond its own task's pods
    peers: frozenset[str]                           # the task's pods it can reach
    api: bool
    kubernetes_token: bool
    aws_role: bool
    devices: int

@dataclass(frozen=True)
class Observation:
    phase: Literal["absent", "suspended", "pending", "running", "succeeded", "failed"]
    evicted: bool                                   # Kueue preempted it
    exit_codes: Mapping[str, int | None]            # per pod and container, such as "engine/engine"
    reason: str | None                              # such as "OOMKilled", "NodeLost", "ImagePullBackOff"
    started_at: datetime | None
    finished_at: datetime | None

class Executor(ABC):                                # launches tasks as JobSets or Jobs; a new process finds them by name
    async def launch(self, task: TaskSpec) -> None: ...                # template: render, check, create; existing is success
    def render(self, task: TaskSpec) -> Mapping[str, str]: ...        # template: manifests by path, golden-tested
    async def observe(self, task: TaskId, attempt: int) -> Observation: ...
    async def runner_report(self, task: TaskId, attempt: int) -> bytes: ...  # template: a kernel pod's framed line, length and digest checked
    def logs(self, task: TaskId, attempt: int, container: str, *, follow: bool) -> AsyncIterator[bytes]: ...
    async def delete(self, task: TaskId, attempt: int) -> None: ...   # absent is fine
    def spec(self) -> ComponentSpec: ...
    def _render(self, task: TaskSpec) -> Mapping[str, str]: ...
    def _pods(self, manifests: Mapping[str, str]) -> Mapping[str, PodFacts]: ...  # hook: read each pod's facts back
    async def _create(self, task: TaskSpec, manifests: Mapping[str, str]) -> None: ...  # raise nothing when it exists
    async def _status(self, name: str) -> Observation: ...
    def _read_log(self, name: str, container: str, follow: bool) -> AsyncIterator[bytes]: ...
    async def _delete(self, name: str) -> None: ...
```

The template checks every rendered manifest before `_create` runs, as the
Compose golden tests check the loopback publish. Each executor reads its own
manifests back into `PodFacts` with `_pods`, so the rules check what was
rendered, not what was meant, and one set of rules serves Docker and
Kubernetes. A manifest that breaks a rule raises `ManifestError`. A candidate pod must have no
egress, no service-account token, a non-root user, a `RuntimeDefault` seccomp
profile, all capabilities dropped, a read-only root filesystem, and images
pinned by digest. A kernel pod must also have no ingress. An engine pod must
come with its two NetworkPolicies, and an evaluator with its affinity to its
own engine. No data-plane pod may use a service account that has an AWS role.
A manifest that breaks a rule raises before anything is created.

- **`KubernetesExecutor`** creates JobSets for engine stages and `batch/v1` Jobs for the rest with `kubernetes_asyncio`, which is maintained ([repository](https://github.com/tomplus/kubernetes_asyncio)), along with each task's Secret and NetworkPolicies. It reads a kernel pod's runner log through the Kubernetes API.
- **`DockerExecutor`** runs the same containers with the `docker` CLI on one GPU machine, reached over the local socket or `ssh://`, as `DockerSandbox` does. It passes devices with `--gpus` and queues tasks in order, one per free device, without Kueue. An engine stage's engine and evaluator containers share an internal Docker network of their own, which reaches nothing else. The network is created with `com.docker.network.bridge.inhibit_ipv4=true`: an internal network alone still gives the host an address on its bridge, and the live egress probe on Docker 25 reached the host's SSH port through it. With no host address, the containers reach only each other. A task that needs more devices than are free raises `TransientTaskError`, so the scheduler's retry keeps tasks in order. Kernel containers get `--network none`. Researcher containers join an internal Docker network that reaches only the gateway. Researcher, evaluator, and other trusted containers reach the API through a Unix socket mounted for that one task, and they upload through it: the API writes each object to the store, a directory or S3. The socket serves the API's own task routes on FastAPI, so H.7 adds routes rather than a second server. Candidate containers read `/task/task.json`, a read-only file that stands in for the per-task Secret.
- **`ScriptedExecutor`** creates nothing. It replays scripted observations, runner lines, and report objects, so the scheduler's tests can crash it at every step.

`ExecutorContract` runs live on Docker and on a kind cluster. A candidate pod's
egress probe must fail, reusing the sandbox contract's probe. An engine pod must
accept connections from its own evaluator and refuse every other pod. A
researcher pod must reach the API and the gateway and nothing else. A second
launch of a task must leave one JobSet or Job. A new executor instance must
observe and delete what an earlier one created. A kernel pod's runner line must
be readable after the pod ends.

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
    def __init__(self, *, name: str, device: str, devices: int, engine: Engine,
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
| Device | H100 first, on P5 instances. Then H200 on P5e and P5en, B200 on P6-B200, and L40S on G6e, all with 8 GPUs at the largest size ([EC2](https://docs.aws.amazon.com/ec2/latest/instancetypes/ac.html)). | trn2.48xlarge: 16 Trainium2 chips with 8 physical NeuronCore-v3 each, presented as 64 NeuronCores at the default logical core setting, and 1.5 TB of HBM3 ([Trn2](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/about-neuron/arch/neuron-hardware/trn2-arch.html)) |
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
    gateway_key_env: str                             # the variable that holds the session's key, or Box's placeholder for it
    plugins: Sequence[Path]                          # unpacked and read-only; swiftarena-lab first, then the harness plugin if the campaign uses it
    deadline: datetime

class Researcher(ABC):                               # one coding agent; researchers/<id>.yaml holds its spec
    image: str                                       # pinned by digest: the agent, the engine source, the lab tools
    def __init__(self, *, model: str, instructions: str, plugins: Sequence[PluginRef] = (), max_session_s: float = 14400.0): ...
    async def run(self, session: SessionContext) -> SessionOutcome: ...   # template: brief, plugins, run, deadline, transcript, stop
    def spec(self) -> ComponentSpec: ...
    def _command(self, session: SessionContext, brief: Path) -> Sequence[str]: ...   # hook: the agent's non-interactive command
    def _environment(self, session: SessionContext) -> Mapping[str, str]: ...       # hook: the gateway URL and session key, in the agent's own Bedrock variables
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
| `swiftarena lab bench` | runs AIPerf against the researcher's own engine on its own device. The result is a playground result and never counts. |
| `swiftarena lab profile` | profiles the researcher's own engine on a workload |
| `swiftarena lab eval` | runs an accuracy eval's dev split against the researcher's own engine. Held-out items never reach the pod. |
| `swiftarena lab submit` | submits a candidate with a proposal and its parent experiments |
| `swiftarena lab show EXP-n` | shows an experiment and its report summaries |
| `swiftarena lab notebook add`, `list` | writes and reads findings |
| `swiftarena lab leaderboard` | reads the leaderboard |
| `swiftarena lab report-problem` | reports a broken campaign, such as a baseline that crashes. Giving agents a way out cut GPT-5's cheating from 54% to 9% in [ImpossibleBench](https://arxiv.org/abs/2510.20270). |

| Implementation | Runs | Reaches the gateway through |
|---|---|---|
| `ClaudeAgentResearcher` | the Claude Agent SDK, a library that runs the Claude Code binary ([overview](https://code.claude.com/docs/en/agent-sdk/overview)) | Claude Code's Bedrock mode pointed at the gateway: `CLAUDE_CODE_USE_BEDROCK=1`, `ANTHROPIC_BEDROCK_BASE_URL`, `CLAUDE_CODE_SKIP_BEDROCK_AUTH=1`, and the session key in `ANTHROPIC_AUTH_TOKEN`, which it sends as a bearer token ([gateway connection](https://code.claude.com/docs/en/llm-gateway-connect)). The SDK passes its environment to the binary it runs ([gateways](https://code.claude.com/docs/en/llm-gateway-connect#agent-sdk)). |
| `CodexResearcher` | `codex exec`, Codex's non-interactive mode | a `[model_providers.<id>]` table with `base_url` at the gateway, `env_key` for the session key, and `wire_api = "responses"`, the only value Codex supports ([config](https://learn.chatgpt.com/docs/config-file/config-reference)). The gateway forwards it to Bedrock's OpenAI-compatible Responses API, which serves OpenAI's open-weight models. Codex also has a built-in `amazon-bedrock` provider, configured by AWS profile and region, which would need AWS credentials in the pod. Which models Codex runs well this way is checked in H.8. |
| `ScriptedResearcher` | nothing: replays scripted submissions and findings | nothing |
| `StrandsResearcher` (later, H.17) | a custom agent built with the Strands Agents SDK, an Apache-2.0 library whose Python SDK lives in `strands-py/` ([SDK](https://github.com/strands-agents/harness-sdk)) | the SDK's Bedrock model provider, its default, pointed at the gateway with the session key as a Bedrock bearer token. Whether the provider takes both settings without AWS credentials is checked in H.17. It follows the same plugin rules: the SDK speaks MCP, so local MCP servers load, and how it loads skills is decided in H.17. |

### The model gateway {#gateway}

Researchers reach models only through the gateway, and the gateway reaches only
Amazon Bedrock. It is a small SwiftArena service in the control plane, with no
proxy product of its own, because Bedrock already returns what metering needs.

- **It speaks Bedrock's format.** It serves `/model/{model}/invoke`, `/model/{model}/invoke-with-response-stream`, `/model/{model}/converse`, `/model/{model}/converse-stream`, and Bedrock's OpenAI-compatible Responses route, and passes request bodies through unchanged. Claude Code's Bedrock mode calls the first two and an optional `/model/{model}/count-tokens`, and it can't parse a stream whose `application/vnd.amazon.eventstream` body or `Content-Type` a gateway rewrote ([gateway protocol](https://code.claude.com/docs/en/llm-gateway-protocol)). So the gateway copies streamed bytes as they arrive and reads the usage from them on the way.
- **It authenticates a session, then signs as itself.** Each request carries the session's key as a bearer token. The API creates the key when the session starts, stores only its hash, and the key expires with the session. The gateway checks the key, then signs the request to Bedrock with its own Pod Identity role. No provider key exists, and no researcher pod holds an AWS credential.
- **It meters from Bedrock's own counts.** Converse returns `usage`, and InvokeModel returns the model's body, whose Anthropic models report `usage` too. Streams end with their counts. The gateway sets `X-Amzn-Bedrock-Request-Metadata` with the campaign and session on each InvokeModel call ([InvokeModel](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_InvokeModel.html)), so Bedrock's invocation logs, when they are on, record the same calls with the caller's role and token counts for an audit ([invocation logging](https://docs.aws.amazon.com/bedrock/latest/userguide/model-invocation-logging.html)).
- **It enforces budgets before the call, in USD.** Prices per model, for input, output, cache-read, and cache-write tokens, come from the deployment and are snapshotted when a campaign starts. Before it forwards a request, the gateway reserves the request's worst-case cost, its `max_tokens` at the output price, from the researcher's remaining dollars, with the conditional subtraction in [state](#state). After the response, it charges the real cost of the input and output tokens and returns the rest. A call can therefore overrun a budget by at most the cost of its input tokens. A session whose reservation fails gets a 429 that names the budget, and the scheduler ends the session. The figure is an estimate; the AWS bill stays the source of truth.
- **It allows only the campaign's models.** A campaign lists the Bedrock model IDs or inference profiles its researchers may use. The gateway refuses any other, and its role allows `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on those resources only. Denying those two actions also denies Converse and ConverseStream, so the two cover those routes ([InvokeModel](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_InvokeModel.html)). The permission the Responses route needs is checked in H.8.
- **It is not exposed.** Its Service is `ClusterIP`, and only researcher pods' egress rules name it.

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
| Plugins: skills, subagents, commands, hooks, and local MCP servers | The model gateway to Bedrock, with a key per session and metered tokens |
| Optionally, an agent of their own, as a `Researcher` implementation that passes `ResearcherContract` | Budgets, deadlines, the notebook, lineage, the evaluators, and the leaderboard |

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

SwiftArena ships one optimization plugin of its own, the SwiftArena harness
plugin. It is separate from the built-in `swiftarena-lab` plugin, which holds
the platform's rules and commands. The harness plugin holds skills and tools
that researchers use to optimize, such as profiling an engine, reading the
attribution report, playbooks for kernel and configuration tuning, and skills
for Triton and NKI kernels. Those are examples: the owner will decide its
contents later ([open questions](#open-questions)). It uses the same Claude
Code plugin layout, so Claude Code loads all of it, and Codex loads its skills
and local MCP servers. A campaign has one plugin, named in `plugin`: the
SwiftArena harness plugin unless the campaign names another, or `"none"`. It is pinned by
digest like any other plugin, so its effect shows up in the leaderboard's
grouping by plugin set.

- **Nothing is dropped silently.** Each session records what it loaded and skipped from each plugin in `Session.plugins`. Before a campaign starts, the campaign page shows the same list for every researcher.
- **A plugin runs with the researcher's rights, no more.** Its hooks and MCP servers run inside the researcher pod, which reaches only the API and the gateway. A remote MCP server, an entry with a `url`, is refused in the first release, because the pod can't reach it. Opening egress to one is an exposure decision for the operator ([open questions](#open-questions)).
- **With the Box flag on, each action is checked too.** Strands Box checks each shell command, network request, and MCP tool call against its Dogwood policy, which covers what plugins, hooks, and MCP servers do inside the box. Its file rules decide only the box's shell, so an MCP server still reaches every file the pod grants ([Box](#box)).
- **A plugin can't change the rules.** The gateway meters tokens, and the worker enforces the deadline from outside the agent, so no hook can extend either. Evaluator-only artifacts never enter a researcher pod, so no plugin can read them.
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
    def build(self, candidate: Candidate | None, engine: Engine, scratch: Path, port: int) -> BuiltEngine: ...
        # template: None builds the baseline; checks kind and paths, copies the tree, applies, records the digest
    def spec(self) -> ComponentSpec: ...
    def _apply_config(self, change: ConfigChange, tree: Path) -> list[str]: ...   # hook: returns extra flags
    def _install_kernel(self, candidate: KernelCandidate, tree: Path) -> None: ...
    def _apply_patch(self, candidate: PatchCandidate, tree: Path) -> None: ...
    def _serve_command(self, tree: Path, engine: Engine, flags: list[str], port: int) -> Sequence[str]: ...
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
class ArtifactStore(ABC):                            # content-addressed artifacts, and create-only task objects
    max_bytes: int
    async def put(self, data: AsyncIterator[bytes], *, media_type: str, audience: Audience) -> ArtifactRef: ...
        # template: hash while streaming, refuse past max_bytes, write under the digest; an existing object is success
    def get(self, ref: ArtifactRef) -> AsyncIterator[bytes]: ...        # template: checks the digest while reading
    async def exists(self, ref: ArtifactRef) -> bool: ...
    async def create(self, key: str, data: AsyncIterator[bytes]) -> None: ...  # template: a report or evidence key, once; 4 MiB for a report
    async def upload_url(self, key: str, *, ttl_s: int = 900) -> str: ...   # template: one create-only PUT, report and evidence keys only (H.9)
    def read(self, key: str) -> AsyncIterator[bytes]: ...               # a report or evidence object, by key
    def keys(self, prefix: str) -> AsyncIterator[str]: ...              # the listing the scheduler reconciles with
    def spec(self) -> ComponentSpec: ...
    async def _put(self, key: str, data: AsyncIterator[bytes]) -> bool: ...   # hook: create if absent; False when it exists
    def _get(self, key: str) -> AsyncIterator[bytes]: ...
    async def _head(self, key: str) -> int | None: ...
    def _list(self, prefix: str) -> AsyncIterator[str]: ...
    async def _presign(self, key: str, ttl_s: int) -> str: ...            # hook: a PUT URL whose upload needs If-None-Match: * (H.9)
```

`S3ArtifactStore` keeps everything in one bucket under four prefixes:
`artifacts/` for content-addressed files such as candidates and plugins,
`campaigns/` and `evaluators/` for the campaign trees, which hold what tasks report ([results](#results)), and
`weights/` for staged model weights. It calls S3 through the shared clients in
`swiftarena.aws`, with its caller's Pod Identity role, and sends
`If-None-Match: *` on every create. S3 answers 412 when the key exists, and 409
`ConditionalRequestConflict` while another conditional write to it is in flight,
which the store retries until S3 decides. A refusal such as 403 is an error,
never read as a missing object. It passes `ArtifactStoreContract` against AWS
Emulator. `FileArtifactStore` keeps
the single-machine path working with no bucket, under the same key layout. It
writes a temp file, syncs it, and hard-links it into place, as `RunDirectory`
did. A hard link fails when the name exists
([link(2)](https://man7.org/linux/man-pages/man2/link.2.html)), so its writes
are create-only too, and its objects are read-only files. A container under
`DockerExecutor` uploads through the task socket instead of a URL.
`FileArtifactStore`, in a temporary directory, also serves the offline tests. `ArtifactStoreContract`
checks a round trip, digest and size checks on read, write-once, two concurrent creates
of one key with exactly one winner, a listing that shows a new key at once,
and, from H.9, the expiry of an upload URL.

### State store

```pyi
class StateStore(ABC):                               # campaign records, with every change conditional
    async def create(self, record: Record) -> bool: ...                  # template: create if absent; False when it exists
    async def move(self, task: TaskId, *, from_state: TaskState, epoch: int, to: TaskState, **changes: object) -> bool: ...
        # template: one conditional update; False when the task moved first
    async def reserve(self, budget: BudgetKey, amount: float) -> bool: ...   # template: remaining - amount, only if remaining >= amount
    async def charge(self, budget: BudgetKey, reserved: float, used: float) -> None: ...   # template: returns reserved - used
    async def submit(self, experiment: Experiment, tasks: Sequence[Task]) -> bool: ...     # template: one transaction
    def open_tasks(self) -> AsyncIterator[Task]: ...                     # template: the sparse index, each task read again consistently
    def campaign(self, campaign: CampaignId, kind: RecordKind) -> AsyncIterator[Record]: ...   # one partition, by sort-key prefix
    def spec(self) -> ComponentSpec: ...
    async def _get(self, key: ItemKey, *, consistent: bool) -> Item | None: ...
    async def _put_if_absent(self, item: Item) -> bool: ...
    async def _update_if(self, key: ItemKey, update: Update, condition: Condition) -> bool: ...
    async def _transact(self, writes: Sequence[Write], *, token: str) -> bool: ...      # hook: all or nothing, idempotent by token
    def _query(self, partition: str, prefix: str, *, index: str | None) -> AsyncIterator[Item]: ...
```

`DynamoStateStore` calls DynamoDB with its caller's Pod Identity role. On one
machine, it points at DynamoDB Local in a container with no published port.
DynamoDB Local is free to use but not open source, so `MemoryStateStore` serves
the offline tests, and the default test run needs neither. `StateStoreContract`
checks a round trip, two concurrent creates of one id with exactly one winner,
a move that loses to a concurrent move, a stale epoch that can't record a
report, two concurrent reservations that can't overdraw a budget, a
transaction that leaves nothing behind when one condition fails, and an open
task that leaves the index when it ends. It runs offline against
`MemoryStateStore`, against DynamoDB Local in CI, and against a real table in
the live job.

## Security {#security}

### Exposure

- **Private by default.** Every Service is `ClusterIP`. People reach the UI and API through an Ingress to an authenticated API, or through `kubectl port-forward`. The chart's Ingress is off by default. When it is on, the AWS Load Balancer Controller makes an Application Load Balancer, and the chart keeps `alb.ingress.kubernetes.io/scheme` at `internal`, which is also the controller's default ([annotations](https://kubernetes-sigs.github.io/aws-load-balancer-controller/latest/guide/ingress/annotations/)).
- **No 0.0.0.0/0 ingress.** An enabled Ingress must list `alb.ingress.kubernetes.io/inbound-cidrs`. The controller opens `0.0.0.0/0` when that annotation is absent, and it ignores the annotation when `alb.ingress.kubernetes.io/security-groups` is set ([annotations](https://kubernetes-sigs.github.io/aws-load-balancer-controller/latest/guide/ingress/annotations/)). So the chart's schema requires the list, refuses `0.0.0.0/0` and `::/0`, and refuses the security-groups annotation. TLS uses an ACM certificate through `alb.ingress.kubernetes.io/certificate-arn`.
- **Datastores never leave the VPC.** The control plane reaches DynamoDB through the VPC's DynamoDB gateway endpoint, and Bedrock through its interface endpoint. DynamoDB has no network listener of ours and answers only signed requests, and only control-plane roles may call it ([the bucket and the table](#aws-posture)). Data-plane pods hold no AWS credential, so they can't call it at all. The bucket blocks all public access, and the data plane reaches it only through the VPC's S3 gateway endpoint. No datastore has an Ingress or a LoadBalancer.
- **A NetworkPolicy needs a CNI that enforces it.** "Creating a NetworkPolicy resource without a controller that implements it will have no effect" ([Kubernetes](https://kubernetes.io/docs/concepts/services-networking/network-policies/)). On EKS, the VPC CNI enforces standard policies from version 1.21.0, on EC2 Linux nodes only ([VPC CNI](https://docs.aws.amazon.com/eks/latest/userguide/cni-network-policy.html)). The chart expects its strict mode, in which new pods start with every connection denied until their policies apply ([troubleshooting](https://docs.aws.amazon.com/eks/latest/userguide/network-policies-troubleshooting.html)). The chart's preflight check creates a probe pod under a deny-all policy and refuses to install when the probe gets out.
- **Pods can't borrow the node's role.** Nodes require IMDSv2 with a hop limit of 1, which keeps pods from reaching the instance metadata service and the node's IAM role ([EKS best practices](https://docs.aws.amazon.com/eks/latest/best-practices/identity-and-access-management.html)). Pods that use Pod Identity don't use IMDS at all ([VPC CNI](https://docs.aws.amazon.com/eks/latest/userguide/cni-network-policy.html)).
- **No domain-name egress rules are needed.** Researcher pods reach models only through the gateway in the control plane. Evaluators reach S3 through an `ipBlock` on the region's S3 prefix list ([JobSet](#jobset)). The standard NetworkPolicy has no domain-name rules, which would otherwise need Cilium's `toFQDNs` ([Cilium](https://docs.cilium.io/en/stable/security/policy/layer3/)).
- **On one machine,** the API listens on `127.0.0.1` only, and DynamoDB Local publishes no port and is reached only on the internal Docker network. Another machine reaches the UI through an SSH local port forward, or, on an EC2 instance, through Session Manager port forwarding, which opens no inbound port ([Session Manager](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager.html)).

### Authentication

| Caller | Mechanism | Verified by |
|---|---|---|
| A person | OIDC login with Amazon Cognito or the self-hoster's own provider, through Authlib's Starlette client (`OAuth().register(..., server_metadata_url=...)`, `authorize_redirect`, `authorize_access_token`), with Starlette's session middleware ([Authlib](https://docs.authlib.org/en/latest/oauth2/client/web/starlette.html)) | the provider. Roles (admin, member, viewer per team) come from a configurable groups claim. Cognito's is `cognito:groups`, an array ([ID token](https://docs.aws.amazon.com/cognito/latest/developerguide/amazon-cognito-user-pools-using-the-id-token.html)). |
| A script or outside proposer | an access token from the same provider's client-credentials flow, with scopes such as `experiments:submit`. In Cognito this is an app client with a client secret that allows only that grant, and the grant is billed ([grants](https://docs.aws.amazon.com/cognito/latest/developerguide/federation-endpoints-oauth-grants.html)). | the provider's signing keys, through a maintained JWT library |
| A researcher or trusted pod | a projected service-account token with audience `swiftarena-api` and a short expiry ([projection](https://kubernetes.io/docs/tasks/configure-pod-container/configure-service-account/)), sent as a bearer token | the Kubernetes `TokenReview` API. Its result names the pod, and the API maps the pod to the one task whose JobSet or Job owns it. The token stops working within 60 seconds of the pod's deletion ([bound tokens](https://kubernetes.io/docs/reference/access-authn-authz/service-accounts-admin/)). |
| A pod uploading to S3 | a presigned PUT for one key, from the API ([results](#results)) | S3 checks the API role's signature. The bucket policy checks the network path and the `If-None-Match` header. |
| A control-plane component calling AWS | EKS Pod Identity: one IAM role per service account ([AWS roles](#aws-roles)) | IAM, on every request |
| A researcher's model calls | a session key that the API issues per session, charged against its researcher's USD budget, sent as a bearer token | the gateway, against the key's hash in DynamoDB |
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

### The bucket and the table {#aws-posture}

| Resource | Setting | Why |
|---|---|---|
| S3 bucket | private, with all four Block Public Access settings on: `BlockPublicAcls`, `IgnorePublicAcls`, `BlockPublicPolicy`, and `RestrictPublicBuckets` ([Block Public Access](https://docs.aws.amazon.com/AmazonS3/latest/userguide/access-control-block-public-access.html)) | No ACL or policy can make an object public |
| | SSE-KMS with a customer managed key, and S3 Bucket Keys | The key policy is a second gate on every read. Writers need `kms:GenerateDataKey`, readers need `kms:Decrypt`, and Bucket Keys cut KMS requests by up to 99% ([SSE-KMS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/UsingKMSEncryption.html)). |
| | a bucket policy that denies every request whose `aws:SecureTransport` is false ([best practices](https://docs.aws.amazon.com/AmazonS3/latest/userguide/security-best-practices.html)) | TLS only |
| | a bucket policy that denies PutObject under `campaigns/` and `evaluators/` when the request didn't come through the gateway endpoint, by `aws:SourceVpce`, or lacks `If-None-Match` | A leaked upload URL is useless outside the VPC ([endpoint policies](https://docs.aws.amazon.com/AmazonS3/latest/userguide/example-bucket-policies-vpc-endpoint.html)). The deny names only those writes, so an operator can't lock everyone out of the bucket, which the same page warns about. |
| | versioning, and server access logs to a second bucket | Recovery from a bad delete, and a record of every request. The log bucket uses SSE-S3, because a log destination can't use SSE-KMS ([SSE-KMS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/UsingKMSEncryption.html)). |
| | lifecycle rules: stale-epoch objects by tag after 7 days, and noncurrent versions after 30 days | Retried attempts leave nothing behind ([lifecycle examples](https://docs.aws.amazon.com/AmazonS3/latest/userguide/lifecycle-configuration-examples.html)) |
| SQS queue | an access policy that lets only this bucket send | No other source can mark a task done |
| DynamoDB table | IAM authorization on every request, from control-plane roles only, reached through the DynamoDB gateway endpoint ([gateway endpoints](https://docs.aws.amazon.com/vpc/latest/privatelink/vpc-endpoints-ddb.html)) | There is no password, and no data-plane pod has a role |
| | encryption at rest with the customer managed KMS key | The key policy is a second gate on every read |
| | deletion protection and point-in-time recovery ([PITR](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/Point-in-time-recovery.html)) | A deleted table or a bad write is recoverable |
| | TTL on session items | Expired session keys disappear on their own |

### AWS roles {#aws-roles}

Each control-plane component's service account has one IAM role, through EKS
Pod Identity. An association maps one role to one service account in one
namespace, and the AWS SDK's default credential chain picks it up from the Pod
Identity Agent ([Pod Identity](https://docs.aws.amazon.com/eks/latest/userguide/pod-identities.html)).
Data-plane pods get no IAM role.

| Component | Allowed | Why |
|---|---|---|
| API | `s3:PutObject` on `campaigns/*`, `evaluators/*`, and `artifacts/*`; `s3:GetObject` on the bucket; `kms:GenerateDataKey` and `kms:Decrypt` on the bucket's key; `dynamodb:GetItem`, `PutItem`, `UpdateItem`, `Query`, and `TransactWriteItems` on the table | It signs every upload URL, and a presigned URL acts with its signer's permissions ([S3](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html)). It stores candidates and plugins itself. |
| Scheduler | `s3:GetObject` and `s3:PutObjectTagging` on `campaigns/*/results/*` and `evaluators/*/evidence/*`; `s3:ListBucket` limited to `campaigns/`; `kms:Decrypt`; `sqs:ReceiveMessage`, `sqs:DeleteMessage`, and `sqs:ChangeMessageVisibility` on the queue; the same DynamoDB actions on the table and its index | It reads reports, tags stale epochs, lists open prefixes, and drains events. It writes no object: its collector uploads through the API's URLs. |
| Evaluator service | `s3:GetObject` on `campaigns/*`, `evaluators/*`, and `artifacts/*`; `s3:PutObject` on `campaigns/*/experiments/*/verdicts/*`, `campaigns/*/leaderboard.json`, and `evaluators/*`; `kms:Decrypt`; `dynamodb:GetItem`, `Query`, and `UpdateItem` on the table | It reads reports and evidence, writes verdicts and the leaderboard into the campaign tree, and writes the hidden splits and references |
| Staging task | `s3:GetObject` on `weights/*`, and `kms:Decrypt` | It copies weights onto the data volume |
| Gateway | `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on the campaign models' resources only; `dynamodb:GetItem` and `UpdateItem` on session items only, through the `dynamodb:LeadingKeys` condition | It forwards and meters model calls and can touch nothing else in the table |

### Pod hardening

Work namespaces carry the Pod Security Standards `restricted` profile:
`runAsNonRoot`, a `RuntimeDefault` seccomp profile, all capabilities dropped,
and no privilege escalation. The profile also rules out host paths
([Pod Security Standards](https://kubernetes.io/docs/concepts/security/pod-security-standards/)).
The one exception is researcher pods with the Box flag on ([Box](#box)).

| | Researcher pods | Candidate pods | Trusted pods | Node DaemonSets |
|---|---|---|---|---|
| Runs | untrusted agent code | untrusted candidate code: the engine pod, and the kernel pod around its trusted runner | the platform's checks and measurement, the evaluator included | the platform's own privileged code |
| Network | egress to the API and the gateway only | engine pod: ingress only from its evaluator, and no egress. Kernel pod: none. | egress to the API and S3. An evaluator also reaches its engine pod. | not applicable |
| Kubernetes API token | none | none | none | a node-scoped role |
| AWS credentials | none | none | none, except the staging task's role | none of their own |
| User, seccomp, capabilities | non-root, `RuntimeDefault`, none. With Box on, `Unconfined` seccomp and an unmasked `/proc` in a user namespace. | non-root, `RuntimeDefault`, none, read-only root | non-root, `RuntimeDefault`, none, read-only root | privileged, in a separate namespace |
| Runtime | gVisor where the device supports it, otherwise runc. With Box on, runc, since no source covers Box under gVisor. | runc, so measurements match production | runc | runc |

gVisor runs CUDA workloads with `runsc --nvproxy` on T4, A100, A10G, L4, and
H100. It doesn't support MIG ([gVisor](https://gvisor.dev/docs/user_guide/gpu/)),
and GKE Sandbox runs GPU pods through gVisor
([GKE](https://docs.cloud.google.com/kubernetes-engine/docs/concepts/sandbox-pods)).
EKS nodes don't ship `runsc`, so dev nodes would need it installed (unverified).
Kata passes a GPU through to a microVM, and the GPU Operator's Kata support is a
technology preview with single-GPU passthrough only
([GPU Operator](https://docs.nvidia.com/datacenter/cloud-native/gpu-operator/latest/gpu-operator-kata.html)).
No source covers Neuron devices under gVisor or Kata, so Trainium researcher
pods run on runc with the hardening above. Candidate pods stay on runc, because
gVisor intercepts device calls, which could change the timings we measure. That
cost is unmeasured. Their lack of egress is their isolation.

### Researcher pods and Strands Box {#box}

Researcher pods can run their agent inside Strands Box, an Apache-2.0 sandbox
for coding agents such as Claude Code and Codex
([Box](https://github.com/strands-agents/box)). It sits behind a flag, off by
default, while Box is in preview, and H.8 builds the prototype. Box adds three
things that pod-level isolation can't:

- **Per-action policy.** Box "checks each shell command, network request, and MCP tool call" against a policy written in Dogwood, before the action happens and outside the model. The policy covers what user plugins, hooks, and MCP servers do inside the box.
- **Credential injection.** The agent "only sees a placeholder" for its session key, and Box puts in the real key as the request leaves. A transcript or a plugin can't leak the key.
- **Temporal rules.** A rule can depend on what the agent already did. Box's README gives "a limit of 60 calls to a server in an hour". A policy could cap `swiftarena lab bench` calls per hour the same way.

What to know before turning it on:

- **It is in preview.** "`box` itself is in preview", and it runs on Linux ARM64 and x86-64 ([Box](https://github.com/strands-agents/box)).
- **Its EKS tutorial uses ARM64 workers.** It needs pod `hostUsers: false`, container `procMount: Unmasked`, and container `seccompProfile.type: Unconfined`. The workload still runs as user 991, drops capabilities, and disables privilege escalation ([EKS tutorial](https://github.com/strands-agents/box/blob/main/docs/user/tutorials/eks.md)). Our researcher pods run on x86-64 GPU nodes ([decisions](#decisions)), and Box in an x86-64 EKS GPU pod is unverified.
- **Those settings break the baseline profile.** Pod Security baseline forbids an `Unconfined` seccomp profile and requires the default `/proc` mount ([Pod Security Standards](https://kubernetes.io/docs/concepts/security/pod-security-standards/)). With the flag on, researcher pods run in a namespace of their own at the `privileged` level, and a ValidatingAdmissionPolicy ([admission policy](https://kubernetes.io/docs/reference/access-authn-authz/validating-admission-policy/)) admits only pods that meet `restricted` apart from those three settings.
- **User namespaces need recent nodes.** `hostUsers: false` needs Linux 6.3 or later, containerd 2.0 or later, and runc 1.2 or later ([user namespaces](https://kubernetes.io/docs/concepts/workloads/pods/user-namespaces/)). EKS's AL2023 NVIDIA AMIs run kernel 6.12 or 6.18 ([EKS AMIs](https://docs.aws.amazon.com/eks/latest/userguide/ml-eks-optimized-ami.html)). Their containerd and runc versions are part of the H.8 check.
- **File rules decide only the box's shell.** "The agent's own file tools, the tools the box starts, and MCP servers reach every file the profile grants them" ([limitations](https://github.com/strands-agents/box/blob/main/docs/cli/limitations.md)). What the pod mounts still decides which files exist at all.

Box is never used for engine or kernel pods. They run no agent, and they keep
pod-level isolation and the `RuntimeDefault` seccomp profile, because an
unconfined profile around candidate code would weaken the pods that judge it.

H.8 starts with one check: Box in an x86-64 GPU pod on the dev pool, with
`hostUsers: false`, `procMount: Unmasked`, an `Unconfined` seccomp profile, and
a GPU from the NVIDIA device plugin that works inside the box. Until that check
passes, the flag stays off, and researcher pods rely on pod-level isolation: a
NetworkPolicy that allows egress to the API and the gateway only.

### Secrets

- Helm values name Kubernetes Secrets or Secrets Manager secrets and never hold a credential. The schema refuses a value where a secret's name belongs.
- There are no model provider keys. The gateway reaches Bedrock with its own role. The few secrets left, such as the OIDC client secret, live in AWS Secrets Manager and reach only their pod, mounted by the Secrets Store CSI Driver's AWS provider with that pod's role ([ASCP](https://docs.aws.amazon.com/secretsmanager/latest/userguide/ascp-pod-identity-integration.html)).
- Engine keys are generated per task and live in the task's Secret, which only its engine pod and its evaluator mount. They never leave the task.
- Specs hold variable names, never keys, as they already do. A plugin's MCP servers name variables too, and the campaign maps each name to a Secret.
- Logs and reports redact anything that matches a mounted secret's value or a session key.

### Open source

The code, the chart, the Terraform, and the docs reference no company-internal
system. Every mechanism above is a public standard, a public project, or a
public AWS service: OIDC, Kubernetes, Kueue, JobSet, Karpenter, Strands Box,
terraform-aws-modules, and Amazon EKS, S3, SQS, DynamoDB, ECR, KMS, Secrets
Manager, Cognito, and Bedrock.

## Deployment {#deployment}

AWS comes first. One Helm chart installs SwiftArena on an EKS cluster, and one
Terraform configuration creates the cluster and everything around it. The
single-machine path stays, on one EC2 GPU instance or any Linux GPU machine.
Other clouds and on-premises clusters come later.

### The Helm chart

| Part | Default | Alternative |
|---|---|---|
| API and UI, scheduler, and evaluator service Deployments | on | |
| Model gateway, SwiftArena's Bedrock pass-through | on | off, when no researcher runs in the cluster |
| State | one DynamoDB table, created by Terraform | DynamoDB Local, for development only |
| Object storage | one S3 bucket and its SQS queue, created by Terraform | none in the cluster. `FileArtifactStore` serves the single-machine path. |
| Kueue objects | flavors, ClusterQueues, and priority classes from the values; LocalQueues created per campaign by the scheduler | |
| Node DaemonSets | clock locking, the bench-slot advertiser, telemetry | |
| Prerequisites, checked and not installed | Kueue 0.21.1 (`oci://registry.k8s.io/kueue/charts/kueue`, [install](https://kueue.sigs.k8s.io/docs/getting-started/installation/)); JobSet v0.13.1 (`oci://registry.k8s.io/jobset/charts/jobset`, [install](https://github.com/kubernetes-sigs/jobset/blob/main/site/content/en/docs/installation/_index.md)); the NVIDIA device plugin, or the NVIDIA GPU Operator (`oci://nvcr.io/nvidia/cloud-native-charts/gpu-operator`) with its driver and toolkit installation off, because the EKS AL2023 NVIDIA AMIs include the driver and toolkit but not the device plugin ([EKS AMIs](https://docs.aws.amazon.com/eks/latest/userguide/ml-eks-optimized-ami.html)); for Trainium, the Neuron chart (`oci://public.ecr.aws/neuron/neuron-helm-chart` with `scheduler.enabled=true`, [Neuron chart](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/deploy/eks/helm-chart.html)); the VPC CNI with network policy in strict mode; the EKS Pod Identity Agent; the Secrets Store CSI Driver with its AWS provider; and the AWS Load Balancer Controller when the Ingress is on | |

```yaml
auth:
  oidc:
    issuer: https://cognito-idp.<region>.amazonaws.com/<user-pool-id>
    clientId: swiftarena
    clientSecret: {secretsManager: swiftarena/oidc-client-secret}
    groupsClaim: cognito:groups
ingress:
  enabled: false          # use kubectl port-forward until an Ingress is needed
  scheme: internal
  host: ""
  certificateArn: ""
  inboundCidrs: []        # required when enabled; 0.0.0.0/0 and ::/0 are refused
aws:                      # Terraform's outputs
  region: <region>
  bucket: <bucket>
  queueUrl: <queue-url>
  s3PrefixListCidrs: []   # the S3 gateway endpoint's ranges, for evaluator egress
  table: <table-name>
gateway:
  models: []              # Bedrock model IDs or inference profiles that campaigns may allow
  invocationLogs: false   # Bedrock invocation logging, which records prompts
researchers:
  box: {enabled: false}   # stays off until the H.8 check passes
pools:
  h100-dev: {nodeLabel: h100-dev}
  h100-bench: {nodeLabel: h100-bench, taint: true, slotsPerNode: 1}
  cpu-compile: {nodeLabel: cpu-compile}
teams:
  team-a: {namespace: sa-team-a, measureGpus: 2, devGpus: 4}
```

Cognito's issuer is `https://cognito-idp.<Region>.amazonaws.com/<user pool ID>`
([ID token](https://docs.aws.amazon.com/cognito/latest/developerguide/amazon-cognito-user-pools-using-the-id-token.html)).
Any other OIDC provider works with its own issuer and groups claim.

### Terraform on AWS {#terraform}

`deploy/terraform/aws/` builds the AWS side from terraform-aws-modules, which
are Apache-2.0 and maintained ([modules](https://github.com/terraform-aws-modules)).
Terraform is the one place that creates AWS resources, and its outputs fill the
chart's `aws` values.

| Resource | Module | Settings |
|---|---|---|
| VPC | `terraform-aws-modules/vpc/aws` | private subnets for nodes, public subnets for NAT gateways only, gateway endpoints for S3 and DynamoDB, which have no extra charge ([gateway endpoints](https://docs.aws.amazon.com/vpc/latest/privatelink/gateway-endpoints.html)), and an interface endpoint for the Bedrock runtime |
| EKS | `terraform-aws-modules/eks/aws`, with its `karpenter` submodule | the API server endpoint private, or public with a list of CIDRs, since a new cluster's endpoint is public to the internet by default ([endpoint access](https://docs.aws.amazon.com/eks/latest/userguide/cluster-endpoint.html)); the VPC CNI with network policy on; the Pod Identity Agent |
| Node pools | Karpenter NodePools, or EKS managed node groups | the pools below, with IMDSv2 required at a hop limit of 1 |
| S3 bucket and KMS key | `terraform-aws-modules/s3-bucket/aws`, `terraform-aws-modules/kms/aws` | the settings in [the bucket and the table](#aws-posture) |
| SQS and the bucket notification | `terraform-aws-modules/sqs/aws` | a standard queue, its access policy, and `s3:ObjectCreated:*` for keys under `campaigns/` that end in `/report.json` |
| DynamoDB table | `terraform-aws-modules/dynamodb-table/aws` | on-demand, the open-task index, TTL on session items, and the settings in [the bucket and the table](#aws-posture) |
| ECR | `terraform-aws-modules/ecr/aws` | one private repository per image. The chart pins every image by digest. |
| Pod Identity associations | `terraform-aws-modules/eks-pod-identity/aws` | one role per control-plane service account, as in [AWS roles](#aws-roles) |

| Pool | Instances | Taint | Runs |
|---|---|---|---|
| system | general-purpose CPU instances | none | the control plane, Kueue, JobSet, and the cluster's controllers |
| dev | the target's GPU type: P5 with H100 first, then P5e and P5en with H200, P6-B200 with B200, or G6e with L40S | none | researcher pods and `integration` JobSets |
| benchmark | the same GPU types | `swiftarena.dev/bench=true:NoSchedule` | `e2e`, `confirm`, `aa`, `baseline`, and `kernel` tasks |
| compile | CPU instances | none | `static` tasks and Neuron compiles |

All of those GPU types, and trn2.48xlarge with 16 Trainium2 chips for H.13, are
x86-64 ([EC2](https://docs.aws.amazon.com/ec2/latest/instancetypes/ac.html)).
Inferentia 2 comes later. The benchmark NodePool consolidates only empty nodes,
with `consolidationPolicy: WhenEmpty`
([Karpenter](https://karpenter.sh/docs/concepts/disruption/)).

### Developing locally

- **Without Kubernetes:** `swiftarena dev up` starts DynamoDB Local in Docker with no published port, runs the API and the scheduler on `127.0.0.1` with `DockerExecutor` and `FileArtifactStore`, and starts the gateway in a container on the internal network, signing Bedrock calls with the machine's own role.
- **Control-plane work without a GPU:** a kind cluster with Kueue and JobSet, and pods whose devices are faked by an extended resource. The scheduler, Kueue objects, JobSets, NetworkPolicies, and token review all run there. `FileArtifactStore` stands in for S3, and its upload URLs point at the API's own route.
- **Default test run:** offline, through `ScriptedExecutor`, `ScriptedResearcher`, `FileArtifactStore` in a temporary directory, `MemoryStateStore`, a scripted engine, and a scripted Bedrock behind the gateway.

### A first campaign on one GPU node

H.3 to H.6 run on this path. What one person needs:

- one Linux machine with an NVIDIA GPU, its driver, and the NVIDIA Container Toolkit. On AWS this is one EC2 GPU instance, such as a p5.4xlarge with one H100 ([EC2](https://docs.aws.amazon.com/ec2/latest/instancetypes/ac.html)), in a private subnet, with no inbound rule in its security group and IMDSv2 at a hop limit of 1;
- Docker Engine 28.0 or later, for the loopback rule in [Compose target](design.md#compose-target);
- Python 3.11 or later and `pip install "swiftarena[harness]"`;
- disk for the weights and the engine image, about 16 GB for an 8B model in bfloat16 plus the image;
- a Hugging Face token for gated models, and, for researchers, Bedrock model access for the instance's role;
- optionally, from H.9 on, an S3 bucket in place of `FileArtifactStore`, reached with the instance's own role. Without one, everything stays on the instance's disk;
- optionally, `sudo nvidia-smi --lock-gpu-clocks` on the host, since no DaemonSet runs here.

Then run these commands:

```text
swiftarena dev up
swiftarena campaign create -f campaign.yaml
swiftarena campaign start llama8b-chat
```

The UI is at `http://127.0.0.1:8000`. From another machine, reach it through
`ssh -L 8000:127.0.0.1:8000`, or, on EC2, through Session Manager port
forwarding, which needs no inbound port
([port forwarding](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-sessions-start.html)):

```text
aws ssm start-session --target <instance-id> \
  --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["8000"],"localPortNumber":["8000"]}'
```

With one device, every leaderboard entry says "same device".

## UI scope for v1 {#ui}

The UI is a React and TypeScript single-page app, built to static files and
served by the API behind the same login. Its API client is generated from the
API's OpenAPI schema, so the two can't drift. Live logs arrive as server-sent
events, which the API reads from the Kubernetes API.

| View | Shows | Actions |
|---|---|---|
| Campaigns | state, device hours and model spend used, the best verified gain | create from YAML or a form, set budgets, start, pause, stop |
| Campaign | goal, datasets, baselines with their noise bars, researchers, a live stage queue | pick datasets before start, with the defaults preselected; add a researcher before start; export |
| Datasets | the Hugging Face datasets the team's campaigns use, each with its revision, the license from its card, and those campaigns | |
| Researchers and sessions | each session's state, tokens, device time, plugins loaded and skipped, and live log | end a session |
| Plugins | pushed plugins by name and digest, their components, and the campaigns that use them | push a plugin, attach one to a researcher before start |
| Experiments | a table with filters by status, researcher, and kind; a lineage graph | cancel; accept or reject a `held` experiment |
| Experiment | the proposal, the candidate's diff or configuration, each stage report, and the environment | download the pull-request bundle |
| Compare | candidate against baseline, on two axes: per eval, the accuracy difference with its interval and the fidelity rate; on the workload, the capacity gain with its interval, the cost per 1M output tokens, the per-block runs, and attribution with predicted against measured gain | |
| Leaderboard | verified entries, ranked by gain | |
| Notebook | findings by author and by cited experiment | add a finding |

## Worked example {#worked-example}

!!! note
    Every number in this example is illustrative. None was measured.

The goal is to raise vLLM's output throughput for Llama-3.1-8B-Instruct on one H100
under a chat trace, without hurting latency or accuracy.

```yaml
team: inference
name: llama8b-chat
model: {repo: meta-llama/Llama-3.1-8B-Instruct, revision: <commit>}
goal: {kind: latency, slos: {ttft_p99_ms: 500, itl_p99_ms: 50}}
workload: {input_tokens: 1024, output_tokens: 256}
hardware: {accelerator: H100, instance: p5.48xlarge, accelerators: 1, usd_per_hour: "6.88"}
engine: {kind: vllm, image: "vllm/vllm-openai:v0.35.0@sha256:<digest>"}
researchers:
  - {agent: claude-code, model: <bedrock model>, usd: "150.00",
     instructions: "Owns the MoE and activation kernels: profile them, then write faster Triton ones."}
  - {agent: codex, model: <bedrock model>, usd: "100.00",
     instructions: "Owns serving flags and tuned kernel configurations; leaves kernel code alone."}
plugin: {name: triton-tuning, digest: "sha256:<digest>"}
evaluator: llama-chat
budget: {device_hours: 40}
```

It names an evaluator the team created first, stricter on accuracy than the
default, on MMLU-Pro:

```yaml
# POST /v1/evaluators
name: llama-chat
accuracy: {dataset: mmlu_pro, max_drop: 0.005}
perf: {min_effect: 0.03}
```

**Start.** The scheduler runs the baseline tasks first.

- `stage-data` puts the weights and the trace on the data volume.
- `baseline` profiles the pinned engine on the chat trace. SiluAndMul takes 3.0% of step time, and the device is idle 9% of the time, waiting on the CPU scheduler.
- `baseline` also records the hidden references.
- Four `aa` tasks set the noise bar at 0.7%.

The evaluators write the profile to the notebook. Then both researchers' sessions
start on the dev pool.

**EXP-1, a fused kernel.** `researcher-1`, the kernel owner, reads the profile and submits a Triton
SiluAndMul kernel as a `kernel` candidate with `ops: ["SiluAndMul"]`.

| Stage | Verdict | Summary |
|---|---|---|
| `static` | pass | plugin package, 4 files, no library fallback |
| `correctness` | pass | 64 secret-seed inputs per shape class, edge shapes, sentinels clean, at most 2 ULP against float64, deterministic |
| `micro` | pass | 2.1x faster [2.0, 2.2] at the trace's shapes. The bound with unlimited speedup is +3.1%, above the 3% minimum, so it continues. |
| `integration` | pass | greedy tokens identical on the hidden prompts, batch invariant, GSM8K -0.1 points |
| `e2e` | no gain | capacity +0.4% [-0.3, +1.1] over 4 blocks, below the 0.7% noise bar and the 3% minimum |
| `attribution` | explained | predicted +1.6%, measured +0.4%. The device's idle share rose from 9% to 10%: the decode step is bound by the CPU scheduler at the baseline's capacity. |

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

EXP-1 ends as `no_gain`. The evaluators post the finding: "SiluAndMul is 3% of
step time on the workload, and decode is bound by the CPU scheduler." This
measures the owner's point. A kernel that is twice as fast in isolation makes
no difference in the engine that stands out from noise.

**EXP-2, a configuration that dies at integration.** `researcher-2`, the configuration owner, submits
`--kv-cache-dtype fp8`. `static` passes. In `integration`, greedy outputs
diverge on 31% of held-out prompts, against 0.4% across A/A runs, and the GSM8K
screen drops 2.6 points, past `llama-chat`'s 0.5-point margin, so the experiment
ends as `rejected` with rule `integration.accuracy` and never uses a benchmark
hour. An fp8 change that stayed within the margin would go on to `e2e`.

**EXP-3, a configuration that wins.** `researcher-2` reads EXP-1's finding and
submits a configuration with EXP-1 as its parent. It raises `--max-num-seqs`
and `--max-num-batched-tokens`, so the CPU scheduler forms larger batches.

| Stage | Verdict | Summary |
|---|---|---|
| `static` | pass | flags only |
| `integration` | pass | greedy tokens identical, GSM8K +0.1 points |
| `e2e` | pass | capacity +5.8% [+4.6, +7.0] over 5 blocks, at TTFT p99 under 500 ms and ITL p99 under 50 ms: from $0.62 to $0.59 per 1M output tokens |
| `attribution` | explained | no prediction for a configuration. Mean running batch size rose from 212 to 251, and the device's idle share fell from 9% to 6%. |
| `confirm` | pass | capacity +5.5% [+4.1, +6.9] on a second H100 node |

EXP-3 becomes `verified` and takes first place on the leaderboard. Its bundle
holds the two flags, the reports, and the fingerprints, ready for a pull request
or for the owner's serving configuration.

## Roadmap {#roadmap}

The evaluators come first, as a command on one NVIDIA machine, and it proves
itself on three open vLLM pull requests (H.6). The platform layers come after
that. H.8 runs the first real campaign with researchers on one GPU, before
Kubernetes, the UI, or Trainium. H.9 moves the control plane onto EKS, and H.10
makes the whole AWS side reproducible.

| Step | Title | Depends on | Needs | Status |
|---|---|---|---|---|
| H.0 | `chore!: remove the RL reward layer, tag v0.2-rl` | none | none | done |
| H.1 | `feat(harness): domain records, candidates, reports, fingerprints` | H.0 | none | done |
| H.2 | `feat(harness): Executor, DockerExecutor, evaluator and runner roles, FileArtifactStore` | H.1 | GPU for live | done |
| C.1 | `feat(api): the campaign API contract` | H.2 | none | done |
| C.2 | `feat(evaluators): named evaluators, with an accuracy part and a perf part` | C.1 | none | done |
| C.3 | `refactor: packages by concern, models in records.py, layers as lint` | C.2 | none | done |
| C.4 | `feat(aws): shared boto3 clients, tested against AWS Emulator` | C.3 | Docker | done |
| C.5 | `feat(artifacts): S3ArtifactStore` | C.4 | Docker | done |
| H.3 | `feat(evaluators): e2e stage and gate run for configuration candidates` | H.2 | GPU | next |
| H.4 | `feat(evaluators): datasets, accuracy evals, and the integration stage` | H.3 | GPU | planned |
| H.5 | `feat(evaluators): correctness, micro, and attribution for kernels` | H.4 | GPU | planned |
| H.6 | `docs(reports): acceptance reports for three vLLM [Perf] pull requests` | H.5 | GPU, two nodes preferred | planned |
| H.7 | `feat(api): control plane on Docker: campaigns, experiments, OIDC, scheduler, evaluator service` | H.6 | GPU for live | planned |
| H.8 | `feat(research): Researcher family, lab tools, gateway, first campaign` | H.7 | GPU; one EKS GPU node for the Box check | planned |
| H.9 | `feat(harness): KubernetesExecutor on EKS with JobSet and Kueue, S3 completion` | H.8 | EKS cluster; GPU node for live | planned |
| H.10 | `feat(deploy): Helm chart and Terraform for AWS` | H.9 | AWS account | planned |
| H.11 | `feat(deploy): benchmark pool on EKS and the neighbor-noise study` | H.10 | EKS, GPU nodes | planned |
| H.12 | `feat(ui): campaign UI` | H.7 | none | planned |
| H.13 | `feat(targets): Trainium 2 on Trn2 with vllm-neuron and NKI` | H.9 | EKS, trn2.48xlarge | planned |
| H.14 | `feat(proposers): OpenEvolve and ShinkaEvolve evaluators` | H.7 | none | planned |
| H.15 | `feat(evaluators): compiled patches and the formal tier` | H.9 | EKS, GPU | planned |
| H.16 | `feat(research): the SwiftArena harness plugin` | H.8 | GPU | planned |
| H.17 | `feat(research): StrandsResearcher` | H.8 | GPU | planned |

```text
H.0 → H.1 → H.2 → H.3 → H.4 → H.5 → H.6 (decision) → H.7 ┬→ H.8 ┬→ H.9 ┬→ H.10 → H.11
                                                           │      ├→ H.16 ├→ H.13
                                                           │      └→ H.17 └→ H.15
                                                           ├→ H.12
                                                           └→ H.14
```

C.1 to C.5 came between H.2 and H.3. They fixed the API's contracts and the
evaluators, enforced the package layers as lint, and built the AWS clients and
the S3 store, ahead of the control plane in H.7 and EKS in H.9, which build on
them. H.3 is next.

H.6 is a decision point:
continue if at least one report materially corrects a claimed gain and an author
or maintainer says they would use the gate. Otherwise narrow the scope or stop
before the platform layers.

### H.0 Prune and tag
- [x] Files: delete `swiftarena/annotate/`, `tests/annotate/`, `swiftarena/sources/`, `swiftarena/testing/contracts/source.py`, `scripts/bench_runner.py`, `docs/src/guides/{judges,datasets}.md`, `docs/src/reference/{annotate,sources}.md`. Delete `swiftarena/sandboxes/{modal,fargate,fargate_stack}.py`, their tests, and `infra/aws/`. Edit `swiftarena/{__init__,components,types}.py`, `scripts/check_docs.py`, `tests/test_layering.py`, `docs/src/{design,roadmap,index,architecture}.md`, `docs/mkdocs.yml`, `README.md`, `pyproject.toml`.
- [x] Change: tag `v0.2-rl` on the commit before. Remove the annotate and `jsonl` entries from `BUILTINS`, and `Item` and `Completion` from the core. The design and roadmap keep the core sections and point to this page.
- [x] Result: the core installs and passes CI with no RL code. The research pages still build.
- [x] Unit: the remaining suite passes. The layering test checks that no core module imports the packages above it. `scripts/check_docs.py` passes.
- [x] Live: the existing sandbox and serving live jobs pass unchanged. Perf: n/a.

### H.1 Domain records
- [x] Files: `swiftarena/records.py`, `swiftarena/{campaigns,experiments,evaluators,targets,researchers}/`, `swiftarena/components.py`, `swiftarena/errors.py`, tests.
- [x] Change: the records in [Domain model](#domain-model), `campaign.yaml` loading, candidate fingerprints, the duplicate rule, the frozen goal, and an allowlist mode in `build` that accepts registry names only.
- [x] Result: a campaign file parses into typed records, or fails with an error that names the field.
- [x] Unit: every record round-trips through JSON. An empty `ConfigCandidate` and a `KernelCandidate` without ops are refused. Changing the goal changes the campaign fingerprint, and changing the budget doesn't. `build` in allowlist mode refuses an import path. Live: n/a. Perf: n/a.

### H.2 Executor, evaluator, and runner
- [x] Files: `swiftarena/executors/{records,base,docker,frame,testing}.py`, `swiftarena/artifacts/{records,base,file,memory,testing}.py`, `swiftarena/api/routes/tasks.py`, `swiftarena/api/sockets.py`, `swiftarena/{worker,cli}.py`, `infra/images/worker.Dockerfile`, golden manifests, tests. Each family's test helpers live beside it, in its `testing.py`, because the core's `swiftarena.testing` may not import the packages above the core.
- [x] Change: `Executor` and its manifest checks, `DockerExecutor` with a per-task internal network for an engine and its evaluator, `ScriptedExecutor`, the worker entrypoint with the `engine`, `evaluator`, and `runner` roles, the runner's framed report, report keys, and `ArtifactStore` with the file and memory stores. Containers upload through a Unix socket that the launching process serves: `gate run` until H.7, then the API.
- [x] Result: an engine container with no egress and its evaluator run on one GPU, the evaluator's report lands under its task's key, and a new process finds it.
- [x] Unit: the manifest checks refuse egress from a candidate, a token, root, an AWS role on a data-plane pod, and an unpinned image. A framed runner report with a wrong length or digest is refused. A second launch is a no-op. A second create of one report key fails. `ArtifactStoreContract` passes on both stores.
- [x] Live (GPU): `ExecutorContract` on Docker. The egress probe fails from a candidate container, the engine container accepts only its own evaluator, and `nvidia-smi -L` inside it shows exactly one device. Perf: container start to the evaluator's first response from the engine, recorded. Measured on 2026-12-17 on one A100-SXM4-40GB with Docker 25.0.18: 66.9 s and 67.4 s from engine start to the evaluator's first answer, for vLLM v0.35.0 serving Qwen3-0.6B. The first egress probe reached the host's SSH port from the internal network, which the network option in [Executor](#executor) closed.

### C.1 The campaign API contract
- [x] Files: `swiftarena/api/{app,auth,errors}.py`, `swiftarena/api/models/{common,campaigns}.py`, `swiftarena/api/routes/campaigns.py`, `swiftarena/api/services/campaigns.py`, `docs/src/reference/openapi.json`, tests. The task routes moved from `swiftarena/api/` to `swiftarena/api/` first, with no change in behaviour.
- [x] Change: the campaign definition: a `team`; a Hugging Face `model`; a `goal`, either latency SLOs, where capacity within them is measured, or throughput, where the peak is; one `workload` of fixed input and output lengths; `hardware`, an accelerator type on an EC2 instance with its price per hour; a baseline `engine` that is only a kind and a pinned image; `researchers` as a list, each scoped by its instructions and capped in USD; one `plugin`; and a `budget` of device hours. An `evaluator` named by the campaign: created through `/v1/evaluators`, never changed, deleted only while no campaign names it, with an `accuracy` part (one of AIPerf's benchmarks and the allowed drop) and a `perf` part (the minimum effect); a built-in `default`. A `paused` state. The campaign routes over a `CampaignService`, with `MemoryCampaignService`, problem details for every error, `ETag` and `If-Match`, `Idempotency-Key`, cursor paging, and an auth dependency that refuses every request until a verifier is configured.
- [x] Result: the contract is fixed and committed, and later steps build storage behind `CampaignService` without changing a route.
- [x] Unit: every route and every error, through `httpx2`'s ASGI transport. The committed `openapi.json` matches the app, and every error response in it is a problem. Live: n/a. Perf: n/a.

### C.2 Evaluators
- [x] Files: `swiftarena/evaluators/records.py`, `swiftarena/api/models/evaluators.py`, `swiftarena/api/routes/{common,evaluators}.py`, `swiftarena/api/services/{evaluators,paging}.py`, `docs/src/reference/openapi.json`, tests.
- [x] Change: an evaluator is a name, an `accuracy` part (one of AIPerf's accuracy benchmarks and the most a candidate may drop below the baseline), and a `perf` part (the least gain that counts). `POST`, `GET`, and `DELETE /v1/evaluators`, with no way to change one: a name is taken once, and one that a campaign names can't be deleted. A built-in `default`, GSM8K within 2 points and a 3% gain. A campaign names one evaluator; a task's pod may read evaluators but not write them. `MAX_BLOCKS` stays one constant.
- [x] Result: a campaign's rules can't change under it, and each stage report records the whole evaluator that judged it.
- [x] Unit: every route and its errors; an unsupported dataset and an out-of-range bound are refused; a pod can't create or delete; a client needs the evaluator scopes; a deleted evaluator is refused while a campaign names it. Live: n/a. Perf: n/a.

### C.3 Packages by concern, and the layers as lint
- [x] Files: `swiftarena/{records,worker,cli}.py`, `swiftarena/{artifacts,researchers,targets,evaluators,campaigns,experiments,executors}/`, `scripts/check_code_rules.py`, `pyproject.toml`, `.github/workflows/ci.yml`, tests.
- [x] Change: `swiftarena/harness/` split into one package per concern. Every package keeps its public models in its `records.py`, and the API keeps its own under `swiftarena/api/models/`. `lint-imports` (import-linter) reads the layers from `pyproject.toml` and fails on an import that crosses one upward; `scripts/check_code_rules.py` fails on a module in no layer, on a layer whose import loads one above it, and on a model outside its package's `records.py`. Both run in CI after mypy, in place of `tests/test_layering.py`.
- [x] Result: a reader knows where a package's data is defined, and a new package can't dodge the import rules.
- [x] Unit: a planted violation of each rule fails its check: an upward import, a sibling import, a lazy import in a function, a package left out of the layers, a module loaded by name at import, and a model outside `records.py`. Live: n/a. Perf: n/a.

### C.4 AWS clients
- [x] Files: `swiftarena/aws/{records,clients}.py`, `infra/images/aws-emulator.Dockerfile`, `tests/emulator.py`, tests.
- [x] Change: boto3 clients for S3, DynamoDB, SQS, and Bedrock Runtime, made once from one `AwsConfig` and shared, with standard retries, timeouts, and a `swiftarena-<version>` user agent. Credentials come only from the default chain; `AwsConfig` has no field for a key. Async code calls the clients through `asyncio.to_thread`, and reads a streamed response with `iterate_in_thread`. The tests marked `emulator` run them against [AWS Emulator](https://github.com/aws/aws-emulator), pinned and installed only after checking AWS's signature, the key's fingerprint, and the package's digest, with telemetry off and its port on loopback only. CI runs them in their own job.
- [x] Result: the control plane reaches S3, DynamoDB, SQS, and Bedrock through one policy, tested without an AWS account.
- [x] Unit: the config is validated and every client follows the policy, offline. Against the emulator: create-only S3 writes and presigned uploads, an unsigned request refused, DynamoDB conditional creates and all-or-nothing transactions, SQS delivery, and Bedrock replies and streams. Live: n/a. Perf: n/a.

### C.5 The S3 artifact store
- [x] Files: `swiftarena/artifacts/s3.py`, tests.
- [x] Change: `S3ArtifactStore` on the shared clients, under the file store's keys. Every create is a PutObject with `If-None-Match: *`: 412 means the key exists, and 409 `ConditionalRequestConflict` is retried until S3 decides. A refusal such as 403 is an error, never read as a missing object. Listings page past 1,000 keys. `MemoryArtifactStore` is removed; the offline tests use `FileArtifactStore` in a temporary directory.
- [x] Result: the collab space's tree has a store in S3 with the same guarantees as on disk.
- [x] Unit: `ArtifactStoreContract` against AWS Emulator, a listing of 1,005 keys, and, offline, a conflict retried until S3 decides, a 403 on each operation, and the spec's rebuild through the registry. Live: n/a. Perf: n/a.

### H.3 The e2e stage and `gate run`
- [ ] Files: `swiftarena/targets/{base,nvidia}.py`, `swiftarena/builders/{base,vllm}.py`, `swiftarena/evaluators/{e2e,stats,supervisor}.py`, `swiftarena/serving/bench.py`, `swiftarena/cli.py`, tests.
- [ ] Change: `NvidiaTarget`, `VllmBuilder` for configuration candidates, the supervisor and its control port, ABBA turns driven by the evaluator, the concurrency sweep with interpolated capacity and the fixed-rate run, with per-request checks from `profile_export.jsonl`, the statistics and stopping rule, A/A noise bars, and `swiftarena gate run <candidate> --target <spec> --workload <workload>`.
- [ ] Result: one command judges a configuration candidate against the pinned baseline on one H100 and writes a fingerprinted report.
- [ ] Unit: the statistics on recorded runs, including the directional rule at 5 runs or fewer. A scripted candidate that leaves a background process is caught before the next baseline turn. A candidate process can't bind the control port, and the supervisor refuses a connection from loopback. The bench adapter reads a recorded AIPerf replay's `profile_export.jsonl` and drops the warmup's requests.
- [ ] Live (GPU): A/A on the dense 8B model with a chat-shaped workload and a long-prompt one. A flag change with a known effect, such as halving `max-num-seqs`, shows the right sign. Perf: the A/A spread over 10 comparisons, which sets the default block count, and the wall time of one stage.

### H.4 Datasets, accuracy, and integration
- [ ] Files: `swiftarena/evaluators/integration.py`, `swiftarena/serving/base.py` (public gates), `swiftarena/evaluators/accuracy.py`, tests.
- [ ] Change: the evaluator's accuracy eval, AIPerf's benchmark for its dataset pinned to a commit, seeded dev and held-out splits, AIPerf accuracy evals in both modes with paired statistics from `accuracy_export.jsonl`, the benchmark plugins that load pinned splits, the integration pod with served-output comparison on held-out prompts from AIPerf's raw export, the batch-invariance probe and the eval screen, accuracy evals and fidelity probes inside `e2e`, and the anonymous gate and `probe` called from the evaluator.
- [ ] Result: a configuration that changes outputs is rejected before any benchmark hour.
- [ ] Unit: scripted engines that change one token, that depend on batch composition, that answer unkeyed requests, and that answer probes differently from eval traffic each fail with their own rule. An evaluator whose dataset's held-out split is too small to detect its `max_drop` is refused. A score far above the baseline's is `held`. The paired bootstrap and McNemar's test on a recorded pair of `accuracy_export.jsonl` files match a hand computation.
- [ ] Live (GPU): first check that a split plugin sends the same prompts as AIPerf's built-in `gsm8k`, `mmlu_pro`, and `math_500`, and that `profile_export_raw.jsonl` keeps vLLM's logprobs. Then `--kv-cache-dtype fp8` and a known-safe flag on the 8B model. Record both verdicts. Perf: the stage's wall time.

### H.5 Kernel stages and attribution
- [ ] Files: `swiftarena/evaluators/{static,correctness,micro,attribution,profile}.py`, protocol fixtures of known-good and known-bad kernels, tests.
- [ ] Change: the correctness protocol and the micro protocol in full, tuned kernel configuration files and Triton kernels through vLLM's plugin entry point, the baseline profile, attribution, and the early stop on the Amdahl bound.
- [ ] Result: kernel and tuned-configuration candidates go through the whole ladder, and the report sets the predicted gain against the measured one.
- [ ] Unit: every fixture in the anti-gaming table fails with its rule: constant output, an input copy, a pointer cache, a precision downgrade, a lazy tensor, work on a hidden stream, and a patched timer. Known-good kernels pass. The Amdahl arithmetic is checked on fixed profiles.
- [ ] Live (GPU): a fused-MoE configuration on the MoE model, such as Qwen3-30B-A3B, and one Triton kernel on the 8B model. Perf: the predicted against measured gain for each, with the limiter named.

### H.6 Three acceptance reports
- [ ] Files: `docs/src/reports/` with three reports and their fingerprints.
- [ ] Change: no code. Run `gate run` on three open vLLM "[Perf]" pull requests: one tuned fused-MoE configuration, one Triton or Python kernel change, and one more of the author's choice. Use a chat-shaped workload and a long-prompt one. Confirm on a second device where one exists. Share each report with the pull request's author and reviewers.
- [ ] Result: three public reports, and the decision rule applied.
- [ ] Unit: n/a. Live (GPU): the three runs. Perf: each report's interval, run count, and limiter, checked against the benchmark checklist.

### H.7 Control plane on Docker
- [ ] Files: `swiftarena/api/`, `swiftarena/scheduler/`, `swiftarena/evaluators/service.py`, `swiftarena/state/{base,dynamo,memory}.py`, `swiftarena/testing/state.py`, tests.
- [ ] Change: FastAPI on `StateStore` with `DynamoStateStore` and `MemoryStateStore`, the campaign, experiment, report, notebook, and leaderboard routes, OIDC through Authlib, client-credentials tokens, the startup refusal and the test bypass, the reconcile loop, upload URLs with the epoch check, leases, retries, budgets, the evaluator service, and the Unix-socket identity for `DockerExecutor`.
- [ ] Result: a campaign created through the API runs its baseline and judges submitted candidates on one GPU machine.
- [ ] Unit: the scheduler converges after a crash at every step in the crash table, through `ScriptedExecutor`. A stale lease epoch gets no upload URL. A repeated report changes nothing. `StateStoreContract` passes offline and against DynamoDB Local. Every route refuses an anonymous request. The server exits with no issuer, and with the bypass on a non-loopback address.
- [ ] Live (GPU): an outside script submits EXP-3 from the worked example through the API and reads its report. Perf: the scheduler's loop time with 1,000 open tasks.

### H.8 Researchers and the first campaign
- [ ] Files: `swiftarena/researchers/{base,claude_agent,codex}.py`, `swiftarena/plugins.py`, `swiftarena/testing/researcher.py`, `swiftarena/lab.py`, the built-in `swiftarena-lab` plugin, `swiftarena/gateway/`, researcher images, the Box prototype's policy and pod settings, tests.
- [ ] Box check first: Strands Box in an x86-64 GPU pod on one EKS GPU node, with `hostUsers: false`, `procMount: Unmasked`, an `Unconfined` seccomp profile, and a GPU from the NVIDIA device plugin that works inside the box. Record the node image's containerd and runc versions. Until this passes, the Box flag stays off and researcher pods rely on pod-level isolation.
- [ ] Change: `Researcher` and its three implementations, plugins (push, pinning by digest, loading per agent), the `swiftarena lab` commands, the Bedrock gateway with per-session keys, metering from Bedrock's counts, and reservations, playground sessions, lineage, evaluator findings, the generated leaderboard, and the Box prototype behind its flag.
- [ ] Result: the [worked example](#worked-example) runs end to end on one H100 with two real agents.
- [ ] Unit: `ResearcherContract` offline. A session past its researcher's USD budget gets a 429 and ends. A streamed response reaches the agent byte for byte. A model outside the campaign's list is refused. A researcher sees summaries and never sees `evaluator` artifacts. A Codex session records a plugin's hooks as skipped. An MCP server with a `url` is refused. With Box on, the agent sees only a placeholder for its session key, and a policy that caps `swiftarena lab bench` calls per hour refuses the next call.
- [ ] Live (GPU): the worked example's campaign, with real numbers replacing the illustrative ones. Perf: tokens and device-hours per verified experiment.

### H.9 Kubernetes on EKS, JobSet, and Kueue
- [ ] Files: `swiftarena/executors/kubernetes.py`, the JobSet and Kueue object renderer, NetworkPolicies, token review in the API, the scheduler's SQS consumer, golden manifests, tests.
- [ ] Change: `KubernetesExecutor` with one JobSet per engine stage and Jobs for the rest, LocalQueues per campaign, flavors and ClusterQueues per pool and work class, priority classes, the bench-slot request, pod-bound tokens, presigned uploads, and completion through S3 events and listing. `S3ArtifactStore` landed early, with the AWS clients; H.9 adds its upload URLs.
- [ ] Result: the same campaign runs on a development EKS cluster, queued and preempted by Kueue, and every task completes through its report object. H.10's Terraform later reproduces the cluster.
- [ ] Unit: golden JobSets, Jobs, NetworkPolicies, and Kueue objects. The scheduler handles eviction without a new attempt. A dropped event is recovered by listing, and a repeated one changes nothing.
- [ ] Live (EKS, then GPU node): `ExecutorContract` on kind with faked devices, then on EKS with one GPU node. A candidate pod's egress probe fails. An engine pod refuses every pod but its evaluator. A researcher pod's token works on the API and fails on the Kubernetes API. An upload URL fails from outside the VPC. Perf: time from JobSet creation to admission with an idle queue, and from report upload to `done`.

### H.10 Helm chart and Terraform
- [ ] Files: `deploy/helm/swiftarena/`, its values schema, its Helm tests, `deploy/terraform/aws/`, `docs/src/guides/deploy.md`.
- [ ] Change: the chart and the Terraform configuration in [Deployment](#deployment), with the chart's preflight checks and the anonymous-refusal test.
- [ ] Result: `terraform apply` and then `helm install` in an empty AWS account give a working control plane that refuses anonymous requests.
- [ ] Unit: rendered templates match golden files. The schema refuses `0.0.0.0/0`, `::/0`, the security-groups annotation, and a literal secret. `terraform validate` passes, and a check on the plan finds no public bucket, no public database, and no `0.0.0.0/0` ingress.
- [ ] Live (AWS account): apply, install, run the Helm test, run one campaign, uninstall the chart, and find nothing left behind in the cluster. Read back the bucket's Block Public Access settings and the database's deletion protection. Perf: time from `terraform apply` to the first admitted task.

### H.11 Benchmark pool and neighbor noise
- [ ] Files: `deploy/helm/swiftarena/templates/node/`, `swiftarena/node.py`, the benchmark NodePool in `deploy/terraform/aws/`, a study page under `docs/src/reports/`.
- [ ] Change: the clock-lock DaemonSet, the bench-slot advertiser, telemetry, preflight checks for the CPU manager and Topology Manager, and the benchmark pool's Karpenter settings.
- [ ] Result: benchmark nodes lock clocks, refuse untolerated pods, and report their noise bars in the UI.
- [ ] Unit: the DaemonSet's renders and node checks.
- [ ] Live (EKS, GPU nodes): A/A spread on P5 nodes with 1, 2, and as many slots as the node has devices, with and without the CPU manager. Perf: the study decides the default slots per node.

### H.12 UI
- [ ] Files: `ui/` (React, TypeScript), the generated API client, the API's static route.
- [ ] Change: the views in [UI scope](#ui).
- [ ] Result: a person runs the worked example's campaign from the browser.
- [ ] Unit: component tests on recorded API responses. The generated client matches the API's schema. Live: the worked example from a browser. Perf: the experiments table with 5,000 rows.

### H.13 Trainium 2
- [ ] Files: `swiftarena/targets/neuron.py`, `swiftarena/builders/vllm_neuron.py`, NKI fixtures, tests.
- [ ] Change: dev and benchmark pools of trn2.48xlarge nodes, `NeuronTarget` with `aws.amazon.com/neuron` and the scheduler extension, `VllmNeuronBuilder`, NKI kernels called through `@nki.jit` ([NKI](https://awsdocs-neuron.readthedocs-hosted.com/en/latest/nki/guides/framework_custom_op.html)), Neuron Explorer profiles, and compilation on the compile queue.
- [ ] Result: the same protocol, models, and traces run on Trainium 2.
- [ ] Unit: golden Neuron manifests, and NKI fixtures through the correctness protocol on the simulator, for correctness only.
- [ ] Live (Trainium 2 on Trn2): A/A, then one vllm-neuron change with a public report. Perf: compile time and the A/A spread without clock locking.

### H.14 Proposer plug-ins
- [ ] Files: `swiftarena/proposers/{openevolve,shinka}.py`, examples.
- [ ] Change: evaluator functions that submit a candidate through the API and return the verdict and the gain.
- [ ] Result: an evolutionary search scores its candidates with the evaluators.
- [ ] Unit: against a scripted API. Live: one short OpenEvolve run on a configuration space. Perf: candidates judged per device-hour.

### H.15 Compiled patches and the formal tier
- [ ] Files: `swiftarena/evaluators/{build,formal}.py`, the build image, tests.
- [ ] Change: a build stage for C++ and CUDA patches on the compile queue, with compiled artifacts cached by fingerprint, and Faial's data-race check on CUDA kernels as evidence in `correctness`.
- [ ] Result: engine patches that touch compiled sources can be judged.
- [ ] Unit: a racy fixture fails the formal check. A patch that breaks the build fails with rule `build.compile`.
- [ ] Live (cluster, GPU): one compiled vLLM patch through the ladder. Perf: build time, cold and cached.

### H.16 The SwiftArena harness plugin
- [ ] Files: `plugins/swiftarena-harness/` in the Claude Code plugin layout, tests.
- [ ] Change: the contents the owner decides first. Candidates are profiling skills, reading the attribution report, kernel and configuration tuning playbooks, and Triton and NKI skills. The campaign's `harness_plugin` setting, on by default with the default datasets.
- [ ] Result: a campaign on the default datasets loads the plugin in Claude Code and Codex sessions, and each session records what it loaded and skipped.
- [ ] Unit: a Codex session loads the plugin's skills and local MCP servers and records the rest as skipped. A campaign that opts out loads nothing from it.
- [ ] Live (GPU): the worked example's campaign with and without the plugin. Perf: tokens and device-hours per verified experiment, for each.

### H.17 StrandsResearcher
- [ ] Files: `swiftarena/researchers/strands.py`, tests.
- [ ] Change: `StrandsResearcher` on the Strands Agents SDK, with its Bedrock provider pointed at the gateway, and plugin loading under the same rules as the other researchers.
- [ ] Result: a custom agent built with the SDK runs a session and submits through `swiftarena lab`.
- [ ] Unit: `ResearcherContract` offline. Live (GPU): one session that submits a configuration candidate, with all of its model traffic going to the gateway. Perf: tokens per submission.

Later, each behind its own decision: shadow and canary promotion, models that
span several nodes with LeaderWorkerSet and topology-aware scheduling,
Inferentia 2 behind the same `Target` interface, other clouds and on-premises
clusters, MultiKueue across clusters, and engine rewrites as a candidate class.

## Decisions {#decisions}

| Decision | Why |
|---|---|
| One repository, pruned, with the RL layer tagged as `v0.2-rl` | The core's specs, connector families, sandboxes, and serving gates carry over. Deleting the rest first leaves a smaller base to build on, and the tag keeps it recoverable. |
| The evaluators ship first, as `swiftarena gate run` | Every other part of the harness depends on the gate's verdicts, and three public reports test demand in weeks. Platform layers that come first would rebuild Hyperloom before learning whether anyone wants a neutral gate. |
| A stage the candidate can touch can reject but never accept | Kernels patch timers, hide work on other streams, and detect tests. Measuring from outside the engine's process makes those hacks useless for promotion, so in-process stages only need to be cheap filters. |
| Each engine stage is one JobSet: an engine pod with no egress, and a trusted evaluator pod on the same node | The evaluator measures from outside the engine's pod, so the candidate can't forge a timing or a verdict, and the engine pod still reaches nothing. The control port and presigned uploads leave no shared directory or log channel to forge, and JobSet gives the pair one admission, one deadline, and one success rule. |
| A task completes when its report object for the current epoch exists in S3 | Completion becomes one durable fact that any process can check, instead of a log the scheduler must read before it rotates. Create-only writes and the epoch in the key make duplicates and stale workers harmless, and listing covers lost events. |
| Baseline and candidate alternate in one engine pod, on one device | Same-model devices differ by up to 22%. A trusted supervisor resets processes, files, and the device between turns, so the candidate can't touch the baseline's turn. |
| Goals and minimum effects are registered before a campaign starts, and confirmation repeats each win | A campaign tests many candidates, so some would win on noise alone. A fresh repeat on another device removes most of them. |
| The control plane in Python: FastAPI, the existing pydantic models, and DynamoDB through a `StateStore` | One language for the evaluators, the workers, and the API. The records are already pydantic. |
| A scheduler that creates JobSets and Jobs through the Kubernetes API, with no custom resources or operator of its own | JobSet, Jobs, and Kueue already give queueing, quotas, preemption, and status. An operator would add a second store of truth. Revisit when people want to manage campaigns with `kubectl` or GitOps, or when the scheduler must run without the API, such as across clusters with MultiKueue. |
| Kueue with flavors per pool, ClusterQueues per team and work class, and LocalQueues per campaign | Kueue's admission fair sharing is between LocalQueues, and its preemption policies are per ClusterQueue. This split gives fairness between campaigns and keeps measurements from being preempted. |
| A dedicated benchmark pool, one bench slot per node, whole devices | Neighbor noise on shared nodes is unmeasured, so start with the safe setting, measure it in H.11, and relax it only with data. |
| Clocks locked by a platform DaemonSet | Locking needs root, and candidate pods never get root |
| Amazon S3 for reports, evidence, and artifacts, with no bundled object store | The first releases run on AWS, and the completion protocol uses S3's conditional writes, event notifications, and lifecycle rules. MinIO's community repository is archived and ships no binaries, and a bundled store would be one more stateful service to secure. |
| Amazon Bedrock as the only model provider, through a small gateway of our own | Bedrock returns token counts with every call, so metering needs no proxy product, and the gateway's role replaces every provider key. Claude Code speaks Bedrock's format natively, so the gateway passes requests through unchanged. A proxy such as LiteLLM's would need its own Postgres for per-key budgets. Researcher egress still needs one destination, so plain NetworkPolicy works without domain-name rules. |
| DynamoDB for state, in one table | The design needs conditional creates, fenced moves, reservations, and a few small transactions, which DynamoDB does natively. It has no server, password, or network listener to secure, and in on-demand mode an idle install pays only for storage. Ranking and reporting are per campaign, so no cross-campaign query needs SQL. DynamoDB Local serves one machine, though it isn't open source. |
| Pod-bound service-account tokens for workers, OIDC for people, client credentials for machines, and EKS Pod Identity for control-plane components | Each is a maintained mechanism native to its context. A token scheme of our own would be authentication we invented and would have to secure. Data-plane pods hold no AWS credential, so a candidate or an agent that escapes its process still can't call AWS. |
| The evaluators measure two axes, accuracy and performance, and verifies only when both pass | A faster engine that answers worse is not an optimization. Measuring both against the same engine pod, on the same engine process, keeps a candidate from being fast for one and correct for the other. |
| Campaigns select their datasets, with defaults for generic optimizations | Accuracy and performance depend on the model's traffic, so the owner chooses. Most early candidates, such as kernels and flags, should help any chat model, so a default set lets a first campaign start without dataset work. |
| Accuracy evals through AIPerf's accuracy mode, one benchmark per evaluator from AIPerf's own, with a non-inferiority margin set by the evaluator | AIPerf is maintained by NVIDIA, Apache-2.0, and already our benchmark, so one tool and one client measure both axes against the same engine. It grades GSM8K and MATH-500 with graders aligned to lighteval's, and MMLU-Pro at parity with its authors' evaluation script, and it writes one record per item, which the paired statistics need. It has no IFEval and no long-context benchmark, which lm-evaluation-harness has, so those are gaps we accept for now ([open questions](#open-questions)). Lossless changes and deliberate accuracy trades need different tests: agreement with the baseline, or non-inferiority within a margin. |
| Researchers are existing coding agents, and their tools are one command | Agents are oversupplied, so we build the evaluators, not an agent. Every coding agent can run a command, so one CLI serves Claude Agent SDK, Codex, and the agents that come later. |
| Users bring plugins in the Claude Code plugin layout, and the platform orchestrates the rest | The skills and tools that make an agent good at kernels or serving flags are the user's know-how, and they change faster than the platform. The layout loads natively in Claude Code, and its skills and local MCP servers map onto Codex. Pinning by digest keeps every experiment reproducible. |
| A first-party SwiftArena harness plugin, separate from `swiftarena-lab`, opt-in, and on by default with the default datasets | `swiftarena-lab` holds what every session needs. Optimization know-how is an optional layer, so a campaign can measure its effect like any other plugin, and a first campaign on the defaults gets a useful start. The owner decides its contents. |
| `StrandsResearcher` after H.8, for custom agents | People who build their own agent with the Strands Agents SDK get the same gateway, budgets, and plugin rules. It waits until the first researchers prove the family. |
| Strands Box in researcher pods, behind a flag, prototyped in H.8 | Pod isolation decides where an agent's traffic can go, but not which commands, tool calls, and requests it makes. Box checks each one against a policy, keeps the gateway key out of the agent's sight, and limits actions over time. It is in preview and needs relaxed pod settings, so it waits for the H.8 check, and it never wraps engine or kernel pods. |
| Researcher pods stay on GPU dev nodes | An agent validates a change fastest with a GPU in its own pod: `swiftarena lab bench`, `profile`, and `eval` run against its own engine with no hop. A split, with agents on Graviton or CPU nodes and their GPU work in separate pods, was considered and rejected: every check would become a remote call, and we would own a protocol between the two pods. The cost is that Box's tutorial uses ARM64 workers, so Box must first pass on x86-64 GPU nodes. |
| `KubernetesExecutor`, `DockerExecutor`, and `ScriptedExecutor` as one family | One machine without Kubernetes is the first user's setup. A scripted executor lets the scheduler's crash tests run offline. Each base ships with two real implementations, as before. |
| `DockerSandbox` stays with no first-release caller, and the Modal and Fargate sandboxes are deleted | The owner chose this in H.0. Nothing in this plan calls the Modal or Fargate sandboxes, Fargate has no GPU, and tag `v0.2-rl` keeps both. The family's rules shaped the `Executor` template. Its shape, one coroutine per job, can't survive a restart of the control plane. |
| AIPerf's synthetic workloads for `e2e`'s load tests, with `vllm bench serve` as a cross-check | AIPerf generates seeded, fixed-length traffic at a concurrency or a request rate, and writes per-request records for the SLO checks. It also runs the accuracy evals and the deploy gate's bench, so the harness depends on one benchmark tool. A second client on the first runs catches a measurement bug in either. |
| FlashInfer-Trace for kernel workloads, and fixed input and output lengths for request workloads | FlashInfer-Trace exists and is maintained. A request workload of fixed lengths at a rate or a concurrency is reproducible, and its shape is the whole definition. |
| Patches limited to Python and Triton in the first release | Compiled patches need image builds with no network. Most early classes, tuned configurations, flags, and Triton kernels, need no build. |
| Formal verification reused, starting with Faial | Volta, Revolta, Faial, and GPUVerify exist. ProofWright, KCert, and Gimlet publish no code. A formal check is evidence for a class where it applies, never a promise for all. |
| Optimization classes in order: tuned kernel configurations, serving flags, kernel swaps, correctness fixes, engine rewrites | The order follows how easy each class is to verify and to upstream. vLLM ships 408 tuned fused-MoE files ([configs](https://github.com/vllm-project/vllm/tree/main/vllm/model_executor/layers/fused_moe/configs)), and Hyperloom's largest merged gain, +314%, replaced an untuned Triton default on MI300X ([sglang#41071](https://github.com/sgl-project/sglang/pull/41071)). |
| NVIDIA with vLLM first, on one dense 8B model and one MoE model, under a chat trace and an agentic trace; Trainium 2 second | The owner has NVIDIA GPUs now. Trainium 2 shows that one protocol works across vendors, which no vendor's harness offers. |
| AWS only in the first releases: EKS, S3, SQS, DynamoDB, Bedrock, ECR, and EC2 GPU and Trainium instances | The owner's GPUs and Trainium 2 are on AWS. One provider lets the design use S3's conditional writes and events, DynamoDB's conditional writes, Pod Identity, and VPC endpoints directly, instead of a lowest common denominator. Other clouds come later behind the same chart. |
| No Volcano, KubeRay, or LeaderWorkerSet in the first release | Kueue, JobSet, and Jobs cover one-node stages. LeaderWorkerSet returns when a target spans nodes. |
| A UI in React and TypeScript, served by the API, with a client generated from OpenAPI | One deployable and one login. The generated client keeps the UI's types tied to the API's. |

## Open questions {#open-questions}

1. **Object storage.** Resolved: the first releases use Amazon S3 and bundle no object store ([results](#results)).
2. **Sandboxes.** Resolved: the owner chose to delete `ModalSandbox` and `FargateSandbox` in H.0 and keep `DockerSandbox`. Tag `v0.2-rl` keeps both, so either can come back if a caller needs it.
3. **The API token in pods.** Does a projected token for the API, which the Kubernetes API refuses, meet the intent of "no service-account token mounted"?
4. **Tenancy.** Is several teams on one install, as ClusterQueues and namespaces, the target for the first release, or is one team per install enough?
5. **Idle devices.** One measured pod per node leaves the other GPUs of a multi-GPU benchmark node idle until H.11 measures neighbor noise. A p5.48xlarge has 8 H100s, so 7 sit idle, while a p5.4xlarge has 1 ([EC2](https://docs.aws.amazon.com/ec2/latest/instancetypes/ac.html)). Accept that cost, or benchmark on p5.4xlarge?
6. **Promotion.** What does "bring to production" mean first: a pull-request bundle, or shadow and canary traffic on a serving stack you run? Which stack?
7. **Prices.** Model spend is in USD, from a price table the deployment carries and each campaign snapshots at start. Who keeps that table current as Bedrock's prices change?
8. **Compiled patches.** When do C++ and CUDA engine patches matter? Their build pods need either egress to ECR through a VPC endpoint or a trusted build step.
9. **Hidden tests.** Held-out splits of the selected datasets now cover the accuracy evals. Who writes and rotates the hidden kernel inputs and the private evals: the evaluators, or the campaign's owner?
10. **Public reports.** The moat depends on publishing reports. Is publishing results measured on your hardware acceptable by default?
11. **Hardware.** Which instance types go in the first benchmark pool: P5, P5e, P5en, P6-B200, or G6e? Are there at least two nodes of one type for confirmation?
12. **Data volume.** A local PersistentVolume on each benchmark node's instance-store NVMe loads weights fastest. A p5.48xlarge has 8 × 3,800 GB of it ([EC2](https://docs.aws.amazon.com/ec2/latest/instancetypes/ac.html)). A shared ReadOnlyMany volume is simpler. Which fits? The staging task runs in the control plane's namespace either way.
13. **OpenHands.** Drop it from the plan, given that its CLI is no longer actively maintained?
14. **Codex on Bedrock.** Codex reaches the gateway through Bedrock's OpenAI-compatible Responses API, which serves OpenAI's open-weight models. Is that enough for `CodexResearcher`, or should Codex wait until a model it runs well is on Bedrock?
15. **Remote MCP servers.** Should a campaign be able to open egress from researcher pods to named MCP servers, and who approves it: the campaign's owner or the cluster's operator?
16. **Regions and capacity.** Which region comes first, and do benchmark pools use reserved capacity? Capacity Blocks for trn2.48xlarge are offered only in us-east-2 and ap-south-2, and can be reserved up to 8 weeks ahead ([Capacity Blocks](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-capacity-blocks.html)).
17. **Harness plugin contents.** What goes into the SwiftArena harness plugin first? The owner will decide, and H.16 starts from that list.
18. **Box's pod settings.** Is an `Unconfined` seccomp profile, an unmasked `/proc`, and a user namespace acceptable for researcher pods on dev-pool nodes, in a namespace at the `privileged` level that an admission policy guards?
19. **Long-context accuracy.** AIPerf has no long-context eval, so the default set has none since RULER left it. Attention and KV-cache changes break first at long context, and a workload with long prompts reaches them only if its campaign asks for one. What covers it: a RULER-style AIPerf benchmark plugin of our own, fidelity probes at the traces' lengths, or the owner's own long-context eval?
20. **Proof-carrying kernels.** A Lachesis proof can show a kernel candidate safe and accurate, but it is written by hand for each build. Can a researcher write or repair one within a campaign's budget, for example adapting the FlashAttention-4 proof to a changed tile schedule? Who writes the theorem statement for each op: the protocol, or the campaign's owner?

## Risks {#risks}

| Risk | Signal | Response |
|---|---|---|
| AMD or AWS widen their tools: Hyperloom adds NVIDIA, or AWS extends its Neuron agents to acceptance on Trainium | a release or an announcement | Neutrality and a published protocol are the answer, so publish reports from H.6 onward. Accept their output as proposers. |
| vLLM turns its perf CI into a bot that gates candidates | a gating job on "[Perf]" pull requests | Offer the protocol and the reports to vLLM, and stay the gate for other engines and for self-hosters |
| Benchmark noise on shared clusters swamps small gains | A/A noise bars above the minimum effect | A dedicated pool, one slot per node, locked clocks, Guaranteed pods, ABBA blocks on one device, and the H.11 study. A node whose A/A spread grows is taken out of the pool. |
| The evaluators get gamed | a gain that the profile can't explain, or many `held` experiments from one researcher | Inside stages can't promote, hidden inputs rotate, the checker is tested on known-bad fixtures, and a person reads every `held` result. Track rejections per researcher. |
| Engine churn makes integration a permanent cost | a pinned vLLM that breaks a builder | Pin per campaign. The repository pins vLLM 0.35.0 for NVIDIA, while vllm-neuron pairs with vLLM 0.32.0, so each target keeps its own pin. |
| Trainium has no documented clock locking, and its compiles are long | a wide A/A spread on Trainium, and slow stages | More blocks, a separate compile queue, and compiled artifacts cached by fingerprint |
| Sandboxed runtimes are immature with devices | gVisor's nvproxy has gaps, Kata's GPU support is a preview, and no source covers Neuron | Researcher pods fall back to runc with hardening. Candidate pods rely on having no egress. |
| Agent tokens cost more than the device time | AMMO's three pull requests cost about $10,237 in tokens ([AMMO](https://arxiv.org/html/2612.15505)) | A required USD cap per researcher, and the H.8 cost measurement before a larger campaign |
| The gateway falls behind the agents' API features | an agent feature fails through the gateway | The gateway passes Bedrock's format through unchanged and reads usage without rewriting. `ResearcherContract` runs live on each Claude Code and Codex upgrade. |
| Bedrock quotas throttle a busy campaign | `ThrottlingException` from Bedrock | The gateway returns Bedrock's 429 to the agent, which retries. Quotas are per account and Region, so a large campaign asks for an increase before it starts. |
| Kueue's API changes between releases | a deprecated field | Pin the Kueue chart version, and render Kueue objects from one module |
| AIPerf changes its flags, exports, or graders between 0.x releases | a bench, replay, or accuracy test fails after a bump, or a score moves when only AIPerf changed | Pin one minor release, record its version in every report, compare runs only within one version, and parse exports against files recorded from real runs |
| AIPerf can't run the evaluators' splits or keep logprobs | H.4's live checks fail | Score only held-out items from a full benchmark run, joined on `conversation_id`, and read logprobs with a small client of our own for the `integration` comparison |
| An S3 event is lost or arrives late | a task whose report object exists while it stays `running` | The scheduler lists its open prefixes at start and every 5 minutes, and a task whose pods ended reads its own key. A repeated event changes nothing. |
| A kernel pod's runner line is lost | kubelet log rotation, or a scheduler down for more than a day | Reports stay well under the rotation size, kernel Jobs keep 24 hours after they finish, and a lost report reruns the stage |
| GPU and Trainium capacity is scarce | NodeClaims that stay pending, or Capacity Blocks sold out in the region | Reserve Capacity Blocks for benchmark pools, keep dev pools small, and let Kueue queue the rest |
| AWS first ties the design to one provider | a self-hoster on another cloud or on premises | Keep S3 behind `ArtifactStore`, DynamoDB behind `StateStore`, and SQS behind one event-source module in the scheduler, so another provider means new implementations, not a new design |
| Strands Box changes or stalls in preview | a breaking release, or the H.8 check failing on x86-64 GPU pods | The flag stays off, and researcher pods keep pod-level isolation |
| Demand for a neutral gate is weak | H.6's decision rule fails | Stop before the platform layers. |
