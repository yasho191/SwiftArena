from pathlib import Path

import pytest

from swiftannotate.serving import ModelEntry, load_models

MODELS_YAML = Path(__file__).parents[2] / "infra" / "models.yaml"


def test_every_entry_in_infra_parses_under_its_key() -> None:
    models = load_models(MODELS_YAML)

    assert models
    assert all(entry.name == name for name, entry in models.items())


def test_an_entry_reads_every_field(tmp_path: Path) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(
        "big:\n  model: org/big\n  engine: vllm\n  gpu: H100\n  tensor_parallel: 4\n"
        "  context: 32768\n  quantization: fp8\n  tokenizer: org/big-tokenizer\n"
        "  baseline_tokens_per_s: 950.5\n"
    )

    assert load_models(path)["big"] == ModelEntry(
        name="big",
        model="org/big",
        engine="vllm",
        gpu="H100",
        tensor_parallel=4,
        context=32768,
        quantization="fp8",
        tokenizer="org/big-tokenizer",
        baseline_tokens_per_s=950.5,
    )


OLLAMA = {"model": "qwen2.5:0.5b", "engine": "ollama", "context": 4096, "tokenizer": "org/qwen"}


def test_an_ollama_entry_with_a_tag_and_a_tokenizer_is_accepted() -> None:
    assert ModelEntry.model_validate({"name": "m", **OLLAMA}).tokenizer == "org/qwen"


@pytest.mark.parametrize(
    "fields",
    [
        {"model": "org/m", "engine": "vllm", "context": 4096},
        {**OLLAMA, "model": "qwen2.5"},
        {**OLLAMA, "quantization": "q4"},
        {**OLLAMA, "gpu": "L4", "tensor_parallel": 2},
        {key: value for key, value in OLLAMA.items() if key != "tokenizer"},
        {**OLLAMA, "engine": "sglang"},
        {**OLLAMA, "port": 1},
    ],
    ids=[
        "vllm-without-gpu",
        "ollama-without-tag",
        "ollama-quantization",
        "ollama-tensor-parallel",
        "ollama-without-tokenizer",
        "unknown-engine",
        "unknown-field",
    ],
)
def test_an_entry_its_engine_cannot_serve_is_refused(fields: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        ModelEntry.model_validate({"name": "m", **fields})


@pytest.mark.parametrize("name", ["Qwen", "qwen.5b", "-qwen", "qwen_5b", ""])
def test_a_name_that_cannot_name_resources_is_refused(name: str) -> None:
    with pytest.raises(ValueError):
        ModelEntry.model_validate({"name": name, **OLLAMA})


def test_a_bad_entry_names_the_file_and_the_entry(tmp_path: Path) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(
        "good:\n  model: a:b\n  engine: ollama\n  context: 1\n  tokenizer: org/a\n"
        "bad:\n  engine: ollama\n"
    )

    with pytest.raises(ValueError, match=r"models\.yaml: bad"):
        load_models(path)
