import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from lkml_review.models import Corpus, ExtractionSpec, Message, Series, Thread


def write_corpus(path: Path, corpus: Corpus) -> None:
    """Serialize a Corpus to JSON (tuples become lists)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(corpus), indent=2))


def _message(d: dict[str, Any]) -> Message:
    return Message(
        msgid=d["msgid"],
        author=d["author"],
        date=d["date"],
        subject=d["subject"],
        in_reply_to=d["in_reply_to"],
        body_text=d["body_text"],
        is_patch=d["is_patch"],
        patch_paths=tuple(d["patch_paths"]),
        diffstat=d["diffstat"],
        role=d["role"],
    )


def _thread(d: dict[str, Any]) -> Thread:
    return Thread(
        root_msgid=d["root_msgid"],
        subject=d["subject"],
        series_info=d["series_info"],
        messages=tuple(_message(m) for m in d["messages"]),
        participants=tuple(d["participants"]),
        touched_paths=tuple(d["touched_paths"]),
    )


def load_corpus(path: Path) -> Corpus:
    """Deserialize a Corpus from JSON, restoring tuples and nested dataclasses."""
    d = json.loads(path.read_text())
    sd = d["spec_used"]
    spec = ExtractionSpec(
        list_name=sd["list_name"],
        path_globs=tuple(sd["path_globs"]),
        keywords=tuple(sd["keywords"]),
        since=sd["since"],
        until=sd["until"],
        min_replies=sd["min_replies"],
        max_threads=sd["max_threads"],
        max_hits=sd["max_hits"],
        refresh_days=sd["refresh_days"],
        series_window_days=sd["series_window_days"],
        max_digest_lines=sd["max_digest_lines"],
    )
    series = tuple(
        Series(series_id=s["series_id"], revisions=tuple(_thread(t) for t in s["revisions"]))
        for s in d["series"]
    )
    return Corpus(spec_used=spec, fetched_at=d["fetched_at"], series=series)
