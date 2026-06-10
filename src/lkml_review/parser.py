import re
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parsedate_to_datetime

from lkml_review.models import Message

_FROM_LINE = re.compile(rb"^From .*?$\r?\n", re.MULTILINE)
_DIFF_GIT = re.compile(r"^diff --git a/(?P<a>\S+) b/(?P<b>\S+)", re.MULTILINE)
_DIFFSTAT_LINE = re.compile(r"^ \S.* \| +\d+ ?[+-]*$", re.MULTILINE)
_DIFFSTAT_SUMMARY = re.compile(r"^ \d+ files? changed.*$", re.MULTILINE)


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
