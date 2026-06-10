import re

from lkml_review.errors import ProfileError
from lkml_review.models import ExtractionSpec

_WILDCARD = re.compile(r"[*?\[]")


def path_to_dfn_token(glob: str) -> str:
    """Longest literal path segment before the first wildcard, as a dfn: token.

    `dfn:` matches tokenized path components, not globs, so the query uses a
    broad literal token and the full glob is re-applied locally.
    """
    match = _WILDCARD.search(glob)
    literal = glob[: match.start()] if match else glob
    token = literal.rstrip("/").rsplit("/", 1)[-1]
    if not token:
        raise ProfileError(
            f"path glob {glob!r} has no literal segment before its first wildcard; "
            "give at least one concrete path component (e.g. 'mm/hugetlb*')"
        )
    return token


def build_query(spec: ExtractionSpec) -> str:
    """Assemble the Xapian query: keywords OR'd, AND'd with dfn path tokens.

    Date is intentionally omitted (filtered locally on whole threads).
    """
    tokens = list(dict.fromkeys(path_to_dfn_token(p) for p in spec.path_globs))
    dfn = " OR ".join(f"dfn:{t}" for t in tokens)
    parts = [f"({dfn})"]
    if spec.keywords:
        parts.insert(0, "(" + " OR ".join(spec.keywords) + ")")
    return " AND ".join(parts)
