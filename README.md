# SwiftArena

![SwiftArena](https://github.com/yasho191/SwiftArena/blob/main/assets/swiftarena-logo.png?raw=true)

<!-- --8<-- [start:intro] -->
SwiftArena is a self-hostable harness for inference optimization research. AI
researchers, such as coding agents and evolutionary searches, propose
optimizations: tuned kernel configurations, serving flags, new kernels, and
engine patches. The harness runs each one as an experiment on your hardware,
verifies it on accuracy and performance against the unchanged baseline, and
moves verified wins toward production.

It runs on AWS as two planes, on Amazon EKS:

- **The control plane** holds campaigns, experiments, and the leaderboard. It
  has an API and a UI, a scheduler that dispatches work within each campaign's
  budget, an evaluator service that decides whether a result counts, and a model gateway
  that meters the researchers' Amazon Bedrock calls. State lives in DynamoDB,
  and every report lands in Amazon S3.
- **The data plane** deploys each candidate as a model on EC2 GPU instances
  first, then Trainium 2, and an evaluator benchmarks it on the campaign's
  datasets. Every campaign selects its datasets, and generic optimizations get
  a default set.

A campaign fixes the model, the goal, the workload, the hardware, and the
budget. You bring the researchers: coding agents such as Claude Code or Codex,
with your own skills, subagents, hooks, and MCP servers as plugins. The
platform orchestrates the rest, from sessions on devices and metered model
calls to verification and the leaderboard. Researchers collaborate through a
shared notebook, experiment lineage, and a leaderboard of verified results.

SwiftArena is under construction. The
[architecture](https://yasho191.github.io/SwiftArena/architecture/) shows the
target design, and the [harness design](https://yasho191.github.io/SwiftArena/harness/)
holds its interfaces and roadmap. What works today is the core the harness
builds on, and the harness's first layer:

- Untrusted code in `DockerSandbox`, with no network, a read-only root, and
  CPU, memory, and time limits, on a local Docker host or one you reach over
  SSH.
- Open models served with `ComposeTarget` on your own machine, published on
  `127.0.0.1` only. A deploy passes three gates before anything calls it: an
  anonymous request is refused, a keyed structured call works, and an
  [AIPerf](https://github.com/ai-dynamo/aiperf) benchmark meets the entry's
  recorded baseline.
- Campaign records in `swiftarena.campaigns`. `load_campaign` parses a
  `campaign.yaml` into frozen, typed records or names the field that is wrong.
  Campaigns and candidates are fingerprinted, a started campaign refuses a
  change to what it registered, and a repeated candidate becomes `duplicate`.
- Evaluators in `swiftarena.evaluators`: a named, unchangeable pair of an
  accuracy rule, one of AIPerf's datasets and the drop allowed on it, and a
  performance rule, the least gain that counts. A campaign names one.
- The HTTP API in `swiftarena.api`, on FastAPI: campaign and evaluator routes
  with a committed OpenAPI contract, problem details for every error, revision
  checks, and idempotent creates. Its storage is in memory until H.7.
- `DockerExecutor` in `swiftarena.executors`, which runs a task's engine and
  evaluator containers on one GPU machine on an internal network of their own,
  after checking every rendered container against the pod rules.
- Artifact stores in `swiftarena.artifacts`, in a directory or an S3 bucket,
  with create-only writes and digest checks on read; and shared boto3 clients
  for S3, DynamoDB, SQS, and Bedrock Runtime in `swiftarena.aws`, tested against
  [AWS Emulator](https://github.com/aws/aws-emulator).
<!-- --8<-- [end:intro] -->

## Install

SwiftArena needs Python 3.11 or later. Install it from the repository:

```bash
pip install "swiftarena @ git+https://github.com/yasho191/SwiftArena"
```

Serving needs the `serving` extra. It adds PyYAML, which reads
`infra/models.yaml`, and AIPerf, which runs the bench gate:

```bash
pip install "swiftarena[serving] @ git+https://github.com/yasho191/SwiftArena"
```

## Quickstart

<!-- --8<-- [start:quickstart] -->
This script runs a check on a candidate's code in a sandbox. It writes a
solution and a test under `/workspace`, runs the test with no network, and
prints the exit code and the output. `ScriptedSandbox` stands in for Docker, so
the script runs offline and prints the same result every time.

```python
import asyncio

from swiftarena import Job, Limits
from swiftarena.testing import ScriptedResult, ScriptedSandbox

PYTHON = "python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
files = {
    "solution.py": b"def add(a, b):\n    return a + b\n",
    "check.py": b"from solution import add\n\nassert add(2, 2) == 4\nprint('ok')\n",
}
job = Job(PYTHON, ["python", "check.py"], files=files, limits=Limits(timeout_s=30))

sandbox = ScriptedSandbox([ScriptedResult(stdout="ok\n")])
result = asyncio.run(sandbox.run(job))
print(result.exit_code, result.stdout, result.timed_out)
```

The output shows that the check passed and finished before its deadline:

```text
0 b'ok\n' False
```

`ScriptedSandbox` runs nothing. It replays the `ScriptedResult` it was given,
so a test of your own code can script a pass, a failure, or a timeout.

### Run it on Docker

To run the check for real, start Docker and replace the
`sandbox = ScriptedSandbox(...)` statement with this sandbox:

```python
from swiftarena import DockerSandbox

sandbox = DockerSandbox()
```

`DockerSandbox` runs the job in a fresh container with `--network none`, as a
non-root user, and removes the container when the job ends. The first run
pulls the image, which is pinned by digest, so every later run uses the same
image.
<!-- --8<-- [end:quickstart] -->

## Serving

`ComposeTarget` serves an entry of `infra/models.yaml` with Docker Compose, and
`deploy` returns its `Endpoint` only after three gates pass in order:

1. **anonymous**: a keyed engine refuses `GET /models` and
   `POST /chat/completions` without the key, and a keyless one must be on a
   loopback address.
2. **contract**: `probe` asks for a `ProbeReply` under a strict JSON schema, and
   the reply must fit it and report its output tokens.
3. **bench**: `bench` runs a fixed AIPerf workload, 8 streamed requests of 64
   prompt tokens and 128 output tokens at a concurrency of 4. Every request
   must succeed, and the output tokens per second must reach 80% of the entry's
   `baseline_tokens_per_s`.

A failed gate raises `GateError`, which names the gate, and tears the deploy
down. AIPerf gets the endpoint's key through its environment, so the key is in
no file and on no command line.

## Learn more

- [Harness design](https://yasho191.github.io/SwiftArena/harness/): the evaluators and platform being built, and its roadmap.
- [Architecture](https://yasho191.github.io/SwiftArena/architecture/): the core in diagrams.
- [Design](https://yasho191.github.io/SwiftArena/design/): the core's interfaces, types, and decisions.
- [Connectors](https://yasho191.github.io/SwiftArena/connectors/): add a sandbox or deploy target.
- [API reference](https://yasho191.github.io/SwiftArena/reference/): generated from the code.

## License

Apache 2.0. See [LICENSE](LICENSE).
