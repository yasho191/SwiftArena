# API reference

Every page in this section is generated from the code: each signature and
docstring comes from the module that defines it. [Design](../design.md)
explains how the pieces fit together.

| Page | Package | Holds |
|---|---|---|
| [Types, errors, and specs](types.md) | `swiftarena` | Items, messages, outputs, the error tree, component specs, retry policy |
| [Backends](backends.md) | `swiftarena.backends` | `Backend`, `LiteLLMBackend`, its strategies |
| [Sources](sources.md) | `swiftarena.sources` | `ItemSource`, `JsonlSource` |
| [Sandboxes](sandboxes.md) | `swiftarena.sandboxes` | `Sandbox` and the Docker, Modal, and Fargate sandboxes |
| [Serving](serving.md) | `swiftarena.serving` | `DeployTarget`, `ComposeTarget`, the model registry, benchmarks |
| [Annotate](annotate.md) | `swiftarena.annotate` | Judges, annotators, the labeler, records, stores, dataset runs, tasks |
| [Testing](testing.md) | `swiftarena.testing`, `swiftarena.annotate.testing` | Scripted fakes and the connector contract suites |
