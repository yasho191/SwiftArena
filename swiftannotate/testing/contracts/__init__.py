import pytest

pytest.register_assert_rewrite(
    "swiftannotate.testing.contracts.sandbox",
    "swiftannotate.testing.contracts.source",
    "swiftannotate.testing.contracts.store",
    "swiftannotate.testing.contracts.target",
)

from swiftannotate.testing.contracts.sandbox import SandboxContract  # noqa: E402
from swiftannotate.testing.contracts.source import SourceContract  # noqa: E402
from swiftannotate.testing.contracts.store import StoreContract  # noqa: E402
from swiftannotate.testing.contracts.target import DeployTargetContract  # noqa: E402

__all__ = ["DeployTargetContract", "SandboxContract", "SourceContract", "StoreContract"]
