import hashlib
import importlib
import json
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Protocol, cast, runtime_checkable

from pydantic import BaseModel, ConfigDict, JsonValue

BUILTINS: Mapping[str, str] = MappingProxyType(
    {
        "compose": "swiftarena.serving.compose:ComposeTarget",
        "docker_executor": "swiftarena.executors.docker:DockerExecutor",
        "docker_sandbox": "swiftarena.sandboxes.docker:DockerSandbox",
        "file_artifact_store": "swiftarena.artifacts.file:FileArtifactStore",
        "import": "swiftarena.components:resolve",
        "memory_artifact_store": "swiftarena.artifacts.memory:MemoryArtifactStore",
        "retry_policy": "swiftarena.connectors:RetryPolicy",
        "s3_artifact_store": "swiftarena.artifacts.s3:S3ArtifactStore",
        "scripted_result": "swiftarena.testing:ScriptedResult",
        "scripted_sandbox": "swiftarena.testing:ScriptedSandbox",
        "scripted_executor": "swiftarena.executors.testing:ScriptedExecutor",
        "scripted_target": "swiftarena.testing.serving:ScriptedTarget",
    }
)
_BUILTIN_NAMES = {path: name for name, path in BUILTINS.items()}


class ComponentSpec(BaseModel):
    """A registry name or import path plus the constructor arguments that rebuild a component."""

    model_config = ConfigDict(frozen=True)

    type: str
    version: str | None = None
    params: dict[str, JsonValue]
    runtime: dict[str, JsonValue] = {}

    def fingerprint(self) -> str:
        """Stable hash of the spec minus `runtime` (here and nested), which can't change results."""
        identity = _without_runtime(self.model_dump(mode="json"))
        canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


_SPEC_KEYS = frozenset(ComponentSpec.model_fields)


@runtime_checkable
class Component(Protocol):
    def spec(self) -> ComponentSpec: ...


def spec_of(
    component: object, /, *, runtime: Mapping[str, object] | None = None, **params: object
) -> ComponentSpec:
    """Spec for `component` built from its constructor arguments; nested components become specs."""
    return ComponentSpec(
        type=type_name(type(component)),
        version=getattr(component, "version", None),
        params={key: _encode(value) for key, value in params.items()},
        runtime={key: _encode(value) for key, value in (runtime or {}).items()},
    )


def build(spec: ComponentSpec, *, registry_only: bool = False) -> Any:
    """Construct a spec's component; `registry_only` refuses import paths, here and nested."""
    if registry_only and (spec.type not in BUILTINS or spec.type == "import"):
        raise ValueError(
            f"{spec.type!r} is not a registry name, and only registry names may be built"
        )
    target = resolve(BUILTINS.get(spec.type, spec.type))
    params = {key: _decode(value, registry_only) for key, value in spec.params.items()}
    runtime = {key: _decode(value, registry_only) for key, value in spec.runtime.items()}
    component = target(**params, **runtime)
    version = getattr(component, "version", None)
    if spec.version is not None and version != spec.version:
        raise ValueError(f"{spec.type} is version {version!r}, the spec has {spec.version!r}")
    return component


def type_name(cls: type) -> str:
    path = import_path(cls)
    return _BUILTIN_NAMES.get(path, path)


def import_path(target: Any) -> str:
    return f"{target.__module__}:{target.__qualname__}"


def resolve(path: str) -> Any:
    module, colon, qualname = path.partition(":")
    if not colon:
        raise ValueError(f"{path!r} is neither a built-in component nor a 'module:attribute' path")
    target: Any = importlib.import_module(module)
    for attribute in qualname.split("."):
        target = getattr(target, attribute)
    return target


def _encode(value: object) -> JsonValue:
    if isinstance(value, type):
        return {"type": "import", "params": {"path": import_path(value)}}
    if isinstance(value, Component):
        return value.spec().model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): _encode(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_encode(item) for item in value]
    return cast(JsonValue, value)


def _decode(value: JsonValue, registry_only: bool) -> Any:
    if isinstance(value, dict):
        if _is_spec(value):
            return build(ComponentSpec.model_validate(value), registry_only=registry_only)
        return {key: _decode(item, registry_only) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode(item, registry_only) for item in value]
    return value


def _without_runtime(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        return {
            key: _without_runtime(item)
            for key, item in value.items()
            if not (key == "runtime" and _is_spec(value))
        }
    if isinstance(value, list):
        return [_without_runtime(item) for item in value]
    return value


def _is_spec(value: dict[str, JsonValue]) -> bool:
    return {"type", "params"} <= value.keys() <= _SPEC_KEYS
