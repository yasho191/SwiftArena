import pytest
from fakes.sandbox import ScriptedResult, ScriptedSandbox
from fakes.serving import ScriptedTarget

from swiftarena.components import BUILTINS, Component, ComponentSpec, build, import_path, resolve
from swiftarena.connectors import RetryPolicy
from swiftarena.sandboxes import DockerSandbox
from swiftarena.serving import ComposeTarget

PASSES = ScriptedResult(stdout="ok\n")

BUILT_INS: list[Component] = [
    RetryPolicy(max_attempts=2, base_delay=0.5, max_delay=4),
    DockerSandbox(max_sessions=2, retry=RetryPolicy(max_attempts=1)),
    ScriptedSandbox(
        [PASSES, ScriptedResult(exit_code=1, seconds=0.5)], retry=RetryPolicy(max_attempts=2)
    ),
    ComposeTarget(port=9000, ready_timeout=60),
    ScriptedTarget(api_key_env=None, reply='{"answer": 5}', latency=0.1),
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
    version = "1"

    def __init__(self, size: int) -> None:
        self.size = size


def test_build_resolves_import_paths() -> None:
    thing = build(ComponentSpec(type=f"{__name__}:Thing", params={"size": 3}))

    assert isinstance(thing, Thing)
    assert thing.size == 3


def test_build_refuses_a_spec_from_another_version(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = ComponentSpec(type=f"{__name__}:Thing", version="1", params={"size": 3})
    monkeypatch.setattr(Thing, "version", "2")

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


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (ComposeTarget(), ComposeTarget(ready_timeout=5)),
        (ScriptedTarget(), ScriptedTarget(latency=2)),
        (ScriptedSandbox([PASSES]), ScriptedSandbox([PASSES], max_sessions=8)),
        (ScriptedSandbox([PASSES]), ScriptedSandbox([PASSES], retry=RetryPolicy(max_attempts=1))),
    ],
    ids=["ready-timeout", "latency", "max-sessions", "retry"],
)
def test_runtime_settings_keep_the_fingerprint(before: Component, after: Component) -> None:
    assert after.spec() != before.spec()
    assert after.spec().fingerprint() == before.spec().fingerprint()


def test_a_changed_parameter_changes_the_fingerprint() -> None:
    four = ScriptedTarget(reply='{"answer": 4}').spec()
    five = ScriptedTarget(reply='{"answer": 5}').spec()

    assert five.fingerprint() != four.fingerprint()


def test_registry_only_builds_a_registry_name() -> None:
    policy = RetryPolicy(max_attempts=2, base_delay=0.5, max_delay=4)

    assert build(policy.spec(), registry_only=True).spec() == policy.spec()


def test_registry_only_refuses_an_import_path() -> None:
    with pytest.raises(ValueError, match="registry"):
        build(ComponentSpec(type=f"{__name__}:Thing", params={"size": 3}), registry_only=True)


def test_registry_only_refuses_the_import_entry() -> None:
    spec = ComponentSpec(type="import", params={"path": "os:getcwd"})

    with pytest.raises(ValueError, match="registry"):
        build(spec, registry_only=True)


def test_registry_only_refuses_an_import_path_nested_in_params() -> None:
    nested = ComponentSpec(type=f"{__name__}:Thing", params={"size": 3})
    spec = ComponentSpec(type="retry_policy", params={"jitter": [nested.model_dump()]})

    with pytest.raises(ValueError, match=f"'{__name__}:Thing' is not a registry name"):
        build(spec, registry_only=True)
