import pytest

from swiftannotate.testing import MemoryStore
from swiftannotate.testing.contracts import StoreContract
from swiftannotate.testing.contracts.store import OpenStore


class TestMemoryStore(StoreContract):
    @pytest.fixture
    def connector(self) -> OpenStore:
        store = MemoryStore()
        return lambda: store
