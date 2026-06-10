from lkml_review.filters import qualifies
from lkml_review.models import ExtractionSpec, Message, Thread


def _thread(paths, date):
    m = Message(
        msgid="r@x",
        author="A <a@e>",
        date=date,
        subject="[PATCH] x",
        in_reply_to=None,
        body_text="",
        is_patch=True,
        patch_paths=paths,
        diffstat="",
        role="patch",
    )
    return Thread(
        root_msgid="r@x",
        subject="[PATCH] x",
        series_info="v1",
        messages=(m,),
        participants=("A <a@e>",),
        touched_paths=paths,
    )


def test_path_glob_must_match_real_diffstat():
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",))
    assert qualifies(_thread(("mm/hugetlb.c",), "2024-01-15T00:00:00+00:00"), spec)
    assert not qualifies(_thread(("mm/slab.c",), "2024-01-15T00:00:00+00:00"), spec)


def test_date_qualifies_if_any_message_in_range():
    spec = ExtractionSpec(
        list_name="linux-mm", path_globs=("mm/hugetlb*",), since="2024-01-01", until="2024-01-31"
    )
    assert qualifies(_thread(("mm/hugetlb.c",), "2024-01-15T00:00:00+00:00"), spec)
    assert not qualifies(_thread(("mm/hugetlb.c",), "2023-12-01T00:00:00+00:00"), spec)
