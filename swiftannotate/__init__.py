"""Rewards, labels, and validation for RL on LLMs, from code judges and LLM judges."""

from swiftannotate._version import __version__
from swiftannotate.backends import (
    PROVIDERS,
    Backend,
    OpenAIBackend,
    Provider,
    RetryPolicy,
    StructuredOutput,
)
from swiftannotate.components import ComponentSpec, build
from swiftannotate.errors import (
    BackendError,
    ItemError,
    OutputParseError,
    ResumeConflictError,
    SwiftAnnotateError,
    TransientBackendError,
    Undecidable,
)
from swiftannotate.types import Item, JsonDict, Message, Output, PromptResponse, TextPart, Usage

__all__ = [
    "PROVIDERS",
    "Backend",
    "BackendError",
    "ComponentSpec",
    "Item",
    "ItemError",
    "JsonDict",
    "Message",
    "OpenAIBackend",
    "Output",
    "OutputParseError",
    "PromptResponse",
    "Provider",
    "ResumeConflictError",
    "RetryPolicy",
    "StructuredOutput",
    "SwiftAnnotateError",
    "TextPart",
    "TransientBackendError",
    "Undecidable",
    "Usage",
    "__version__",
    "build",
]
