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
               → walk ALL lore search result pages (hits are messages)
               → collapse message hits to unique threads by root msgid
               → rank threads by most-recent activity, keep top max_threads
               → download each as t.mbox.gz
               → store raw in workdir/raw/<sha256(root-msgid)>.mbox
        │
        ▼
[2] extract  — parse mboxes into Thread/Message/Patch models, apply
               post-filters lore cannot express (min reply count, exact
               path globs against the real diffstat), group series
               revisions (v1..vN) into Series units
               → write workdir/corpus.json
        │
        ▼
[3] render   — corpus.json → workdir/digests/<NNN>-<slug>.md
               (one file per series) + index.md summarizing the set
```

- **lore does the heavy filtering.** Date range, list, diff-filename (`dfn:`)
  and keywords go into the Xapian query so only matching threads are
  downloaded. Local filters only refine (`dfn:` matching is token-based, so
  exact globs are re-checked locally).
- **Search hits are messages, not threads.** Fetch deduplicates hits to
  threads before downloading: pagination is walked to exhaustion, hits
  collapse to their thread root msgid, and `max_threads` selects
  deterministically by most-recent thread activity. One thread = one raw
  file, named by sha256 of the root msgid (raw message-ids are not
  filesystem-safe); an `index.json` in the workdir maps hash → msgid →
  fetch timestamp.
- **Raw mboxes are kept** in the workdir: `extract`/`render` re-run offline
  without re-fetching. Downloads write to a temp name and rename on
  completion, so a file's presence always means it is complete.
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
| `filters.py` | Post-fetch refinement: exact path globs, minimum discussion depth, grouping of patch-series revisions (v1/v2/v3) into one series unit |
| `corpus.py` | Serialize models ↔ `corpus.json` |
| `render.py` | Corpus → markdown digests + index |
| `cli.py` | `fetch` / `extract` / `render` / `run` subcommands |

## Data models

Frozen dataclasses, mirrored 1:1 in the JSON corpus:

```
ExtractionSpec: list, since/until, path_globs, keywords, min_replies,
                max_threads, refresh_days, max_digest_lines
Message:  msgid, author, date, subject, in_reply_to, body_text,
          is_patch, patch_paths, diffstat, role   # role: patch|review|author-reply
Thread:   root_msgid, subject, series_info (e.g. v2, 3/5),
          messages: [Message], participants, touched_paths
Series:   series_id, revisions: [Thread]   # v1..vN of the same series, ordered
Corpus:   spec_used, fetched_at, series: [Series]
```

**Revisions are grouped, never deduplicated.** The review discussion on
v1–v(N-1) is precisely the recurring-reviewer-feedback signal this project
exists to distill — a v5 thread is the version where every interesting
objection was already resolved. All revisions' discussion is kept; only
duplicate patch *bodies* may be elided in rendering (the latest revision's
diff is shown in full, earlier revisions keep discussion plus diffstat).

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

### Query semantics

- **Keywords** are OR'd with each other, then AND'd with the path and date
  criteria: `(race OR refcount) AND dfn:… AND d:…`. A keyword may match any
  message in a thread, not only the patch.
- **Paths** are OR'd with each other (`dfn:a OR dfn:b`).
- **Date range selects threads, not messages**: a thread qualifies if any
  message falls in range, and qualifying threads are kept whole — including
  messages outside the range — because truncating a conversation mid-thread
  destroys review context. Out-of-range threads roots are normal (review
  replies often arrive weeks after the patch).
- The final assembled Xapian query string is always printed so users can
  refine it or paste it into lore's web UI.

## Markdown digest format

One digest per *series* (all revisions together, in revision order): subject
+ series info, participants with roles, paths touched, then each revision's
conversation in order with quoted-reply noise stripped — keeping reviewer
comments adjacent to the diff hunks they quote. The latest revision's diff
appears in full; earlier revisions show discussion plus diffstat only. An
`index.md` summarizes the whole set.

**Size bound:** a single digest is capped (default 8,000 lines, configurable
via `max_digest_lines`); beyond the cap, the largest patch bodies are elided
first (replaced by their diffstat), then oldest-revision discussion. The cap
is what makes "token-efficient" enforceable — a 60-patch series otherwise
blows any budget regardless of `max_threads`.

## Network behavior

- Single shared `httpx` client, sequential downloads with a small delay
  between thread fetches, honest `User-Agent`. No parallel requests — lore is
  community infrastructure.
- Retry with exponential backoff on 429/5xx (3 attempts); a thread that still
  fails is logged and skipped, and the run summary reports
  `fetched: N, failed: M` instead of aborting.
- Downloads are atomic: written to `<name>.tmp` and renamed on completion, so
  a killed run never leaves a truncated file that resume would trust.
- `fetch` is resumable: complete threads already in `workdir/raw/` are
  skipped — **unless** the thread's last known activity (from `index.json`)
  is within the refresh window (`refresh_days`, default 14), in which case it
  is re-fetched. Review discussion arrives days or weeks after a patch;
  without a refresh window, incremental corpora would systematically miss
  discussion on the newest threads. `--refresh` forces re-fetching everything.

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
- **Golden-file tests are the acceptance bar for digest quality**: each
  fixture mbox has a checked-in expected digest; the test asserts exact
  output, including that named reviewer comments appear adjacent to the
  hunks they quote. Quoted-text stripping is the most heuristic code in the
  pipeline, and golden files are what keep it honest under change.
- The lore HTTP layer is tested against `respx`-mocked responses (search page
  + mbox.gz bytes). No live-network tests in CI.
- One optional `@pytest.mark.live` smoke test against lore for manual runs.
- Guardrails from the first commit: `ruff`, `ty`, `pytest`, `prek` hooks.

## Out of scope

- Calling any LLM API.
- Mirroring/cloning full public-inbox git archives.
- A long-lived local cache with invalidation beyond the raw-mbox workdir.
- Web UI or non-CLI interfaces.
