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
| [Harness](harness.md) | `swiftarena.harness` | Campaign records, `campaign.yaml` loading, fingerprints, and the campaign rules |
