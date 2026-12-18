# Design

This page describes the `swiftarena` package: the records a campaign is made
of, the evaluators, the AWS clients and the artifact store, the executor
family, and the API. SwiftArena is Kubernetes-native. Every task runs as pods
on Amazon EKS, and the package has no path that runs a task without a cluster.
The [architecture](architecture.md) shows the platform, and
[Harness design](harness.md) specifies it, step by step, as its
[roadmap](harness.md#roadmap) lists. H.0 removed the RL reward layer that the
package first served; tag `v0.2-rl` keeps it.

## Packages and the dependency rule

| Package | Holds | Public API |
|---|---|---|
| `swiftarena` | The error tree, component specs, and the registry | `swiftarena.__all__` |
| `swiftarena.records` | What every record shares: the base, the ids, and their constrained forms | the module |
| `swiftarena.aws` | `AwsConfig` and the shared boto3 clients for S3, DynamoDB, SQS, and Bedrock Runtime, which take credentials only from the default chain | `swiftarena.aws.__all__` |
| `swiftarena.artifacts` | `ArtifactRef`, `ReportKey`, and the artifact store on S3 | `swiftarena.artifacts.__all__` |
| `swiftarena.researchers` | `Researcher`, `PluginRef`, and sessions | `swiftarena.researchers.__all__` |
| `swiftarena.targets` | `Hardware` and the baseline `Engine` | `swiftarena.targets.__all__` |
| `swiftarena.evaluators` | Evaluators (an accuracy part and a perf part), baselines, splits, stage reports, and the leaderboard | `swiftarena.evaluators.__all__` |
| `swiftarena.campaigns` | The campaign definition, `campaign.yaml` loading, and the rule that freezes a started campaign | `swiftarena.campaigns.__all__` |
| `swiftarena.experiments` | Candidates, experiments and their status, and `submit` | `swiftarena.experiments.__all__` |
| `swiftarena.executors` | `Executor`, `TaskSpec`, and the checks every rendered manifest passes | `swiftarena.executors.__all__` |
| `swiftarena.api` | The HTTP API, above everything else: the campaign and evaluator routes with their committed OpenAPI contract | `swiftarena.api.__all__` |

Dependencies point one way. The core, `components`, `errors`, and `_version`,
imports none of the packages above it. Those packages are ranked, and each
imports only packages ranked below it: `records`, then `aws`, then `artifacts`,
then `researchers` and `targets`, then `evaluators`, `campaigns`, `experiments`,
and `executors`. The API sits on top, and nothing imports it. No import crosses
a layer upward, not even inside a function or under `TYPE_CHECKING`. Two lint
checks enforce this. `lint-imports` reads the layers from `[tool.importlinter]`
in `pyproject.toml` and fails on any import that crosses one upward.
`scripts/check_code_rules.py` checks that every top-level module belongs to a
layer and that importing a layer loads nothing above it.

Each package defines its public models in its `records.py`, and the API defines
its own under `swiftarena/api/models/`. `scripts/check_code_rules.py` enforces
this too.

The registry is the one place where the core may name a module above it.
`BUILTINS` maps registry names, such as `s3_artifact_store`, to import-path
strings, and `build` imports a module only when a spec names it. A stored spec
therefore rebuilds without the caller importing the component first.

The package ships no test code. The contract suites and the scripted fakes live
in the repository's tests, under `tests/contracts/` and `tests/fakes/`.

## Goals

- Every task runs on Kubernetes, and every pod is held to the rules of its
  class, checked on the rendered manifest before anything is created.
- Every connector family is one abstract base with a fixed template. A new
  integration writes only its hooks and passes its family's contract suite.
- Every component rebuilds from its spec, and its fingerprint changes only
  when a setting that can change its result changes.
- The unit tests run offline, with no network, cluster, or GPU. AWS calls are
  checked against AWS Emulator in CI, and the platform end to end against a
  real AWS account.

## Non-goals

- A single-machine mode. A task needs a cluster.
- A benchmark or an eval suite of our own.
  [AIPerf](https://github.com/ai-dynamo/aiperf) measures serving performance
  and grades accuracy benchmarks.
- Training. [What we build and what we don't](harness.md#scope) covers the
  harness's scope.

## Errors (`swiftarena.errors`) {#errors}

```
SwiftArenaError
├── TaskError                    retryable = False: a task's infrastructure failed
│   ├── TransientTaskError       retryable = True
│   └── ManifestError            a rendered manifest breaks a pod-class rule, so nothing was created
├── CampaignError                a campaign file, revision, or submission breaks a rule; the message names the field
│   └── CampaignFrozenError      a revision changes what a started campaign registered; `fields` names it
└── ArtifactError                an artifact store refused an object: too large, a bad key, or a failed digest
    ├── ArtifactExistsError      a create-only key already holds an object
    └── MissingArtifactError     no object is stored under the key or digest
```

Each connector family raises errors from this tree, so callers never see a
provider's exception types. Any other exception is a bug.

## Components and specs (`swiftarena.components`) {#components-and-specs}

A spec is a component's registry name and constructor arguments as JSON. A
spec can be stored, sent to another process, and rebuilt there.

```pyi
class ComponentSpec(BaseModel):   # frozen
    type: str                      # registry name ("s3_artifact_store") or import path ("pkg.module:Name")
    version: str | None = None     # the component's `version` attribute, for code the params can't describe
    params: dict[str, JsonValue]   # constructor arguments; nested components appear as nested specs
    runtime: dict[str, JsonValue] = {}   # constructor arguments that can't change a result
    def fingerprint(self) -> str: ...   # sha256 of the canonical JSON without runtime

def build(spec: ComponentSpec) -> Any   # registry lookup, construct from params and runtime, check version
def spec_of(component, *, runtime=None, **params) -> ComponentSpec   # what every spec() calls
```

- `BUILTINS` in `swiftarena/components.py` maps each registry name to an import
  path, so `build` imports a module only when a spec names it. `spec_of` maps
  the path back to the name, so a test checks that each path is where its
  target is defined. A class that moves modules would otherwise change the
  type, and the fingerprint, of every spec that names it.
- `spec_of` encodes every constructor argument as JSON. A value with a `spec()`
  method becomes its spec as a nested object `{"type": ..., "version": ...,
  "params": ..., "runtime": ...}`. `build` turns every object whose keys are
  `type`, `params`, and optionally `version` and `runtime` back into a
  component before it calls the constructor.
- Every component's `spec()` satisfies `build(c.spec())` ≅ `c`, so a spec can
  never silently lose a setting.
- The fingerprint is the hash of the canonical spec with `runtime` left out, in
  the spec and in every nested spec. Runtime settings are the arguments that
  can't change a result. Every other argument is in `params` and changes the
  fingerprint. The spec keeps both, so provenance and reconstruction are the
  same data.
- Secrets never appear in a spec. An `S3ArtifactStore`'s spec holds its bucket
  and its `AwsConfig`, which has no field for a credential.
- `version` stands for code that params can't describe. `build` raises
  `ValueError` when the built component's `version` differs from the spec's.
- `build` imports the modules that a spec names, so build only specs you trust.
  With `registry_only=True` it accepts registry names only, at every level of
  nesting, and refuses the `import` entry, so a spec that arrives through the
  API can't name a module.

## Connector families {#connectors}

A connector is anything that talks to a system outside the process. Each kind
of connector is a family with one abstract base. The base is a fixed template:
it owns validation, security checks, and the error mapping, and an integration
fills in a few abstract hooks.

| Family | Base | Template the base owns | Hooks an integration writes | Ships |
|---|---|---|---|---|
| Executor | `Executor` | render, read each pod's facts back from the manifest, check them against its pod class, then create; observe, logs, delete | `_render`, `_pods`, `_create`, `_status`, `_read_log`, `_delete` | `KubernetesExecutor` (H.9) |
| Artifact store | `ArtifactStore` | hashing while streaming, content addresses, create-only writes, size caps, digest checks on read | `_put`, `_get`, `_head`, `_list` | `S3ArtifactStore` |

Every family base follows the same rules:

- **Hooks only.** The public methods live on the base and are not overridden. A
  hook does one provider operation and nothing else.
- **Errors map into the shared tree.** A hook raises its family's error
  classes, so callers never see provider exception types.
- **Spec discipline.** Constructor arguments that can change a result go into
  `params`. Operational ones such as timeouts go into `runtime`. Secrets never
  appear.
- **A contract suite earns a registry entry.** `tests/contracts/` has one
  pytest class per family. An integration's test module subclasses its
  family's class and overrides the `connector` fixture, which returns a
  function, because a contract needs more than one connector per test.

#### Adding an integration

1. Create `<name>.py` in the family's subpackage, such as `swiftarena/artifacts/`.
   It holds one subclass of the family base.
2. Write the hooks. Put constructor arguments in `spec()` by the rule above.
3. Map the provider's errors into the family's error classes.
4. Add the registry name to `BUILTINS` and the SDK to an extra in `pyproject.toml`.
5. Subclass the family contract in the family's test folder, and add a row to
   the family table above.

## Package layout

```
swiftarena/
  __init__.py      the core's public API
  _version.py
  errors.py        the error tree
  components.py    ComponentSpec, build, spec_of, BUILTINS
  records.py       Record, the ids and their constrained forms
  aws/             records.py (AwsConfig), clients.py (AwsClients, iterate_in_thread)
  artifacts/       records.py (ArtifactRef, ReportKey), base.py (ArtifactStore), s3.py (S3ArtifactStore)
  researchers/     records.py (Researcher, PluginRef, Session)
  targets/         records.py (Hardware, Engine)
  evaluators/      records.py (Evaluator, AccuracyRule, PerfRule, Baseline, StageReport, LeaderboardEntry)
  campaigns/       records.py (CampaignDefinition, Campaign), campaign.py (load_campaign, revise_campaign)
  experiments/     records.py (candidates, Experiment), submit.py
  executors/       records.py (TaskSpec, Container), base.py (Executor, check_pods)
  api/             app.py (create_app), models/, routes/, services/ (CampaignService, EvaluatorService), auth.py, errors.py
tests/
  contracts/       one suite per family (ArtifactStoreContract, ExecutorContract)
  fakes/           ScriptedExecutor
scripts/e2e/       the end-to-end tests against a real AWS account (H.9)
```

## Quality bar

- `ruff check`, `ruff format --check`, `mypy --strict`, `lint-imports`,
  `scripts/check_code_rules.py`, and `pytest` gate CI on Python 3.11 to 3.13.
- Three tiers of tests:
  - **Unit tests,** the default `pytest` run: offline, with no network,
    cluster, or GPU. Scripted fakes, such as `ScriptedExecutor`, and botocore's
    stubber stand in for the services.
  - **Emulator tests,** marked `emulator`: the AWS clients and the S3 store
    against [AWS Emulator](https://github.com/aws/aws-emulator), in their own CI
    job, with no account.
  - **End-to-end tests,** in `scripts/e2e/`: the platform on a real EKS cluster
    in an AWS account you name through the environment, never in the
    repository (H.9). They cover what the emulator can't: pods scheduled by
    Kueue, GPUs, IAM and Pod Identity, VPC endpoint policies, NetworkPolicies,
    and Bedrock's real models.
- Tests assert observable behavior: records, rendered manifests, requests sent
  to the service, and error types.
- Comments only for constraints the code can't express. Docstrings only for the
  public API contract.

### Docs stay in sync

| Check | Catches |
|---|---|
| `mkdocs build --strict` | broken links and anchors |
| `tests/test_docs.py` runs every `python` block in `docs/src/` and `README.md` under pytest, offline | examples that no longer run |
| API reference generated from docstrings (mkdocstrings) | signatures documented by hand |
| `scripts/check_docs.py`: every backticked capitalized name, `swiftarena` path, or decorator in `design.md` exists in the code or the test helpers, unless its line or nearest heading names a harness roadmap step such as "(H.1)" | design names that the code renamed or dropped |

Interface sketches, like the ones in this document, are signatures rather than
programs. Fence them as `pyi`: they get Python highlighting, and the docs tests
skip them.

## Decisions

| Decision | Why |
|---|---|
| Kubernetes-native, with no single-machine path | Every task's isolation, scheduling, and state come from the cluster: NetworkPolicies, Kueue, and the status of Jobs and pods. A second path without a cluster would need its own isolation and its own state, and be tested twice. |
| One distribution, a core, and the harness on it | One install and one version for every part, so the parts can't drift apart. The import layers, not a package boundary, keep the core from importing the harness. |
| Test code stays out of the package | The contract suites and fakes import pytest and serve only tests. An integration elsewhere copies the suite it needs. |
| Python 3.11+ | 3.10 is end-of-life. `asyncio.TaskGroup` is available. |
| hatchling and pip/uv instead of Poetry | Standard PEP 621 metadata. |
| boto3, not an async SDK | AWS supports boto3. Async code calls it through `asyncio.to_thread`. AWS's own async SDK is pre-alpha, and aiobotocore isn't AWS's. |
| Connector families as abstract bases with fixed templates | A new integration writes only its hooks and passes its family's contract suite. Validation, error mapping, and security checks live once, in the base, so an integration can't skip them. |
