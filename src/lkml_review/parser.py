import re
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parsedate_to_datetime

from lkml_review.models import Message

_FROM_LINE = re.compile(rb"^From .*?$\r?\n", re.MULTILINE)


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


def parse_message(block: bytes) -> Message:
    """Parse one mbox message block into a Message (role/patch fields filled later)."""
    msg = message_from_bytes(block, policy=policy.default)
    body = _body_text(msg)
    return Message(
        msgid=_clean_msgid(msg.get("Message-ID")) or "",
        author=str(msg.get("From", "")).strip(),
        date=_iso_date(msg),
        subject=str(msg.get("Subject", "")).strip(),
        in_reply_to=_clean_msgid(msg.get("In-Reply-To")),
        body_text=body,
        is_patch=False,
        patch_paths=(),
        diffstat="",
        role="review",
    )


def parse_mbox(data: bytes) -> list[Message]:
    """Parse all messages in an mbox blob into Message objects."""
    return [parse_message(block) for block in split_mbox(data)]
