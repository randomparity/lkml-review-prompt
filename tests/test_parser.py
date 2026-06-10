from pathlib import Path

from lkml_review.parser import parse_mbox

FIX = Path(__file__).parent / "fixtures"


def test_parse_single_patch_message():
    msgs = parse_mbox((FIX / "single_patch.mbox").read_bytes())
    assert len(msgs) == 1
    m = msgs[0]
    assert m.msgid == "patch-v2@example.org"
    assert m.author == "Alice Dev <alice@example.org>"
    assert m.subject == "[PATCH v2 1/1] mm/hugetlb: fix refcount race"
    assert m.date.startswith("2024-01-15T10:00:00")
    assert m.in_reply_to is None
    assert "refcount race" in m.body_text
