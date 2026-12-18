import pytest

from swiftarena.artifacts import S3ArtifactStore
from swiftarena.components import (
    BUILTINS,
    ComponentSpec,
    build,
    import_path,
    resolve,
    spec_of,
)

STORE = S3ArtifactStore("swiftarena", aws={"region": "us-east-1"}, max_bytes=1024)


class Tuned:
    """A component with a parameter, which its fingerprint covers, and a runtime setting."""

    def __init__(self, block: int, *, workers: int = 1) -> None:
        self.block, self.workers = block, workers

    def spec(self) -> ComponentSpec:
        return spec_of(self, runtime={"workers": self.workers}, block=self.block)


def test_build_round_trips_a_registered_component() -> None:
    rebuilt = build(STORE.spec())

    assert type(rebuilt) is S3ArtifactStore
    assert rebuilt.spec() == STORE.spec()


def test_build_round_trips_a_component_by_import_path() -> None:
    rebuilt = build(Tuned(64, workers=4).spec())

    assert isinstance(rebuilt, Tuned)
    assert (rebuilt.block, rebuilt.workers) == (64, 4)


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


def test_a_runtime_setting_keeps_the_fingerprint() -> None:
    before, after = Tuned(64).spec(), Tuned(64, workers=8).spec()

    assert after != before
    assert after.fingerprint() == before.fingerprint()


def test_a_changed_parameter_changes_the_fingerprint() -> None:
    assert Tuned(64).spec().fingerprint() != Tuned(128).spec().fingerprint()


def test_registry_only_builds_a_registry_name() -> None:
    assert build(STORE.spec(), registry_only=True).spec() == STORE.spec()


def test_registry_only_refuses_an_import_path() -> None:
    with pytest.raises(ValueError, match="registry"):
        build(ComponentSpec(type=f"{__name__}:Thing", params={"size": 3}), registry_only=True)


def test_registry_only_refuses_the_import_entry() -> None:
    spec = ComponentSpec(type="import", params={"path": "os:getcwd"})

    with pytest.raises(ValueError, match="registry"):
        build(spec, registry_only=True)


def test_registry_only_refuses_an_import_path_nested_in_params() -> None:
    nested = ComponentSpec(type=f"{__name__}:Thing", params={"size": 3})
    spec = ComponentSpec(type="s3_artifact_store", params={"bucket": [nested.model_dump()]})

    with pytest.raises(ValueError, match=f"'{__name__}:Thing' is not a registry name"):
        build(spec, registry_only=True)
