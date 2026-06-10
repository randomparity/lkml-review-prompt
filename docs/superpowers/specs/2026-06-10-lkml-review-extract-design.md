# LKML Review-Thread Extraction Pipeline — Design

**Date:** 2026-06-10
**Status:** Approved (brainstorming session)

## Purpose

Produce a structured, token-efficient corpus of real LKML review threads for a
chosen kernel subsystem, so an external LLM agent (e.g. Claude Code) can
synthesize a maintainer-grade code review prompt from it. This tool does **not**
call an LLM itself — it ends at the extracted corpus and rendered digests.

## Scope decisions (settled during brainstorming)

| Decision | Choice |
|----------|--------|
| LLM role | External agent consumes the output; no API calls in this project |
| Data source | lore.kernel.org public-inbox HTTP search (Xapian queries) + per-thread `t.mbox.gz` downloads |
| Output | JSON corpus as source of truth + markdown digests rendered from it |
| Run configuration | Reusable YAML profiles per subsystem, overridable by CLI flags |
| Shape | Single uv-managed Python 3.13 package `lkml_review`, CLI `lkml-review`, layered modules |

## Architecture & data flow

Three stages, each writing an on-disk artifact so stages re-run independently:

```
profile (YAML) + CLI overrides
        │
        ▼
[1] fetch    — build Xapian query (list, d:date-range, dfn:paths, keywords)
               → lore search → download matching threads as t.mbox.gz
               → store raw in workdir/raw/<msgid>.mbox
        │
        ▼
[2] extract  — parse mboxes into Thread/Message/Patch models, apply
               post-filters lore cannot express (min reply count, exact
               path globs against the real diffstat, revision dedup)
               → write workdir/corpus.json
        │
        ▼
[3] render   — corpus.json → workdir/digests/<NNN>-<slug>.md
               (one file per thread) + index.md summarizing the set
```

- **lore does the heavy filtering.** Date range, list, diff-filename (`dfn:`)
  and keywords go into the Xapian query so only matching threads are
  downloaded. Local filters only refine (`dfn:` matching is token-based, so
  exact globs are re-checked locally).
- **Raw mboxes are kept** in the workdir: `extract`/`render` re-run offline
  without re-fetching. Cache is just files keyed by message-id — no
  invalidation logic.
- **`run` subcommand** chains all three; individual subcommands exist for
  iteration.
- **Workdir** defaults to `./workdir/<profile-name>/`, overridable with
  `--workdir`. All artifacts (raw mboxes, corpus.json, digests, errors) live
  under it.

## Components

| Module | Purpose |
|--------|---------|
| `profiles.py` | Load YAML profile, merge CLI overrides, produce validated `ExtractionSpec` |
| `lore.py` | Build Xapian query string; HTTP client for lore (search → message-ids → `/<list>/<msgid>/t.mbox.gz`); polite rate limiting |
| `parser.py` | mbox → models: MIME/charset decoding, patch detection, diffstat path parsing, quoted-text stripping, threading via `In-Reply-To`/`References` |
| `filters.py` | Post-fetch refinement: exact path globs, minimum discussion depth, dedup of patch-series revisions (v1/v2/v3) |
| `corpus.py` | Serialize models ↔ `corpus.json` |
| `render.py` | Corpus → markdown digests + index |
| `cli.py` | `fetch` / `extract` / `render` / `run` subcommands |

## Data models

Frozen dataclasses, mirrored 1:1 in the JSON corpus:

```
ExtractionSpec: list, since/until, path_globs, keywords, min_replies, max_threads
Message:  msgid, author, date, subject, in_reply_to, body_text,
          is_patch, patch_paths, diffstat, role   # role: patch|review|author-reply
Thread:   root_msgid, subject, series_info (e.g. v2, 3/5),
          messages: [Message], participants, touched_paths
Corpus:   spec_used, fetched_at, threads: [Thread]
```

The `role` field and revision dedup exist so the downstream agent can weight
recurring reviewer feedback — the SME signal this project is built to distill.

## Profile format

`profiles/mm-hugetlb.yaml`:

```yaml
list: linux-mm
paths: ["mm/hugetlb*", "include/linux/hugetlb*"]
keywords: ["race", "refcount"]   # optional
min_replies: 2                   # drop drive-by patches nobody reviewed
max_threads: 50                  # cap corpus size for token budgets
```

CLI overrides any field: `lkml-review run --profile mm-hugetlb --since 2024-01`.

## Markdown digest format

Per thread: subject + series info, participants with roles, paths touched,
then the conversation in order with quoted-reply noise stripped — keeping
reviewer comments adjacent to the diff hunks they quote. An `index.md`
summarizes the whole set.

## Network behavior

- Single shared `httpx` client, sequential downloads with a small delay
  between thread fetches, honest `User-Agent`. No parallel requests — lore is
  community infrastructure.
- Retry with exponential backoff on 429/5xx (3 attempts); a thread that still
  fails is logged and skipped, and the run summary reports
  `fetched: N, failed: M` instead of aborting.
- `fetch` is resumable: threads already in `workdir/raw/` are skipped.

## Error handling

- Profile/CLI validation fails before any network I/O, naming the offending
  field (fail fast on inputs we control).
- A malformed individual email never kills a run: it is quarantined to
  `workdir/errors/` with a logged reason and the thread proceeds without it
  (lenient only toward third-party data we cannot fix).
- Zero search results is a normal outcome, reported with the final Xapian
  query string shown so the user can refine it — not an exception.

## Testing

- Fixture-based and fully offline: small sanitized real thread mboxes in
  `tests/fixtures/`, covering a multi-revision series, MIME/encoding
  weirdness, and a zero-reply patch. Parser/filters/render are pure functions
  over these.
- The lore HTTP layer is tested against `respx`-mocked responses (search page
  + mbox.gz bytes). No live-network tests in CI.
- One optional `@pytest.mark.live` smoke test against lore for manual runs.
- Guardrails from the first commit: `ruff`, `ty`, `pytest`, `prek` hooks.

## Out of scope

- Calling any LLM API.
- Mirroring/cloning full public-inbox git archives.
- A long-lived local cache with invalidation beyond the raw-mbox workdir.
- Web UI or non-CLI interfaces.
