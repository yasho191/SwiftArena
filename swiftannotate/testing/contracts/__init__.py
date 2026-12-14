import pytest

pytest.register_assert_rewrite(
    "swiftannotate.testing.contracts.sandbox",
    "swiftannotate.testing.contracts.source",
    "swiftannotate.testing.contracts.store",
)

from swiftannotate.testing.contracts.sandbox import SandboxContract  # noqa: E402
from swiftannotate.testing.contracts.source import SourceContract  # noqa: E402
from swiftannotate.testing.contracts.store import StoreContract  # noqa: E402

__all__ = ["SandboxContract", "SourceContract", "StoreContract"]
