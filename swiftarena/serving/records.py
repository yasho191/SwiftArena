"""What the serving gates read and check: a served model's entry, and the probe's reply."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt, model_validator

Engine = Literal["vllm", "ollama"]


class ProbeReply(BaseModel):
    """The probe's output type: any reply that fits it shows structured output works."""

    model_config = ConfigDict(extra="forbid")

    answer: int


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
    tokenizer: str | None = None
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
            if self.tokenizer is None:
                raise ValueError("an Ollama tag is no Hugging Face repo; set tokenizer to one")
        return self
