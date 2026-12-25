"""Outside sources: open datasets stored in the lake, and Vivino through a paid catalogue."""

LIMITED = (
    "limits what one address may download: wait a few minutes and try again; if it still refuses, use another"
    " connection."
)


class EnrichmentError(ValueError):
    """An outside source that cannot be used as asked; the message says what to do."""


class SnapshotWarning(UserWarning):
    """A source is left out because the lake has it in another version only."""
