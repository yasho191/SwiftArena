import pytest

from swiftarena.annotate.testing import MemoryStore
from swiftarena.annotate.testing.contracts import StoreContract
from swiftarena.annotate.testing.contracts.store import OpenStore


class TestMemoryStore(StoreContract):
    @pytest.fixture
    def connector(self) -> OpenStore:
        store = MemoryStore()
        return lambda: store
