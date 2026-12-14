import hashlib
import importlib
import json
from collections.abc import Awaitable, Callable, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol, TypeVar, cast, runtime_checkable

from pydantic import BaseModel, ConfigDict, JsonValue

from swiftannotate.types import Item, JsonDict, Output, Score, Usage

if TYPE_CHECKING:
    from swiftannotate.annotators import Annotator, Feedback, Validator

ItemT = TypeVar("ItemT", bound=Item)
LabelT = TypeVar("LabelT", bound=BaseModel)
ModelT = TypeVar("ModelT", bound=BaseModel)

BUILTINS: Mapping[str, str] = MappingProxyType(
    {
        "classification_validator": "swiftannotate.tasks.text:ClassificationValidator",
        "code_judge": "swiftannotate.judges:load_code_judge",
        "compose": "swiftannotate.serving.compose:ComposeTarget",
        "docker_sandbox": "swiftannotate.sandboxes.docker:DockerSandbox",
        "import": "swiftannotate.components:resolve",
        "jsonl": "swiftannotate.sources.jsonl:JsonlSource",
        "labeler": "swiftannotate.labeler:Labeler",
        "memory_store": "swiftannotate.testing:MemoryStore",
        "openai": "swiftannotate.backends.openai:OpenAIBackend",
        "provider": "swiftannotate.backends.providers:Provider",
        "retry_policy": "swiftannotate.connectors:RetryPolicy",
        "rubric_judge": "swiftannotate.tasks.text:RubricJudge",
        "run_directory": "swiftannotate.stores.run_directory:RunDirectory",
        "scripted": "swiftannotate.testing:ScriptedBackend",
        "scripted_result": "swiftannotate.testing:ScriptedResult",
        "scripted_sandbox": "swiftannotate.testing:ScriptedSandbox",
        "scripted_target": "swiftannotate.testing.serving:ScriptedTarget",
        "text_classifier": "swiftannotate.tasks.text:TextClassifier",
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
        """Stable hash of the spec minus `runtime` (here and nested), which can't change a label."""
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


def build(spec: ComponentSpec) -> Any:
    """Construct a spec's component, importing the modules it names; build only trusted specs."""
    target = resolve(BUILTINS.get(spec.type, spec.type))
    params = {key: _decode(value) for key, value in spec.params.items()}
    runtime = {key: _decode(value) for key, value in spec.runtime.items()}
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


def _decode(value: JsonValue) -> Any:
    if isinstance(value, dict):
        if _is_spec(value):
            return build(ComponentSpec.model_validate(value))
        return {key: _decode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode(item) for item in value]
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


class Journal(Protocol):
    """Where a run context records each child result, keyed by item id and key path."""

    def get(self, item_id: str, path: str) -> JsonDict | None: ...
    def put(self, item_id: str, path: str, output: JsonDict) -> None: ...


class InMemoryJournal:
    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], JsonDict] = {}

    def get(self, item_id: str, path: str) -> JsonDict | None:
        return self._entries.get((item_id, path))

    def put(self, item_id: str, path: str, output: JsonDict) -> None:
        self._entries[(item_id, path)] = output


class RunContext:
    """Runs child components for one item and replays results already in the journal."""

    def __init__(self, item_id: str, journal: Journal | None = None, *, path: str = "") -> None:
        self.item_id = item_id
        self.journal: Journal = InMemoryJournal() if journal is None else journal
        self.path = path

    async def annotate(
        self,
        key: str,
        annotator: "Annotator[ItemT, LabelT]",
        item: ItemT,
        feedback: "Feedback[LabelT] | None" = None,
    ) -> Output[LabelT]:
        """Label `item` with `annotator` under `key`, or replay the recorded label."""
        return await self._recorded(
            key, annotator.label_type, lambda ctx: annotator.annotate(item, ctx, feedback)
        )

    async def validate(
        self, key: str, validator: "Validator[ItemT, LabelT]", item: ItemT, label: LabelT
    ) -> Output[Score]:
        """Score `label` with `validator` under `key`, or replay the recorded score."""
        return await self._recorded(key, Score, lambda ctx: validator.validate(item, label, ctx))

    async def _recorded(
        self,
        key: str,
        value_type: type[ModelT],
        run: "Callable[[RunContext], Awaitable[Output[ModelT]]]",
    ) -> Output[ModelT]:
        path = f"{self.path}/{key}" if self.path else key
        entry = self.journal.get(self.item_id, path)
        if entry is not None:
            return Output(
                value_type.model_validate(entry["value"]), Usage.model_validate(entry["usage"])
            )
        output = await run(RunContext(self.item_id, self.journal, path=path))
        self.journal.put(
            self.item_id,
            path,
            {"value": output.value.model_dump(mode="json"), "usage": output.usage.model_dump()},
        )
        return output
