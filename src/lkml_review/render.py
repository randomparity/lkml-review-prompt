import re
import shutil
from pathlib import Path

from lkml_review.models import Corpus, Message, Series
from lkml_review.parser import strip_quotes

_SLUG = re.compile(r"[^a-z0-9]+")


def _slug(text: str, limit: int = 50) -> str:
    return _SLUG.sub("-", text.lower()).strip("-")[:limit] or "series"


def _render_message(m: Message, full_diff: bool) -> list[str]:
    out = [f"#### {m.role}: {m.author} — {m.date}"]
    body = m.body_text if (m.is_patch and full_diff) else strip_quotes(m.body_text)
    if m.is_patch and not full_diff and m.diffstat:
        body = m.diffstat
    out.append(body.rstrip())
    return out


def _render_series(series: Series) -> str:
    latest = series.revisions[-1]
    all_participants = dict.fromkeys(p for t in series.revisions for p in t.participants)
    all_paths = dict.fromkeys(p for t in series.revisions for p in t.touched_paths)
    revision_labels = ", ".join(t.series_info for t in series.revisions)
    lines = [
        f"# {latest.subject}",
        "",
        f"- Series: {series.series_id}",
        f"- Revisions: {revision_labels}",
        f"- Participants: {', '.join(all_participants)}",
        f"- Paths: {', '.join(all_paths)}",
        "",
    ]
    for rev in series.revisions:
        full_diff = rev is latest
        lines.append(f"## {rev.series_info}")
        for m in rev.messages:
            lines.extend(_render_message(m, full_diff))
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _apply_cap(text: str, max_lines: int) -> str:
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    marker = "_[digest truncated to max_digest_lines]_"
    kept = lines[: max(0, max_lines - 1)] + [marker]
    return "\n".join(kept[:max_lines]) + "\n"


def render_corpus(corpus: Corpus, workdir: Path) -> None:
    """Render one markdown digest per series plus index.md into a clean digests/ dir."""
    digests = workdir / "digests"
    if digests.exists():
        shutil.rmtree(digests)
    digests.mkdir(parents=True)

    index_rows = []
    for i, series in enumerate(corpus.series, start=1):
        latest_subject = series.revisions[-1].subject
        name = f"{i:03d}-{_slug(latest_subject)}.md"
        text = _apply_cap(_render_series(series), corpus.spec_used.max_digest_lines)
        (digests / name).write_text(text)
        index_rows.append(f"- [{latest_subject}]({name})")

    list_name = corpus.spec_used.list_name
    series_count = len(corpus.series)
    header = f"# Review corpus — {list_name} ({series_count} series)\n\n"
    (digests / "index.md").write_text(header + "\n".join(index_rows) + "\n")
