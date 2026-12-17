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


class ArtifactError(SwiftArenaError):
    """An artifact store refused an object: too large, a bad key, or bytes failing their digest."""


class ArtifactExistsError(ArtifactError):
    """A create-only key already holds an object; an uploader that wrote it treats this as done."""


class MissingArtifactError(ArtifactError):
    """No object is stored under the key or digest."""


class ManifestError(TaskError):
    """A rendered manifest breaks a pod-class rule, so nothing of the task was created."""


class CampaignFrozenError(CampaignError):
    """A revision changes what a started campaign registered; `fields` names what it changed."""

    def __init__(self, message: str, fields: list[str]) -> None:
        super().__init__(message)
        self.fields = fields
