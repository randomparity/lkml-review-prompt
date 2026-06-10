from lkml_review.models import Corpus, ExtractionSpec, Message, Series, Thread
from lkml_review.render import render_corpus


def _series():
    patch_body = "Fix race.\n\ndiff --git a/mm/hugetlb.c b/mm/hugetlb.c\n@@\n-old\n+new\n"
    patch = Message(
        msgid="p@x",
        author="Alice <a@e>",
        date="2024-01-15T10:00:00+00:00",
        subject="[PATCH v2 1/1] mm/hugetlb: fix race",
        in_reply_to=None,
        body_text=patch_body,
        is_patch=True,
        patch_paths=("mm/hugetlb.c",),
        diffstat="mm/hugetlb.c | 2 +-",
        role="patch",
    )
    review = Message(
        msgid="r@x",
        author="Bob <b@e>",
        date="2024-01-15T12:00:00+00:00",
        subject="Re: [PATCH v2 1/1] mm/hugetlb: fix race",
        in_reply_to="p@x",
        body_text="> +new\nThis still races.\n",
        is_patch=False,
        patch_paths=(),
        diffstat="",
        role="review",
    )
    t = Thread(
        root_msgid="p@x",
        subject="[PATCH v2 1/1] mm/hugetlb: fix race",
        series_info="v2",
        messages=(patch, review),
        participants=("Alice <a@e>", "Bob <b@e>"),
        touched_paths=("mm/hugetlb.c",),
    )
    return Series(series_id="mm/hugetlb: fix race|a@e|linux-mm", revisions=(t,))


def _corpus():
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",))
    return Corpus(spec_used=spec, fetched_at="2024-02-01T00:00:00+00:00", series=(_series(),))


def test_render_writes_one_digest_per_series_plus_index(tmp_path):
    render_corpus(_corpus(), tmp_path)
    digests = sorted((tmp_path / "digests").glob("*.md"))
    names = [p.name for p in digests]
    assert "index.md" in names
    assert any(p.name.startswith("001-") for p in digests)


def test_render_keeps_reviewer_comment_adjacent_to_hunk(tmp_path):
    render_corpus(_corpus(), tmp_path)
    digest = next(p for p in (tmp_path / "digests").glob("001-*.md"))
    text = digest.read_text()
    assert "This still races." in text
    assert "+new" in text  # quoted hunk context retained


def test_render_truncates_stale_digests(tmp_path):
    stale = tmp_path / "digests" / "999-old.md"
    stale.parent.mkdir(parents=True)
    stale.write_text("stale")
    render_corpus(_corpus(), tmp_path)
    assert not stale.exists()  # output dir cleaned to match current corpus


def test_render_honors_max_digest_lines(tmp_path):
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",), max_digest_lines=5)
    render_corpus(
        Corpus(spec_used=spec, fetched_at="2024-02-01T00:00:00+00:00", series=(_series(),)),
        tmp_path,
    )
    digest = next(p for p in (tmp_path / "digests").glob("001-*.md"))
    assert len(digest.read_text().splitlines()) <= 5
