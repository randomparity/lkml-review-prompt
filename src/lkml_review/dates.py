from datetime import UTC, datetime


def parse_date(value: str) -> datetime | None:
    """Parse an ISO-8601 date string to an aware datetime (naive→UTC).

    Returns None for empty or unparseable input.
    """
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
