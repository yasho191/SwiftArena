from swiftarena.types import Message, TextPart, Usage


def test_usage_adds_fieldwise() -> None:
    total = Usage(input_tokens=3, output_tokens=1) + Usage(input_tokens=2, output_tokens=5)

    assert total == Usage(input_tokens=5, output_tokens=6)


def test_user_message_keeps_a_single_string_plain() -> None:
    assert Message.user("hi").content == "hi"
    assert Message.user("a", TextPart(text="b")).content == [TextPart(text="a"), TextPart(text="b")]
