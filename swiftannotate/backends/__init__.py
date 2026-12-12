"""Backends turn messages into validated structured output from a model API."""

from swiftannotate.backends.base import Backend, RetryPolicy

__all__ = ["Backend", "RetryPolicy"]
