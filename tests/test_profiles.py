import pytest

from lkml_review.errors import ProfileError
from lkml_review.profiles import load_spec

PROFILE = """\
list: linux-mm
paths: ["mm/hugetlb*", "include/linux/hugetlb*"]
keywords: ["race", "refcount"]
min_replies: 2
max_threads: 50
max_hits: 2000
series_window_days: 120
"""


def _write(tmp_path, text):
    p = tmp_path / "p.yaml"
    p.write_text(text)
    return p


def test_load_spec_from_yaml(tmp_path):
    spec = load_spec(_write(tmp_path, PROFILE), overrides={})
    assert spec.list_name == "linux-mm"
    assert spec.path_globs == ("mm/hugetlb*", "include/linux/hugetlb*")
    assert spec.keywords == ("race", "refcount")
    assert spec.min_replies == 2


def test_cli_overrides_win(tmp_path):
    spec = load_spec(_write(tmp_path, PROFILE), overrides={"since": "2024-01", "max_threads": 10})
    assert spec.since == "2024-01"
    assert spec.max_threads == 10


def test_missing_list_is_profile_error(tmp_path):
    with pytest.raises(ProfileError, match="list"):
        load_spec(_write(tmp_path, "paths: ['mm/x*']\n"), overrides={})


def test_empty_paths_is_profile_error(tmp_path):
    with pytest.raises(ProfileError, match="paths"):
        load_spec(_write(tmp_path, "list: linux-mm\npaths: []\n"), overrides={})


def test_all_wildcard_path_rejected_at_load(tmp_path):
    with pytest.raises(ProfileError):
        load_spec(_write(tmp_path, "list: linux-mm\npaths: ['*.c']\n"), overrides={})
