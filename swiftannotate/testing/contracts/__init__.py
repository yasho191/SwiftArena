import pytest

pytest.register_assert_rewrite("swiftannotate.testing.contracts.source")

from swiftannotate.testing.contracts.source import SourceContract  # noqa: E402

__all__ = ["SourceContract"]
