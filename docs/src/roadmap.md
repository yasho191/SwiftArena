# Roadmap

The live roadmap is the [harness roadmap](harness.md#roadmap). It builds the
evaluators for AI-proposed inference optimizations on the core, one step at a
time, starting with H.0.

## Built before the harness

These pull requests built the core that the harness reuses. They are history.
Tag `v0.2-rl` holds the repository as it was before H.0 removed the RL reward
layer, with each entry's full checklist. Tag `v0.1-legacy` holds v0.1.

| PR | Title | Now |
|---|---|---|
| 0.1 | `chore: replace v0.1 with tooling scaffold` | kept |
| 0.2 | `feat(core): types, errors, Backend, RetryPolicy, ScriptedBackend` | errors kept; the rest removed in H.0 and C.6 |
| 0.3 | `feat(backends): OpenAIBackend with provider registry and output strategies` | replaced by N.1 |
| 0.4 | `feat(labeler): annotators, code judges, Labeler, LabelRecord` | removed in H.0 |
| 0.5 | `feat(runner): label_dataset with idempotent resume` | removed in H.0 |
| 0.6 | `feat(tasks): text classification, rubric judge, text code judges` | removed in H.0 |
| 0.7 | `refactor(connectors): family bases, contract suites, package layout` | the family rules kept; the families removed in H.0 and C.6 |
| 0.8 | `docs: README, site, and connector guide for the new API` | rewritten in H.0 |
| I.1 | `feat(serving): DeployTarget, models.yaml, ComposeTarget` | removed in C.6 |
| I.2 | `test(contract): provider contract suite in CI` | removed with LiteLLM |
| N.1 | `feat(backends): replace OpenAIBackend with LiteLLMBackend` | removed: the contract gate calls the engine over HTTP |
| S.1 | `feat(sandboxes): Sandbox base, contract suite, DockerSandbox` | removed in C.6 |
| S.2 | `feat(sandboxes): ModalSandbox` | removed in H.0 |
| S.3 | `feat(sandboxes): FargateSandbox` | removed in H.0 |

The old roadmap's unbuilt entries were dropped when the owner chose the harness
direction. They were the reward trust, Lean, and modality tracks, the AWS and
Modal deploy targets, `RunPodSandbox`, and the labeling platform.

Later, the owner dropped LiteLLM. The core no longer calls hosted models.
Researchers reach Amazon Bedrock through the harness's
[model gateway](harness.md#gateway), which H.8 builds.
[AIPerf](https://github.com/ai-dynamo/aiperf) replaced GuideLLM for benchmarks
and lm-evaluation-harness for accuracy evals.

C.6 then made the package Kubernetes-native: the sandbox and serving families,
the Docker executor, and every other path that ran work without a cluster were
removed. Git history keeps them.
