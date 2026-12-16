# Judges and rewards

A judge turns a model's output into a reward: a `Score` with a `value` in
[0, 1] and a `reason`. This guide shows how to score with the built-in judges,
write your own code and model judges, and version them so that a run never
mixes rewards from two versions of a judge.

The examples score `PromptResponse` items: a prompt, the response to score, and
an optional gold `reference`. Wherever a model would answer, `ScriptedBackend`
replays a fixed reply, so every example runs offline.

## Score a response with a code judge

A code judge is a Python function from an item to a `Score`. It needs no model,
costs no tokens, and gives the same score for the same item every time.
SwiftAnnotate ships four for text: `exact_match`, `regex_answer`, `json_valid`,
and `follows_constraints`. [Text tasks](../design.md#text-tasks-swiftarenaannotatetaskstext)
in the design says what each one checks.

A code judge is callable, so you can try it on one item:

```python
from swiftarena import Message, PromptResponse
from swiftarena.annotate import exact_match, regex_answer

item = PromptResponse(
    id="mul",
    prompt=[Message.user("What is 6 * 7? End with 'Answer: <number>'.")],
    response="6 * 7 = 42.\nAnswer: 42",
    reference="42",
)

print(exact_match(item))
print(regex_answer(item))
```

```text
value=0.0 reason='differs' breakdown={}
value=1.0 reason="extracted '42'" breakdown={}
```

`exact_match` compares the whole response with the reference, so the working
before the answer makes it fail. `regex_answer` extracts the last `Answer: ...`
and compares only that.

## Configure a judge with options

Some judges take options. `with_options` returns a configured copy, and checks
the options when you set them. A misspelled option raises `TypeError`, and a
value the judge can't score with, such as a `regex_answer` pattern that doesn't
compile, raises `ValueError`.

`follows_constraints` scores the fraction of its constraints that a response
meets, and puts each constraint's result in `breakdown`:

```python
from swiftarena.annotate import follows_constraints

brief = follows_constraints.with_options(max_words=5, include=["42"], exclude=["as an AI"])

print(brief(item))
```

```text
value=0.6666666666666666 reason='failed max_words' breakdown={'max_words': 0.0, 'include:42': 1.0, 'exclude:as an AI': 1.0}
```

`breakdown` holds sub-scores that code fills in. A model asked for a `Score`
sees only `value` and `reason`, because `breakdown` is left out of the JSON
schema.

`follows_constraints` needs at least one constraint, because a judge with no
constraints would reward every response. Without one it raises `ValueError`
when it scores, and when a run takes its spec, before the run claims its run
directory. The fixed configuration can still use that directory:

```python
try:
    follows_constraints(item)
except ValueError as error:
    print(error)
```

```text
follows_constraints needs a constraint: set min_words, max_words, include, or exclude with with_options(...)
```

`regex_answer` takes a `pattern` option for answers that aren't written as
`Answer: ...`.

## Get a reward from the Labeler

A judge is an annotator whose label is a `Score`. The `Labeler` runs an
annotator on one item and returns a record:

```python
import asyncio

from swiftarena.annotate import Labeler

record = asyncio.run(Labeler(regex_answer).label(item))

print(record)
```

```text
status='unvalidated' item_id='mul' label={'value': 1.0, 'reason': "extracted '42'", 'breakdown': {}} usage=Usage(input_tokens=0, output_tokens=0)
```

`unvalidated` is the normal status for a reward: no validator checked the
label. The label is the `Score` as a JSON object, and `usage` counts the tokens spent,
which is zero for a code judge. [Labeling datasets](datasets.md) runs a labeler
over a whole dataset.

## Write a code judge

Decorate a module-level function with `@code_judge`. The function takes an
item and returns a `Score`, and its keyword-only parameters are the judge's
options:

```python
import re

from swiftarena.annotate import Score, Undecidable, code_judge

NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def non_negative(*, tolerance: float) -> None:
    if tolerance < 0:
        raise ValueError("tolerance must be at least 0")


@code_judge(version="1", check_options=non_negative)
def numeric_answer(item: PromptResponse, *, tolerance: float = 0.0) -> Score:
    """1 when the last number in the response is within `tolerance` of the reference."""
    if item.reference is None:
        raise Undecidable("item has no reference")
    numbers = NUMBER.findall(item.response)
    if not numbers:
        raise Undecidable("no number in the response")
    hit = abs(float(numbers[-1]) - float(item.reference)) <= tolerance
    return Score(value=float(hit), reason=f"answered {numbers[-1]}")
```

```python
pi = PromptResponse(
    id="pi",
    prompt=[Message.user("What is pi to two decimal places?")],
    response="Pi is about 3.14.",
    reference="3.14159",
)

print(numeric_answer(pi))
print(numeric_answer.with_options(tolerance=0.01)(pi))
```

```text
value=0.0 reason='answered 3.14' breakdown={}
value=1.0 reason='answered 3.14' breakdown={}
```

- `version` is required. It stands for the function's logic, which nothing
  else in the spec describes. Bump it when you change the logic; see
  [Version a judge](#version-a-judge).
- `check_options` takes a function that raises `ValueError` for options the
  judge can't score with, here a negative `tolerance`. It gets every option,
  defaults included, as a keyword argument. It runs when the options are set,
  so `numeric_answer.with_options(tolerance=-1)` raises, and again before a run
  claims its run directory.
- The judge runs off the event loop, so it never stalls model calls for other
  items. `run_in="thread"`, the default, suits light checks.
  `run_in="process"` runs the judge in a shared process pool and suits
  CPU-heavy checks.
- `Score` rejects a `value` outside [0, 1]. That error, like any exception
  that isn't an `ItemError` such as `Undecidable`, is a bug: it stops the run.

!!! warning "Decorate the judge where its function is defined"

    A judge's spec names its function's import path, and `build` rebuilds the
    judge from the `@code_judge` at that path, which declares its `version`. A
    lambda, a nested function, or `CodeJudge(function, ...)` of an undecorated
    function has no `@code_judge` at its path, so its `spec()` raises
    `TypeError`, and a run with it stops before it claims a run directory.

    The process pool starts its workers with spawn, and each worker rebuilds
    the judge from its spec. In a script, run the labeling under
    `if __name__ == "__main__":`, so the workers don't start the run again when
    they import the script.

Code that an agent wrote is untrusted, so a judge must never run it in its own
process. Run it in a [sandbox](sandboxes.md) instead. `tests_pass`, planned in
[R.1](../roadmap.md#r1-judge-combinators), will be a built-in judge that does
this.

## Say when a judge can't decide

Raise `Undecidable` when an item gives the judge nothing to score, such as a
missing reference or no answer to extract. A score of 0 would tell the trainer
that the response was wrong when the judge doesn't know. `Undecidable` is an
`ItemError`, so the Labeler records the item as `failed` and the run moves on:

```python
vague = PromptResponse(
    id="vague",
    prompt=[Message.user("What is pi to two decimal places?")],
    response="It is a little more than three.",
    reference="3.14159",
)

print(asyncio.run(Labeler(numeric_answer).label(vague)))
```

```text
status='failed' item_id='vague' error='Undecidable: no number in the response' input_digest='11904629e3e6356ad22780ecf05c1ef59a9603886df5fef639f23932a786ab6d' previous_attempts=[] usage=Usage(input_tokens=0, output_tokens=0)
```

A code judge is deterministic, so it raises `Undecidable` again for the same
item. `input_digest` is a hash of the item, and a rerun of the dataset skips
the item until its data changes; see [Resume a run](datasets.md#resume-a-run).
The built-in judges raise
`Undecidable` the same way: `exact_match` and `regex_answer` when the item has
no reference, and `regex_answer` when nothing matches its pattern.

## Check that a judge is deterministic

Every annotator declares `deterministic`. It is a contract: a deterministic
judge returns the same label for the same item and the same spec. Code judges
declare `True`. Model judges declare `False`, even at temperature 0, because
providers don't guarantee it.

A code judge that reads the clock or a random number breaks the contract
without an error. `assert_deterministic` runs a judge twice on each item and
raises `AssertionError` naming the items whose label changed. Call it in your
judge's tests:

```python
from swiftarena.annotate.testing import assert_deterministic

asyncio.run(assert_deterministic(numeric_answer, [item, pi]))
```

The Labeler relies on the contract too. Retrying a deterministic annotator
returns the same label, so a Labeler with a validator and a deterministic
annotator raises `ValueError` unless `max_attempts=1`.
[`deterministic` is a contract](../design.md#deterministic-is-a-contract) in the
design has the full rule.

## Score with a rubric

`RubricJudge` asks a model to grade a response against named criteria. For
each criterion the model writes a short reason, then a score from 0 to 1. The
judge computes the overall `value` in code, as the weighted mean of the
criterion scores, and puts each criterion's score in `breakdown`:

```python
from swiftarena.annotate import RubricJudge
from swiftarena.testing import ScriptedBackend

answer = PromptResponse(
    id="paris",
    prompt=[Message.user("What is the capital of France? Answer in one sentence.")],
    response="The capital of France is Paris, a city famous for the Eiffel Tower.",
)
model = ScriptedBackend(
    [
        {
            "correct": {"reason": "It names Paris.", "score": 1.0},
            "concise": {"reason": "The clause about the Eiffel Tower is extra.", "score": 0.5},
        }
    ]
)
rubric = RubricJudge(
    model,
    {
        "correct": "The response answers the question correctly.",
        "concise": "The response is one sentence with no extra detail.",
    },
    weights={"correct": 3.0},
)

record = asyncio.run(Labeler(rubric).label(answer))

print(record.label)
```

```text
{'value': 0.875, 'reason': 'correct: It names Paris.\nconcise: The clause about the Eiffel Tower is extra.', 'breakdown': {'correct': 1.0, 'concise': 0.5}}
```

The scripted reply has the shape that the model must return: one key per
criterion name, each with a `reason` and a `score`. A criterion without a
weight weighs 1, so the value is (3 × 1.0 + 1 × 0.5) / 4 = 0.875.

!!! tip "Use a real model"

    Swap the scripted backend for a model. Constructing a backend makes no
    call, so this block runs without a server:

    ```python
    from swiftarena import LiteLLMBackend

    llama = LiteLLMBackend("ollama_chat/llama3.2", api_base="http://127.0.0.1:11434")
    local_rubric = RubricJudge(llama, rubric.criteria, weights=rubric.weights)
    ```

    [Model providers](providers.md) covers hosted APIs and other servers.

## Classify a response

`TextClassifier` asks a model to pick one of a fixed set of labels. Its label
type allows only those labels: the request's schema lists them as an `enum`,
and a reply with any other label raises `OutputParseError`. The backend retries
that error, so one bad reply costs another call, not the item:

```python
from swiftarena.annotate import TextClassifier

router = PromptResponse(
    id="router",
    prompt=[Message.user("How do I reset my router?")],
    response="I can't help with network hardware, but unplugging it for 30 seconds restarts it.",
)
model = ScriptedBackend(['{"label": "unsure"}', {"label": "partial"}])
classifier = TextClassifier(model, ["answer", "partial", "refusal"])

record = asyncio.run(Labeler(classifier).label(router))

print(record.label, len(model.calls))
```

```text
{'label': 'partial'} 2
```

The first reply, `unsure`, isn't an allowed label, so the backend asked again.
The backend's `RetryPolicy` sets how many times it asks before the item fails.

A classifier's label is a `Classification`, not a `Score`. To have a second
model check each label, pair the classifier with `ClassificationValidator`, as
[Validate labels and retry](datasets.md#validate-labels-and-retry) shows.

## Write a model judge

Subclass `LLMAnnotator`, set `label_type` and `default_instructions`, and
write `build_prompt`, which returns the turns that follow the instructions. The
base class sends the instructions as the system turn and asks the backend for
structured output of `label_type`. On a retry it adds the rejected answer and
the validator's critique, so no task writes that dialog itself.

An item can be any `Item` subclass. This judge scores a summary against its
document:

```python
from swiftarena import Item
from swiftarena.annotate import LLMAnnotator


class Summary(Item):
    document: str
    summary: str


class Faithfulness(LLMAnnotator[Summary, Score]):
    """Scores whether the document supports every claim in the summary."""

    label_type = Score
    version = "1"
    default_instructions = (
        "You check a summary against its document. Give a value of 1 if the document "
        "supports every claim in the summary and 0 if it supports none. In the reason, "
        "name each claim the document doesn't support."
    )

    def build_prompt(self, item: Summary) -> list[Message]:
        return [Message.user(f"Document:\n{item.document}\n\nSummary:\n{item.summary}")]
```

`messages` returns what the model receives, which is useful when you write the
prompt:

```python
memo = Summary(
    id="memo",
    document="The office closes at 5 pm on Fridays. Parking is free after 6 pm.",
    summary="The office closes at 5 pm on Fridays, and parking is always free.",
)
faithfulness = Faithfulness(
    ScriptedBackend([{"value": 0.5, "reason": "Parking is free only after 6 pm."}])
)

for message in faithfulness.messages(memo):
    print(f"[{message.role}] {message.content}")
```

```text
[system] You check a summary against its document. Give a value of 1 if the document supports every claim in the summary and 0 if it supports none. In the reason, name each claim the document doesn't support.
[user] Document:
The office closes at 5 pm on Fridays. Parking is free after 6 pm.

Summary:
The office closes at 5 pm on Fridays, and parking is always free.
```

A validator checks a label instead of producing one. Subclass `LLMValidator`,
set `default_instructions`, and write `build_prompt(item, label)`. A validator
always returns a `Score`, so it has no `label_type`. This one has a second
model review the faithfulness verdict:

```python
from swiftarena.annotate import LLMValidator


class VerdictReview(LLMValidator[Summary, Score]):
    """Asks a second model whether a faithfulness verdict is right."""

    default_instructions = (
        "You review a grader's verdict on a summary. Give a value of 1 if the verdict "
        "is right and 0 if it is wrong. In the reason, say what the grader missed."
    )

    def build_prompt(self, item: Summary, label: Score) -> list[Message]:
        return [
            Message.user(
                f"Document:\n{item.document}\n\nSummary:\n{item.summary}\n\n"
                f"Verdict: {label.value}. {label.reason}"
            )
        ]


reviewer = VerdictReview(
    ScriptedBackend([{"value": 1.0, "reason": "The parking claim is the only error."}])
)
record = asyncio.run(Labeler(faithfulness, reviewer).label(memo))

print(record.status, record.label["value"])
```

```text
accepted 0.5
```

A task whose model output differs from its label overrides `annotate` and still
calls `messages`. `RubricJudge` does this: the model returns criterion scores,
and the judge returns their weighted mean.
[LLM base classes](../design.md#llm-base-classes) in the design describes the
base classes.

## Version a judge

Every judge has a spec: its registry name or import path, its `version`, and
the arguments that rebuild it. The Labeler's fingerprint is a hash of its spec,
which nests the judge's. A run directory belongs to one fingerprint, so a
changed judge needs a new run directory and never mixes its rewards with the
old ones.

```python
print(brief.spec().model_dump_json(indent=2))
```

```json
{
  "type": "code_judge",
  "version": "1",
  "params": {
    "function": "swiftarena.annotate.tasks.text:follows_constraints",
    "options": {
      "max_words": 5,
      "include": [
        "42"
      ],
      "exclude": [
        "as an AI"
      ]
    }
  },
  "runtime": {
    "run_in": "thread"
  }
}
```

The fingerprint changes when any of these change:

- A code judge's `version`, its options, or its function's import path. Moving
  or renaming the function counts.
- A model judge's instructions, its parameters (such as criteria, weights, or
  labels), its class's `version`, and its backend's model, provider, and
  parameters.
- The Labeler's validator, `threshold`, and `max_attempts`.

Runtime settings, such as a backend's `timeout` and `retry` policy, can't
change a label, so they are left out of the fingerprint and changing them
still resumes a run.

!!! warning "Bump `version` when you change a judge's code"

    The spec can't see code. Editing a code judge's function body, or the
    `build_prompt` of a model judge, leaves the fingerprint as it was, and a
    resumed run would mix labels from the old and new code. Bump `version` in
    the same edit.

`build` rebuilds a component from its spec, and raises `ValueError` when the
code's `version` differs from the spec's. [Components and
specs](../design.md#components-and-specs) in the design has the full rules.

## Combine and check judges (planned)

!!! note "Not built yet"

    Judge combinators arrive in [R.1](../roadmap.md#r1-judge-combinators):
    `Gate` runs an expensive judge only when a cheap check passes, `Weighted`
    blends judges, `Vote` samples a model judge several times, and `Fallback`
    asks a second judge when the first raises `Undecidable`. Each combinator is
    itself a judge. [Composing judges](../design.md#composing-judges-phase-1)
    in the design defines them.

    The trust checks follow in the [R-track](../roadmap.md#phase-1-reward-trust-r-track):
    calibration against human labels, exploit probes, and diffs between reward
    runs. [Reward trust](../design.md#reward-trust) in the design describes
    them.

## Next steps

- [Labeling datasets](datasets.md): run a judge over a dataset, validate
  labels, and resume after a crash.
- [Model providers](providers.md): reach hosted and self-hosted models.
- [Sandboxes](sandboxes.md): run agent-written code for a judge with no network.
- [Annotation and judges](../design.md#annotation-and-judges) in the design:
  the interfaces behind this page.
- [API reference](../reference/annotate.md): every class and function in
  `swiftarena.annotate`.
