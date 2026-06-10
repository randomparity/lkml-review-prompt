from fnmatch import fnmatch

from lkml_review.models import ExtractionSpec, Thread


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
