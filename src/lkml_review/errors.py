class ProfileError(ValueError):
    """A profile or CLI override is invalid; raised before any network I/O."""


class BreadthExceeded(RuntimeError):
    """A search matched more messages than the configured max_hits guard."""
