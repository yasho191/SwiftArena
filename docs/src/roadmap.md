# Roadmap

SwiftAnnotate becomes an open-source, self-hostable annotator for RL gyms,
text first: prompt and response pairs, then LLM agent trajectories. Other
modalities and domain verifier packs follow on the same core. It works with every inference
provider, and we maintain our own infra for serving open-source models. Offline
labeling comes first, then online reward serving. [Design](design.md) defines the
abstractions every PR below builds on.

## Landing order

| PR | Title | Depends on |
|---|---|---|
| 0.1 | `chore: replace v0.1 with tooling scaffold` | none |
| 0.2 | `feat(core): types, errors, Backend, RetryPolicy, ScriptedBackend` | 0.1 |
| 0.3 | `feat(backends): OpenAIBackend with provider registry and output strategies` | 0.2 |
| 0.4 | `feat(labeler): annotators, code judges, Labeler, LabelRecord` | 0.2 |
| 0.5 | `feat(runner): label_dataset with idempotent resume` | 0.4 |
| 0.6 | `feat(tasks): text classification, rubric judge, text code judges` | 0.3, 0.5 |
| 0.7 | `docs: README and site for the new API` | 0.6 |
| I.1 | `feat(infra): models.yaml, render.py, local compose stack` | 0.3 |
| I.2 | `test(contract): provider contract suite in CI` | 0.3, I.1 |
| N.1 | `feat(backends): AnthropicBackend` | I.2 |
| N.2 | `feat(backends): BedrockBackend` | I.2 |
| I.3 | `feat(infra): cloud deploy and bench.py` | I.1, cloud target decision |
| L.1 | `feat(lean): LeanProject, sandboxed REPL pool, lean_compiles` | 0.4, Phase 1 `Sandbox` |
| L.2 | `feat(lean): lean_proves via lake comparator, exploit suite` | L.1 |
| L.3 | `feat(lean): proof repair and autoformalization tasks` | L.2 |
| L.4 | `feat(lean): tactic-level step labels` | L.1, Phase 2 step labels |
| M.1 | `feat(image): ImagePart, image tasks ported from v0.1` | 0.6 |
| M.2 | `feat(audio): AudioPart and audio tasks` | M.1 |
| M.3 | `feat(video): VideoPart and video tasks` | M.1 |

```
0.1 → 0.2 ┬→ 0.3 ┬────────────→ 0.6 → 0.7
          │      ├→ I.1 → I.2 ┬→ N.1
          │      │            └→ N.2
          │      └───────── I.1 → I.3
          └→ 0.4 → 0.5 ──────────┘(0.6)
```

0.3 and 0.4 are independent after 0.2. N.1, N.2, and I.3 are independent of
each other. Each PR touches only its own files, so parallel PRs don't conflict.

## Phase 0: Foundation

### 0.1 Tooling scaffold
- [ ] Files: delete `swiftannotate/**` v0.1, `tests/test_*.py`, `poetry.lock`, `requirements.txt`, v0.1 docs pages. Add `pyproject.toml` (hatchling, extras `dev`, `docs`), `.github/workflows/ci.yml`, `swiftannotate/__init__.py`, `swiftannotate/_version.py`, `swiftannotate/py.typed`.
- [ ] Change: Python 3.11+, ruff, mypy strict, pytest config. Tag `v0.1-legacy` on the commit before.
- [ ] Change: docs CI skeleton: `mkdocs build --strict` and `mmdc` rendering of every Mermaid diagram, so docs checks exist before the code does.
- [ ] Result: `pip install -e ".[dev]"` works. CI runs lint, types, and tests on 3.11 to 3.13.
- [ ] Unit: CI green. Live: n/a, no runtime code. Perf: n/a.

### 0.2 Core types and backend contract
- [ ] Files: `swiftannotate/{types,errors,components}.py`, `swiftannotate/backends/{__init__,base}.py`, `swiftannotate/testing.py`, tests.
- [ ] Change: `Usage`, `Item`, `TextPart`, `Message`, `PromptResponse`, the error tree with `retryable`, `ComponentSpec` and `build`, `Backend`, `Output`, `RetryPolicy`, `ScriptedBackend`.
- [ ] Result: a scripted backend returns validated outputs and retries only retryable errors.
- [ ] Unit: retry counts per error type, `OutputParseError` on schema mismatch, `build(c.spec())` round-trips and contains no secret. Live: n/a. Perf: n/a.

### 0.3 OpenAIBackend
- [ ] Files: `swiftannotate/backends/{openai,providers}.py`, tests.
- [ ] Change: strategy table (`json_schema`, `json_object`, `tool_call`), `Provider`, `PROVIDERS` with `openai` only (others enter with I.2), error mapping.
- [ ] Result: one class reaches any OpenAI-compatible endpoint.
- [ ] Unit: mocked HTTP transport asserts the request body per strategy, 429 retried, 401 not retried, bad JSON raises `OutputParseError`.
- [ ] Live: one structured call to a local Ollama and, with a key, to OpenAI. Pass when both return a valid `Score`.
- [ ] Perf: n/a, dominated by the provider.

### 0.4 Labeler and code judges
- [ ] Files: `swiftannotate/{components,annotators,judges,labeler}.py`, `swiftannotate/testing.py`, tests.
- [ ] Change: `RunContext`, `Journal`, `InMemoryJournal`; `Annotator` and `Validator` protocols with `label_type`, `deterministic`, and `ctx`; `Score`, `Feedback`, `LLMAnnotator`, `LLMValidator`, `CodeJudge` and `code_judge`, `assert_deterministic`, `Labeler`, the `LabelRecord` union.
- [ ] Result: one Labeler drives a code judge and an LLM annotator through the same records. The protocols ship with two implementations from day one.
- [ ] Unit: the second prompt contains the previous answer and the critique; each status in the design table; usage summed; fingerprint changes with config and with a judge's `version`; a deterministic annotator with `max_attempts > 1` raises `ValueError`; `assert_deterministic` fails on a judge that reads randomness; replaying an item with its journal makes zero backend calls and yields the same record.
- [ ] Unit: four blocking 200 ms code judges at `concurrency=4` finish in under 400 ms, which proves code runs off the event loop.
- [ ] Live: covered by 0.6. Perf: n/a.

### 0.5 Runner
- [ ] Files: `swiftannotate/{sources,stores,runner}.py`, `scripts/bench_runner.py`, tests.
- [ ] Change: `ItemSource`, `JsonlSource`, `RecordStore`, `RunDirectory`, `label_dataset`, `label_dataset_sync`, `RunSummary`.
- [ ] Result: crash, rerun, and get each item labeled exactly once (failed items retried).
- [ ] Unit: resume skips done ids and retries failed ones; truncated last line repaired; `ResumeConflictError` on a changed config; in-flight items never exceed `concurrency`.
- [ ] Live: kill a 1,000-item scripted run midway, rerun, and check the record count equals 1,000 with no duplicate ids.
- [ ] Perf: scripted backend with 100 ms latency at `concurrency=32` on 10,000 items (`scripts/bench_runner.py`). Baseline is the ideal of 320 items/s. Fail below 250 items/s, or if peak RSS between 10k and 100k items grows by more than the set of seen ids (about 130 bytes per id), which resume and duplicate detection need.

### 0.6 Text tasks
- [ ] Files: `swiftannotate/tasks/{__init__,text}.py`, tests.
- [ ] Change: `TextClassifier` (labels constrained by the schema) with `ClassificationValidator`; `RubricJudge` for `PromptResponse` (per-criterion scores, overall computed in code); text code judges `exact_match`, `regex_answer`, `json_valid`, `follows_constraints`; `prompt_responses(path)` JSONL loader.
- [ ] Result: label and reward text datasets with any provider, mixing code and model judges.
- [ ] Unit: classifier rejects an out-of-set label through `OutputParseError`; rubric overall equals the weighted sum of its criteria; each code judge on fixtures; end-to-end run with `ScriptedBackend`.
- [ ] Live: score 200 prompt and response pairs from a public preference dataset with `follows_constraints` and with `RubricJudge` through local Ollama, and read the records. (`Gate` combines them in Phase 1.)
- [ ] Perf: n/a.

### 0.7 Docs
- [ ] Files: `README.md`, `docs/mkdocs.yml`, `docs/src/{index,architecture}.md`, `.github/workflows/docs.yml`, `scripts/check_docs.py`.
- [ ] Change: executable doc examples, generated API reference, design-name check. The architecture diagrams move from `architecture.html` into `architecture.md` and render in the docs site.
- [ ] Result: a quickstart that runs as written against Ollama.
- [ ] Live: run the README quickstart verbatim. Perf: n/a.

**Phase 0 exit:** text tasks run on the new core through OpenAI and local Ollama. CI is green.

## Infra and provider track

### I.1 Local inference stack
- [ ] Files: `infra/{models.yaml,render.py,compose.yaml}`, `infra/README.md`.
- [ ] Change: one model registry; `render.py` produces engine args and compose services; vLLM (GPU) and Ollama (CPU/Mac) services.
- [ ] Result: `docker compose up` serves the registered models on `127.0.0.1` with engine API keys from `.env`.
- [ ] Live: an anonymous request is refused, then a keyed structured call succeeds through `OpenAIBackend`. `lsof` shows only `127.0.0.1` listeners.
- [ ] Perf: `bench.py` baseline tokens/s per model recorded in `models.yaml`.

### I.2 Provider contract suite
- [ ] Files: `tests/contract/`, `.github/workflows/contract.yml`, `swiftannotate/backends/providers.py`.
- [ ] Change: the parametrized suite. `PROVIDERS` gains each provider that passes, with the strategy it passed on.
- [ ] Result: the compatibility table in the README is generated from passing runs.
- [ ] Live: Ollama in CI on every PR; hosted providers nightly with secrets.

### N.1 AnthropicBackend, N.2 BedrockBackend
- [ ] Files: `swiftannotate/backends/{anthropic,bedrock}.py`, extras in `pyproject.toml`, contract entries.
- [ ] Change: native Messages API and Converse API backends, errors mapped into the shared tree.
- [ ] Live: contract suite passes. Bedrock uses the standard AWS credential chain with a least-privilege `bedrock:InvokeModel` policy.

### I.3 Cloud serving
- [ ] Blocked on the cloud target decision.
- [ ] Change: deploy config generated from `models.yaml`, private networking, ingress from named sources only.
- [ ] Live: an anonymous request is refused, the contract suite passes, and `bench.py` meets the `models.yaml` baseline.

## Verifier packs

Domain packs are code judges on the shared core. Math (`math_equivalent` via sympy, with `Fallback` to a model) and code (`tests_pass` in the Phase 1 sandbox) are small. Lean is the largest pack.

### Lean

#### L.1 Fast tier
- [ ] Files: `swiftannotate/lean/{__init__,project,repl,judges}.py`, `infra/lean/{projects.yaml,Dockerfile,render.py}`, tests.
- [ ] Change: `LeanProject`, `LeanProblem`, `LeanAttempt`, a warm REPL pool inside the sandbox, `lean_compiles`, `LeanValidator`.
- [ ] Result: check a proof against pinned Lean and Mathlib with no network listener.
- [ ] Unit: verdicts on fixture proofs; fingerprint changes with `mathlib_rev`; a wall timeout raises `Undecidable`.
- [ ] Live: 100 Mathlib proofs (50 valid, 50 broken) get the right verdict through the pool.
- [ ] Perf: proofs per second at pool sizes 1, 4, and 8, measured after Mathlib is imported, with the baseline recorded in `projects.yaml`. Fail if pool size 8 gives less than 5× the throughput of pool size 1, which would mean workers contend for memory or CPU.

#### L.2 Trusted tier
- [ ] Files: `swiftannotate/lean/comparator.py`, `tests/contract/lean/`.
- [ ] Change: `lean_proves` through `lake comparator`, `lean_reward = Gate(lean_compiles, lean_proves)`.
- [ ] Live: every fixture in the design's exploit table gets the right verdict.
- [ ] Perf: n/a beyond L.1, since the gate sends only passing proofs to the trusted tier.

#### L.3 Lean tasks
- [ ] Files: `swiftannotate/tasks/lean.py`, tests.
- [ ] Change: proof repair (`Labeler(LLM prover, LeanValidator)`) and autoformalization (`Gate(compiles, Vote(FaithfulnessJudge))`).
- [ ] Live: on 50 miniF2F-style problems, report how many proofs the repair loop raises from attempt 1 to attempt 3.

#### L.4 Tactic-level labels
- [ ] Change: replay proofs tactic by tactic and label progress, no-op, or error per step.
- [ ] Live: the first error index matches the REPL's own error position on the broken fixtures.

## Modality track

Each modality adds one content part and its tasks. The core doesn't change.

- **M.1 Images.** `ImagePart`, data-URL encoding in `OpenAIBackend`, and the v0.1 captioning and classification tasks ported. Live: caption and classify `tests/images/` through a local Ollama vision model.
- **M.2 Audio.** `AudioPart` and transcription and audio-QA judges.
- **M.3 Video.** `VideoPart`, frame sampling, and video caption judges.

## Phase 1: Trajectory rewards (offline)

- `Trajectory`, `TaskSpec`, `Outcome`, tool messages; loaders for OpenAI-chat JSONL.
- `TrajectoryRenderer`: deterministic text with step indices and token-budget truncation of long tool outputs.
- `RubricJudge` over trajectories (0.6 ships it for `PromptResponse`): per-criterion scores with reasons. The overall reward is a weighted sum computed in code, not by the model. It composes with code judges through `Gate` and `Weighted`.
- Deterministic judges first: `Gate`, `Weighted`, `Vote`, `Fallback`. `Undecidable` already ships with the 0.2 error tree. Reference code judges for exact match, regex answer extraction, and environment end-state checks.
- `Sandbox` and `DockerSandbox` (no network, read-only root, CPU, memory, and time limits), and a `tests_pass` judge that runs agent-written code inside it.
- `shard()` for multi-process runs; `swiftannotate` CLI (`label`, `summarize`).

**Exit:** label a public agent-trajectory dataset end to end, with judge agreement reported against a small hand-labeled gold set.

## Phase 2: Preferences and step-level labels

- `TrajectoryPair` items and `PairwiseJudge` with position-swap debiasing. Inconsistent verdicts become ties.
- Step-level judge (process reward): per-step score and failure-mode tags.
- Exports to Hugging Face `datasets` and TRL DPO/RM formats.
- Judge QA reports: agreement, calibration against gold, position and length bias.

## Phase 3: Online rewards

- `as_reward_fn(labeler)` adapters for TRL GRPO and verl.
- `CachingBackend`, request batching, cost and latency accounting.

## Phase 4: Environment curation

- Task and verifier synthesis.
- Difficulty calibration from pass@k rollouts. Filter trivially easy or unsolvable tasks.
- Reward-hacking detectors: judge disagreement, verifier-vs-judge divergence.
- Export low-confidence records to a review queue (Argilla, Label Studio).

## Platform (later)

Starts after Phase 2, on the hooks built in Phase 0. See the design's
[Platform (later)](design.md#platform-later) section for stage details.

- **P.1** CLI and YAML pipelines, plugin entry points.
- **P.2** API server, Postgres store and queue, workers, object storage, Docker Compose.
- **P.3** Web UI: runs, record browser with judgment trees, agreement dashboards.
- **P.4** Human judges: `HumanJudge`, review queue, `Pending` records, `Escalate`.
- **P.5** Helm chart.
