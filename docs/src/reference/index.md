# API reference

Every page in this section is generated from the code: each signature and
docstring comes from the module that defines it. [Design](../design.md)
explains how the pieces fit together.

| Page | Package | Holds |
|---|---|---|
| [Types, errors, and specs](types.md) | `swiftarena` | Shared types, the error tree, component specs, retry policy |
| [Sandboxes](sandboxes.md) | `swiftarena.sandboxes` | `Sandbox` and `DockerSandbox` |
| [Serving](serving.md) | `swiftarena.serving` | `DeployTarget`, `ComposeTarget`, the model registry, the probe, the AIPerf bench |
| [Testing](testing.md) | `swiftarena.testing` | Scripted fakes and the connector contract suites |
| [API](api.md) | `swiftarena.api` | The campaign routes and their OpenAPI contract, and the task routes that `TaskServer` serves on per-pod sockets |
| [Campaigns](campaigns.md) | `swiftarena.records`, `swiftarena.campaigns`, `swiftarena.targets`, `swiftarena.researchers` | The shared ids, the campaign definition, `campaign.yaml` loading, hardware and engine, researchers |
| [Experiments](experiments.md) | `swiftarena.experiments` | Candidates, experiments and their status, `submit` |
| [Evaluators](evaluators.md) | `swiftarena.evaluators` | Evaluators, baselines, stage reports, the leaderboard |
| [AWS clients](aws.md) | `swiftarena.aws` | `AwsConfig`, and the shared S3, DynamoDB, SQS, and Bedrock Runtime clients |
| [Artifacts](artifacts.md) | `swiftarena.artifacts` | The stores, report and evidence keys, `ArtifactStoreContract` |
| [Executors and workers](executors.md) | `swiftarena.executors`, `swiftarena.worker`, `swiftarena.cli` | `Executor`, `DockerExecutor`, the framed report, the pod roles, `ExecutorContract` |
