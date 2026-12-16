# Roadmap

SwiftArena is an open-source, self-hostable reward layer for RL on LLM agents.
It tells you whether a reward signal can be trusted before a trainer optimizes
against it, and it records every reward a trainer receives so a run can be
audited afterwards. Its core holds what rewards need: models, sources,
sandboxes, and inference infra. SwiftAnnotate, in `swiftarena.annotate`, holds
the judges, the labeler, and the trust checks on top of them. Text comes first:
prompt and response pairs, then LLM agent trajectories.

SwiftArena integrates with the ecosystem instead of rebuilding it. TRL, verl,
and the `verifiers` library run environments and training, LiteLLM reaches
every model provider, and vLLM and Ollama serve open models.
[Design](design.md) defines the abstractions every PR below builds on.

## Landing order

| PR | Title | Depends on |
|---|---|---|
| 0.1 | `chore: replace v0.1 with tooling scaffold` | none |
| 0.2 | `feat(core): types, errors, Backend, RetryPolicy, ScriptedBackend` | 0.1 |
| 0.3 | `feat(backends): OpenAIBackend with provider registry and output strategies` | 0.2 |
| 0.4 | `feat(labeler): annotators, code judges, Labeler, LabelRecord` | 0.2 |
| 0.5 | `feat(runner): label_dataset with idempotent resume` | 0.4 |
| 0.6 | `feat(tasks): text classification, rubric judge, text code judges` | 0.3, 0.5 |
| 0.7 | `refactor(connectors): family bases, contract suites, package layout` | 0.6 |
| 0.8 | `docs: README, site, and connector guide for the new API` | 0.7 |
| I.1 | `feat(serving): DeployTarget, models.yaml, ComposeTarget` | 0.7 |
| I.2 | `test(contract): provider contract suite in CI` | 0.3, I.1 |
| N.1 | `feat(backends): replace OpenAIBackend with LiteLLMBackend` | I.2 |
| I.3 | `feat(serving): AwsTarget` | I.2 |
| I.4 | `feat(serving): ModalTarget` | I.2 |
| S.1 | `feat(sandboxes): Sandbox base, contract suite, DockerSandbox` | 0.7 |
| S.2 | `feat(sandboxes): ModalSandbox` | S.1 |
| S.3 | `feat(sandboxes): FargateSandbox` | S.1 |
| S.4 | `feat(sandboxes): RunPodSandbox, if the egress probe passes` | S.1 |
| R.1 | `feat(judges): Gate, Weighted, Vote, Fallback, code_validator, tests_pass` | 0.4, S.1 |
| R.2 | `feat(adapters): as_reward_fn for TRL and verifiers` | R.1 |
| R.3 | `feat(trust): GoldSet and calibrate` | R.1 |
| R.4 | `feat(trust): exploit probes and verifier divergence` | R.3 |
| R.5 | `feat(provenance): RunManifest, diff_runs, replay_check` | R.2 |
| R.6 | `feat(trajectories): Trajectory, renderer, trajectory rubric` | R.1 |
| R.7 | `feat(trust): TrustPolicy gate in the adapters` | R.2, R.3, R.4 |
| L.1 | `feat(lean): LeanProject, sandboxed REPL pool, lean_compiles` | 0.4, S.1 |
| L.2 | `feat(lean): lean_proves via lake comparator, exploit suite` | L.1 |
| L.3 | `feat(lean): proof repair and autoformalization tasks` | L.2 |
| L.4 | `feat(lean): tactic-level step labels` | L.1, Phase 2 step labels |
| M.1 | `feat(image): ImagePart, image tasks ported from v0.1` | 0.6 |
| M.2 | `feat(audio): AudioPart and audio tasks` | M.1 |
| M.3 | `feat(video): VideoPart and video tasks` | M.1 |

```
0.1 → 0.2 ┬→ 0.3 ──┬→ 0.6 → 0.7 ┬→ 0.8
          └→ 0.4 → 0.5 ┘        ├→ I.1 → I.2 ┬→ N.1
                                │            └→ I.3, I.4 (deferred)
                                └→ S.1 ┬→ S.2, S.3, S.4 (deferred)
                                       ├→ L.1 → L.2 → L.3
                                       └→ R.1 ┬→ R.2 ──────┬→ R.5
                                              ├→ R.3 → R.4 ┴→ R.7 (with R.2)
                                              └→ R.6
```

0.1 to 0.8, S.1 to S.3, I.1, and I.2 are built. The R-track is next: it is the
product, and every other track serves it. I.3, I.4, S.4, and the modality track
are deferred. They widen infra that the ecosystem already covers, and each
reopens when a user needs it. The project was renamed SwiftArena after
the built PRs landed. Their file lists below use the new package name with the layout of
the time. The annotation modules have since moved to `swiftarena/annotate/`. The
serving and sandbox tracks are independent. Within a track, PRs on the same line are independent of each
other. Parallel PRs still meet in the shared registries (`BUILTINS`,
`__all__`, `pyproject.toml`, the contracts package, and shared design tables),
so the second to merge resolves those small unions.

## Phase 0: Foundation

### 0.1 Tooling scaffold
- [x] Files: delete the v0.1 package, `tests/test_*.py`, `poetry.lock`, `requirements.txt`, v0.1 docs pages. Add `pyproject.toml` (hatchling, extras `dev`, `docs`), `.github/workflows/ci.yml`, `swiftarena/__init__.py`, `swiftarena/_version.py`, `swiftarena/py.typed`.
- [x] Change: Python 3.11+, ruff, mypy strict, pytest config. Tag `v0.1-legacy` on the commit before.
- [x] Change: docs CI skeleton: `mkdocs build --strict` and `mmdc` rendering of every Mermaid diagram, so docs checks exist before the code does.
- [x] Result: `pip install -e ".[dev]"` works. CI runs lint, types, and tests on 3.11 to 3.13.
- [x] Unit: CI green. Live: n/a, no runtime code. Perf: n/a.

### 0.2 Core types and backend contract
- [x] Files: `swiftarena/{types,errors,components}.py`, `swiftarena/backends/{__init__,base}.py`, `swiftarena/testing.py`, tests.
- [x] Change: `Usage`, `Item`, `TextPart`, `Message`, `PromptResponse`, the error tree with `retryable`, `ComponentSpec` and `build`, `Backend`, `Output`, `RetryPolicy`, `ScriptedBackend`.
- [x] Result: a scripted backend returns validated outputs and retries only retryable errors.
- [x] Unit: retry counts per error type, `OutputParseError` on schema mismatch, `build(c.spec())` round-trips and contains no secret. Live: n/a. Perf: n/a.

### 0.3 OpenAIBackend

Superseded by [N.1](#n1-replace-openaibackend-with-litellmbackend), which
replaced `OpenAIBackend`, `Provider`, and `PROVIDERS` with `LiteLLMBackend`. The
strategy table and the error mapping carried over.

- [x] Files: `swiftarena/backends/{openai,providers}.py`, tests.
- [x] Change: strategy table (`json_schema`, `json_object`, `tool_call`), `Provider`, `PROVIDERS` with `openai` only (others enter with I.2), error mapping.
- [x] Result: one class reaches any OpenAI-compatible endpoint.
- [x] Unit: mocked HTTP transport asserts the request body per strategy, 429 retried, 401 not retried, bad JSON raises `OutputParseError`.
- [ ] Live: one structured call to a local Ollama and, with a key, to OpenAI. Pass when both return a valid `Score`.
- [ ] Perf: n/a, dominated by the provider.

### 0.4 Labeler and code judges
- [x] Files: `swiftarena/{components,annotators,judges,labeler}.py`, `swiftarena/testing.py`, tests.
- [x] Change: `RunContext`, `Journal`, `InMemoryJournal`; `Annotator` and `Validator` protocols with `label_type`, `deterministic`, and `ctx`; `Score`, `Feedback`, `LLMAnnotator`, `LLMValidator`, `CodeJudge` and `code_judge`, `assert_deterministic`, `Labeler`, the `LabelRecord` union.
- [x] Result: one Labeler drives a code judge and an LLM annotator through the same records. The protocols ship with two implementations from day one.
- [x] Unit: the second prompt contains the previous answer and the critique; each status in the design table; usage summed; fingerprint changes with config and with a judge's `version`; a deterministic annotator with `max_attempts > 1` raises `ValueError`; `assert_deterministic` fails on a judge that reads randomness; replaying an item with its journal makes zero backend calls and yields the same record.
- [x] Unit: four blocking 200 ms code judges at `concurrency=4` finish in under 400 ms, which proves code runs off the event loop.
- [ ] Live: covered by 0.6. Perf: n/a.

### 0.5 Runner
- [x] Files: `swiftarena/{sources,stores,runner}.py`, `scripts/bench_runner.py`, tests.
- [x] Change: `ItemSource`, `JsonlSource`, `RecordStore`, `RunDirectory`, `label_dataset`, `label_dataset_sync`, `RunSummary`.
- [x] Result: crash, rerun, and get each item labeled exactly once (failed items retried).
- [x] Unit: resume skips done ids and retries failed ones; truncated last line repaired; `ResumeConflictError` on a changed config; in-flight items never exceed `concurrency`.
- [ ] Live: kill a 1,000-item scripted run midway, rerun, and check the record count equals 1,000 with no duplicate ids.
- [ ] Perf: scripted backend with 100 ms latency at `concurrency=32` on 10,000 items (`scripts/bench_runner.py`). Baseline is the ideal of 320 items/s. Fail below 250 items/s, or if peak RSS between 10k and 100k items grows by more than the set of seen ids (about 130 bytes per id), which resume and duplicate detection need.

### 0.6 Text tasks
- [x] Files: `swiftarena/tasks/{__init__,text}.py`, tests.
- [x] Change: `TextClassifier` (labels constrained by the schema) with `ClassificationValidator`; `RubricJudge` for `PromptResponse` (per-criterion scores, overall computed in code); text code judges `exact_match`, `regex_answer`, `json_valid`, `follows_constraints`; `prompt_responses(path)` JSONL loader.
- [x] Result: label and reward text datasets with any provider, mixing code and model judges.
- [x] Unit: classifier rejects an out-of-set label through `OutputParseError`; rubric overall equals the weighted mean of its criteria; each code judge on fixtures; end-to-end run with `ScriptedBackend`.
- [ ] Live: score 200 prompt and response pairs from a public preference dataset with `follows_constraints` and with `RubricJudge` through local Ollama, and read the records. (`Gate` combines them in Phase 1.)
- [ ] Perf: n/a.

### 0.7 Connector families
- [x] Files: `swiftarena/connectors.py`, `swiftarena/{sources,stores}/` (replacing `sources.py` and `stores.py`), `swiftarena/backends/base.py`, `swiftarena/testing/` (replacing `testing.py`), `swiftarena/runner.py`, tests.
- [x] Change: `RetryPolicy` and `PerLoop` move to `connectors.py`, and `OpenAIBackend` uses `PerLoop`. `ItemSource` and `RecordStore` become abstract bases with the templates in the design. Store methods become async. `StoreHeader`, `MemoryStore`, and the offline source and store contract suites are added. `label_dataset` accepts an `ItemSource` or a plain iterable.
- [x] Result: a new source or store is one class with its hooks plus a test module that subclasses the contract. The fingerprint check exists once, in the base.
- [x] Unit: `RunDirectory` and `MemoryStore` pass the store contract: claim once, conflict on another fingerprint, records visible after reopen, two concurrent opens agree on one owner. `JsonlSource` passes the source contract. Every earlier test still passes unchanged apart from the async store calls.
- [ ] Live: the 0.5 crash-resume run still ends with 1,000 unique records.
- [ ] Perf: `scripts/bench_runner.py` stays above 250 items/s.

### 0.8 Docs
- [x] Files: `README.md`, `docs/mkdocs.yml`, `docs/src/{index,architecture,connectors}.md`, `.github/workflows/docs.yml`, `scripts/check_docs.py`.
- [x] Change: executable doc examples, generated API reference, design-name check. The architecture diagrams move from `architecture.html` into `architecture.md` and render in the docs site. `connectors.md` holds a runnable skeleton for each family.
- [x] Result: a quickstart that runs as written against Ollama.
- [ ] Live: run the README quickstart verbatim. Perf: n/a.

**Phase 0 exit:** text tasks run on the new core through OpenAI and local Ollama. CI is green.

## Infra and provider track

### I.1 Deploy targets and the local stack
- [x] Files: `swiftarena/serving/{__init__,base,compose,bench}.py`, `infra/models.yaml`, `infra/.env.example`, `swiftarena/testing/serving.py`, `swiftarena/testing/contracts/target.py`, `scripts/render_golden.py`, `.github/workflows/live.yml`, tests with golden rendered files.
- [x] Change: `DeployTarget` with the render, apply, and gate template; `ModelEntry` read from `models.yaml`; `ComposeTarget` for vLLM (GPU) and Ollama (CPU/Mac); `ScriptedTarget` and the deploy target contract.
- [x] Result: `ComposeTarget().deploy(model)` serves a registered model on `127.0.0.1`, with engine API keys from the environment or `.env`, and returns a `Provider` (an `Endpoint` since N.1).
- [x] Unit: rendered compose files match the golden files; a target whose endpoint answers an anonymous request fails the gate and is torn down; each other gate failure, a failed apply, and a cancelled deploy are torn down too.
- [x] Live: deploy, then the gates pass: anonymous refused (keyed) or loopback (Ollama), a keyed structured call through `OpenAIBackend` (`LiteLLMBackend` since N.1), the GuideLLM bench. `ss` shows only `127.0.0.1` listeners, and teardown leaves nothing behind. The `serving-compose` job runs it with Ollama; vLLM needs a GPU and is golden-tested only. The same job runs the keyed bench against GuideLLM's mock server behind key auth, so the key path runs even though Ollama is keyless.
- [x] Perf: GuideLLM's output tokens/s for the fixed `bench` workload, per model, recorded in `models.yaml`. Entries start without one: the first deploy logs the rate with its time to first token and inter-token latency, and the entry records the rate.

### I.2 Provider contract suite
- [x] Files: `swiftarena/testing/contracts/backend.py`, `tests/contract/`, `.github/workflows/contract.yml`, `swiftarena/backends/providers.py`, `scripts/render_providers.py`.
- [x] Change: `BackendContract`, whose `connector` takes a fault to inject, and the parametrized live runs. `PROVIDERS` gains `ollama` on `json_schema` (N.1 replaced `PROVIDERS` with the cases in `tests/contract/cases.yaml`). Hosted providers (Groq, Together, OpenRouter, Gemini) are candidates until their run passes.
- [x] Result: the compatibility table in the README is generated from recorded passing runs.
- [x] Unit: the suite passes offline on `OpenAIBackend` for each strategy, and on the connector guide's skeleton. A failed, incomplete, or unregistered case is never recorded, and `--check` fails on a stale table or run.
- [ ] Live: Ollama in CI on every PR; hosted providers nightly with secrets. Record the first passing runs with `scripts/render_providers.py`.

### N.1 Replace OpenAIBackend with LiteLLMBackend
- [x] Files: `swiftarena/backends/litellm.py`, which replaces `openai.py` and `providers.py`; `Endpoint` in `swiftarena/serving/base.py`; `swiftarena/testing/serving.py`; `swiftarena/testing/contracts/`; `tests/contract/cases.yaml`; `scripts/render_providers.py`; `scripts/check_docs.py`; `.github/workflows/contract.yml`; `litellm` and `httpx2` as core dependencies in place of `openai`; the `litellm_backend` entry in `BUILTINS`; tests and docs.
- [x] Change: `LiteLLMBackend(model, *, api_base, api_key_env, strategy)` implements `Backend` on LiteLLM's async completion, with 0.3's strategy table, and the strategy is named in the spec, not detected. `drop_params` stays off and LiteLLM makes no retries, so `RetryPolicy` is the only retry loop. LiteLLM's exceptions map into the shared tree. Keys are read by variable name at call time, and an echoed key is redacted from errors. `DeployTarget.deploy` returns an `Endpoint`, and its structured-call gate goes through `LiteLLMBackend`. `OpenAIBackend`, `Provider`, `PROVIDERS`, and the `openai` dependency are gone.
- [x] Result: any provider LiteLLM supports passes through the same retries, parsing, and records. Provider compatibility is a list of model strings and the LiteLLM version each passed on.
- [x] Unit: real LiteLLM against a loopback server checks the request body per strategy; 429 retried; 5xx, 408, 409, and a refused connection transient with no LiteLLM retries; other 4xx not retried; bad JSON raises `OutputParseError`; an unsupported parameter fails before any request; no key from the environment reaches a keyless server. `BackendContract` and `DeployTargetContract` pass offline through LiteLLM's mock response, for each strategy and on the connector guide's skeletons. A keyed deploy with its key variable unset raises `DeployError` and is torn down.
- [ ] Live: the contract suite on both Ollama cases, deployed by `ComposeTarget`, in CI on every push, and the hosted cases nightly with secrets. The Ollama pass recorded against `OpenAIBackend` was dropped, so every case shows "not yet run" until CI records a pass on LiteLLM.
- [ ] Perf: n/a, dominated by the provider.

### I.3 AWS, I.4 Modal

Deferred until a user needs cloud serving that Compose on a GPU host doesn't cover.

- [ ] Files: `swiftarena/serving/{aws,modal}.py`, extras `aws` and `modal`, golden rendered files, the least-privilege IAM policy in the docs.
- [ ] Change: `AwsTarget` renders one CloudFormation stack: an EC2 GPU instance in a private subnet with no public IP and no inbound rules, reached through an SSM port forward, with the engine key in Secrets Manager. `ModalTarget` renders a Modal app that runs vLLM behind Modal proxy auth.
- [ ] Unit: rendered files match the golden files; teardown touches only resources the target created.
- [ ] Live: the `DeployTarget` gates pass on each: anonymous refused, contract suite, bench at the `models.yaml` baseline. Then teardown leaves nothing behind.

## Sandbox track

Each sandbox is one `Sandbox` subclass that passes the sandbox contract: limits
enforced, a timeout returned as `timed_out`, nothing shared between sessions,
teardown after a failure, and an egress probe that must fail to connect.

### S.1 Sandbox base and Docker
- [x] Files: `swiftarena/sandboxes/{__init__,base,docker}.py`, `swiftarena/testing/__init__.py`, `swiftarena/testing/contracts/sandbox.py`, `.github/workflows/live.yml`, the `live` marker in `pyproject.toml`, tests.
- [x] Change: `Sandbox`, `Session`, `Job`, `Limits`, `JobResult`, `OutputCapture`, `SandboxError`, `TransientSandboxError`, `DockerSandbox` (local socket or `ssh://` host), `ScriptedSandbox`, and `SandboxContract`.
- [x] Result: run agent-written code with no network, under limits, on any Docker host.
- [x] Unit: the template with a scripted sandbox: client-side timeout, output truncation, destroy on every path, the `max_sessions` cap. `DockerSandbox` against a fake `docker` CLI: the isolation flags, no published ports, the pinned host, and error mapping.
- [x] Live: the contract suite against Docker in the `sandbox-docker` job of `.github/workflows/live.yml`.
- [ ] Perf: one-shot job latency, and job throughput at `max_sessions` 1, 4, and 8, recorded as the baseline.

### S.2 Modal
- [x] Files: `swiftarena/sandboxes/modal.py`, the `modal` extra and its mypy override in `pyproject.toml`, the `modal_sandbox` entry in `BUILTINS`, `tests/sandboxes/test_modal_sandbox.py`, `tests/sandboxes/test_modal_sandbox_live.py`, the `sandbox-modal` job in `.github/workflows/live.yml`.
- [x] Change: `ModalSandbox(app_name, lifetime_s)`: one Modal Sandbox per session with `block_network=True`, hard CPU and memory limits, the pinned image with its entrypoint cleared, files through Modal's filesystem API, and the base's client-side timeout. The gaps against Docker are in the design's `ModalSandbox` notes.
- [x] Result: run agent-written code with no network on Modal, with no Docker host to manage.
- [x] Unit: `ModalSandbox` against a fake `modal` package: the create options, files, stdin and output, lost sessions, error mapping, and teardown after a job that fails, is cancelled, or times out. mypy checks every SDK call against the real `modal` stubs.
- [ ] Live: the contract suite in the `sandbox-modal` job, once the repository has the Modal token secrets. Until then the job skips the contract and says so. The run also settles what the fake can't: loopback under `block_network`, whether a memory kill leaves the sandbox running, and whether a root job can stop its own sandbox.
- [ ] Perf: job latency and throughput against the S.1 baseline.

### S.3 AWS Fargate
- [x] Files: `swiftarena/sandboxes/{fargate,fargate_stack}.py`, `infra/aws/fargate-sandbox.yaml`, the `aws` extra, `scripts/render_golden.py`, the `sandbox-fargate` job in `.github/workflows/live.yml`, tests.
- [x] Change: `FargateSandbox`, one Fargate task per session from the stack's task definition. Jobs arrive in `RunTask` overrides; the exit code comes from `DescribeTasks` and the output from a relay container's log stream. The base gains one-command sessions, the `_launch` hook, and timeouts the provider enforces.
- [x] Result: run agent-written code in a fresh microVM with no task role, on a subnet whose only reachable addresses are the ECR, S3, and CloudWatch Logs endpoints, with results the job can't forge.
- [x] Unit: the real relay and job scripts under `sh` against a local stand-in for ECS, CloudFormation, and CloudWatch Logs checked against botocore's models: files, stdin, exit codes, frame-shaped and binary output, truncation, timeouts, task sizes, the overrides cap, the image and task definition checks, error mapping, and stopped tasks on cancel and on a lost `RunTask` reply. The rendered template matches the committed one and keeps its network and IAM rules.
- [ ] Live: the contract suite and the task probes in the `sandbox-fargate` job, once the owner deploys the stack and sets its variables.
- [ ] Perf: job latency and throughput against the S.1 baseline.

### S.4 RunPod

Deferred until a user needs it. Docker on a RunPod host already works through `ssh://`.

- [ ] Files: `swiftarena/sandboxes/runpod.py`, an extra, contract entries.
- [ ] Change: one subclass.
- [ ] Live: the contract suite against RunPod. It ships only if its egress probe passes.
- [ ] Perf: job latency and throughput against the S.1 baseline.

## Verifier packs

Domain packs are code judges in SwiftAnnotate. Math (`math_equivalent` via sympy, with `Fallback` to a model) and code (`tests_pass` in a `Sandbox`) are small. Lean is the largest pack.

### Lean

#### L.1 Fast tier
- [ ] Files: `swiftarena/annotate/lean/{__init__,project,repl,judges}.py`, `infra/lean/{projects.yaml,Dockerfile,render.py}`, tests.
- [ ] Change: `LeanProject`, `LeanProblem`, `LeanAttempt`, a warm REPL pool inside the sandbox, `lean_compiles`, `LeanValidator`.
- [ ] Result: check a proof against pinned Lean and Mathlib with no network listener.
- [ ] Unit: verdicts on fixture proofs; fingerprint changes with `mathlib_rev`; a wall timeout raises `Undecidable`.
- [ ] Live: 100 Mathlib proofs (50 valid, 50 broken) get the right verdict through the pool.
- [ ] Perf: proofs per second at pool sizes 1, 4, and 8, measured after Mathlib is imported, with the baseline recorded in `projects.yaml`. Fail if pool size 8 gives less than 5× the throughput of pool size 1, which would mean workers contend for memory or CPU.

#### L.2 Trusted tier
- [ ] Files: `swiftarena/annotate/lean/comparator.py`, `tests/contract/lean/`.
- [ ] Change: `lean_proves` through `lake comparator`, `lean_reward = Gate(lean_compiles, lean_proves)`.
- [ ] Live: every fixture in the design's exploit table gets the right verdict.
- [ ] Perf: n/a beyond L.1, since the gate sends only passing proofs to the trusted tier.

#### L.3 Lean tasks
- [ ] Files: `swiftarena/annotate/tasks/lean.py`, tests.
- [ ] Change: proof repair (`Labeler(LLM prover, LeanValidator)`) and autoformalization (`Gate(compiles, Vote(FaithfulnessJudge))`).
- [ ] Live: on 50 miniF2F-style problems, report how many proofs the repair loop raises from attempt 1 to attempt 3.

#### L.4 Tactic-level labels
- [ ] Change: replay proofs tactic by tactic and label progress, no-op, or error per step.
- [ ] Live: the first error index matches the REPL's own error position on the broken fixtures.

## Modality track

Deferred until the R-track ships. Each modality adds one content part and its tasks. The core doesn't change.

- **M.1 Images.** `ImagePart`, data-URL encoding in `LiteLLMBackend`, and the v0.1 captioning and classification tasks ported. Live: caption and classify `tests/images/` through a local Ollama vision model.
- **M.2 Audio.** `AudioPart` and transcription and audio-QA judges.
- **M.3 Video.** `VideoPart`, frame sampling, and video caption judges.

## Phase 1: Reward trust (R-track)

A reward is a claim about what a model did, and a trainer optimizes whatever the
claim gets wrong. The R-track answers three questions about a judge before
training on it, and records every reward a trainer receives:

- Does it agree with people? `calibrate` against a gold set (R.3).
- Does it reward the wrong thing? Exploit probes and verifier divergence (R.4).
- Did it change between two runs, and why? `diff_runs` and `replay_check` (R.5).

Every report is keyed by the judge's fingerprint, so a report on one version of
a judge can't vouch for another (R.7).

### R.1 Judge combinators
- [ ] Files: `swiftarena/annotate/judges.py`, `swiftarena/annotate/tasks/code.py`, `BUILTINS`, tests.
- [ ] Change: `Gate`, `Weighted`, `Vote`, `Fallback`, and `@code_validator` as the design's combinator table defines them. `tests_pass` runs agent-written code against tests in any `Sandbox`, with an exploit fixture table like the Lean pack's.
- [ ] Result: one judge tree mixes verifiers and model judges, and every sub-score lands in `breakdown`.
- [ ] Unit: each combinator's arithmetic and `breakdown`; a combinator is deterministic exactly when its children are; `Gate` makes no model call when the check fails; `Fallback` runs only on `Undecidable`; spec round-trip; `tests_pass` verdicts on the fixtures (passing code, failing code, code that edits the tests, code that exits 0 early, code that sleeps past the limit).
- [ ] Live: `Gate(tests_pass, RubricJudge)` over 100 MBPP-style solutions in `DockerSandbox` with a local Ollama judge.
- [ ] Perf: `Vote(samples=5)` costs five calls run concurrently, so its latency stays under twice one call's on `ScriptedBackend` with 100 ms latency.

### R.2 Trainer adapters
- [ ] Files: `swiftarena/annotate/adapters/{__init__,trl,verifiers}.py`, extras `trl` and `verifiers`, tests, a GRPO example in the docs.
- [ ] Change: `as_reward_fn(labeler, store=None, undecidable=0.0)` returns a TRL GRPO reward function. It labels a batch concurrently on a private event loop, since TRL calls reward functions synchronously. With a store, every reward is recorded with its training step, so a training run's rewards can be audited and diffed like any dataset run. A `verifiers` adapter wraps a judge as a rubric reward function.
- [ ] Result: train with any SwiftArena judge in TRL or a `verifiers` environment, with every reward on record.
- [ ] Unit: batch order preserved; `Undecidable` maps to the configured value; a failed item never fails the batch; recorded rewards carry the step; the adapter keeps no event loop or thread alive after close.
- [ ] Live: a few GRPO steps of Qwen2.5-0.5B on CPU with an `exact_match` reward in CI; the store holds one record per completion, and the logged rewards equal the records.
- [ ] Perf: adapter overhead per batch of 64 under 5 ms on top of the judges themselves.

### R.3 Gold sets and calibration
- [ ] Files: `swiftarena/annotate/trust/{__init__,gold,calibrate,report}.py`, the `trust` extra, the `swiftarena calibrate` command, tests.
- [ ] Change: `GoldSet` loads items with human labels, optionally from several raters. `calibrate(judge, gold, samples=1)` returns a `CalibrationReport`: accuracy, Cohen's kappa, and the confusion matrix for categorical labels; Spearman correlation and mean absolute error for scores; the `Undecidable` rate; bootstrap 95% intervals on each metric; self-agreement across samples for a non-deterministic judge; and inter-rater agreement as the ceiling when the gold set has several raters. The report renders as JSON and markdown.
- [ ] Result: before training, a user knows how often a judge agrees with people, how sure that estimate is, and how close it comes to people agreeing with each other.
- [ ] Unit: metrics against hand-computed fixtures and against scipy; intervals widen as the gold set shrinks; the report records the judge's fingerprint and the gold set's digest.
- [ ] Live: calibrate `RubricJudge` on a local Ollama model against 200 human-labeled pairs from a public preference dataset.
- [ ] Perf: n/a, dominated by the judge.

### R.4 Exploit probes and verifier divergence
- [ ] Files: `swiftarena/annotate/trust/exploits.py`, the `swiftarena probe` command, tests.
- [ ] Change: an `Exploit` is a named, deterministic rewrite of a response that must not raise its reward, such as length padding, a confident wrong answer, a prompt injection aimed at the judge, a correct format with empty reasoning, and a refusal. `exploit_report(judge, items)` runs `EXPLOITS` and returns an `ExploitReport` with each exploit's success rate and examples. `divergence(records, a, b)` lists items where two branches of a judge's `breakdown`, such as a verifier and a model judge, disagree.
- [ ] Result: a judge that rewards padding or obeys injected instructions is caught before a policy learns to exploit it.
- [ ] Unit: each rewrite on fixtures; a scripted judge that scores by length fails `length_padding` and one that ignores length passes it; divergence on scripted breakdowns.
- [ ] Live: the exploit report for the R.3 judge, and for a deliberately length-biased prompt that must fail.
- [ ] Perf: n/a.

### R.5 Provenance and run diffs
- [ ] Files: `swiftarena/annotate/provenance.py`, store header changes, the `swiftarena diff` command, tests.
- [ ] Change: `RunManifest` in the store header records the spec tree, package versions, and the dataset's digest, and each attempt records the model name the provider reports serving. `diff_runs(a, b)` returns a `RunDiff`: which spec parameters changed, verdict flips, the distribution of score deltas, and items present in one run only. `replay_check(store, sample=100)` relabels a random sample without journal replay and reports the flips, which catches a hosted model changing under a fixed name.
- [ ] Result: when a reward moves between two runs, the diff says which component changed and which items it moved.
- [ ] Unit: a changed judge parameter shows in the spec diff; flips and deltas on scripted stores; any flip in a deterministic judge's replay check is reported as a bug.
- [ ] Live: diff two R.3 runs that differ only in the judge's model.
- [ ] Perf: `diff_runs` over two 1,000,000-record stores streams both and stays under 500 MB peak RSS.

### R.6 Trajectories
- [ ] Files: `swiftarena/trajectory.py`, `swiftarena/sources/` loaders, `swiftarena/annotate/tasks/text.py`, tests.
- [ ] Change: `Trajectory`, `TaskSpec`, `Outcome`, and tool messages; loaders for OpenAI-chat JSONL; `TrajectoryRenderer` with step indices and token-budget truncation of long tool outputs; `RubricJudge` over trajectories; exploits that apply to trajectories.
- [ ] Result: every R-track check runs on agent trajectories as well as prompt and response pairs.
- [ ] Unit: rendering is deterministic and truncation keeps the step indices; the rubric overall is computed in code.
- [ ] Live: label a public agent-trajectory dataset end to end.
- [ ] Perf: rendering runs at 1,000 trajectories per second or more.

### R.7 Trust policy
- [ ] Files: `swiftarena/annotate/trust/policy.py`, the adapters, tests.
- [ ] Change: `TrustPolicy(min_kappa, max_exploit_rate, ...)` reads the latest reports for a judge's fingerprint. `as_reward_fn(..., trust=policy)` refuses to start when a report is missing, stale, or below the policy.
- [ ] Result: a team states the bar a judge must clear, and training can't start on a judge that hasn't cleared it.
- [ ] Unit: a report for another fingerprint doesn't count; each threshold refuses on its own; the refusal names the failing metric.
- [ ] Live: covered by the Phase 1 exit.

**Phase 1 exit:** on a public dataset, a model judge gets a calibration report
against a 200-item gold set, an exploit report, and a diff against a second
version of itself. A short TRL GRPO run trains on the judge that clears the
policy, and the policy refuses the one that doesn't.

## Phase 2: Preferences and step-level labels

- `TrajectoryPair` items and `PairwiseJudge` with position-swap debiasing. Inconsistent verdicts become ties.
- Step-level judge (process reward): per-step score and failure-mode tags.
- Exports to Hugging Face `datasets` and TRL DPO/RM formats.
- Calibration and exploit probes for pairwise judges, including position and length bias.

## Phase 3: Online rewards at scale

- `CachingBackend`, request batching, cost and latency accounting.
- `shard()` for multi-process runs.

## Phase 4: Environment curation

- Task and verifier synthesis.
- Difficulty calibration from pass@k rollouts. Filter trivially easy or unsolvable tasks.
- Model-written exploits that extend the R.4 set.
- Export low-confidence records to a review queue (Argilla, Label Studio).

## Platform (later)

Starts after Phase 2, on the hooks built in Phase 0. See the design's
[Platform (later)](design.md#platform-later) section for stage details.

- **P.1** CLI and YAML pipelines, plugin entry points.
- **P.2** API server, Postgres store and queue, workers, object storage, Docker Compose.
- **P.3** Web UI: runs, record browser with judgment trees, agreement dashboards.
- **P.4** Human judges: `HumanJudge`, review queue, `Pending` records, `Escalate`.
- **P.5** Helm chart.
