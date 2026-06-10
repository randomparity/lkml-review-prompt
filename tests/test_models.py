import dataclasses

import pytest

from lkml_review.models import ExtractionSpec, Message, Series, Thread


def test_extraction_spec_defaults():
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",))
    assert spec.keywords == ()
    assert spec.max_threads == 50
    assert spec.max_hits == 2000
    assert spec.refresh_days == 14
    assert spec.series_window_days == 120
    assert spec.max_digest_lines == 8000


def test_models_are_frozen():
    msg = Message(
        msgid="a@b",
        author="X <x@e>",
        date="2024-01-01T00:00:00+00:00",
        subject="s",
        in_reply_to=None,
        body_text="",
        is_patch=False,
        patch_paths=(),
        diffstat="",
        role="review",
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        msg.role = "patch"  # type: ignore[misc]  # ty: ignore[invalid-assignment]


def test_thread_and_series_compose():
    msg = Message(
        msgid="root@b",
        author="A <a@e>",
        date="2024-01-01T00:00:00+00:00",
        subject="[PATCH] x",
        in_reply_to=None,
        body_text="",
        is_patch=True,
        patch_paths=("mm/hugetlb.c",),
        diffstat="",
        role="patch",
    )
    thread = Thread(
        root_msgid="root@b",
        subject="[PATCH] x",
        series_info="v1",
        messages=(msg,),
        participants=("A <a@e>",),
        touched_paths=("mm/hugetlb.c",),
    )
    series = Series(series_id="x|a@e|linux-mm", revisions=(thread,))
    assert series.revisions[0].root_msgid == "root@b"
