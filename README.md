# SwiftArena

<!-- --8<-- [start:about] -->
SwiftArena is an open-source, self-hostable RL gym framework for LLM agents. It
provides the parts of an RL gym that live outside the trainer, in two parts:

- The core, `swiftarena`, holds what every gym component needs: types,
  component specs, and connectors to models, datasets, sandboxes, and inference
  infra. Models are reached through any OpenAI-compatible API, hosted or
  self-hosted, such as OpenAI, vLLM, SGLang, or Ollama. Untrusted code runs in
  Docker sandboxes with no network.
- SwiftAnnotate, `swiftarena.annotate`, is the labeling and reward component. It
  turns model outputs into training signal: rewards from code judges and LLM
  judges, labels, and the checks on those labels. Every record keeps the models,
  prompts, and settings that produced it, and a crashed run resumes where it
  stopped.

SwiftArena doesn't train. TRL, verl, or OpenRLHF train on the rewards and
datasets that it produces. Text comes first. Prompt and response pairs work
today, and agent trajectories come next.

## Install

SwiftArena needs Python 3.11 or later. Install it from the repository:

```bash
pip install "swiftarena @ git+https://github.com/yasho191/SwiftArena"
```

## Quickstart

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
from swiftarena import OpenAIBackend, Provider

ollama = Provider(
    name="ollama",
    base_url="http://localhost:11434/v1",
    api_key_env=None,
    structured_output="json_schema",
)
backend = OpenAIBackend("llama3.2", provider=ollama)
```

Also change the run directory, for example to `runs/llama`. A run directory
belongs to one labeler configuration, and a different backend is a different
configuration, so reusing `runs/quickstart` raises `ResumeConflictError`.
<!-- --8<-- [end:about] -->

## Learn more

- [Architecture](https://yasho191.github.io/SwiftArena/architecture/): the system in diagrams.
- [Design](https://yasho191.github.io/SwiftArena/design/): the interfaces, types, and decisions.
- [Connectors](https://yasho191.github.io/SwiftArena/connectors/): add a backend, source, store, sandbox, or deploy target.
- [API reference](https://yasho191.github.io/SwiftArena/reference/): generated from the code.
- [Roadmap](https://yasho191.github.io/SwiftArena/roadmap/): what ships next, PR by PR.

## License

Apache 2.0. See [LICENSE](LICENSE).
