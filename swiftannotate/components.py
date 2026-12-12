"""Component specs: the serializable description that every component round-trips through."""

import hashlib
import importlib
import json
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Protocol, cast, runtime_checkable

from pydantic import BaseModel, ConfigDict, JsonValue

BUILTINS: Mapping[str, str] = MappingProxyType(
    {
        "openai": "swiftannotate.backends.openai:OpenAIBackend",
        "provider": "swiftannotate.backends.providers:Provider",
        "retry_policy": "swiftannotate.backends.base:RetryPolicy",
        "scripted": "swiftannotate.testing:ScriptedBackend",
    }
)
_BUILTIN_NAMES = {path: name for name, path in BUILTINS.items()}


class ComponentSpec(BaseModel):
    """A registry name or import path plus the constructor arguments that rebuild a component."""

    model_config = ConfigDict(frozen=True)

    type: str
    params: dict[str, JsonValue]

    def fingerprint(self) -> str:
        """Stable hash of the canonical spec."""
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


@runtime_checkable
class Component(Protocol):
    def spec(self) -> ComponentSpec: ...


def spec_of(component: object, /, **params: object) -> ComponentSpec:
    """Spec for `component` built from its constructor arguments; nested components become specs."""
    return ComponentSpec(
        type=type_name(type(component)), params={k: _encode(v) for k, v in params.items()}
    )


def build(spec: ComponentSpec) -> Any:
    """Construct the component a spec describes, importing the modules it names; trusted only."""
    target = resolve(BUILTINS.get(spec.type, spec.type))
    return target(**{key: _decode(value) for key, value in spec.params.items()})


def type_name(cls: type) -> str:
    """Registry name of a built-in class, otherwise its import path."""
    path = f"{cls.__module__}:{cls.__qualname__}"
    return _BUILTIN_NAMES.get(path, path)


def resolve(path: str) -> Any:
    """Import the object at a `module:attribute` path."""
    module, colon, qualname = path.partition(":")
    if not colon:
        raise ValueError(f"{path!r} is neither a built-in component nor a 'module:attribute' path")
    target: Any = importlib.import_module(module)
    for attribute in qualname.split("."):
        target = getattr(target, attribute)
    return target


def _encode(value: object) -> JsonValue:
    if isinstance(value, Component):
        return value.spec().model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): _encode(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_encode(item) for item in value]
    return cast(JsonValue, value)


def _decode(value: JsonValue) -> Any:
    if isinstance(value, dict):
        if value.keys() == {"type", "params"}:
            return build(ComponentSpec.model_validate(value))
        return {key: _decode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode(item) for item in value]
    return value
