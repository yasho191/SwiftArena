from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal

from swiftarena.components import ComponentSpec, spec_of

StructuredOutput = Literal["json_schema", "json_object", "tool_call"]


@dataclass(frozen=True)
class Provider:
    """An OpenAI-compatible endpoint, the env var holding its key, and its output strategy."""

    name: str
    base_url: str
    api_key_env: str | None
    structured_output: StructuredOutput

    def spec(self) -> ComponentSpec:
        return spec_of(
            self,
            name=self.name,
            base_url=self.base_url,
            api_key_env=self.api_key_env,
            structured_output=self.structured_output,
        )


PROVIDERS: Mapping[str, Provider] = MappingProxyType(
    {
        "ollama": Provider(
            name="ollama",
            base_url="http://127.0.0.1:11434/v1",
            api_key_env=None,
            structured_output="json_schema",
        ),
        "openai": Provider(
            name="openai",
            base_url="https://api.openai.com/v1",
            api_key_env="OPENAI_API_KEY",
            structured_output="json_schema",
        ),
    }
)
