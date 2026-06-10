import gzip
import json
from datetime import UTC, datetime

import httpx
import pytest
import respx

from lkml_review.errors import BreadthExceeded
from lkml_review.lore import download_thread, raw_path, search_hits, store_thread, write_index

BASE = "https://lore.kernel.org"
NS = 'xmlns="http://www.w3.org/2005/Atom"'


def _feed(entries):
    items = "".join(
        f'<entry><link href="{BASE}/linux-mm/{mid}/"/><updated>{date}</updated></entry>'
        for mid, date in entries
    )
    return f'<?xml version="1.0"?><feed {NS}>{items}</feed>'


@respx.mock
def test_search_walks_pages_until_short_page():
    page0 = [(f"m{i}@x", "2024-01-15T00:00:00Z") for i in range(200)]
    page1 = [("m200@x", "2024-01-16T00:00:00Z")]
    respx.get(f"{BASE}/linux-mm/", params={"o": "0"}).respond(text=_feed(page0))
    respx.get(f"{BASE}/linux-mm/", params={"o": "200"}).respond(text=_feed(page1))
    with httpx.Client() as client:
        hits = search_hits(client, BASE, "linux-mm", "dfn:hugetlb", max_hits=2000)
    assert len(hits) == 201
    assert hits[0] == ("m0@x", "2024-01-15T00:00:00Z")


@respx.mock
def test_search_raises_when_breadth_exceeded():
    full = [(f"m{i}@x", "2024-01-15T00:00:00Z") for i in range(200)]
    respx.get(f"{BASE}/linux-mm/").respond(text=_feed(full))
    with httpx.Client() as client, pytest.raises(BreadthExceeded, match="max_hits"):
        search_hits(client, BASE, "linux-mm", "dfn:hugetlb", max_hits=300)


@respx.mock
def test_download_thread_gunzips():
    raw = b"From x\nSubject: hi\n\nbody\n"
    respx.get(f"{BASE}/linux-mm/root@x/t.mbox.gz").respond(content=gzip.compress(raw))
    with httpx.Client() as client:
        assert download_thread(client, BASE, "linux-mm", "root@x") == raw


def test_store_thread_is_atomic_and_hashed(tmp_path):
    p = store_thread(tmp_path, "root@x", b"data")
    assert p == raw_path(tmp_path, "root@x")
    assert p.read_bytes() == b"data"
    assert not list(tmp_path.glob("raw/*.tmp"))  # temp file cleaned up


def test_write_index_atomic_roundtrip(tmp_path):
    now = datetime(2024, 1, 20, tzinfo=UTC)
    entry = {"msgid": "root@x", "last_date": "2024-01-15", "fetched_at": now.isoformat()}
    write_index(tmp_path, {"hash1": entry})
    data = json.loads((tmp_path / "index.json").read_text())
    assert data["hash1"]["msgid"] == "root@x"
