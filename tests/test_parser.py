from pathlib import Path

from lkml_review.parser import detect_patch, parse_mbox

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


def test_detect_patch_extracts_paths_and_diffstat():
    body = (FIX / "single_patch.mbox").read_bytes().decode()
    is_patch, paths, diffstat = detect_patch("[PATCH v2 1/1] mm/hugetlb: fix refcount race", body)
    assert is_patch is True
    assert paths == ("mm/hugetlb.c",)
    assert "1 file changed" in diffstat


def test_detect_patch_false_for_plain_reply():
    is_patch, paths, diffstat = detect_patch("Re: something", "I think this races.\n")
    assert is_patch is False
    assert paths == ()
    assert diffstat == ""
