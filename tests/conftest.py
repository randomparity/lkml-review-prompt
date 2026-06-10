import pytest

import lkml_review.lore as lore


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """Patch the lore sleep indirection so retries/politeness never block tests."""
    monkeypatch.setattr(lore, "_SLEEP", lambda *_a, **_k: None)
