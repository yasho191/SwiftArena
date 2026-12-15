import pytest

pytest.register_assert_rewrite("swiftarena.annotate.testing.contracts.store")

from swiftarena.annotate.testing.contracts.store import StoreContract  # noqa: E402

__all__ = ["StoreContract"]
