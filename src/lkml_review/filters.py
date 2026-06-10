import re
from datetime import UTC, datetime
from email.utils import parseaddr
from fnmatch import fnmatch

from lkml_review.dates import parse_date
from lkml_review.models import ExtractionSpec, Series, Thread

_TAG = re.compile(r"\[[^\]]*\]")
_PREFIX = re.compile(r"^((re|fwd):\s*)+", re.IGNORECASE)
_VERSION_TOKEN = re.compile(r"\bv\d+\b", re.IGNORECASE)

_OLD = datetime.min.replace(tzinfo=UTC)


def _path_ok(thread: Thread, globs: tuple[str, ...]) -> bool:
    return any(fnmatch(path, g) for path in thread.touched_paths for g in globs)


def _date_ok(thread: Thread, since: str | None, until: str | None) -> bool:
    if not since and not until:
        return True
    for m in thread.messages:
        day = m.date[:10]
        if since and day < since:
            continue
        if until and day > until:
            continue
        return True
    return False


def qualifies(thread: Thread, spec: ExtractionSpec) -> bool:
    """A thread qualifies if a touched path matches a glob AND any message is in range."""
    return _path_ok(thread, spec.path_globs) and _date_ok(thread, spec.since, spec.until)


def normalize_subject(subject: str) -> str:
    """Strip Re:/Fwd:, all [..] tags (PATCH vN M/K, RFC, RESEND), and version tokens."""
    s = _PREFIX.sub("", subject)
    s = _TAG.sub("", s)
    s = _VERSION_TOKEN.sub("", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def _key(thread: Thread, list_name: str) -> tuple[str, str, str]:
    return (
        normalize_subject(thread.subject),
        parseaddr(thread.participants[0])[1].lower(),
        list_name,
    )


def _version_num(thread: Thread) -> int:
    return int(thread.series_info[1:]) if thread.series_info.startswith("v") else 1


def _reply_count(thread: Thread) -> int:
    return sum(1 for m in thread.messages if not m.is_patch)


def _split_by_window(group: list[Thread], window_days: int) -> list[list[Thread]]:
    """Split a same-key bucket into sub-clusters where consecutive revisions
    (by first-message date) are within window_days of each other.
    """
    ordered = sorted(group, key=lambda t: t.messages[0].date)
    clusters: list[list[Thread]] = []
    for thread in ordered:
        start = parse_date(thread.messages[0].date) or _OLD
        if clusters:
            prev = parse_date(clusters[-1][-1].messages[0].date) or _OLD
            if (start - prev).days <= window_days:
                clusters[-1].append(thread)
                continue
        clusters.append([thread])
    return clusters


def group_series(threads: list[Thread], spec: ExtractionSpec) -> list[Series]:
    """Group revisions by (normalized subject + author + list) within the time
    window, then drop series whose summed reply count is below min_replies.
    """
    buckets: dict[tuple[str, str, str], list[Thread]] = {}
    for thread in threads:
        buckets.setdefault(_key(thread, spec.list_name), []).append(thread)

    series: list[Series] = []
    for key, group in buckets.items():
        for cluster in _split_by_window(group, spec.series_window_days):
            cluster.sort(key=lambda t: (_version_num(t), t.messages[0].date))
            if sum(_reply_count(t) for t in cluster) < spec.min_replies:
                continue
            sid = "|".join(key)
            series.append(Series(series_id=sid, revisions=tuple(cluster)))
    return series
