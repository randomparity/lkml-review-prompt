from datetime import UTC, datetime

from lkml_review.dates import parse_date


def test_parse_date_aware():
    assert parse_date("2024-01-15T10:00:00+00:00") == datetime(2024, 1, 15, 10, tzinfo=UTC)


def test_parse_date_naive_becomes_utc():
    dt = parse_date("2024-01-15T10:00:00")
    assert dt is not None and dt.tzinfo == UTC


def test_parse_date_empty_and_invalid():
    assert parse_date("") is None
    assert parse_date("not-a-date") is None


def test_parse_date_offset_normalizes_for_comparison():
    # 10:00-05:00 == 15:00 UTC, which is later than 12:00 UTC
    later = parse_date("2024-01-15T10:00:00-05:00")
    earlier = parse_date("2024-01-15T12:00:00+00:00")
    assert later is not None and earlier is not None
    assert later > earlier
