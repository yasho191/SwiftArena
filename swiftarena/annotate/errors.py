from swiftarena.errors import ItemError, SwiftArenaError


class Undecidable(ItemError):
    """A judge cannot score this item."""


class ResumeConflictError(SwiftArenaError):
    """The store belongs to a different labeler configuration."""
