import pytest
from pydantic import ValidationError

from swiftannotate.types import Item, Message, PromptResponse, TextPart, Usage


def test_usage_adds_fieldwise() -> None:
    total = Usage(input_tokens=3, output_tokens=1) + Usage(input_tokens=2, output_tokens=5)

    assert total == Usage(input_tokens=5, output_tokens=6)


def test_user_message_keeps_a_single_string_plain() -> None:
    assert Message.user("hi").content == "hi"
    assert Message.user("a", TextPart(text="b")).content == [TextPart(text="a"), TextPart(text="b")]


def test_prompt_response_round_trips_through_json() -> None:
    item = PromptResponse(
        id="1", prompt=[Message.system("Be brief."), Message.user("2+2?")], response="4"
    )

    assert PromptResponse.model_validate_json(item.model_dump_json()) == item


def test_items_are_frozen_and_need_an_id() -> None:
    with pytest.raises(ValidationError):
        Item(id="")
    with pytest.raises(ValidationError):
        Item(id="1").id = "2"
