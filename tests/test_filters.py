from lkml_review.filters import group_series, normalize_subject, qualifies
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


def test_normalize_subject_strips_tags_and_version():
    assert normalize_subject("[PATCH v2 3/5] mm/hugetlb: fix race") == "mm/hugetlb: fix race"
    assert normalize_subject("Re: [RFC] Foo Bar") == "foo bar"


def _rev(subject, author, date, paths=("mm/hugetlb.c",), nreplies=2):
    msgs = [
        Message(
            msgid=f"p@{date}",
            author=author,
            date=date,
            subject=subject,
            in_reply_to=None,
            body_text="",
            is_patch=True,
            patch_paths=paths,
            diffstat="",
            role="patch",
        )
    ]
    for i in range(nreplies):
        msgs.append(
            Message(
                msgid=f"r{i}@{date}",
                author="Bob <b@e>",
                date=date,
                subject="Re: " + subject,
                in_reply_to=f"p@{date}",
                body_text="",
                is_patch=False,
                patch_paths=(),
                diffstat="",
                role="review",
            )
        )
    return Thread(
        root_msgid=f"p@{date}",
        subject=subject,
        series_info="v2" if "v2" in subject else "v1",
        messages=tuple(msgs),
        participants=(author, "Bob <b@e>"),
        touched_paths=paths,
    )


def test_group_series_links_revisions_within_window():
    v1 = _rev("[PATCH] mm/hugetlb: fix race", "Alice <a@e>", "2024-01-01T00:00:00+00:00")
    v2 = _rev("[PATCH v2] mm/hugetlb: fix race", "Alice <a@e>", "2024-02-01T00:00:00+00:00")
    spec = ExtractionSpec(
        list_name="linux-mm",
        path_globs=("mm/hugetlb*",),
        series_window_days=120,
        min_replies=2,
    )
    series = group_series([v2, v1], spec)
    assert len(series) == 1
    assert [t.series_info for t in series[0].revisions] == ["v1", "v2"]


def test_reworded_subject_splits_into_two_series():
    v1 = _rev("[PATCH] mm/hugetlb: fix race", "Alice <a@e>", "2024-01-01T00:00:00+00:00")
    v2 = _rev("[PATCH v2] mm/hugetlb: rename and fix", "Alice <a@e>", "2024-02-01T00:00:00+00:00")
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",), min_replies=2)
    assert len(group_series([v1, v2], spec)) == 2


def test_min_replies_summed_across_revisions():
    v1 = _rev("[PATCH] x", "Alice <a@e>", "2024-01-01T00:00:00+00:00", nreplies=1)
    v2 = _rev("[PATCH v2] x", "Alice <a@e>", "2024-02-01T00:00:00+00:00", nreplies=0)
    spec_keep = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",), min_replies=1)
    spec_drop = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",), min_replies=3)
    assert len(group_series([v1, v2], spec_keep)) == 1  # 1 reply summed >= 1
    assert len(group_series([v1, v2], spec_drop)) == 0  # 1 reply summed < 3
