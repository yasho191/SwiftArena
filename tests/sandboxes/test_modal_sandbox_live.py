"""ModalSandbox against Modal: the sandbox contract, on the token in MODAL_TOKEN_ID and _SECRET."""

import os

import pytest

from swiftarena.sandboxes import ModalSandbox
from swiftarena.sandboxes.modal import APP_NAME
from swiftarena.testing.contracts import SandboxContract
from swiftarena.testing.contracts.sandbox import MakeSandbox, OpenSessions

pytestmark = pytest.mark.live

TOKEN = ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET")


@pytest.fixture(scope="module")
def modal_token() -> None:
    present = [name for name in TOKEN if os.environ.get(name)]
    if not present:
        pytest.skip("MODAL_TOKEN_ID and MODAL_TOKEN_SECRET are not set")
    if len(present) < len(TOKEN):
        pytest.fail(f"only {present[0]} is set; Modal needs both {' and '.join(TOKEN)}")


class TestModalSandbox(SandboxContract):
    @pytest.fixture
    def connector(self, modal_token: None) -> MakeSandbox:
        return ModalSandbox

    @pytest.fixture
    def open_sessions(self, modal_token: None) -> OpenSessions:
        import modal

        async def sandboxes() -> set[str]:
            app = await modal.App.lookup.aio(APP_NAME, create_if_missing=True)
            listing = modal.Sandbox.list.aio(app_id=app.app_id)
            return {str(sandbox.object_id) async for sandbox in listing}

        return sandboxes
