"""Rewards, labels, and validation for RL on LLMs, from code judges and LLM judges."""

from swiftannotate._version import __version__
from swiftannotate.annotators import Annotator, Feedback, LLMAnnotator, LLMValidator, Validator
from swiftannotate.backends import (
    PROVIDERS,
    Backend,
    OpenAIBackend,
    Provider,
    RetryPolicy,
    StructuredOutput,
)
from swiftannotate.components import ComponentSpec, InMemoryJournal, Journal, RunContext, build
from swiftannotate.errors import (
    BackendError,
    ItemError,
    OutputParseError,
    ResumeConflictError,
    SwiftAnnotateError,
    TransientBackendError,
    Undecidable,
)
from swiftannotate.judges import CodeJudge, Judge, code_judge
from swiftannotate.labeler import (
    Accepted,
    Attempt,
    Failed,
    Labeler,
    LabelRecord,
    Rejected,
    Unvalidated,
)
from swiftannotate.runner import RunSummary, label_dataset, label_dataset_sync
from swiftannotate.sources import ItemSource, JsonlSource
from swiftannotate.stores import RecordStore, RunDirectory
from swiftannotate.types import (
    Item,
    JsonDict,
    Message,
    Output,
    PromptResponse,
    Score,
    TextPart,
    Usage,
)

__all__ = [
    "PROVIDERS",
    "Accepted",
    "Annotator",
    "Attempt",
    "Backend",
    "BackendError",
    "CodeJudge",
    "ComponentSpec",
    "Failed",
    "Feedback",
    "InMemoryJournal",
    "Item",
    "ItemError",
    "ItemSource",
    "Journal",
    "JsonDict",
    "JsonlSource",
    "Judge",
    "LLMAnnotator",
    "LLMValidator",
    "LabelRecord",
    "Labeler",
    "Message",
    "OpenAIBackend",
    "Output",
    "OutputParseError",
    "PromptResponse",
    "Provider",
    "RecordStore",
    "Rejected",
    "ResumeConflictError",
    "RetryPolicy",
    "RunContext",
    "RunDirectory",
    "RunSummary",
    "Score",
    "StructuredOutput",
    "SwiftAnnotateError",
    "TextPart",
    "TransientBackendError",
    "Undecidable",
    "Unvalidated",
    "Usage",
    "Validator",
    "__version__",
    "build",
    "code_judge",
    "label_dataset",
    "label_dataset_sync",
]
