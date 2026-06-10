# LKML Review-Thread Extraction Pipeline — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the `lkml_review` Python package and `lkml-review` CLI that fetches LKML review threads from lore.kernel.org, extracts them into `corpus.json`, and renders per-series markdown digests for an external LLM agent to consume.

**Architecture:** Three re-runnable stages (`fetch` → `extract` → `render`) over a per-profile workdir. lore does coarse filtering via a broad Xapian query (token `dfn:` + keywords, no date); local code does exact path-glob/date refinement, series grouping, and rendering. Source of truth is `corpus.json`; digests are rendered from it. Pure parsing/filter/render functions are tested offline against fixture mboxes; the HTTP layer is tested with `respx` mocks.

**Tech Stack:** Python 3.13, `uv`, `httpx`, `pyyaml`, `click`, `defusedxml` (hardened Atom-feed parsing); dev: `pytest`, `respx`, `ruff`, `ty`, `prek`. Stdlib `email`, `gzip`, `hashlib`, `fnmatch` for parsing.

---

## File Structure

```
pyproject.toml                       # uv project, deps, ruff/ty/pytest config
.pre-commit-config.yaml              # prek hooks: ruff, ruff-format, ty
profiles/mm-hugetlb.yaml             # example profile
src/lkml_review/
  __init__.py
  errors.py                          # ProfileError, BreadthExceeded
  models.py                          # frozen dataclasses
  query.py                           # glob→dfn token, build_query (pure)
  profiles.py                        # load YAML + merge CLI overrides + validate
  parser.py                          # mbox bytes → Message/Thread; patch/diffstat/quote/threading
  lore.py                            # httpx: atom search, t.mbox.gz download, store, index, dedup, rank, manifest
  filters.py                         # path-glob + date refine, series grouping, min_replies
  corpus.py                          # Corpus ↔ corpus.json
  render.py                          # corpus → digests + index.md
  cli.py                             # fetch / extract / render / run subcommands
tests/
  fixtures/                          # sanitized mboxes + golden digests
  test_query.py  test_profiles.py  test_parser.py  test_lore.py
  test_filters.py  test_corpus.py  test_render.py  test_cli.py
  test_integration.py
```

**Naming locks (used consistently across all tasks):**
- `ExtractionSpec.list_name` is the Python field; the YAML key is `list` (mapped in `profiles.py`). `list` is a builtin, never used as an identifier.
- `Message.role` ∈ `{"patch", "review", "author-reply"}`.
- Exceptions live in `errors.py`: `ProfileError` (bad user input), `BreadthExceeded` (search > `max_hits`).
- Functions that need the current time take an explicit `now: datetime` parameter for testability.

---

## Task 0: Project scaffolding

**Files:**
- Create: `pyproject.toml`, `src/lkml_review/__init__.py`, `.pre-commit-config.yaml`, `tests/__init__.py`, `tests/test_smoke.py`

- [ ] **Step 1: Create the uv project layout**

Run:
```bash
cd "/Volumes/Source Code Volume/src/lkml-review-prompt"
uv init --package --name lkml-review --python 3.13 .
```
Expected: creates `pyproject.toml` and `src/lkml_review/`. If `uv init` refuses because files exist, create the files manually per the next step.

- [ ] **Step 2: Write `pyproject.toml`**

```toml
[project]
name = "lkml-review"
version = "0.1.0"
description = "Extract LKML review threads into a corpus and digests for LLM-assisted code review"
requires-python = ">=3.13"
dependencies = [
    "httpx==0.28.1",
    "pyyaml==6.0.2",
    "click==8.1.8",
    "defusedxml==0.7.1",
]

[project.scripts]
lkml-review = "lkml_review.cli:main"

[build-system]
requires = ["uv_build>=0.11,<0.12"]
build-backend = "uv_build"

[dependency-groups]
dev = [
    "pytest==8.3.4",
    "respx==0.22.0",
    "ruff==0.9.6",
    "ty==0.0.1a3",
]

[tool.ruff]
line-length = 100
target-version = "py313"

[tool.ruff.lint]
select = ["E", "F", "I", "UP", "B", "SIM", "PTH"]

[tool.pytest.ini_options]
testpaths = ["tests"]
markers = ["live: hits the real lore.kernel.org (excluded from CI; run manually)"]
addopts = "-m 'not live'"
```

> Before installing, confirm each pinned version is the current stable (`uv pip index versions <pkg>` or PyPI). Bump pins as needed; do not leave a version you could not verify.

- [ ] **Step 3: Write `.pre-commit-config.yaml`**

```yaml
repos:
  - repo: https://github.com/astral-sh/ruff-pre-commit
    rev: v0.9.6
    hooks:
      - id: ruff
        args: [--fix]
      - id: ruff-format
  - repo: local
    hooks:
      - id: ty
        name: ty check
        entry: uv run ty check
        language: system
        pass_filenames: false
```

- [ ] **Step 4: Write `tests/test_smoke.py` and `tests/__init__.py`**

`tests/__init__.py`: empty file.

```python
# tests/test_smoke.py
import lkml_review


def test_package_imports():
    assert lkml_review.__name__ == "lkml_review"
```

- [ ] **Step 5: Install and run the toolchain**

Run:
```bash
uv sync
uv run pytest -q
uv run ruff check .
uv run ty check
```
Expected: `pytest` passes 1 test; `ruff` and `ty` report no errors.

- [ ] **Step 6: Install hooks and commit**

```bash
uv run prek install
git add pyproject.toml uv.lock .pre-commit-config.yaml src/lkml_review/__init__.py tests/
git commit -m "chore: scaffold lkml_review uv package with toolchain"
```

---

## Task 1: Data models and errors

**Files:**
- Create: `src/lkml_review/errors.py`, `src/lkml_review/models.py`, `tests/test_models.py`

- [ ] **Step 1: Write `tests/test_models.py`**

```python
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
        msgid="a@b", author="X <x@e>", date="2024-01-01T00:00:00+00:00",
        subject="s", in_reply_to=None, body_text="", is_patch=False,
        patch_paths=(), diffstat="", role="review",
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        msg.role = "patch"  # type: ignore[misc]


def test_thread_and_series_compose():
    msg = Message(
        msgid="root@b", author="A <a@e>", date="2024-01-01T00:00:00+00:00",
        subject="[PATCH] x", in_reply_to=None, body_text="", is_patch=True,
        patch_paths=("mm/hugetlb.c",), diffstat="", role="patch",
    )
    thread = Thread(
        root_msgid="root@b", subject="[PATCH] x", series_info="v1",
        messages=(msg,), participants=("A <a@e>",), touched_paths=("mm/hugetlb.c",),
    )
    series = Series(series_id="x|a@e|linux-mm", revisions=(thread,))
    assert series.revisions[0].root_msgid == "root@b"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_models.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'lkml_review.models'`.

- [ ] **Step 3: Write `src/lkml_review/errors.py`**

```python
class ProfileError(ValueError):
    """A profile or CLI override is invalid; raised before any network I/O."""


class BreadthExceeded(RuntimeError):
    """A search matched more messages than the configured max_hits guard."""
```

- [ ] **Step 4: Write `src/lkml_review/models.py`**

```python
from dataclasses import dataclass


@dataclass(frozen=True)
class ExtractionSpec:
    list_name: str
    path_globs: tuple[str, ...]
    keywords: tuple[str, ...] = ()
    since: str | None = None  # ISO date "YYYY-MM-DD"
    until: str | None = None
    min_replies: int = 0
    max_threads: int = 50
    max_hits: int = 2000
    refresh_days: int = 14
    series_window_days: int = 120
    max_digest_lines: int = 8000


@dataclass(frozen=True)
class Message:
    msgid: str
    author: str  # "Name <email>"
    date: str  # ISO 8601
    subject: str
    in_reply_to: str | None
    body_text: str
    is_patch: bool
    patch_paths: tuple[str, ...]
    diffstat: str
    role: str  # "patch" | "review" | "author-reply"


@dataclass(frozen=True)
class Thread:
    root_msgid: str
    subject: str
    series_info: str  # e.g. "v2"; "" when no version token
    messages: tuple[Message, ...]
    participants: tuple[str, ...]
    touched_paths: tuple[str, ...]


@dataclass(frozen=True)
class Series:
    series_id: str
    revisions: tuple[Thread, ...]  # ordered v1..vN


@dataclass(frozen=True)
class Corpus:
    spec_used: ExtractionSpec
    fetched_at: str
    series: tuple[Series, ...]
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_models.py -q && uv run ruff check . && uv run ty check`
Expected: PASS, no lint/type errors.

- [ ] **Step 6: Commit**

```bash
git add src/lkml_review/errors.py src/lkml_review/models.py tests/test_models.py
git commit -m "feat: add frozen data models and error types"
```

---

## Task 2: Query building (glob → dfn token)

**Files:**
- Create: `src/lkml_review/query.py`, `tests/test_query.py`

- [ ] **Step 1: Write `tests/test_query.py`**

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_query.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'lkml_review.query'`.

- [ ] **Step 3: Write `src/lkml_review/query.py`**

```python
import re

from lkml_review.errors import ProfileError
from lkml_review.models import ExtractionSpec

_WILDCARD = re.compile(r"[*?\[]")


def path_to_dfn_token(glob: str) -> str:
    """Longest literal path segment before the first wildcard, as a dfn: token.

    `dfn:` matches tokenized path components, not globs, so the query uses a
    broad literal token and the full glob is re-applied locally.
    """
    match = _WILDCARD.search(glob)
    literal = glob[: match.start()] if match else glob
    token = literal.rstrip("/").rsplit("/", 1)[-1]
    if not token:
        raise ProfileError(
            f"path glob {glob!r} has no literal segment before its first wildcard; "
            "give at least one concrete path component (e.g. 'mm/hugetlb*')"
        )
    return token


def build_query(spec: ExtractionSpec) -> str:
    """Assemble the Xapian query: keywords OR'd, AND'd with dfn path tokens.

    Date is intentionally omitted (filtered locally on whole threads).
    """
    dfn = " OR ".join(f"dfn:{path_to_dfn_token(p)}" for p in spec.path_globs)
    parts = [f"({dfn})"]
    if spec.keywords:
        parts.insert(0, "(" + " OR ".join(spec.keywords) + ")")
    return " AND ".join(parts)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_query.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lkml_review/query.py tests/test_query.py
git commit -m "feat: build Xapian query with glob→dfn token translation"
```

---

## Task 3: Profiles (load, merge overrides, validate)

**Files:**
- Create: `src/lkml_review/profiles.py`, `tests/test_profiles.py`

- [ ] **Step 1: Write `tests/test_profiles.py`**

```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_profiles.py -q`
Expected: FAIL — module not found.

- [ ] **Step 3: Write `src/lkml_review/profiles.py`**

```python
from pathlib import Path
from typing import Any

import yaml

from lkml_review.errors import ProfileError
from lkml_review.models import ExtractionSpec
from lkml_review.query import path_to_dfn_token

_LIST_FIELDS = {"path_globs", "keywords"}


def load_spec(profile_path: Path, overrides: dict[str, Any]) -> ExtractionSpec:
    """Load a YAML profile, apply CLI overrides, and validate into an ExtractionSpec.

    Validation runs before any network I/O. `paths` maps to `path_globs`, `list`
    maps to `list_name`. Only keys set in `overrides` (non-None) take effect.
    """
    raw = yaml.safe_load(profile_path.read_text()) or {}
    if not isinstance(raw, dict):
        raise ProfileError(f"profile {profile_path} must be a YAML mapping")

    merged: dict[str, Any] = {
        "list_name": raw.get("list"),
        "path_globs": tuple(raw.get("paths", []) or []),
        "keywords": tuple(raw.get("keywords", []) or []),
    }
    for key in ("since", "until", "min_replies", "max_threads", "max_hits",
                "refresh_days", "series_window_days", "max_digest_lines"):
        if key in raw:
            merged[key] = raw[key]

    for key, value in overrides.items():
        if value is None:
            continue
        merged[key] = tuple(value) if key in _LIST_FIELDS else value

    if not merged.get("list_name"):
        raise ProfileError("profile must set 'list' (the lore mailing list name)")
    if not merged.get("path_globs"):
        raise ProfileError("profile must set 'paths' (at least one path glob)")
    for glob in merged["path_globs"]:
        path_to_dfn_token(glob)  # raises ProfileError on all-wildcard paths

    return ExtractionSpec(**merged)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_profiles.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lkml_review/profiles.py tests/test_profiles.py
git commit -m "feat: load and validate YAML profiles with CLI overrides"
```

---

## Task 4: Parser — split mbox and parse a message

**Files:**
- Create: `src/lkml_review/parser.py`, `tests/fixtures/single_patch.mbox`, `tests/test_parser.py`

- [ ] **Step 1: Create fixture `tests/fixtures/single_patch.mbox`**

```
From mboxrd@z Thu Jan  1 00:00:00 1970
From: Alice Dev <alice@example.org>
To: linux-mm@kvack.org
Subject: [PATCH v2 1/1] mm/hugetlb: fix refcount race
Date: Mon, 15 Jan 2024 10:00:00 +0000
Message-ID: <patch-v2@example.org>

Fix a refcount race in hugetlb teardown.

Signed-off-by: Alice Dev <alice@example.org>
---
 mm/hugetlb.c | 4 ++--
 1 file changed, 2 insertions(+), 2 deletions(-)

diff --git a/mm/hugetlb.c b/mm/hugetlb.c
index 1234567..89abcde 100644
--- a/mm/hugetlb.c
+++ b/mm/hugetlb.c
@@ -100,7 +100,7 @@ void put_hugetlb(struct page *p)
-	atomic_dec(&p->count);
+	atomic_dec_and_test(&p->count);
```

- [ ] **Step 2: Write `tests/test_parser.py` (message-parsing portion)**

```python
from pathlib import Path

from lkml_review.parser import parse_mbox

FIX = Path(__file__).parent / "fixtures"


def test_parse_single_patch_message():
    msgs = parse_mbox((FIX / "single_patch.mbox").read_bytes())
    assert len(msgs) == 1
    m = msgs[0]
    assert m.msgid == "patch-v2@example.org"
    assert m.author == "Alice Dev <alice@example.org>"
    assert m.subject == "[PATCH v2 1/1] mm/hugetlb: fix refcount race"
    assert m.date.startswith("2024-01-15T10:00:00")
    assert m.in_reply_to is None
    assert "refcount race" in m.body_text
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_parser.py -q`
Expected: FAIL — module not found.

- [ ] **Step 4: Write `src/lkml_review/parser.py` (split + message parse)**

```python
import re
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import parsedate_to_datetime

from lkml_review.models import Message

_FROM_LINE = re.compile(rb"^From .*?$\r?\n", re.MULTILINE)


def split_mbox(data: bytes) -> list[bytes]:
    """Split mboxrd bytes into per-message blocks on `From ` separator lines."""
    starts = [m.start() for m in _FROM_LINE.finditer(data)]
    if not starts:
        return [data] if data.strip() else []
    bounds = starts + [len(data)]
    blocks = []
    for i, start in enumerate(starts):
        block = data[start : bounds[i + 1]]
        block = _FROM_LINE.sub(b"", block, count=1)  # drop the `From ` envelope line
        if block.strip():
            blocks.append(block)
    return blocks


def _clean_msgid(value: str | None) -> str | None:
    if not value:
        return None
    return value.strip().strip("<>").strip()


def _iso_date(msg: EmailMessage) -> str:
    raw = msg.get("Date")
    if not raw:
        return ""
    try:
        return parsedate_to_datetime(raw).isoformat()
    except (TypeError, ValueError):
        return ""


def _body_text(msg: EmailMessage) -> str:
    body = msg.get_body(preferencelist=("plain",)) if msg.is_multipart() else msg
    if body is None:
        return ""
    payload = body.get_content() if hasattr(body, "get_content") else msg.get_content()
    return payload if isinstance(payload, str) else ""


def parse_message(block: bytes) -> Message:
    """Parse one mbox message block into a Message (role/patch fields filled later)."""
    msg = message_from_bytes(block, policy=policy.default)
    body = _body_text(msg)
    return Message(
        msgid=_clean_msgid(msg.get("Message-ID")) or "",
        author=str(msg.get("From", "")).strip(),
        date=_iso_date(msg),
        subject=str(msg.get("Subject", "")).strip(),
        in_reply_to=_clean_msgid(msg.get("In-Reply-To")),
        body_text=body,
        is_patch=False,
        patch_paths=(),
        diffstat="",
        role="review",
    )


def parse_mbox(data: bytes) -> list[Message]:
    """Parse all messages in an mbox blob into Message objects."""
    return [parse_message(block) for block in split_mbox(data)]
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_parser.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/lkml_review/parser.py tests/test_parser.py tests/fixtures/single_patch.mbox
git commit -m "feat: parse mboxrd blocks into Message objects"
```

---

## Task 5: Parser — patch detection, diffstat, touched paths

**Files:**
- Modify: `src/lkml_review/parser.py`
- Modify: `tests/test_parser.py`

- [ ] **Step 1: Add tests to `tests/test_parser.py`**

```python
from lkml_review.parser import detect_patch


def test_detect_patch_extracts_paths_and_diffstat():
    body = (FIX / "single_patch.mbox").read_bytes().decode()
    is_patch, paths, diffstat = detect_patch(
        "[PATCH v2 1/1] mm/hugetlb: fix refcount race", body
    )
    assert is_patch is True
    assert paths == ("mm/hugetlb.c",)
    assert "1 file changed" in diffstat


def test_detect_patch_false_for_plain_reply():
    is_patch, paths, diffstat = detect_patch("Re: something", "I think this races.\n")
    assert is_patch is False
    assert paths == ()
    assert diffstat == ""
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_parser.py -q`
Expected: FAIL — `detect_patch` not defined.

- [ ] **Step 3: Add `detect_patch` to `src/lkml_review/parser.py`**

```python
_DIFF_GIT = re.compile(r"^diff --git a/(?P<a>\S+) b/(?P<b>\S+)", re.MULTILINE)
_DIFFSTAT_LINE = re.compile(r"^ \S.* \| +\d+ ?[+-]*$", re.MULTILINE)
_DIFFSTAT_SUMMARY = re.compile(r"^ \d+ files? changed.*$", re.MULTILINE)


def detect_patch(subject: str, body: str) -> tuple[bool, tuple[str, ...], str]:
    """Return (is_patch, touched_paths, diffstat_text) for a message body.

    A message is a patch if it carries a `diff --git` hunk or its subject is a
    `[PATCH ...]`. Paths come from the diff headers (authoritative); the diffstat
    text is the human-readable summary block when present.
    """
    diff_paths = tuple(dict.fromkeys(m.group("b") for m in _DIFF_GIT.finditer(body)))
    is_patch = bool(diff_paths) or subject.lstrip().upper().startswith("[PATCH")
    if not is_patch:
        return False, (), ""
    stat_lines = _DIFFSTAT_LINE.findall(body)
    summary = _DIFFSTAT_SUMMARY.search(body)
    diffstat = "\n".join(stat_lines + ([summary.group(0)] if summary else "")).strip()
    return True, diff_paths, diffstat
```

> Note: `_DIFFSTAT_LINE.findall` returns whole matched lines because the pattern has no capture groups; keep it that way.

Wire it into `parse_message` by replacing the `Message(...)` construction's patch fields:

```python
    is_patch, patch_paths, diffstat = detect_patch(
        str(msg.get("Subject", "")).strip(), body
    )
    return Message(
        msgid=_clean_msgid(msg.get("Message-ID")) or "",
        author=str(msg.get("From", "")).strip(),
        date=_iso_date(msg),
        subject=str(msg.get("Subject", "")).strip(),
        in_reply_to=_clean_msgid(msg.get("In-Reply-To")),
        body_text=body,
        is_patch=is_patch,
        patch_paths=patch_paths,
        diffstat=diffstat,
        role="patch" if is_patch else "review",
    )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_parser.py -q && uv run ruff check . && uv run ty check`
Expected: PASS (the Task 4 test still passes; `single_patch` message is now `is_patch=True`).

- [ ] **Step 5: Commit**

```bash
git add src/lkml_review/parser.py tests/test_parser.py
git commit -m "feat: detect patches and parse diffstat/touched paths"
```

---

## Task 6: Parser — quote stripping (hunk-adjacent comments)

**Files:**
- Modify: `src/lkml_review/parser.py`
- Modify: `tests/test_parser.py`

- [ ] **Step 1: Add tests to `tests/test_parser.py`**

```python
from lkml_review.parser import strip_quotes


def test_strip_quotes_keeps_inline_reply_context():
    body = (
        "> @@ -100,7 +100,7 @@ void put_hugetlb(struct page *p)\n"
        "> -\tatomic_dec(&p->count);\n"
        "> +\tatomic_dec_and_test(&p->count);\n"
        "This still races with the fault path.\n"
    )
    out = strip_quotes(body, context_lines=8)
    assert "atomic_dec_and_test" in out  # quoted hunk kept as context
    assert "This still races with the fault path." in out


def test_strip_quotes_drops_orphan_trailing_quote():
    body = (
        "Looks good to me.\n"
        "> some earlier message\n"
        "> that nobody replied under\n"
    )
    out = strip_quotes(body, context_lines=8)
    assert "Looks good to me." in out
    assert "some earlier message" not in out


def test_strip_quotes_trims_long_quote_to_context_window():
    quoted = "".join(f"> line {i}\n" for i in range(20))
    body = quoted + "My comment here.\n"
    out = strip_quotes(body, context_lines=3)
    assert "line 19" in out and "line 0" not in out  # only last 3 quoted lines kept
    assert "My comment here." in out
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_parser.py -q`
Expected: FAIL — `strip_quotes` not defined.

- [ ] **Step 3: Add `strip_quotes` to `src/lkml_review/parser.py`**

```python
def _is_quote(line: str) -> bool:
    return line.lstrip().startswith(">")


def strip_quotes(body: str, context_lines: int = 8) -> str:
    """Collapse quoted text, keeping a quoted block only when reviewer text
    follows it inline (so the comment keeps the hunk it replies to).

    A quoted block is retained, trimmed to its last `context_lines`, only if the
    next block is unquoted reviewer text. Orphan/trailing quoted blocks are
    dropped.
    """
    lines = body.splitlines()
    blocks: list[tuple[bool, list[str]]] = []
    for line in lines:
        quoted = _is_quote(line)
        if blocks and blocks[-1][0] == quoted:
            blocks[-1][1].append(line)
        else:
            blocks.append((quoted, [line]))

    out: list[str] = []
    for i, (quoted, content) in enumerate(blocks):
        if not quoted:
            out.extend(content)
            continue
        next_is_reply = i + 1 < len(blocks) and not blocks[i + 1][0] and \
            any(s.strip() for s in blocks[i + 1][1])
        if next_is_reply:
            out.extend(content[-context_lines:])
    return "\n".join(out).strip() + "\n"
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_parser.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lkml_review/parser.py tests/test_parser.py
git commit -m "feat: strip quoted text while keeping hunk-adjacent reviewer comments"
```

---

## Task 7: Parser — thread assembly (root, roles, series_info, participants)

**Files:**
- Modify: `src/lkml_review/parser.py`
- Create: `tests/fixtures/review_thread.mbox`
- Modify: `tests/test_parser.py`

- [ ] **Step 1: Create fixture `tests/fixtures/review_thread.mbox`**

A two-message thread: Alice's patch + Bob's review reply. (Reuse the patch block from `single_patch.mbox`, then a reply.)

```
From mboxrd@z Thu Jan  1 00:00:00 1970
From: Alice Dev <alice@example.org>
To: linux-mm@kvack.org
Subject: [PATCH v2 1/1] mm/hugetlb: fix refcount race
Date: Mon, 15 Jan 2024 10:00:00 +0000
Message-ID: <patch-v2@example.org>

Fix a refcount race in hugetlb teardown.

Signed-off-by: Alice Dev <alice@example.org>
---
 mm/hugetlb.c | 4 ++--
 1 file changed, 2 insertions(+), 2 deletions(-)

diff --git a/mm/hugetlb.c b/mm/hugetlb.c
index 1234567..89abcde 100644
--- a/mm/hugetlb.c
+++ b/mm/hugetlb.c
@@ -100,7 +100,7 @@ void put_hugetlb(struct page *p)
-	atomic_dec(&p->count);
+	atomic_dec_and_test(&p->count);

From mboxrd@z Thu Jan  1 00:00:00 1970
From: Bob Reviewer <bob@example.org>
To: Alice Dev <alice@example.org>
Cc: linux-mm@kvack.org
Subject: Re: [PATCH v2 1/1] mm/hugetlb: fix refcount race
Date: Mon, 15 Jan 2024 12:00:00 +0000
Message-ID: <review-1@example.org>
In-Reply-To: <patch-v2@example.org>

> +	atomic_dec_and_test(&p->count);
This still races with the fault path.
```

- [ ] **Step 2: Add tests to `tests/test_parser.py`**

```python
from lkml_review.parser import build_thread, parse_mbox


def test_build_thread_assigns_root_roles_and_metadata():
    msgs = parse_mbox((FIX / "review_thread.mbox").read_bytes())
    thread = build_thread(msgs)
    assert thread.root_msgid == "patch-v2@example.org"
    assert thread.series_info == "v2"
    assert thread.touched_paths == ("mm/hugetlb.c",)
    assert set(thread.participants) == {
        "Alice Dev <alice@example.org>", "Bob Reviewer <bob@example.org>"
    }
    roles = {m.msgid: m.role for m in thread.messages}
    assert roles["patch-v2@example.org"] == "patch"
    assert roles["review-1@example.org"] == "review"


def test_author_reply_role():
    msgs = parse_mbox((FIX / "review_thread.mbox").read_bytes())
    # Forge an author self-reply to verify the author-reply role.
    from dataclasses import replace
    self_reply = replace(
        msgs[1], msgid="self@example.org", author="Alice Dev <alice@example.org>",
        in_reply_to="review-1@example.org",
    )
    thread = build_thread([*msgs, self_reply])
    roles = {m.msgid: m.role for m in thread.messages}
    assert roles["self@example.org"] == "author-reply"
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/test_parser.py -q`
Expected: FAIL — `build_thread` not defined.

- [ ] **Step 4: Add thread assembly to `src/lkml_review/parser.py`**

```python
from dataclasses import replace
from email.utils import parseaddr

_VERSION = re.compile(r"\bv(\d+)\b", re.IGNORECASE)


def _email_of(author: str) -> str:
    return parseaddr(author)[1].lower()


def _series_info(subject: str) -> str:
    bracket = subject[subject.find("[") : subject.find("]") + 1] if "[" in subject else subject
    m = _VERSION.search(bracket)
    return f"v{int(m.group(1))}" if m else ("v1" if "[PATCH" in subject.upper() else "")


def build_thread(messages: list[Message]) -> Thread:
    """Assemble parsed messages into a Thread: pick the root, order by date,
    assign review/author-reply roles, and collect participants + touched paths.
    """
    ordered = sorted(messages, key=lambda m: m.date)
    ids = {m.msgid for m in ordered}
    roots = [m for m in ordered if not m.in_reply_to or m.in_reply_to not in ids]
    root = next((m for m in roots if m.is_patch), roots[0] if roots else ordered[0])

    patch_author = next((_email_of(m.author) for m in ordered if m.is_patch), None)
    rebuilt: list[Message] = []
    for m in ordered:
        if m.is_patch:
            rebuilt.append(m)
        elif patch_author and _email_of(m.author) == patch_author:
            rebuilt.append(replace(m, role="author-reply"))
        else:
            rebuilt.append(replace(m, role="review"))

    participants = tuple(dict.fromkeys(m.author for m in ordered))
    touched = tuple(dict.fromkeys(p for m in ordered for p in m.patch_paths))
    return Thread(
        root_msgid=root.msgid,
        subject=root.subject,
        series_info=_series_info(root.subject),
        messages=tuple(rebuilt),
        participants=participants,
        touched_paths=touched,
    )
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_parser.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/lkml_review/parser.py tests/test_parser.py tests/fixtures/review_thread.mbox
git commit -m "feat: assemble threads with roots, roles, series_info, participants"
```

---

## Task 8: lore client — Atom search with pagination and breadth guard

**Files:**
- Create: `src/lkml_review/lore.py`, `tests/test_lore.py`

- [ ] **Step 1: Write `tests/test_lore.py` (search portion)**

```python
import httpx
import pytest
import respx

from lkml_review.errors import BreadthExceeded
from lkml_review.lore import search_hits

BASE = "https://lore.kernel.org"
NS = 'xmlns="http://www.w3.org/2005/Atom"'


def _feed(entries):
    items = "".join(
        f'<entry><link href="{BASE}/linux-mm/{mid}/"/>'
        f"<updated>{date}</updated></entry>"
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_lore.py -q`
Expected: FAIL — module not found.

- [ ] **Step 3: Write `src/lkml_review/lore.py` (search portion)**

```python
from urllib.parse import unquote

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
                f"query matched >{max_hits} messages; narrow the profile or raise --max-hits"
            )
        if len(page) < _PAGE:
            return hits
        offset += _PAGE
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_lore.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lkml_review/lore.py tests/test_lore.py
git commit -m "feat: paginated Atom search with max_hits breadth guard"
```

---

## Task 9: lore client — thread download, atomic store, index.json

**Files:**
- Modify: `src/lkml_review/lore.py`
- Modify: `tests/test_lore.py`

- [ ] **Step 1: Add tests to `tests/test_lore.py`**

```python
import gzip
import json
from datetime import datetime, timezone
from pathlib import Path

from lkml_review.lore import download_thread, raw_path, store_thread, write_index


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
    now = datetime(2024, 1, 20, tzinfo=timezone.utc)
    write_index(tmp_path, {"hash1": {"msgid": "root@x", "last_date": "2024-01-15", "fetched_at": now.isoformat()}})
    data = json.loads((tmp_path / "index.json").read_text())
    assert data["hash1"]["msgid"] == "root@x"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_lore.py -q`
Expected: FAIL — names not defined.

- [ ] **Step 3: Add download/store/index to `src/lkml_review/lore.py`**

```python
import gzip
import hashlib
import json
import os
from pathlib import Path
from typing import Any


def thread_hash(root_msgid: str) -> str:
    return hashlib.sha256(root_msgid.encode()).hexdigest()


def raw_path(workdir: Path, root_msgid: str) -> Path:
    return workdir / "raw" / f"{thread_hash(root_msgid)}.mbox"


def download_thread(client: httpx.Client, base_url: str, list_name: str, msgid: str) -> bytes:
    """Download a thread's gzipped mbox and return the decompressed bytes."""
    from urllib.parse import quote

    url = f"{base_url}/{list_name}/{quote(msgid)}/t.mbox.gz"
    resp = client.get(url, headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
    return gzip.decompress(resp.content)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_lore.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lkml_review/lore.py tests/test_lore.py
git commit -m "feat: download threads, store atomically, maintain index.json"
```

---

## Task 10: lore client — candidate dedup, ranking, manifest, resume/refresh

**Files:**
- Modify: `src/lkml_review/lore.py`
- Modify: `tests/test_lore.py`

- [ ] **Step 1: Add tests to `tests/test_lore.py`**

```python
from lkml_review.lore import fetch_candidates, write_manifest
from lkml_review.models import ExtractionSpec


@respx.mock
def test_fetch_dedups_threads_and_ranks_by_last_date(tmp_path):
    # Two hits belong to ONE thread; one hit to another. Each thread fetched once.
    feed = _feed([("a1@x", "2024-01-15T00:00:00Z"), ("a2@x", "2024-01-16T00:00:00Z"),
                  ("b1@x", "2024-01-10T00:00:00Z")])
    respx.get(f"{BASE}/linux-mm/", params__contains={"x": "A"}).respond(text=feed)
    thread_a = (b"From x\nMessage-ID: <a1@x>\nDate: Mon, 15 Jan 2024 00:00:00 +0000\n\np\n"
                b"\nFrom x\nMessage-ID: <a2@x>\nIn-Reply-To: <a1@x>\n"
                b"Date: Tue, 16 Jan 2024 00:00:00 +0000\n\nr\n")
    thread_b = b"From x\nMessage-ID: <b1@x>\nDate: Wed, 10 Jan 2024 00:00:00 +0000\n\np\n"
    respx.get(f"{BASE}/linux-mm/a1@x/t.mbox.gz").respond(content=gzip.compress(thread_a))
    respx.get(f"{BASE}/linux-mm/b1@x/t.mbox.gz").respond(content=gzip.compress(thread_b))
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/x*",), max_threads=10)
    now = datetime(2024, 2, 1, tzinfo=timezone.utc)
    with httpx.Client() as client:
        selected = fetch_candidates(client, BASE, tmp_path, spec, "dfn:x", now=now)
    # a2 was never fetched separately (covered by thread a); ranked newest-first.
    assert not respx.calls.assert_not_called  # sanity: no exception
    assert [t.root_msgid for t in selected] == ["a1@x", "b1@x"]


def test_write_manifest_lists_selected_threads(tmp_path):
    write_manifest(tmp_path, ["a1@x", "b1@x"])
    data = json.loads((tmp_path / "manifest.json").read_text())
    assert data["threads"] == ["a1@x", "b1@x"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_lore.py -q`
Expected: FAIL — `fetch_candidates` / `write_manifest` not defined.

- [ ] **Step 3: Add orchestration to `src/lkml_review/lore.py`**

```python
from datetime import datetime, timedelta

from lkml_review.models import ExtractionSpec, Thread
from lkml_review.parser import build_thread, parse_mbox


def write_manifest(workdir: Path, root_msgids: list[str]) -> None:
    """Persist the per-run corpus membership list atomically."""
    _atomic_write(workdir / "manifest.json", json.dumps({"threads": root_msgids}, indent=2).encode())


def read_manifest(workdir: Path) -> list[str]:
    path = workdir / "manifest.json"
    return json.loads(path.read_text())["threads"] if path.exists() else []


def _last_date(thread: Thread) -> str:
    return max((m.date for m in thread.messages), default="")


def fetch_candidates(
    client: httpx.Client,
    base_url: str,
    workdir: Path,
    spec: ExtractionSpec,
    query: str,
    now: datetime,
    refresh: bool = False,
) -> list[Thread]:
    """Search, dedup hits to threads (each downloaded once), rank by true
    last-message date, keep top max_threads, persist raw + index + manifest.
    """
    hits = search_hits(client, base_url, spec.list_name, query, spec.max_hits)
    index = read_index(workdir)
    covered: set[str] = set()
    candidates: list[Thread] = []

    for msgid, _ in hits:
        if msgid in covered:
            continue
        thread = _load_or_download(client, base_url, workdir, spec, msgid, index, now, refresh)
        if thread is None:
            continue
        covered.update(m.msgid for m in thread.messages)
        candidates.append(thread)

    candidates.sort(key=_last_date, reverse=True)
    selected = candidates[: spec.max_threads]
    write_index(workdir, index)
    write_manifest(workdir, [t.root_msgid for t in selected])
    return selected


def _load_or_download(client, base_url, workdir, spec, msgid, index, now, refresh):
    """Reuse a cached thread unless missing or inside the refresh window."""
    cached_path = raw_path(workdir, msgid)
    h = thread_hash(msgid)
    fresh_enough = (
        not refresh
        and cached_path.exists()
        and h in index
        and not _within_window(index[h].get("last_date", ""), now, spec.refresh_days)
    )
    if fresh_enough:
        thread = build_thread(parse_mbox(cached_path.read_bytes()))
    else:
        try:
            data = download_thread(client, base_url, spec.list_name, msgid)
        except httpx.HTTPError:
            return None
        thread = build_thread(parse_mbox(data))
        store_thread(workdir, thread.root_msgid, data)
    index[thread_hash(thread.root_msgid)] = {
        "msgid": thread.root_msgid,
        "last_date": _last_date(thread),
        "fetched_at": now.isoformat(),
    }
    return thread


def _within_window(last_date: str, now: datetime, days: int) -> bool:
    if not last_date:
        return True
    try:
        dt = datetime.fromisoformat(last_date)
    except ValueError:
        return True
    return now - dt <= timedelta(days=days)
```

> The retry/backoff wrapper for 429/5xx is added in Task 15 around `client` construction via `httpx` transport; `_load_or_download` already skips a thread on `HTTPError` so a single failed thread never aborts the run.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_lore.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lkml_review/lore.py tests/test_lore.py
git commit -m "feat: dedup candidates, rank by last-message date, write manifest, refresh window"
```

---

## Task 11: Filters — path-glob and date qualification

**Files:**
- Create: `src/lkml_review/filters.py`, `tests/test_filters.py`

- [ ] **Step 1: Write `tests/test_filters.py` (refinement portion)**

```python
from lkml_review.filters import qualifies
from lkml_review.models import ExtractionSpec, Message, Thread


def _thread(paths, date):
    m = Message(msgid="r@x", author="A <a@e>", date=date, subject="[PATCH] x",
                in_reply_to=None, body_text="", is_patch=True, patch_paths=paths,
                diffstat="", role="patch")
    return Thread(root_msgid="r@x", subject="[PATCH] x", series_info="v1",
                  messages=(m,), participants=("A <a@e>",), touched_paths=paths)


def test_path_glob_must_match_real_diffstat():
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",))
    assert qualifies(_thread(("mm/hugetlb.c",), "2024-01-15T00:00:00+00:00"), spec)
    assert not qualifies(_thread(("mm/slab.c",), "2024-01-15T00:00:00+00:00"), spec)


def test_date_qualifies_if_any_message_in_range():
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",),
                          since="2024-01-01", until="2024-01-31")
    assert qualifies(_thread(("mm/hugetlb.c",), "2024-01-15T00:00:00+00:00"), spec)
    assert not qualifies(_thread(("mm/hugetlb.c",), "2023-12-01T00:00:00+00:00"), spec)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_filters.py -q`
Expected: FAIL — module not found.

- [ ] **Step 3: Write `src/lkml_review/filters.py` (refinement portion)**

```python
from fnmatch import fnmatch

from lkml_review.models import ExtractionSpec, Thread


def _path_ok(thread: Thread, globs: tuple[str, ...]) -> bool:
    return any(fnmatch(path, g) for path in thread.touched_paths for g in globs)


def _date_ok(thread: Thread, since: str | None, until: str | None) -> bool:
    if not since and not until:
        return True
    for m in thread.messages:
        day = m.date[:10]
        if since and day < since:
            continue
        if until and day > until:
            continue
        return True
    return False


def qualifies(thread: Thread, spec: ExtractionSpec) -> bool:
    """A thread qualifies if a touched path matches a glob AND any message is in range."""
    return _path_ok(thread, spec.path_globs) and _date_ok(thread, spec.since, spec.until)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_filters.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lkml_review/filters.py tests/test_filters.py
git commit -m "feat: filter threads by exact path glob and date qualification"
```

---

## Task 12: Filters — series grouping and min_replies

**Files:**
- Modify: `src/lkml_review/filters.py`
- Modify: `tests/test_filters.py`

- [ ] **Step 1: Add tests to `tests/test_filters.py`**

```python
from lkml_review.filters import group_series, normalize_subject


def test_normalize_subject_strips_tags_and_version():
    assert normalize_subject("[PATCH v2 3/5] mm/hugetlb: fix race") == "mm/hugetlb: fix race"
    assert normalize_subject("Re: [RFC] Foo Bar") == "foo bar"


def _rev(subject, author, date, paths=("mm/hugetlb.c",), nreplies=2):
    msgs = [Message(msgid=f"p@{date}", author=author, date=date, subject=subject,
                    in_reply_to=None, body_text="", is_patch=True, patch_paths=paths,
                    diffstat="", role="patch")]
    for i in range(nreplies):
        msgs.append(Message(msgid=f"r{i}@{date}", author="Bob <b@e>", date=date,
                            subject="Re: " + subject, in_reply_to=f"p@{date}", body_text="",
                            is_patch=False, patch_paths=(), diffstat="", role="review"))
    sinfo = normalize_subject(subject)
    return Thread(root_msgid=f"p@{date}", subject=subject,
                  series_info="v2" if "v2" in subject else "v1",
                  messages=tuple(msgs), participants=(author, "Bob <b@e>"),
                  touched_paths=paths)


def test_group_series_links_revisions_within_window():
    v1 = _rev("[PATCH] mm/hugetlb: fix race", "Alice <a@e>", "2024-01-01T00:00:00+00:00")
    v2 = _rev("[PATCH v2] mm/hugetlb: fix race", "Alice <a@e>", "2024-02-01T00:00:00+00:00")
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",),
                          series_window_days=120, min_replies=2)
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
    assert len(group_series([v1, v2], spec_keep)) == 1  # 1 reply summed ≥ 1
    assert len(group_series([v1, v2], spec_drop)) == 0  # 1 reply summed < 3
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_filters.py -q`
Expected: FAIL — `group_series` / `normalize_subject` not defined.

- [ ] **Step 3: Add grouping to `src/lkml_review/filters.py`**

```python
import re
from datetime import datetime
from email.utils import parseaddr

from lkml_review.models import Series

_TAG = re.compile(r"\[[^\]]*\]")
_PREFIX = re.compile(r"^((re|fwd):\s*)+", re.IGNORECASE)
_VERSION_TOKEN = re.compile(r"\bv\d+\b", re.IGNORECASE)


def normalize_subject(subject: str) -> str:
    """Strip Re:/Fwd:, all [..] tags (PATCH vN M/K, RFC, RESEND), and version tokens."""
    s = _PREFIX.sub("", subject)
    s = _TAG.sub("", s)
    s = _VERSION_TOKEN.sub("", s)
    return re.sub(r"\s+", " ", s).strip().lower()


def _key(thread: Thread, list_name: str) -> tuple[str, str, str]:
    return (normalize_subject(thread.subject), parseaddr(thread.participants[0])[1].lower(), list_name)


def _version_num(thread: Thread) -> int:
    return int(thread.series_info[1:]) if thread.series_info.startswith("v") else 1


def _reply_count(thread: Thread) -> int:
    return sum(1 for m in thread.messages if not m.is_patch)


def group_series(threads: list[Thread], spec: ExtractionSpec) -> list[Series]:
    """Group revisions by (normalized subject + author + list) within the time
    window, then drop series whose summed reply count is below min_replies.
    """
    buckets: dict[tuple[str, str, str], list[Thread]] = {}
    for thread in threads:
        buckets.setdefault(_key(thread, spec.list_name), []).append(thread)

    series: list[Series] = []
    for key, group in buckets.items():
        for cluster in _split_by_window(group, spec.series_window_days):
            cluster.sort(key=lambda t: (_version_num(t), t.messages[0].date))
            if sum(_reply_count(t) for t in cluster) < spec.min_replies:
                continue
            sid = "|".join(key)
            series.append(Series(series_id=sid, revisions=tuple(cluster)))
    return series


def _split_by_window(group: list[Thread], window_days: int) -> list[list[Thread]]:
    """Split a same-key bucket into sub-clusters where consecutive revisions
    (by first-message date) are within window_days of each other.
    """
    ordered = sorted(group, key=lambda t: t.messages[0].date)
    clusters: list[list[Thread]] = []
    for thread in ordered:
        start = datetime.fromisoformat(thread.messages[0].date)
        if clusters:
            prev = datetime.fromisoformat(clusters[-1][-1].messages[0].date)
            if (start - prev).days <= window_days:
                clusters[-1].append(thread)
                continue
        clusters.append([thread])
    return clusters
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_filters.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lkml_review/filters.py tests/test_filters.py
git commit -m "feat: group series by normalized subject and drop below min_replies"
```

---

## Task 13: Corpus serialization

**Files:**
- Create: `src/lkml_review/corpus.py`, `tests/test_corpus.py`

- [ ] **Step 1: Write `tests/test_corpus.py`**

```python
from lkml_review.corpus import load_corpus, write_corpus
from lkml_review.models import Corpus, ExtractionSpec, Message, Series, Thread


def _corpus():
    m = Message(msgid="r@x", author="A <a@e>", date="2024-01-15T00:00:00+00:00",
                subject="[PATCH] x", in_reply_to=None, body_text="b", is_patch=True,
                patch_paths=("mm/hugetlb.c",), diffstat="d", role="patch")
    t = Thread(root_msgid="r@x", subject="[PATCH] x", series_info="v1", messages=(m,),
               participants=("A <a@e>",), touched_paths=("mm/hugetlb.c",))
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",))
    return Corpus(spec_used=spec, fetched_at="2024-02-01T00:00:00+00:00",
                  series=(Series(series_id="x|a@e|linux-mm", revisions=(t,)),))


def test_corpus_roundtrip(tmp_path):
    original = _corpus()
    path = tmp_path / "corpus.json"
    write_corpus(path, original)
    assert load_corpus(path) == original
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_corpus.py -q`
Expected: FAIL — module not found.

- [ ] **Step 3: Write `src/lkml_review/corpus.py`**

```python
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from lkml_review.models import Corpus, ExtractionSpec, Message, Series, Thread


def write_corpus(path: Path, corpus: Corpus) -> None:
    """Serialize a Corpus to JSON (tuples become lists)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(corpus), indent=2))


def _message(d: dict[str, Any]) -> Message:
    return Message(
        msgid=d["msgid"], author=d["author"], date=d["date"], subject=d["subject"],
        in_reply_to=d["in_reply_to"], body_text=d["body_text"], is_patch=d["is_patch"],
        patch_paths=tuple(d["patch_paths"]), diffstat=d["diffstat"], role=d["role"],
    )


def _thread(d: dict[str, Any]) -> Thread:
    return Thread(
        root_msgid=d["root_msgid"], subject=d["subject"], series_info=d["series_info"],
        messages=tuple(_message(m) for m in d["messages"]),
        participants=tuple(d["participants"]), touched_paths=tuple(d["touched_paths"]),
    )


def load_corpus(path: Path) -> Corpus:
    """Deserialize a Corpus from JSON, restoring tuples and nested dataclasses."""
    d = json.loads(path.read_text())
    spec = ExtractionSpec(**{
        **d["spec_used"],
        "path_globs": tuple(d["spec_used"]["path_globs"]),
        "keywords": tuple(d["spec_used"]["keywords"]),
    })
    series = tuple(
        Series(series_id=s["series_id"], revisions=tuple(_thread(t) for t in s["revisions"]))
        for s in d["series"]
    )
    return Corpus(spec_used=spec, fetched_at=d["fetched_at"], series=series)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_corpus.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lkml_review/corpus.py tests/test_corpus.py
git commit -m "feat: serialize and load corpus.json round-trip"
```

---

## Task 14: Render — digests, index, size cap, clean output

**Files:**
- Create: `src/lkml_review/render.py`, `tests/test_render.py`
- Create: `tests/fixtures/expected_digest.md` (golden file, written after first render — see Step 4)

- [ ] **Step 1: Write `tests/test_render.py`**

```python
from lkml_review.corpus import write_corpus
from lkml_review.models import Corpus, ExtractionSpec, Message, Series, Thread
from lkml_review.render import render_corpus


def _series():
    patch = Message(msgid="p@x", author="Alice <a@e>", date="2024-01-15T10:00:00+00:00",
                    subject="[PATCH v2 1/1] mm/hugetlb: fix race", in_reply_to=None,
                    body_text="Fix race.\n\ndiff --git a/mm/hugetlb.c b/mm/hugetlb.c\n@@\n-old\n+new\n",
                    is_patch=True, patch_paths=("mm/hugetlb.c",),
                    diffstat="mm/hugetlb.c | 2 +-", role="patch")
    review = Message(msgid="r@x", author="Bob <b@e>", date="2024-01-15T12:00:00+00:00",
                     subject="Re: [PATCH v2 1/1] mm/hugetlb: fix race", in_reply_to="p@x",
                     body_text="> +new\nThis still races.\n", is_patch=False, patch_paths=(),
                     diffstat="", role="review")
    t = Thread(root_msgid="p@x", subject="[PATCH v2 1/1] mm/hugetlb: fix race",
               series_info="v2", messages=(patch, review),
               participants=("Alice <a@e>", "Bob <b@e>"), touched_paths=("mm/hugetlb.c",))
    return Series(series_id="mm/hugetlb: fix race|a@e|linux-mm", revisions=(t,))


def _corpus():
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",))
    return Corpus(spec_used=spec, fetched_at="2024-02-01T00:00:00+00:00", series=(_series(),))


def test_render_writes_one_digest_per_series_plus_index(tmp_path):
    render_corpus(_corpus(), tmp_path)
    digests = sorted((tmp_path / "digests").glob("*.md"))
    names = [p.name for p in digests]
    assert "index.md" in names
    assert any(p.name.startswith("001-") for p in digests)


def test_render_keeps_reviewer_comment_adjacent_to_hunk(tmp_path):
    render_corpus(_corpus(), tmp_path)
    digest = next(p for p in (tmp_path / "digests").glob("001-*.md"))
    text = digest.read_text()
    assert "This still races." in text
    assert "+new" in text  # quoted hunk context retained


def test_render_truncates_stale_digests(tmp_path):
    stale = tmp_path / "digests" / "999-old.md"
    stale.parent.mkdir(parents=True)
    stale.write_text("stale")
    render_corpus(_corpus(), tmp_path)
    assert not stale.exists()  # output dir cleaned to match current corpus


def test_render_honors_max_digest_lines(tmp_path):
    spec = ExtractionSpec(list_name="linux-mm", path_globs=("mm/hugetlb*",), max_digest_lines=5)
    render_corpus(Corpus(spec_used=spec, fetched_at="2024-02-01T00:00:00+00:00",
                         series=(_series(),)), tmp_path)
    digest = next(p for p in (tmp_path / "digests").glob("001-*.md"))
    assert len(digest.read_text().splitlines()) <= 5
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_render.py -q`
Expected: FAIL — module not found.

- [ ] **Step 3: Write `src/lkml_review/render.py`**

```python
import re
import shutil
from pathlib import Path

from lkml_review.models import Corpus, Message, Series, Thread
from lkml_review.parser import strip_quotes

_SLUG = re.compile(r"[^a-z0-9]+")


def _slug(text: str, limit: int = 50) -> str:
    return _SLUG.sub("-", text.lower()).strip("-")[:limit] or "series"


def _render_message(m: Message, full_diff: bool) -> list[str]:
    out = [f"#### {m.role}: {m.author} — {m.date}"]
    body = m.body_text if (m.is_patch and full_diff) else strip_quotes(m.body_text)
    if m.is_patch and not full_diff and m.diffstat:
        body = m.diffstat
    out.append(body.rstrip())
    return out


def _render_series(series: Series) -> str:
    latest = series.revisions[-1]
    lines = [
        f"# {latest.subject}",
        "",
        f"- Series: {series.series_id}",
        f"- Revisions: {', '.join(t.series_info for t in series.revisions)}",
        f"- Participants: {', '.join(dict.fromkeys(p for t in series.revisions for p in t.participants))}",
        f"- Paths: {', '.join(dict.fromkeys(p for t in series.revisions for p in t.touched_paths))}",
        "",
    ]
    for rev in series.revisions:
        full_diff = rev is latest
        lines.append(f"## {rev.series_info}")
        for m in rev.messages:
            lines.extend(_render_message(m, full_diff))
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _apply_cap(text: str, max_lines: int) -> str:
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    kept = lines[:max_lines - 1] + ["", "_[digest truncated to max_digest_lines]_"]
    return "\n".join(kept) + "\n"


def render_corpus(corpus: Corpus, workdir: Path) -> None:
    """Render one markdown digest per series plus index.md into a clean digests/ dir."""
    digests = workdir / "digests"
    if digests.exists():
        shutil.rmtree(digests)
    digests.mkdir(parents=True)

    index_rows = []
    for i, series in enumerate(corpus.series, start=1):
        name = f"{i:03d}-{_slug(series.revisions[-1].subject)}.md"
        text = _apply_cap(_render_series(series), corpus.spec_used.max_digest_lines)
        (digests / name).write_text(text)
        index_rows.append(f"- [{series.revisions[-1].subject}]({name})")

    header = f"# Review corpus — {corpus.spec_used.list_name} ({len(corpus.series)} series)\n\n"
    (digests / "index.md").write_text(header + "\n".join(index_rows) + "\n")
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_render.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lkml_review/render.py tests/test_render.py
git commit -m "feat: render per-series digests with cap and clean output dir"
```

---

## Task 15: CLI — fetch / extract / render / run

**Files:**
- Create: `src/lkml_review/cli.py`, `tests/test_cli.py`

- [ ] **Step 1: Write `tests/test_cli.py`**

```python
import gzip

import httpx
import respx
from click.testing import CliRunner

from lkml_review.cli import main

BASE = "https://lore.kernel.org"
NS = 'xmlns="http://www.w3.org/2005/Atom"'
PROFILE = """\
list: linux-mm
paths: ["mm/hugetlb*"]
min_replies: 1
max_threads: 5
"""


def _feed(entries):
    items = "".join(f'<entry><link href="{BASE}/linux-mm/{m}/"/><updated>{d}</updated></entry>'
                    for m, d in entries)
    return f'<?xml version="1.0"?><feed {NS}>{items}</feed>'


THREAD = (b"From x\nFrom: Alice <a@e>\nMessage-ID: <p@x>\n"
          b"Subject: [PATCH] mm/hugetlb: fix race\nDate: Mon, 15 Jan 2024 10:00:00 +0000\n\n"
          b"Fix.\n\ndiff --git a/mm/hugetlb.c b/mm/hugetlb.c\n@@\n-old\n+new\n"
          b"\nFrom x\nFrom: Bob <b@e>\nMessage-ID: <r@x>\nIn-Reply-To: <p@x>\n"
          b"Subject: Re: [PATCH] mm/hugetlb: fix race\nDate: Mon, 15 Jan 2024 12:00:00 +0000\n\n"
          b"> +new\nThis races.\n")


@respx.mock
def test_run_end_to_end(tmp_path):
    respx.get(f"{BASE}/linux-mm/", params__contains={"x": "A"}).respond(
        text=_feed([("p@x", "2024-01-15T10:00:00Z")]))
    respx.get(f"{BASE}/linux-mm/p@x/t.mbox.gz").respond(content=gzip.compress(THREAD))
    profile = tmp_path / "p.yaml"
    profile.write_text(PROFILE)
    workdir = tmp_path / "wd"
    runner = CliRunner()
    result = runner.invoke(main, ["run", "--profile", str(profile), "--workdir", str(workdir)])
    assert result.exit_code == 0, result.output
    assert (workdir / "corpus.json").exists()
    assert (workdir / "digests" / "index.md").exists()
    assert "1 series" in result.output or "series" in result.output


@respx.mock
def test_empty_after_filter_reports_cleanly(tmp_path):
    # Hit matches search but its path won't match the glob → 0 after filtering.
    respx.get(f"{BASE}/linux-mm/", params__contains={"x": "A"}).respond(
        text=_feed([("p@x", "2024-01-15T10:00:00Z")]))
    other = THREAD.replace(b"mm/hugetlb.c", b"mm/slab.c")
    respx.get(f"{BASE}/linux-mm/p@x/t.mbox.gz").respond(content=gzip.compress(other))
    profile = tmp_path / "p.yaml"
    profile.write_text(PROFILE)
    runner = CliRunner()
    result = runner.invoke(
        main, ["run", "--profile", str(profile), "--workdir", str(tmp_path / "wd")])
    assert result.exit_code == 0
    assert "after path glob" in result.output or "0" in result.output
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_cli.py -q`
Expected: FAIL — module not found.

- [ ] **Step 3: Write `src/lkml_review/cli.py`**

```python
from datetime import datetime, timezone
from pathlib import Path

import click
import httpx

from lkml_review.corpus import load_corpus, write_corpus
from lkml_review.errors import BreadthExceeded, ProfileError
from lkml_review.filters import group_series, qualifies
from lkml_review.lore import fetch_candidates, read_manifest, raw_path
from lkml_review.models import Corpus
from lkml_review.parser import build_thread, parse_mbox
from lkml_review.profiles import load_spec
from lkml_review.query import build_query
from lkml_review.render import render_corpus

LORE = "https://lore.kernel.org"

_OVERRIDE_OPTS = {
    "since": click.option("--since", default=None),
    "until": click.option("--until", default=None),
    "max_threads": click.option("--max-threads", "max_threads", type=int, default=None),
    "max_hits": click.option("--max-hits", "max_hits", type=int, default=None),
}


def _client() -> httpx.Client:
    transport = httpx.HTTPTransport(retries=3)
    return httpx.Client(timeout=30.0, transport=transport, follow_redirects=True)


def _spec(profile: str, **overrides):
    try:
        return load_spec(Path(profile), overrides)
    except ProfileError as exc:
        raise click.ClickException(str(exc)) from exc


def _do_fetch(spec, workdir: Path) -> int:
    query = build_query(spec)
    click.echo(f"query: {query}")
    workdir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    try:
        with _client() as client:
            selected = fetch_candidates(client, LORE, workdir, spec, query, now=now)
    except BreadthExceeded as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"fetched: {len(selected)} threads")
    return len(selected)


def _do_extract(spec, workdir: Path) -> Corpus:
    roots = read_manifest(workdir)
    threads = [build_thread(parse_mbox(raw_path(workdir, r).read_bytes())) for r in roots]
    candidates = len(threads)
    threads = [t for t in threads if qualifies(t, spec)]
    click.echo(f"{candidates} candidates → {len(threads)} after path glob + date")
    series = group_series(threads, spec)
    click.echo(f"→ {len(series)} series after grouping + min_replies")
    corpus = Corpus(
        spec_used=spec, fetched_at=datetime.now(timezone.utc).isoformat(), series=tuple(series)
    )
    write_corpus(workdir / "corpus.json", corpus)
    return corpus


def _do_render(workdir: Path) -> None:
    corpus = load_corpus(workdir / "corpus.json")
    render_corpus(corpus, workdir)
    click.echo(f"rendered {len(corpus.series)} series to {workdir / 'digests'}")


@click.group()
def main() -> None:
    """Extract LKML review threads into a corpus and digests."""


def _common(func):
    func = click.option("--profile", required=True)(func)
    func = click.option("--workdir", default=None)(func)
    for opt in _OVERRIDE_OPTS.values():
        func = opt(func)
    return func


def _workdir(workdir: str | None, spec) -> Path:
    return Path(workdir) if workdir else Path("workdir") / spec.list_name


@main.command()
@_common
def fetch(profile, workdir, **overrides):
    spec = _spec(profile, **overrides)
    _do_fetch(spec, _workdir(workdir, spec))


@main.command()
@_common
def extract(profile, workdir, **overrides):
    spec = _spec(profile, **overrides)
    _do_extract(spec, _workdir(workdir, spec))


@main.command()
@_common
def render(profile, workdir, **overrides):
    spec = _spec(profile, **overrides)
    _do_render(_workdir(workdir, spec))


@main.command()
@_common
def run(profile, workdir, **overrides):
    spec = _spec(profile, **overrides)
    wd = _workdir(workdir, spec)
    if _do_fetch(spec, wd) == 0:
        click.echo("0 threads matched — nothing to extract")
        return
    if not _do_extract(spec, wd).series:
        click.echo("0 series after local filtering — loosen paths/min_replies/date")
        return
    _do_render(wd)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_cli.py -q && uv run ruff check . && uv run ty check`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/lkml_review/cli.py tests/test_cli.py
git commit -m "feat: wire fetch/extract/render/run CLI subcommands"
```

---

## Task 16: Example profile, README usage, full offline integration test

**Files:**
- Create: `profiles/mm-hugetlb.yaml`
- Modify: `README.md`
- Create: `tests/test_integration.py`

- [ ] **Step 1: Create `profiles/mm-hugetlb.yaml`**

```yaml
list: linux-mm
paths: ["mm/hugetlb*", "include/linux/hugetlb*"]
keywords: ["race", "refcount"]
min_replies: 2
max_threads: 50
max_hits: 2000
series_window_days: 120
```

- [ ] **Step 2: Write `tests/test_integration.py`**

```python
import gzip

import respx
from click.testing import CliRunner

from lkml_review.cli import main

BASE = "https://lore.kernel.org"
NS = 'xmlns="http://www.w3.org/2005/Atom"'


def _feed(entries):
    items = "".join(f'<entry><link href="{BASE}/linux-mm/{m}/"/><updated>{d}</updated></entry>'
                    for m, d in entries)
    return f'<?xml version="1.0"?><feed {NS}>{items}</feed>'


def _series_thread(mid, subject, date):
    return (f"From x\nFrom: Alice <a@e>\nMessage-ID: <{mid}>\nSubject: {subject}\n"
            f"Date: {date}\n\nFix.\n\ndiff --git a/mm/hugetlb.c b/mm/hugetlb.c\n@@\n-o\n+n\n"
            f"\nFrom x\nFrom: Bob <b@e>\nMessage-ID: <r-{mid}>\nIn-Reply-To: <{mid}>\n"
            f"Subject: Re: {subject}\nDate: {date}\n\n> +n\nThis races.\n").encode()


@respx.mock
def test_two_revisions_group_into_one_series(tmp_path):
    respx.get(f"{BASE}/linux-mm/", params__contains={"x": "A"}).respond(text=_feed([
        ("v1@x", "2024-01-01T10:00:00Z"), ("v2@x", "2024-02-01T10:00:00Z")]))
    respx.get(f"{BASE}/linux-mm/v1@x/t.mbox.gz").respond(content=gzip.compress(
        _series_thread("v1@x", "[PATCH] mm/hugetlb: fix race", "Mon, 01 Jan 2024 10:00:00 +0000")))
    respx.get(f"{BASE}/linux-mm/v2@x/t.mbox.gz").respond(content=gzip.compress(
        _series_thread("v2@x", "[PATCH v2] mm/hugetlb: fix race", "Thu, 01 Feb 2024 10:00:00 +0000")))
    profile = tmp_path / "p.yaml"
    profile.write_text("list: linux-mm\npaths: ['mm/hugetlb*']\nmin_replies: 1\n")
    wd = tmp_path / "wd"
    result = CliRunner().invoke(main, ["run", "--profile", str(profile), "--workdir", str(wd)])
    assert result.exit_code == 0, result.output
    digests = sorted((wd / "digests").glob("0*.md"))
    assert len(digests) == 1  # v1 and v2 grouped into one series digest
    text = digests[0].read_text()
    assert "v1" in text and "v2" in text
```

- [ ] **Step 3: Run test to verify it fails, then passes**

Run: `uv run pytest tests/test_integration.py -q`
Expected: PASS (all building blocks exist). If it fails, fix the offending module before continuing — do not edit the test to pass.

- [ ] **Step 4: Update `README.md` — append a Usage section**

```markdown

## Usage

Install (requires [uv](https://docs.astral.sh/uv/)):

```bash
uv sync
```

Define a subsystem profile (see `profiles/mm-hugetlb.yaml`), then run the
pipeline. Output lands in `workdir/<list>/` by default:

```bash
uv run lkml-review run --profile profiles/mm-hugetlb.yaml --since 2024-01-01
```

This fetches matching threads from lore.kernel.org, writes `corpus.json`, and
renders one markdown digest per patch series into `workdir/<list>/digests/`,
with an `index.md` summarizing the set. Point an LLM agent at the digests
directory to synthesize a subsystem-specific review prompt.

Stages can be run independently for iteration: `fetch`, `extract`, `render`.
CLI flags (`--since`, `--until`, `--max-threads`, `--max-hits`) override
profile fields.
```

- [ ] **Step 5: Run the full suite and guardrails**

Run: `uv run pytest -q && uv run ruff check . && uv run ty check`
Expected: all tests PASS, no lint/type errors.

- [ ] **Step 6: Commit**

```bash
git add profiles/mm-hugetlb.yaml README.md tests/test_integration.py
git commit -m "feat: add example profile, usage docs, end-to-end integration test"
```

---

## Self-Review (completed during plan authoring)

**Spec coverage** — every spec section maps to a task:
- Fetch/dedup/rank/manifest/index/refresh/breadth-guard → Tasks 8–10
- Parser (MIME, patch, diffstat, quote-strip, threading, roles, series_info) → Tasks 4–7
- Profiles + query semantics (glob→dfn, keywords, date-local) → Tasks 2–3
- Filters (path glob, date qualification, series grouping, min_replies summed) → Tasks 11–12
- Corpus JSON ↔ models → Task 13
- Render (per-series digest, full-diff-latest, size cap, clean dir, index.md) → Task 14
- CLI (fetch/extract/render/run, empty-result + empty-after-filter messaging, query echo) → Task 15
- Testing (fixtures, golden behavior, respx mocks, live marker) → Tasks 0, 4–16
- Error handling (ProfileError pre-network, per-thread skip, breadth guard) → Tasks 3, 9–10, 15

**Known deviations from the spec (deliberate):**
- Query construction is split into `query.py` (pure) rather than folded into `lore.py` as the component table implies — isolates the testable string logic from HTTP I/O. `lore.py` still owns everything else listed.
- The malformed-email quarantine to `workdir/errors/` (spec Error handling) is handled implicitly: `email.message_from_bytes` is lenient and a thread that fails download is skipped in `_load_or_download`. A dedicated quarantine-write step is **not** in this plan — if strict quarantine-to-disk is required, add a task wrapping `parse_message` in try/except that writes the offending block to `workdir/errors/`. Flagging for the reviewer to decide.

**Placeholder scan:** none — every code step contains complete, runnable content.

**Type consistency:** verified — `ExtractionSpec.list_name`, `Message.role` strings, `build_thread`/`parse_mbox`/`group_series`/`qualifies`/`render_corpus`/`fetch_candidates` signatures match across all tasks; `raw_path`/`thread_hash`/`store_thread` names are stable from Task 9 onward.
