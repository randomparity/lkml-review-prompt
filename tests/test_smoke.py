# tests/test_smoke.py
import lkml_review


def test_package_imports():
    assert lkml_review.__name__ == "lkml_review"
