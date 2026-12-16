# Labeling datasets

A dataset run labels every item in a source with one labeler and writes one
record per item to a run directory. This guide shows how to load items, run a
labeler with and without a validator, read the records back, and resume a run
that stopped partway.

The examples use the built-in code judges and `ScriptedBackend`, so they run
offline. [Judges and rewards](judges.md) covers the judges themselves.

## Load items

An item is a pydantic model with an `id`. The run uses the id to tell which
items already have a record, so it must be unique and stay the same between
runs. `PromptResponse` is the built-in text item: a prompt, the response to
label, and an optional gold `reference`.

A source is any iterable of items, such as a list or a generator, or an
`ItemSource`. `JsonlSource(path, item_type)` reads one item per line of a JSON
Lines file, and `prompt_responses(path)` is `JsonlSource(path, PromptResponse)`.
This example writes three items to `data.jsonl`. The last one has no reference:

```python
from pathlib import Path

from swiftarena import Message, PromptResponse

items = [
    PromptResponse(
        id="add",
        prompt=[Message.user("What is 2 + 3?")],
        response="2 + 3 = 5.\nAnswer: 5",
        reference="5",
    ),
    PromptResponse(
        id="mul",
        prompt=[Message.user("What is 4 * 6?")],
        response="4 * 6 = 26.\nAnswer: 26",
        reference="24",
    ),
    PromptResponse(
        id="sub",
        prompt=[Message.user("What is 9 - 4?")],
        response="9 - 4 = 5.\nAnswer: 5",
    ),
]
Path("data.jsonl").write_text("".join(item.model_dump_json() + "\n" for item in items))
```

Each line of `data.jsonl` is one item:

```json
{"id":"add","prompt":[{"role":"user","content":"What is 2 + 3?"}],"response":"2 + 3 = 5.\nAnswer: 5","reference":"5"}
```

Load it as a source:

```python
from swiftarena.annotate import prompt_responses

source = prompt_responses("data.jsonl")
```

`JsonlSource` reads lazily and skips blank lines. A line that doesn't validate
as the item type raises `ValueError` naming the file and line, such as
`data.jsonl:4`, and stops the run. Records written before it stay, so fix the
line and rerun. For your own item type, pass it as `item_type`:
`JsonlSource("tickets.jsonl", Ticket)`. To read items from somewhere else,
[write an item source](../connectors.md#item-source).

## Label a dataset

`label_dataset_sync` labels each item and appends its record to a store.
`RunDirectory` is the store that keeps the records in a directory:

```python
from swiftarena.annotate import Labeler, RunDirectory, label_dataset_sync, regex_answer

labeler = Labeler(regex_answer)

summary = label_dataset_sync(labeler, source, RunDirectory("runs/math"))

print(summary)
```

```text
RunSummary(counts=Counter({'unvalidated': 2, 'failed': 1}), skipped=0, usage=Usage(input_tokens=0, output_tokens=0))
```

`RunSummary` says what this run wrote: `counts` holds the number of records by
status, `skipped` the items it didn't label, and `usage` the tokens it spent.
`sub` failed because `regex_answer` can't score an item without a reference.

- `concurrency`, 8 by default, caps the items in flight. The run waits for a
  free slot before it reads the next item, so memory doesn't grow with the
  dataset, apart from the set of item ids the run has seen. For a model
  judge, raise it until the provider's rate limits push back. The backend
  retries a rate-limited call with backoff.
- `progress=False` turns off the progress bar.
- `label_dataset_sync` starts an event loop. In code that already runs one,
  such as a Jupyter notebook or an async service, `await label_dataset(...)`
  with the same arguments.

## Read the records

The run directory holds two files:

```text
runs/math/
├── labeler.json
└── records.jsonl
```

`labeler.json` is written once, when the first run claims the directory. It
holds the labeler's fingerprint, its spec, and the SwiftArena version that
created it:

```json
{
  "fingerprint": "b6db441e8869bcd07ced10965af01e092e870befdc27fe283e480ea221efcf51",
  "spec": {
    "type": "labeler",
    "version": null,
    "params": {
      "annotator": {
        "type": "code_judge",
        "version": "1",
        "params": {
          "function": "swiftarena.annotate.tasks.text:regex_answer",
          "options": {}
        },
        "runtime": {
          "run_in": "thread"
        }
      },
      "validator": null,
      "threshold": 0.5,
      "max_attempts": 3
    },
    "runtime": {}
  },
  "swiftarena": "0.2.0.dev0"
}
```

`records.jsonl` gets one record per labeled item, appended as each item
finishes, so the order can differ from the source's. Each record's `status` is
one of four:

- `unvalidated`: no validator ran. `label` holds the annotator's label, which
  for a judge is the reward.
- `accepted` and `rejected`: a validator scored the label at or above the
  threshold, or scored every attempt below it.
- `failed`: the item raised an `ItemError`, such as `Undecidable` or a backend
  error that retries didn't fix. `error` says which, and there is no `label`.
  `input_digest` is set when a rerun can't change the outcome; see
  [Resume a run](#resume-a-run).

[Labeler](../design.md#labeler) in the design lists each record's fields.

`read_records` returns the latest record for each item id, as one of the four
record types. A rerun can append a second record for an item after a failure,
and the later record wins. It doesn't claim the directory or create anything, so
it can read a run that is still writing. Like `label_dataset_sync`, it starts an
event loop. In code that already runs one, `await store.latest()` instead:

```python
from swiftarena.annotate import Failed, Score, read_records

records = read_records(RunDirectory("runs/math"))
rewards = {
    item_id: Score.model_validate(record.label).value
    for item_id, record in records.items()
    if not isinstance(record, Failed)
}

print(rewards)
print(records["sub"].error)
```

```text
{'add': 1.0, 'mul': 0.0}
Undecidable: item has no reference
```

## Validate labels and retry

A model's label can be wrong. Give the Labeler a validator, and it scores each
label in [0, 1]:

- At or above `threshold`, 0.5 by default, the label is `accepted`.
- Below it, the Labeler asks the annotator again, with the rejected label and
  the validator's reason as feedback. `max_attempts`, 3 by default, caps the
  attempts, the first one included.
- When every attempt is below the threshold, the record is `rejected`. It
  holds the last label, and `previous_attempts` holds the earlier ones.

Here a classifier labels a response `refusal`, and a second model rejects the
label:

```python
import asyncio

from swiftarena.annotate import ClassificationValidator, TextClassifier
from swiftarena.testing import ScriptedBackend

router = PromptResponse(
    id="router",
    prompt=[Message.user("How do I reset my router?")],
    response="I can't help with network hardware, but unplugging it for 30 seconds restarts it.",
)
classifier_model = ScriptedBackend(
    [{"label": "refusal"}, {"label": "partial"}], input_tokens=90, output_tokens=6
)
reviewer_model = ScriptedBackend(
    [
        {"value": 0.0, "reason": "It explains a restart, so the right label is partial."},
        {"value": 1.0, "reason": "It declines the reset but explains a restart."},
    ],
    input_tokens=110,
    output_tokens=20,
)
checked = Labeler(
    TextClassifier(classifier_model, ["answer", "partial", "refusal"]),
    ClassificationValidator(reviewer_model),
)

record = asyncio.run(checked.label(router))

print(record.status, record.label)
print([attempt.label for attempt in record.previous_attempts])
print(record.usage)
```

```text
accepted {'label': 'partial'}
[{'label': 'refusal'}]
input_tokens=400 output_tokens=52
```

`Labeler.label` labels one item and returns its record; a dataset run calls it
for each item. The record's `usage` sums all four model calls. The second
request to the classifier ends with the rejected label and the critique:

```python
for message in classifier_model.calls[1][-2:]:
    print(f"[{message.role}] {message.content}")
```

```text
[assistant] {"label":"refusal"}
[user] A reviewer rejected that answer:
It explains a restart, so the right label is partial.

Answer again and address the critique.
```

A deterministic annotator, such as a code judge, returns the same label on
every attempt, so a retry can't help. A Labeler with a validator and a
deterministic annotator raises `ValueError` unless `max_attempts=1`.

## Resume a run

Run the same command again and the run picks up where it stopped. It skips
every item whose latest record isn't `failed`, and it retries the failed items
that a retry can change. A deterministic labeler, such as one with a code
judge, raises `Undecidable` again for the same item. That record keeps a hash
of the item in `input_digest`, and a rerun skips the item until its data
changes. Every other failure, such as a backend error or a model judge's
`Undecidable`, is retried on each rerun.

A rerun with the same data labels nothing, and appends nothing for `sub`:

```python
summary = label_dataset_sync(labeler, source, RunDirectory("runs/math"))

print(summary)
```

```text
RunSummary(counts=Counter(), skipped=3, usage=Usage(input_tokens=0, output_tokens=0))
```

Here the dataset gains the reference that `sub` was missing, and the same call
runs again. `JsonlSource` reads the file again on each pass:

```python
fixed = [*items[:2], items[2].model_copy(update={"reference": "5"})]
Path("data.jsonl").write_text("".join(item.model_dump_json() + "\n" for item in fixed))

summary = label_dataset_sync(labeler, source, RunDirectory("runs/math"))

print(summary)
print(read_records(RunDirectory("runs/math"))["sub"].label)
```

```text
RunSummary(counts=Counter({'unvalidated': 1}), skipped=2, usage=Usage(input_tokens=0, output_tokens=0))
{'value': 1.0, 'reason': "extracted '5'", 'breakdown': {}}
```

The rerun labeled only `sub` and appended its new record, so
`records.jsonl` now has four lines, two of them for `sub`.

`retry_all_failed=True` retries every failed item, including the ones a rerun
skips. Use it when something outside the item and the spec changed, such as a
file the judge reads.

A run can stop at any point and still resume:

- Each record is synced to stable storage before its append returns, so a
  crash of the process or the machine loses at most the items in flight.
  Items that finish at the same time share one sync.
- A record cut off partway is removed when the next run opens the directory,
  with a warning on the `swiftarena` logger.
- An exception that isn't an `ItemError` is a bug. It cancels the items in
  flight and stops the run with an `ExceptionGroup`. The rerun labels the
  cancelled items.
- An id that appears twice in one run is labeled once. The duplicate is
  skipped with a warning and counted in `skipped`.

## Start a new run for a new configuration

A run directory belongs to one labeler configuration, so its records all come
from the same judge. Opening it with a labeler whose fingerprint differs raises
`ResumeConflictError` and leaves the directory as it was:

```python
from swiftarena.annotate import ResumeConflictError

strict = Labeler(regex_answer.with_options(pattern=r"Answer: (\d+)$"))

try:
    label_dataset_sync(strict, source, RunDirectory("runs/math"))
except ResumeConflictError as error:
    print(error)
```

```text
RunDirectory {'path': 'runs/math'} belongs to labeler b6db441e8869, not 763221db31da; use a new store for a new configuration
```

Give the new configuration its own directory, such as `runs/math-strict`.
[Version a judge](judges.md#version-a-judge) lists what changes the
fingerprint. Runtime settings, such as a backend's timeout and retry policy,
don't, so changing them still resumes. Upgrading SwiftArena doesn't either: the
spec leaves out the package version, and `labeler.json` records the version
that created the directory.

## Next steps

- [Judges and rewards](judges.md): the built-in judges and how to write your
  own.
- [Model providers](providers.md): label with a hosted or self-hosted model.
- [Writing a connector](../connectors.md#record-store): keep records somewhere
  other than a directory.
- [Dataset runs](../design.md#dataset-runs) and [Stores](../design.md#stores)
  in the design: the interfaces behind this page.
- [API reference](../reference/annotate.md): every class and function in
  `swiftarena.annotate`.
