import gzip
import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import quote, unquote

import httpx
from defusedxml import ElementTree  # hardened against XXE / billion-laughs

from lkml_review.dates import parse_date
from lkml_review.errors import BreadthExceeded
from lkml_review.models import ExtractionSpec, Thread
from lkml_review.parser import build_thread, parse_mbox

_ATOM = "{http://www.w3.org/2005/Atom}"
_PAGE = 200
USER_AGENT = "lkml-review/0.1 (+https://lore.kernel.org tooling; contact via repo)"

_RETRY_STATUSES = {429, 500, 502, 503, 504}
_MAX_ATTEMPTS = 3
_BACKOFF_BASE = 0.5
_POLITE_DELAY = 0.5
_SLEEP = time.sleep  # indirection so tests can patch it out


class FetchResult(NamedTuple):
    threads: list[Thread]
    failed: int


def _retry_delay(resp: httpx.Response, attempt: int) -> float:
    retry_after = resp.headers.get("Retry-After", "")
    if retry_after.isdigit():
        return float(retry_after)
    return _BACKOFF_BASE * (2**attempt)


def _get(client: httpx.Client, url: str, params: dict[str, str] | None = None) -> httpx.Response:
    """GET with retry+backoff on 429/5xx; raises HTTPStatusError after retries."""
    headers = {"User-Agent": USER_AGENT}
    resp = client.get(url, params=params, headers=headers)
    for attempt in range(_MAX_ATTEMPTS - 1):
        if resp.status_code not in _RETRY_STATUSES:
            break
        _SLEEP(_retry_delay(resp, attempt))
        resp = client.get(url, params=params, headers=headers)
    resp.raise_for_status()
    return resp


def _msgid_from_href(href: str, list_name: str) -> str:
    marker = f"/{list_name}/"
    tail = href.split(marker, 1)[-1].rstrip("/")
    return unquote(tail)


def _parse_feed(xml: str, list_name: str) -> list[tuple[str, str]]:
    root = ElementTree.fromstring(xml)
    hits = []
    for entry in root.findall(f"{_ATOM}entry"):
        link = entry.find(f"{_ATOM}link")
        updated = entry.findtext(f"{_ATOM}updated", default="")
        if link is not None and link.get("href"):
            hits.append((_msgid_from_href(link.get("href", ""), list_name), updated))
    return hits


def search_hits(
    client: httpx.Client, base_url: str, list_name: str, query: str, max_hits: int
) -> list[tuple[str, str]]:
    """Walk the Atom search feed page by page, returning [(msgid, iso_date)].

    Raises BreadthExceeded if the cumulative hit count would exceed max_hits.
    """
    hits: list[tuple[str, str]] = []
    offset = 0
    while True:
        resp = _get(client, f"{base_url}/{list_name}/", {"q": query, "x": "A", "o": str(offset)})
        page = _parse_feed(resp.text, list_name)
        hits.extend(page)
        if len(hits) > max_hits:
            raise BreadthExceeded(
                f"query matched >{max_hits} messages (max_hits={max_hits}); "
                "narrow the profile or raise --max-hits"
            )
        if len(page) < _PAGE:
            return hits
        offset += _PAGE


def thread_hash(root_msgid: str) -> str:
    return hashlib.sha256(root_msgid.encode()).hexdigest()


def raw_path(workdir: Path, root_msgid: str) -> Path:
    return workdir / "raw" / f"{thread_hash(root_msgid)}.mbox"


def download_thread(client: httpx.Client, base_url: str, list_name: str, msgid: str) -> bytes:
    """Download a thread's gzipped mbox and return the decompressed bytes."""
    url = f"{base_url}/{list_name}/{quote(msgid)}/t.mbox.gz"
    resp = _get(client, url)
    return gzip.decompress(resp.content)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def store_thread(workdir: Path, root_msgid: str, mbox_bytes: bytes) -> Path:
    """Write a thread's raw mbox atomically, named by sha256 of the root msgid."""
    path = raw_path(workdir, root_msgid)
    _atomic_write(path, mbox_bytes)
    return path


def write_index(workdir: Path, index: dict[str, dict[str, Any]]) -> None:
    """Persist index.json atomically (hash → {msgid, last_date, fetched_at})."""
    _atomic_write(workdir / "index.json", json.dumps(index, indent=2).encode())


def read_index(workdir: Path) -> dict[str, dict[str, Any]]:
    path = workdir / "index.json"
    return json.loads(path.read_text()) if path.exists() else {}


def write_manifest(workdir: Path, root_msgids: list[str]) -> None:
    """Persist the per-run corpus membership list atomically."""
    _atomic_write(
        workdir / "manifest.json",
        json.dumps({"threads": root_msgids}, indent=2).encode(),
    )


def read_manifest(workdir: Path) -> list[str]:
    path = workdir / "manifest.json"
    return json.loads(path.read_text())["threads"] if path.exists() else []


def _last_date(thread: Thread) -> str:
    oldest = datetime.min.replace(tzinfo=UTC)
    latest = max(thread.messages, key=lambda m: parse_date(m.date) or oldest, default=None)
    return latest.date if latest else ""


def _within_window(last_date: str, now: datetime, days: int) -> bool:
    dt = parse_date(last_date)
    if dt is None:
        return False  # unknown date: treat as old → reuse the cached copy
    return now - dt <= timedelta(days=days)


def _last_instant(thread: Thread) -> datetime:
    return parse_date(_last_date(thread)) or datetime.min.replace(tzinfo=UTC)


def _load_or_download(
    client: httpx.Client,
    base_url: str,
    workdir: Path,
    spec: ExtractionSpec,
    msgid: str,
    index: dict[str, dict[str, Any]],
    now: datetime,
    refresh: bool,
) -> tuple[Thread | None, bool]:
    """Reuse a cached thread unless missing or inside the refresh window.

    The index records every member msgid (hashed) → the thread's ROOT msgid, so
    a thread reached via a non-root hit still resolves its cached file.

    Returns (thread, did_download): thread is None on download failure; did_download
    is True only when an actual HTTP download occurred (not a cache hit).
    """
    entry = index.get(thread_hash(msgid))
    fresh_enough = (
        not refresh
        and entry is not None
        and raw_path(workdir, entry["msgid"]).exists()
        and not _within_window(entry.get("last_date", ""), now, spec.refresh_days)
    )
    if fresh_enough:
        thread = build_thread(parse_mbox(raw_path(workdir, entry["msgid"]).read_bytes()))
        downloaded = False
    else:
        try:
            data = download_thread(client, base_url, spec.list_name, msgid)
        except httpx.HTTPError:
            return None, False
        thread = build_thread(parse_mbox(data))
        store_thread(workdir, thread.root_msgid, data)
        downloaded = True
    last = _last_date(thread)
    fetched = now.isoformat()
    for m in thread.messages:
        index[thread_hash(m.msgid)] = {
            "msgid": thread.root_msgid,
            "last_date": last,
            "fetched_at": fetched,
        }
    return thread, downloaded


def fetch_candidates(
    client: httpx.Client,
    base_url: str,
    workdir: Path,
    spec: ExtractionSpec,
    query: str,
    now: datetime,
    refresh: bool = False,
) -> FetchResult:
    """Search, dedup hits to threads (each downloaded once), rank by true
    last-message date, keep top max_threads, persist raw + index + manifest.
    """
    hits = search_hits(client, base_url, spec.list_name, query, spec.max_hits)
    index = read_index(workdir)
    covered: set[str] = set()
    candidates: list[Thread] = []
    failed = 0

    for msgid, _ in hits:
        if msgid in covered:
            continue
        thread, downloaded = _load_or_download(
            client, base_url, workdir, spec, msgid, index, now, refresh
        )
        if thread is None:
            failed += 1
            continue
        covered.update(m.msgid for m in thread.messages)
        candidates.append(thread)
        if downloaded:
            _SLEEP(_POLITE_DELAY)

    candidates.sort(key=_last_instant, reverse=True)
    selected = candidates[: spec.max_threads]
    write_index(workdir, index)
    write_manifest(workdir, [t.root_msgid for t in selected])
    return FetchResult(threads=selected, failed=failed)
