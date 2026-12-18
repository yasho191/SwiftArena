"""Opaque list cursors: the key of the last item a page returned, which the next page follows."""

import base64
import binascii
import re

from swiftarena.api.errors import Invalid
from swiftarena.api.models.common import FieldError


def encode_cursor(key: str) -> str:
    """The cursor that resumes a list after `key`."""
    return base64.urlsafe_b64encode(key.encode()).decode().rstrip("=")


def decode_cursor(cursor: str, key: re.Pattern[str]) -> str:
    """The key `cursor` resumes after; anything this API didn't issue is refused."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        decoded = base64.b64decode(padded, altchars=b"-_", validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        decoded = ""
    if not key.fullmatch(decoded):
        raise Invalid(errors=[FieldError(field="cursor", message="not a cursor this API issued")])
    return decoded
