"""Backends turn messages into validated structured output from a model API."""

from swiftannotate.backends.base import Backend, RetryPolicy
from swiftannotate.backends.openai import OpenAIBackend
from swiftannotate.backends.providers import PROVIDERS, Provider, StructuredOutput

__all__ = ["PROVIDERS", "Backend", "OpenAIBackend", "Provider", "RetryPolicy", "StructuredOutput"]
