from dataclasses import dataclass


@dataclass(frozen=True)
class ExtractionSpec:
    list_name: str
    path_globs: tuple[str, ...]
    keywords: tuple[str, ...] = ()
    since: str | None = None  # ISO date "YYYY-MM-DD"
    until: str | None = None
    min_replies: int = 0
    max_threads: int = 50
    max_hits: int = 2000
    refresh_days: int = 14
    series_window_days: int = 120
    max_digest_lines: int = 8000


@dataclass(frozen=True)
class Message:
    msgid: str
    author: str  # "Name <email>"
    date: str  # ISO 8601
    subject: str
    in_reply_to: str | None
    body_text: str
    is_patch: bool
    patch_paths: tuple[str, ...]
    diffstat: str
    role: str  # "patch" | "review" | "author-reply"


@dataclass(frozen=True)
class Thread:
    root_msgid: str
    subject: str
    series_info: str  # e.g. "v2"; "" when no version token
    messages: tuple[Message, ...]
    participants: tuple[str, ...]
    touched_paths: tuple[str, ...]


@dataclass(frozen=True)
class Series:
    series_id: str
    revisions: tuple[Thread, ...]  # ordered v1..vN


@dataclass(frozen=True)
class Corpus:
    spec_used: ExtractionSpec
    fetched_at: str
    series: tuple[Series, ...]
