import pytest

from swiftannotate.backends import OpenAIBackend, Provider, RetryPolicy
from swiftannotate.components import Component, ComponentSpec, build
from swiftannotate.testing import ScriptedBackend

LOCAL = Provider("vllm-local", "http://127.0.0.1:8000/v1", None, "json_object")

BUILT_INS: list[Component] = [
    RetryPolicy(max_attempts=2, base_delay=0.5, max_delay=4),
    LOCAL,
    OpenAIBackend("qwen", provider=LOCAL, params={"temperature": 0.2}, timeout=30),
    OpenAIBackend("qwen", provider=LOCAL, base_url="http://127.0.0.1:9000/v1"),
    ScriptedBackend(
        [{"value": 1}, "raw"], latency=0.1, input_tokens=3, retry=RetryPolicy(max_attempts=1)
    ),
]


@pytest.mark.parametrize("component", BUILT_INS, ids=lambda c: type(c).__name__)
def test_build_round_trips_every_built_in_component(component: Component) -> None:
    rebuilt = build(component.spec())

    assert type(rebuilt) is type(component)
    assert rebuilt.spec() == component.spec()


class Thing:
    def __init__(self, size: int) -> None:
        self.size = size


def test_build_resolves_import_paths() -> None:
    thing = build(ComponentSpec(type=f"{__name__}:Thing", params={"size": 3}))

    assert isinstance(thing, Thing)
    assert thing.size == 3


def test_build_rejects_unknown_names() -> None:
    with pytest.raises(ValueError):
        build(ComponentSpec(type="no_such_component", params={}))


def test_fingerprint_ignores_key_order_and_tracks_values() -> None:
    spec = ComponentSpec(type="x", params={"a": 1, "b": [1, 2]})

    assert spec.fingerprint() == ComponentSpec(type="x", params={"b": [1, 2], "a": 1}).fingerprint()
    assert spec.fingerprint() != ComponentSpec(type="x", params={"a": 2, "b": [1, 2]}).fingerprint()
