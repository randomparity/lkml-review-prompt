import gzip
import json
from datetime import UTC, datetime

import httpx
import pytest
import respx

from lkml_review.errors import BreadthExceeded
from lkml_review.lore import (
    download_thread,
    fetch_candidates,
    raw_path,
    search_hits,
    store_thread,
    write_index,
    write_manifest,
)
from lkml_review.models import ExtractionSpec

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


@respx.mock
def test_fetch_dedups_threads_and_ranks_by_last_date(tmp_path):
    # Two hits belong to ONE thread; one hit to another. Each thread fetched once.
    feed = _feed(
        [
            ("a1@x", "2024-01-15T00:00:00Z"),
            ("a2@x", "2024-01-16T00:00:00Z"),
            ("b1@x", "2024-01-10T00:00:00Z"),
        ]
    )
    respx.get(f"{BASE}/linux-mm/", params__contains={"x": "A"}).respond(text=feed)
    thread_a = (
        b"From x\nMessage-ID: <a1@x>\nDate: Mon, 15 Jan 2024 00:00:00 +0000\n\np\n"
        b"\nFrom x\nMessage-ID: <a2@x>\nIn-Reply-To: <a1@x>\n"
        b"Date: Tue, 16 Jan 2024 00:00:00 +0000\n\nr\n"
    )
    thread_b = b"From x\nMessage-ID: <b1@x>\nDate: Wed, 10 Jan 2024 00:00:00 +0000\n\np\n"
    respx.get(f"{BASE}/linux-mm/a1@x/t.mbox.gz").respond(content=gzip.compress(thread_a))
    respx.get(f"{BASE}/linux-mm/b1@x/t.mbox.gz").respond(content=gzip.compress(thread_b))
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/x*",), max_threads=10)
    now = datetime(2024, 2, 1, tzinfo=UTC)
    with httpx.Client() as client:
        result = fetch_candidates(client, BASE, tmp_path, spec, "dfn:x", now=now)
    # a2 was never fetched separately (covered by thread a); ranked newest-first.
    assert [t.root_msgid for t in result.threads] == ["a1@x", "b1@x"]


def test_write_manifest_lists_selected_threads(tmp_path):
    write_manifest(tmp_path, ["a1@x", "b1@x"])
    data = json.loads((tmp_path / "manifest.json").read_text())
    assert data["threads"] == ["a1@x", "b1@x"]


@respx.mock
def test_second_run_reuses_cache_for_nonroot_hit(tmp_path):
    # Only the REPLY (a2@x, non-root) matches the search both runs.
    feed = _feed([("a2@x", "2024-01-16T00:00:00Z")])
    respx.get(f"{BASE}/linux-mm/", params__contains={"x": "A"}).respond(text=feed)
    thread_a = (
        b"From x\nMessage-ID: <a1@x>\nDate: Mon, 15 Jan 2024 00:00:00 +0000\n\np\n"
        b"\nFrom x\nMessage-ID: <a2@x>\nIn-Reply-To: <a1@x>\n"
        b"Date: Tue, 16 Jan 2024 00:00:00 +0000\n\nr\n"
    )
    dl = respx.get(f"{BASE}/linux-mm/a2@x/t.mbox.gz").respond(content=gzip.compress(thread_a))
    spec = ExtractionSpec(
        list_name="linux-mm", path_globs=("mm/x*",), max_threads=10, refresh_days=14
    )
    now = datetime(2024, 6, 1, tzinfo=UTC)  # far outside the refresh window
    with httpx.Client() as client:
        fetch_candidates(client, BASE, tmp_path, spec, "dfn:x", now=now)
        fetch_candidates(client, BASE, tmp_path, spec, "dfn:x", now=now)
    assert dl.call_count == 1  # second run reused the cache — no re-download


@respx.mock
def test_search_retries_on_429_then_succeeds():
    route = respx.get(f"{BASE}/linux-mm/")
    route.side_effect = [
        httpx.Response(429),
        httpx.Response(200, text=_feed([("m@x", "2024-01-01T00:00:00Z")])),
    ]
    with httpx.Client() as client:
        hits = search_hits(client, BASE, "linux-mm", "dfn:x", max_hits=2000)
    assert hits == [("m@x", "2024-01-01T00:00:00Z")]
    assert route.call_count == 2


@respx.mock
def test_search_raises_after_exhausting_retries():
    route = respx.get(f"{BASE}/linux-mm/")
    route.side_effect = [httpx.Response(503), httpx.Response(503), httpx.Response(503)]
    with httpx.Client() as client, pytest.raises(httpx.HTTPStatusError):
        search_hits(client, BASE, "linux-mm", "dfn:x", max_hits=2000)
    assert route.call_count == 3


@respx.mock
def test_download_failure_is_counted(tmp_path):
    respx.get(f"{BASE}/linux-mm/", params__contains={"x": "A"}).respond(
        text=_feed([("a@x", "2024-01-01T00:00:00Z")])
    )
    respx.get(f"{BASE}/linux-mm/a@x/t.mbox.gz").mock(
        side_effect=[httpx.Response(500), httpx.Response(500), httpx.Response(500)]
    )
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/x*",), max_threads=5)
    now = datetime(2024, 2, 1, tzinfo=UTC)
    with httpx.Client() as client:
        result = fetch_candidates(client, BASE, tmp_path, spec, "dfn:x", now=now)
    assert result.threads == []
    assert result.failed == 1


@respx.mock
def test_ranking_uses_true_instant_across_offsets(tmp_path):
    feed = _feed([("p@x", "x"), ("q@x", "x")])
    respx.get(f"{BASE}/linux-mm/", params__contains={"x": "A"}).respond(text=feed)
    tp = b"From x\nMessage-ID: <p@x>\nDate: Mon, 15 Jan 2024 12:00:00 +0000\n\np\n"
    tq = b"From x\nMessage-ID: <q@x>\nDate: Mon, 15 Jan 2024 10:00:00 -0500\n\nq\n"  # 15:00 UTC
    respx.get(f"{BASE}/linux-mm/p@x/t.mbox.gz").respond(content=gzip.compress(tp))
    respx.get(f"{BASE}/linux-mm/q@x/t.mbox.gz").respond(content=gzip.compress(tq))
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/x*",), max_threads=10)
    now = datetime(2024, 2, 1, tzinfo=UTC)
    with httpx.Client() as client:
        result = fetch_candidates(client, BASE, tmp_path, spec, "dfn:x", now=now)
    assert [t.root_msgid for t in result.threads] == ["q@x", "p@x"]  # q is truly newer
