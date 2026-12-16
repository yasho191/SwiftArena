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
  budget, a referee that decides whether a result counts, and a model gateway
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
builds on:

- Model calls through `LiteLLMBackend`, to hosted or self-hosted models such as
  OpenAI, Anthropic, Gemini, vLLM, SGLang, or Ollama. The provider table below
  shows a contract run only where CI recorded one that passed.
- Untrusted code in `DockerSandbox`, with no network, a read-only root, and
  CPU, memory, and time limits, on a local Docker host or one you reach over
  SSH.
- Open models served with `ComposeTarget` on your own machine, published on
  `127.0.0.1` only. A deploy passes three gates before anything calls it: an
  anonymous request is refused, a keyed structured call works, and a GuideLLM
  benchmark meets the entry's recorded baseline.
<!-- --8<-- [end:intro] -->

## Install

SwiftArena needs Python 3.11 or later. Install it from the repository:

```bash
pip install "swiftarena @ git+https://github.com/yasho191/SwiftArena"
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

## Providers

`LiteLLMBackend` reaches every provider that
[LiteLLM](https://docs.litellm.ai/docs/providers) does. Name the model with a
LiteLLM model string, such as `anthropic/claude-haiku-5-5`, pass `api_key_env`
the environment variable that holds the key, and pass `api_base` for a server
at another address. This table lists the model strings that the provider
contract suite runs on, and shows a run only when CI recorded one that passed,
with the LiteLLM version it passed on. `scripts/render_providers.py` writes it
from those runs:

<!-- --8<-- [start:providers] -->
| Model | API base | Key variable | Strategy | Params | Contract run |
|---|---|---|---|---|---|
| `openai/qwen2.5:0.5b` | `http://127.0.0.1:11434/v1` | none | `json_schema` | `{"temperature": 0}` | passed on LiteLLM 1.113.5 on 2026-12-16 ([run](https://github.com/yasho191/SwiftArena/actions/runs/49691904004)) |
| `ollama_chat/qwen2.5:0.5b` | `http://127.0.0.1:11434` | none | `json_schema` | `{"temperature": 0}` | passed on LiteLLM 1.113.5 on 2026-12-16 ([run](https://github.com/yasho191/SwiftArena/actions/runs/49691904004)) |
| `openai/gpt-6-luna` | LiteLLM's default | `OPENAI_API_KEY` | `json_schema` | none | not yet run |
| `anthropic/claude-haiku-5-5` | LiteLLM's default | `ANTHROPIC_API_KEY` | `json_schema` | none | not yet run |
| `groq/openai/gpt-oss-20b` | LiteLLM's default | `GROQ_API_KEY` | `json_schema` | none | not yet run |
| `together_ai/Qwen/Qwen3.5-9B` | LiteLLM's default | `TOGETHER_API_KEY` | `json_schema` | none | not yet run |
| `openrouter/openai/gpt-oss-20b` | LiteLLM's default | `OPENROUTER_API_KEY` | `json_schema` | `{"provider": {"require_parameters": true}}` | not yet run |
| `gemini/gemini-3.5-flash-lite` | LiteLLM's default | `GEMINI_API_KEY` | `json_schema` | none | not yet run |
<!-- --8<-- [end:providers] -->

## Learn more

- [Harness design](https://yasho191.github.io/SwiftArena/harness/): the referee and platform being built, and its roadmap.
- [Architecture](https://yasho191.github.io/SwiftArena/architecture/): the core in diagrams.
- [Design](https://yasho191.github.io/SwiftArena/design/): the core's interfaces, types, and decisions.
- [Connectors](https://yasho191.github.io/SwiftArena/connectors/): add a backend, sandbox, or deploy target.
- [API reference](https://yasho191.github.io/SwiftArena/reference/): generated from the code.

## License

Apache 2.0. See [LICENSE](LICENSE).
