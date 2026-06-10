import re
from dataclasses import replace
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parseaddr, parsedate_to_datetime

from lkml_review.models import Message, Thread

_FROM_LINE = re.compile(rb"^From .*?$\r?\n", re.MULTILINE)
_DIFF_GIT = re.compile(r"^diff --git a/(?P<a>\S+) b/(?P<b>\S+)", re.MULTILINE)
_DIFFSTAT_LINE = re.compile(r"^ \S.* \| +\d+ ?[+-]*$", re.MULTILINE)
_DIFFSTAT_SUMMARY = re.compile(r"^ \d+ files? changed.*$", re.MULTILINE)
_VERSION = re.compile(r"\bv(\d+)\b", re.IGNORECASE)


def split_mbox(data: bytes) -> list[bytes]:
    """Split mboxrd bytes into per-message blocks on `From ` separator lines."""
    starts = [m.start() for m in _FROM_LINE.finditer(data)]
    if not starts:
        return [data] if data.strip() else []
    bounds = starts + [len(data)]
    blocks = []
    for i, start in enumerate(starts):
        block = data[start : bounds[i + 1]]
        block = _FROM_LINE.sub(b"", block, count=1)  # drop the `From ` envelope line
        if block.strip():
            blocks.append(block)
    return blocks


def _clean_msgid(value: str | None) -> str | None:
    if not value:
        return None
    return value.strip().strip("<>").strip()


def _iso_date(msg: EmailMessage) -> str:
    raw = msg.get("Date")
    if not raw:
        return ""
    try:
        return parsedate_to_datetime(raw).isoformat()
    except (TypeError, ValueError):
        return ""


def _body_text(msg: EmailMessage) -> str:
    body = msg.get_body(preferencelist=("plain",)) if msg.is_multipart() else msg
    if body is None:
        return ""
    payload = body.get_content() if hasattr(body, "get_content") else msg.get_content()
    return payload if isinstance(payload, str) else ""


def detect_patch(subject: str, body: str) -> tuple[bool, tuple[str, ...], str]:
    """Return (is_patch, touched_paths, diffstat_text) for a message body.

    A message is a patch if it carries a `diff --git` hunk or its subject is a
    `[PATCH ...]`. Paths come from the diff headers (authoritative); the diffstat
    text is the human-readable summary block when present.
    """
    diff_paths = tuple(dict.fromkeys(m.group("b") for m in _DIFF_GIT.finditer(body)))
    is_patch = bool(diff_paths) or subject.lstrip().upper().startswith("[PATCH")
    if not is_patch:
        return False, (), ""
    stat_lines = _DIFFSTAT_LINE.findall(body)
    summary = _DIFFSTAT_SUMMARY.search(body)
    diffstat = "\n".join(stat_lines + ([summary.group(0)] if summary else [])).strip()
    return True, diff_paths, diffstat


def parse_message(block: bytes) -> Message:
    """Parse one mbox message block into a Message with patch detection."""
    msg = message_from_bytes(block, policy=policy.default)
    body = _body_text(msg)
    subject = str(msg.get("Subject", "")).strip()
    is_patch, patch_paths, diffstat = detect_patch(subject, body)
    return Message(
        msgid=_clean_msgid(msg.get("Message-ID")) or "",
        author=str(msg.get("From", "")).strip(),
        date=_iso_date(msg),
        subject=subject,
        in_reply_to=_clean_msgid(msg.get("In-Reply-To")),
        body_text=body,
        is_patch=is_patch,
        patch_paths=patch_paths,
        diffstat=diffstat,
        role="patch" if is_patch else "review",
    )


def _is_quote(line: str) -> bool:
    return line.lstrip().startswith(">")


def strip_quotes(body: str, context_lines: int = 8) -> str:
    """Collapse quoted text, keeping a quoted block only when reviewer text
    follows it inline (so the comment keeps the hunk it replies to).

    A quoted block is retained, trimmed to its last `context_lines`, only if the
    next block is unquoted reviewer text. Orphan/trailing quoted blocks are
    dropped.
    """
    lines = body.splitlines()
    blocks: list[tuple[bool, list[str]]] = []
    for line in lines:
        quoted = _is_quote(line)
        if blocks and blocks[-1][0] == quoted:
            blocks[-1][1].append(line)
        else:
            blocks.append((quoted, [line]))

    out: list[str] = []
    for i, (quoted, content) in enumerate(blocks):
        if not quoted:
            out.extend(content)
            continue
        next_is_reply = (
            i + 1 < len(blocks)
            and not blocks[i + 1][0]
            and any(s.strip() for s in blocks[i + 1][1])
        )
        if next_is_reply:
            out.extend(content[-context_lines:])
    return "\n".join(out).strip() + "\n"


def parse_mbox(data: bytes) -> list[Message]:
    """Parse all messages in an mbox blob into Message objects."""
    return [parse_message(block) for block in split_mbox(data)]


def _email_of(author: str) -> str:
    return parseaddr(author)[1].lower()


def _date_key(date: str) -> datetime:
    """Sort key: parse to an aware datetime; naive→UTC; missing/bad sorts last."""
    if not date:
        return datetime.max.replace(tzinfo=UTC)
    try:
        dt = datetime.fromisoformat(date)
    except ValueError:
        return datetime.max.replace(tzinfo=UTC)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _series_info(subject: str) -> str:
    for bracket in re.findall(r"\[[^\]]*\]", subject):
        m = _VERSION.search(bracket)
        if m:
            return f"v{int(m.group(1))}"
    return "v1" if "[PATCH" in subject.upper() else ""


def build_thread(messages: list[Message]) -> Thread:
    """Assemble parsed messages into a Thread: pick the root, order by date,
    assign review/author-reply roles, and collect participants + touched paths.
    """
    ordered = sorted(messages, key=lambda m: _date_key(m.date))
    ids = {m.msgid for m in ordered}
    roots = [m for m in ordered if not m.in_reply_to or m.in_reply_to not in ids]
    root = next((m for m in roots if m.is_patch), roots[0] if roots else ordered[0])

    patch_author = next((_email_of(m.author) for m in ordered if m.is_patch), None)
    rebuilt: list[Message] = []
    for m in ordered:
        if m.is_patch:
            rebuilt.append(m)
        elif patch_author and _email_of(m.author) == patch_author:
            rebuilt.append(replace(m, role="author-reply"))
        else:
            rebuilt.append(replace(m, role="review"))

    participants = tuple(dict.fromkeys(m.author for m in ordered))
    touched = tuple(dict.fromkeys(p for m in ordered for p in m.patch_paths))
    return Thread(
        root_msgid=root.msgid,
        subject=root.subject,
        series_info=_series_info(root.subject),
        messages=tuple(rebuilt),
        participants=participants,
        touched_paths=touched,
    )
