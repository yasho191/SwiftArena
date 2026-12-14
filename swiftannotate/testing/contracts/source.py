from collections.abc import Callable, Sequence
from typing import Any

import pytest

from swiftannotate.components import build
from swiftannotate.sources.base import ItemSource
from swiftannotate.types import JsonDict, Message, PromptResponse

MakeSource = Callable[[Sequence[JsonDict]], ItemSource[PromptResponse]]

ITEMS = [
    PromptResponse(id="a", prompt=[Message.user("2 + 2?")], response="4", reference="4"),
    PromptResponse(id="b", prompt=[Message.system("Be brief."), Message.user("Hi")], response="Hi"),
    PromptResponse(id="c", prompt=[Message.user("Name a color.", "One word.")], response="Teal"),
]
ROWS = [item.model_dump(mode="json") for item in ITEMS]


async def items_of(source: ItemSource[Any]) -> list[Any]:
    return [item async for item in source]


class SourceContract:
    """Behavior every `ItemSource` keeps; subclass it and override the `connector` fixture."""

    @pytest.fixture
    def connector(self) -> MakeSource:
        """A function that stores `rows` where the source reads and returns a source over them."""
        raise NotImplementedError("override `connector` in the integration's test class")

    async def test_yields_every_row_as_an_item_in_order(self, connector: MakeSource) -> None:
        assert await items_of(connector(ROWS)) == ITEMS

    async def test_every_pass_yields_the_same_items(self, connector: MakeSource) -> None:
        source = connector(ROWS)

        assert await items_of(source) == await items_of(source)

    async def test_an_empty_source_yields_nothing(self, connector: MakeSource) -> None:
        assert await items_of(connector([])) == []

    async def test_a_row_that_is_not_an_item_raises_value_error(
        self, connector: MakeSource
    ) -> None:
        with pytest.raises(ValueError):
            await items_of(connector([ROWS[0], {"id": "d", "prompt": "not a list"}]))

    async def test_spec_rebuilds_a_source_over_the_same_items(self, connector: MakeSource) -> None:
        source = connector(ROWS)

        rebuilt = build(source.spec())

        assert rebuilt.spec() == source.spec()
        assert await items_of(rebuilt) == ITEMS
