"""The error tree. The Labeler catches `ItemError`; anything else is a bug and stops the run."""

from typing import ClassVar


class SwiftAnnotateError(Exception):
    """Base class for errors SwiftAnnotate raises on purpose."""


class ItemError(SwiftAnnotateError):
    """This item cannot be labeled; the run records it as failed and continues."""


class Undecidable(ItemError):
    """A judge cannot score this item."""


class BackendError(ItemError):
    """A model call failed and retrying will not help (auth, bad request)."""

    retryable: ClassVar[bool] = False


class TransientBackendError(BackendError):
    """A model call failed in a way that may succeed on retry (408, 409, 429, 5xx, network)."""

    retryable = True


class OutputParseError(BackendError):
    """The model's output failed schema validation."""

    retryable = True


class ResumeConflictError(SwiftAnnotateError):
    """The run directory belongs to a different labeler configuration."""
