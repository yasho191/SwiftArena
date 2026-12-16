# API reference

Every page in this section is generated from the code: each signature and
docstring comes from the module that defines it. [Design](../design.md)
explains how the pieces fit together.

| Page | Package | Holds |
|---|---|---|
| [Types, errors, and specs](types.md) | `swiftarena` | Messages, outputs, the error tree, component specs, retry policy |
| [Backends](backends.md) | `swiftarena.backends` | `Backend`, `LiteLLMBackend`, its strategies |
| [Sandboxes](sandboxes.md) | `swiftarena.sandboxes` | `Sandbox` and `DockerSandbox` |
| [Serving](serving.md) | `swiftarena.serving` | `DeployTarget`, `ComposeTarget`, the model registry, benchmarks |
| [Testing](testing.md) | `swiftarena.testing` | Scripted fakes and the connector contract suites |
