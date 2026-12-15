import pytest

pytest.register_assert_rewrite(
    "swiftarena.testing.contracts.backend",
    "swiftarena.testing.contracts.sandbox",
    "swiftarena.testing.contracts.source",
    "swiftarena.testing.contracts.target",
)

from swiftarena.testing.contracts.backend import BackendContract  # noqa: E402
from swiftarena.testing.contracts.sandbox import SandboxContract  # noqa: E402
from swiftarena.testing.contracts.source import SourceContract  # noqa: E402
from swiftarena.testing.contracts.target import DeployTargetContract  # noqa: E402

__all__ = ["BackendContract", "DeployTargetContract", "SandboxContract", "SourceContract"]
