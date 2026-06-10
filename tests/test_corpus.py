from lkml_review.corpus import load_corpus, write_corpus
from lkml_review.models import Corpus, ExtractionSpec, Message, Series, Thread


def _corpus():
    m = Message(
        msgid="r@x",
        author="A <a@e>",
        date="2024-01-15T00:00:00+00:00",
        subject="[PATCH] x",
        in_reply_to=None,
        body_text="b",
        is_patch=True,
        patch_paths=("mm/hugetlb.c",),
        diffstat="d",
        role="patch",
    )
    t = Thread(
        root_msgid="r@x",
        subject="[PATCH] x",
        series_info="v1",
        messages=(m,),
        participants=("A <a@e>",),
        touched_paths=("mm/hugetlb.c",),
    )
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",))
    return Corpus(
        spec_used=spec,
        fetched_at="2024-02-01T00:00:00+00:00",
        series=(Series(series_id="x|a@e|linux-mm", revisions=(t,)),),
    )


def test_corpus_roundtrip(tmp_path):
    original = _corpus()
    path = tmp_path / "corpus.json"
    write_corpus(path, original)
    assert load_corpus(path) == original
