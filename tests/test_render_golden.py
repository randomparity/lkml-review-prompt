from pathlib import Path

from lkml_review.models import Corpus, ExtractionSpec, Series
from lkml_review.parser import build_thread, parse_mbox
from lkml_review.render import render_corpus

FIX = Path(__file__).parent / "fixtures"


def _corpus_from_fixture() -> Corpus:
    thread = build_thread(parse_mbox((FIX / "review_thread.mbox").read_bytes()))
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",))
    series = Series(
        series_id="mm/hugetlb: fix refcount race|alice@example.org|linux-mm",
        revisions=(thread,),
    )
    return Corpus(spec_used=spec, fetched_at="2024-02-01T00:00:00+00:00", series=(series,))


def test_digest_matches_golden(tmp_path: Path) -> None:
    render_corpus(_corpus_from_fixture(), tmp_path)
    digest = next((tmp_path / "digests").glob("001-*.md"))
    expected = (FIX / "expected_digest_001.md").read_text()
    assert digest.read_text() == expected
