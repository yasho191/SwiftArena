"""The error tree. Code that runs many jobs catches `ItemError` per job; anything else is a bug."""

from typing import ClassVar


class SwiftArenaError(Exception):
    """Base class for errors SwiftArena raises on purpose."""


class ItemError(SwiftArenaError):
    """One unit of work failed; the caller records it and goes on."""


class SandboxError(ItemError):
    """A sandbox could not run a job and retrying will not help (bad image, rejected job)."""

    retryable: ClassVar[bool] = False


class TransientSandboxError(SandboxError):
    """A sandbox failed in a way that may succeed on retry (provider capacity, lost session)."""

    retryable = True


class TaskError(ItemError):
    """A harness task's infrastructure failed and retrying will not help."""

    retryable: ClassVar[bool] = False


class TransientTaskError(TaskError):
    """A harness task's infrastructure failed in a way that may succeed on retry."""

    retryable = True


class CampaignError(SwiftArenaError):
    """A campaign file, revision, or submission breaks a rule; the message names the field."""
