# SwiftArena

![SwiftArena](https://github.com/yasho191/SwiftArena/blob/main/assets/swiftarena-logo.png?raw=true)

<!-- --8<-- [start:intro] -->
SwiftArena is an open-source, self-hostable reward layer for RL on LLM agents.
A trainer optimizes whatever its reward gets wrong, so SwiftArena produces
rewards and then checks them before a policy learns from them.

What works today:

- Rewards from code judges and LLM judges, through SwiftAnnotate
  (`swiftarena.annotate`). Every record keeps the models, prompts, and settings
  that produced it, and a crashed run resumes where it stopped.
- Models through LiteLLM, hosted or self-hosted, such as OpenAI, Anthropic,
  Gemini, vLLM, SGLang, or Ollama, with a Compose stack to serve open models on
  your own GPU.
- Untrusted code in sandboxes with no network, on Docker, Modal, or AWS Fargate.

What comes next, in the [roadmap](https://yasho191.github.io/SwiftArena/roadmap/):

- Calibration of a judge against human labels, with confidence intervals.
- Exploit probes that catch a judge rewarding padding, injected instructions,
  or confident wrong answers.
- Diffs between two reward runs, down to the component that changed and the
  items it moved.
- Reward functions for TRL and the `verifiers` library that record every reward
  and refuse to start on a judge that hasn't passed its checks.

SwiftArena doesn't train or run environments. TRL, verl, OpenRLHF, and
`verifiers` do, on the rewards and datasets that SwiftArena produces. Text comes
first. Prompt and response pairs work today, and agent trajectories come next.
<!-- --8<-- [end:intro] -->

## Install

SwiftArena needs Python 3.11 or later. Install it from the repository:

```bash
pip install "swiftarena @ git+https://github.com/yasho191/SwiftArena"
```

## Quickstart

<!-- --8<-- [start:quickstart] -->
This script uses SwiftAnnotate to score two responses with a rubric judge, and
writes one record per response to `runs/quickstart`. `ScriptedBackend` stands in
for the model, so the script runs offline and gives the same scores every time.

```python
from pathlib import Path

from swiftarena import Message, PromptResponse
from swiftarena.annotate import Labeler, RubricJudge, RunDirectory, label_dataset_sync
from swiftarena.testing import ScriptedBackend

items = [
    PromptResponse(
        id="paris",
        prompt=[Message.user("What is the capital of France?")],
        response="Paris.",
    ),
    PromptResponse(
        id="prime",
        prompt=[Message.user("Name a prime number above 10.")],
        response="Nine.",
    ),
]
backend = ScriptedBackend(
    [
        {"correct": {"reason": "Paris is the capital.", "score": 1.0}},
        {"correct": {"reason": "Nine is below 10 and not prime.", "score": 0.0}},
    ]
)
judge = RubricJudge(backend, {"correct": "The response answers the question correctly."})

summary = label_dataset_sync(Labeler(judge), items, RunDirectory("runs/quickstart"))

print(summary.counts)
print(Path("runs/quickstart/records.jsonl").read_text())
```

The output shows two `unvalidated` records, one per item. Each label is a
`Score` whose `value` is the reward:

```text
Counter({'unvalidated': 2})
{"status":"unvalidated","item_id":"paris","label":{"value":1.0,"reason":"correct: Paris is the capital.","breakdown":{"correct":1.0}},...}
{"status":"unvalidated","item_id":"prime","label":{"value":0.0,"reason":"correct: Nine is below 10 and not prime.","breakdown":{"correct":0.0}},...}
```

Run the script again and it labels nothing, because both items already have a
record.

### Use a real model

To score with a local model, start [Ollama](https://ollama.com), run
`ollama pull llama3.2`, and replace the `backend = ScriptedBackend(...)` statement
with this backend:

```python
from swiftarena import LiteLLMBackend

backend = LiteLLMBackend("ollama_chat/llama3.2", api_base="http://127.0.0.1:11434")
```

`ollama_chat/llama3.2` is a LiteLLM model string: LiteLLM's Ollama route and
the model's tag. The backend calls Ollama at its default address and asks for
JSON-schema structured output.

Also change the run directory, for example to `runs/llama`. A run directory
belongs to one labeler configuration, and a different backend is a different
configuration, so reusing `runs/quickstart` raises `ResumeConflictError`.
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

- [Architecture](https://yasho191.github.io/SwiftArena/architecture/): the system in diagrams.
- [Design](https://yasho191.github.io/SwiftArena/design/): the interfaces, types, and decisions.
- [Connectors](https://yasho191.github.io/SwiftArena/connectors/): add a backend, source, store, sandbox, or deploy target.
- [API reference](https://yasho191.github.io/SwiftArena/reference/): generated from the code.
- [Roadmap](https://yasho191.github.io/SwiftArena/roadmap/): what ships next, PR by PR.

## License

Apache 2.0. See [LICENSE](LICENSE).
