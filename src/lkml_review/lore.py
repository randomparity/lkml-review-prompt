import gzip
import hashlib
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

import httpx
from defusedxml import ElementTree  # hardened against XXE / billion-laughs

from lkml_review.errors import BreadthExceeded

_ATOM = "{http://www.w3.org/2005/Atom}"
_PAGE = 200
USER_AGENT = "lkml-review/0.1 (+https://lore.kernel.org tooling; contact via repo)"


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
        resp = client.get(
            f"{base_url}/{list_name}/",
            params={"q": query, "x": "A", "o": str(offset)},
            headers={"User-Agent": USER_AGENT},
        )
        resp.raise_for_status()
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
    resp = client.get(url, headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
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
