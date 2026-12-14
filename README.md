# SwiftAnnotate

![SwiftAnnotate](https://github.com/yasho191/SwiftAnnotate/blob/main/assets/swiftannotate-high-resolution-logo.png?raw=True)

<!-- --8<-- [start:about] -->
SwiftAnnotate is an open-source, self-hostable annotator for RL gyms. It turns
model outputs into training signal: rewards from code judges and LLM judges,
labels, and the checks on those labels. Every record keeps the models, prompts,
and settings that produced it, and a crashed run resumes where it stopped.

Text comes first. Prompt and response pairs work today, and agent trajectories
come next. Models are reached through any OpenAI-compatible API, hosted or
self-hosted, such as OpenAI, vLLM, SGLang, or Ollama.

## Install

SwiftAnnotate needs Python 3.11 or later. Install it from the repository:

```bash
pip install "swiftannotate @ git+https://github.com/yasho191/SwiftAnnotate"
```

## Quickstart

This script scores two responses with a rubric judge and writes one record per
response to `runs/quickstart`. `ScriptedBackend` stands in for the model, so the
script runs offline and gives the same scores every time.

```python
from pathlib import Path

from swiftannotate import Labeler, Message, PromptResponse, RubricJudge, RunDirectory
from swiftannotate import label_dataset_sync
from swiftannotate.testing import ScriptedBackend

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
from swiftannotate import OpenAIBackend, Provider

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

- [Architecture](https://yasho191.github.io/SwiftAnnotate/architecture/): the system in diagrams.
- [Design](https://yasho191.github.io/SwiftAnnotate/design/): the interfaces, types, and decisions.
- [Connectors](https://yasho191.github.io/SwiftAnnotate/connectors/): add a backend, source, or store.
- [API reference](https://yasho191.github.io/SwiftAnnotate/reference/): generated from the code.
- [Roadmap](https://yasho191.github.io/SwiftAnnotate/roadmap/): what ships next, PR by PR.

## License

Apache 2.0. See [LICENSE](LICENSE).
