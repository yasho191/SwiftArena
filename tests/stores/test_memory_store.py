import pytest

from swiftarena.testing import MemoryStore
from swiftarena.testing.contracts import StoreContract
from swiftarena.testing.contracts.store import OpenStore


class TestMemoryStore(StoreContract):
    @pytest.fixture
    def connector(self) -> OpenStore:
        store = MemoryStore()
        return lambda: store
