import pytest

pytest.register_assert_rewrite(
    "swiftarena.testing.contracts.sandbox",
    "swiftarena.testing.contracts.source",
    "swiftarena.testing.contracts.store",
    "swiftarena.testing.contracts.target",
)

from swiftarena.testing.contracts.sandbox import SandboxContract  # noqa: E402
from swiftarena.testing.contracts.source import SourceContract  # noqa: E402
from swiftarena.testing.contracts.store import StoreContract  # noqa: E402
from swiftarena.testing.contracts.target import DeployTargetContract  # noqa: E402

__all__ = ["DeployTargetContract", "SandboxContract", "SourceContract", "StoreContract"]
