import pytest

from lkml_review.errors import ProfileError
from lkml_review.models import ExtractionSpec
from lkml_review.query import build_query, path_to_dfn_token


@pytest.mark.parametrize(
    ("glob", "token"),
    [
        ("mm/hugetlb*", "hugetlb"),
        ("include/linux/hugetlb*", "hugetlb"),
        ("drivers/net/foo*.c", "foo"),
        ("mm/page_alloc.c", "page_alloc.c"),  # no wildcard → basename
        ("mm/*", "mm"),  # literal segment before wildcard
    ],
)
def test_path_to_dfn_token(glob, token):
    assert path_to_dfn_token(glob) == token


def test_all_wildcard_path_is_rejected():
    with pytest.raises(ProfileError):
        path_to_dfn_token("*.c")


def test_build_query_paths_only():
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*", "fs/foo*"))
    assert build_query(spec) == "(dfn:hugetlb OR dfn:foo)"


def test_build_query_keywords_and_paths():
    spec = ExtractionSpec(
        list_name="linux-mm", path_globs=("mm/hugetlb*",), keywords=("race", "refcount")
    )
    assert build_query(spec) == "(race OR refcount) AND (dfn:hugetlb)"


def test_build_query_dedups_repeated_dfn_tokens():
    spec = ExtractionSpec(
        list_name="linux-mm", path_globs=("mm/hugetlb*", "include/linux/hugetlb*")
    )
    assert build_query(spec) == "(dfn:hugetlb)"
