import pytest
from pydantic import BaseModel

from swiftarena.annotate.annotators import LLMAnnotator, LLMValidator, Score
from swiftarena.annotate.judges import code_judge
from swiftarena.annotate.labeler import Labeler
from swiftarena.annotate.tasks import (
    ClassificationValidator,
    RubricJudge,
    TextClassifier,
    exact_match,
    follows_constraints,
    prompt_responses,
    regex_answer,
)
from swiftarena.backends import OpenAIBackend, Provider
from swiftarena.components import BUILTINS, Component, ComponentSpec, build, import_path, resolve
from swiftarena.connectors import RetryPolicy
from swiftarena.sandboxes import FargateSandbox
from swiftarena.testing import ScriptedBackend
from swiftarena.types import Message, PromptResponse


class Topic(BaseModel):
    topic: str


class Tagger(LLMAnnotator[PromptResponse, Topic]):
    label_type = Topic
    default_instructions = "Name the topic."

    def build_prompt(self, item: PromptResponse) -> list[Message]:
        return [Message.user(item.response)]


class TopicCheck(LLMValidator[PromptResponse, Topic]):
    default_instructions = "Is the topic right?"

    def build_prompt(self, item: PromptResponse, label: Topic) -> list[Message]:
        return [Message.user(label.topic)]


@code_judge(version="3")
def nonempty(item: PromptResponse, *, minimum: int = 1) -> Score:
    return Score(value=float(len(item.response) >= minimum), reason="length")


LOCAL = Provider("vllm-local", "http://127.0.0.1:8000/v1", None, "json_object")

BUILT_INS: list[Component] = [
    RetryPolicy(max_attempts=2, base_delay=0.5, max_delay=4),
    LOCAL,
    OpenAIBackend(
        "qwen",
        provider=LOCAL,
        params={"temperature": 0.2},
        timeout=30,
        retry=RetryPolicy(max_attempts=2),
    ),
    OpenAIBackend("qwen", provider=LOCAL, base_url="http://127.0.0.1:9000/v1"),
    nonempty.with_options(minimum=10),
    Tagger(ScriptedBackend([{"topic": "tides"}]), instructions="Name the topic in one word."),
    Labeler(
        Tagger(OpenAIBackend("qwen", provider=LOCAL)),
        TopicCheck(ScriptedBackend([{"value": 1, "reason": "ok"}])),
        threshold=0.7,
        max_attempts=2,
    ),
    Labeler(nonempty),
    TextClassifier(OpenAIBackend("qwen", provider=LOCAL), ["yes", "no"]),
    ClassificationValidator(OpenAIBackend("qwen", provider=LOCAL), instructions="Be strict."),
    RubricJudge(
        OpenAIBackend("qwen", provider=LOCAL),
        {"accuracy": "Correct.", "tone": "Polite."},
        weights={"accuracy": 2},
    ),
    exact_match,
    regex_answer.with_options(pattern=r"####\s*(\d+)"),
    follows_constraints.with_options(max_words=100, include=["sources"]),
    prompt_responses("data/pairs.jsonl"),
    ScriptedBackend(
        [{"value": 1}, "raw"], latency=0.1, input_tokens=3, retry=RetryPolicy(max_attempts=1)
    ),
    FargateSandbox("arena-sandbox", region="eu-west-1", retry=RetryPolicy(max_attempts=2)),
]


@pytest.mark.parametrize("component", BUILT_INS, ids=lambda c: type(c).__name__)
def test_build_round_trips_every_built_in_component(component: Component) -> None:
    rebuilt = build(component.spec())

    assert type(rebuilt) is type(component)
    assert rebuilt.spec() == component.spec()


@pytest.mark.parametrize("name", sorted(BUILTINS))
def test_every_registry_path_is_where_its_target_is_defined(name: str) -> None:
    assert import_path(resolve(BUILTINS[name])) == BUILTINS[name]


class Thing:
    def __init__(self, size: int) -> None:
        self.size = size


def test_build_resolves_import_paths() -> None:
    thing = build(ComponentSpec(type=f"{__name__}:Thing", params={"size": 3}))

    assert isinstance(thing, Thing)
    assert thing.size == 3


def test_build_refuses_a_spec_from_another_version(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = TextClassifier(ScriptedBackend([{"label": "yes"}]), ["yes", "no"]).spec()
    monkeypatch.setattr(TextClassifier, "version", "2")

    with pytest.raises(ValueError, match="version"):
        build(spec)


def test_build_rejects_unknown_names() -> None:
    with pytest.raises(ValueError):
        build(ComponentSpec(type="no_such_component", params={}))


def test_fingerprint_ignores_key_order_and_tracks_values() -> None:
    spec = ComponentSpec(type="x", params={"a": 1, "b": [1, 2]})

    assert spec.fingerprint() == ComponentSpec(type="x", params={"b": [1, 2], "a": 1}).fingerprint()
    assert spec.fingerprint() != ComponentSpec(type="x", params={"a": 2, "b": [1, 2]}).fingerprint()


def test_fingerprint_leaves_out_runtime_at_every_level() -> None:
    def spec(timeout: float) -> ComponentSpec:
        child = ComponentSpec(type="y", params={"b": 1}, runtime={"timeout": timeout})
        return ComponentSpec(
            type="x", params={"children": [child.model_dump(mode="json")]}, runtime={"t": timeout}
        )

    assert spec(1).fingerprint() == spec(2).fingerprint()
    assert spec(1) != spec(2)


def tagged(backend: OpenAIBackend | ScriptedBackend) -> Labeler[PromptResponse, Topic]:
    return Labeler(Tagger(backend))


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (OpenAIBackend("qwen", provider=LOCAL), OpenAIBackend("qwen", provider=LOCAL, timeout=5)),
        (
            OpenAIBackend("qwen", provider=LOCAL),
            OpenAIBackend("qwen", provider=LOCAL, retry=RetryPolicy(max_attempts=1)),
        ),
        (ScriptedBackend([{"topic": "tides"}]), ScriptedBackend([{"topic": "tides"}], latency=2)),
        (
            ScriptedBackend([{"topic": "tides"}]),
            ScriptedBackend([{"topic": "tides"}], retry=RetryPolicy(max_attempts=1)),
        ),
    ],
    ids=["timeout", "openai-retry", "latency", "scripted-retry"],
)
def test_runtime_settings_keep_the_fingerprint(
    before: OpenAIBackend | ScriptedBackend, after: OpenAIBackend | ScriptedBackend
) -> None:
    assert after.spec() != before.spec()
    assert after.spec().fingerprint() == before.spec().fingerprint()
    assert tagged(after).fingerprint == tagged(before).fingerprint


def test_a_changed_model_changes_the_fingerprint() -> None:
    qwen = tagged(OpenAIBackend("qwen", provider=LOCAL))

    assert tagged(OpenAIBackend("llama", provider=LOCAL)).fingerprint != qwen.fingerprint
