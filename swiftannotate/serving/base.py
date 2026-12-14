from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PositiveFloat,
    PositiveInt,
    ValidationError,
    model_validator,
)

Engine = Literal["vllm", "ollama"]


class ModelEntry(BaseModel):
    """One model we serve: an entry of `infra/models.yaml`, whose key is `name`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    model: str = Field(min_length=1)
    engine: Engine
    gpu: str | None = None
    tensor_parallel: PositiveInt = 1
    context: PositiveInt
    quantization: str | None = None
    baseline_tokens_per_s: PositiveFloat | None = None

    @model_validator(mode="after")
    def _fits_its_engine(self) -> Self:
        if self.engine == "vllm" and self.gpu is None:
            raise ValueError("vllm serves on a GPU; set gpu")
        if self.engine == "ollama":
            if ":" not in self.model:
                raise ValueError("name the Ollama tag, such as qwen2.5:0.5b; it is the served id")
            if self.quantization is not None:
                raise ValueError("the Ollama tag picks the quantization; leave quantization unset")
            if self.tensor_parallel > 1:
                raise ValueError("Ollama has no tensor parallelism; leave tensor_parallel at 1")
        return self


def load_models(path: str | Path) -> Mapping[str, ModelEntry]:
    """The entries of a `models.yaml` file by name; needs the `serving` extra."""
    import yaml

    path = Path(path)
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path}: expected a mapping from model names to entries")
    entries = {}
    for name, fields in document.items():
        if not isinstance(fields, dict) or "name" in fields:
            raise ValueError(f"{path}: {name}: expected a mapping of fields; the key is the name")
        try:
            entries[name] = ModelEntry.model_validate({"name": name, **fields})
        except ValidationError as error:
            raise ValueError(f"{path}: {name}: {error}") from error
    return MappingProxyType(entries)
