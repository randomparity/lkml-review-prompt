from pathlib import Path
from typing import Any

import yaml

from lkml_review.errors import ProfileError
from lkml_review.models import ExtractionSpec
from lkml_review.query import path_to_dfn_token

_LIST_FIELDS = {"path_globs", "keywords"}


def load_spec(profile_path: Path, overrides: dict[str, Any]) -> ExtractionSpec:
    """Load a YAML profile, apply CLI overrides, and validate into an ExtractionSpec.

    Validation runs before any network I/O. `paths` maps to `path_globs`, `list`
    maps to `list_name`. Only keys set in `overrides` (non-None) take effect.
    """
    raw = yaml.safe_load(profile_path.read_text()) or {}
    if not isinstance(raw, dict):
        raise ProfileError(f"profile {profile_path} must be a YAML mapping")

    merged: dict[str, Any] = {
        "list_name": raw.get("list"),
        "path_globs": tuple(raw.get("paths", []) or []),
        "keywords": tuple(raw.get("keywords", []) or []),
    }
    for key in (
        "since",
        "until",
        "min_replies",
        "max_threads",
        "max_hits",
        "refresh_days",
        "series_window_days",
        "max_digest_lines",
    ):
        if key in raw:
            merged[key] = raw[key]

    for key, value in overrides.items():
        if value is None:
            continue
        merged[key] = tuple(value) if key in _LIST_FIELDS else value

    if not merged.get("list_name"):
        raise ProfileError("profile must set 'list' (the lore mailing list name)")
    if not merged.get("path_globs"):
        raise ProfileError("profile must set 'paths' (at least one path glob)")
    for glob in merged["path_globs"]:
        path_to_dfn_token(glob)  # raises ProfileError on all-wildcard paths

    return ExtractionSpec(**merged)
