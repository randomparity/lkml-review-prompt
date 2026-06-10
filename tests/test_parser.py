from pathlib import Path

from lkml_review.parser import build_thread, detect_patch, parse_mbox, strip_quotes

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


def test_strip_quotes_keeps_inline_reply_context():
    body = (
        "> @@ -100,7 +100,7 @@ void put_hugetlb(struct page *p)\n"
        "> -\tatomic_dec(&p->count);\n"
        "> +\tatomic_dec_and_test(&p->count);\n"
        "This still races with the fault path.\n"
    )
    out = strip_quotes(body, context_lines=8)
    assert "atomic_dec_and_test" in out  # quoted hunk kept as context
    assert "This still races with the fault path." in out


def test_strip_quotes_drops_orphan_trailing_quote():
    body = "Looks good to me.\n> some earlier message\n> that nobody replied under\n"
    out = strip_quotes(body, context_lines=8)
    assert "Looks good to me." in out
    assert "some earlier message" not in out


def test_strip_quotes_trims_long_quote_to_context_window():
    quoted = "".join(f"> line {i}\n" for i in range(20))
    body = quoted + "My comment here.\n"
    out = strip_quotes(body, context_lines=3)
    assert "line 19" in out and "line 0" not in out  # only last 3 quoted lines kept
    assert "My comment here." in out


def test_build_thread_assigns_root_roles_and_metadata():
    msgs = parse_mbox((FIX / "review_thread.mbox").read_bytes())
    thread = build_thread(msgs)
    assert thread.root_msgid == "patch-v2@example.org"
    assert thread.series_info == "v2"
    assert thread.touched_paths == ("mm/hugetlb.c",)
    assert set(thread.participants) == {
        "Alice Dev <alice@example.org>",
        "Bob Reviewer <bob@example.org>",
    }
    roles = {m.msgid: m.role for m in thread.messages}
    assert roles["patch-v2@example.org"] == "patch"
    assert roles["review-1@example.org"] == "review"


def test_author_reply_role():
    msgs = parse_mbox((FIX / "review_thread.mbox").read_bytes())
    from dataclasses import replace

    self_reply = replace(
        msgs[1],
        msgid="self@example.org",
        author="Alice Dev <alice@example.org>",
        in_reply_to="review-1@example.org",
    )
    thread = build_thread([*msgs, self_reply])
    roles = {m.msgid: m.role for m in thread.messages}
    assert roles["self@example.org"] == "author-reply"
