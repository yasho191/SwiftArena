# API reference

Every page in this section is generated from the code: each signature and
docstring comes from the module that defines it. [Design](../design.md)
explains how the pieces fit together.

| Page | Package | Holds |
|---|---|---|
| [Errors and specs](types.md) | `swiftarena` | The error tree, component specs, retry policy |
| [API](api.md) | `swiftarena.api` | The campaign and evaluator routes, and their OpenAPI contract |
| [Campaigns](campaigns.md) | `swiftarena.records`, `swiftarena.campaigns`, `swiftarena.targets`, `swiftarena.researchers` | The shared ids, the campaign definition, `campaign.yaml` loading, hardware and engine, researchers |
| [Experiments](experiments.md) | `swiftarena.experiments` | Candidates, experiments and their status, `submit` |
| [Evaluators](evaluators.md) | `swiftarena.evaluators` | Evaluators, baselines, stage reports, the leaderboard |
| [AWS clients](aws.md) | `swiftarena.aws` | `AwsConfig`, and the shared S3, DynamoDB, SQS, and Bedrock Runtime clients |
| [Artifacts](artifacts.md) | `swiftarena.artifacts` | The file and S3 stores, report and evidence keys |
| [Executors](executors.md) | `swiftarena.executors` | `Executor`, `TaskSpec`, and the manifest checks |
