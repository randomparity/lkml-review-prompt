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
[1] fetch    — build Xapian query (list, dfn: path-tokens, keywords;
                 date filtered locally, see Query semantics)
               → walk search result pages (hits are messages) up to the
                 breadth guard (max_hits); abort loudly if exceeded
               → collapse message hits to unique CANDIDATE threads by root msgid
               → download each candidate's t.mbox.gz
               → rank candidates by TRUE last-message date (from the
                 downloaded thread), keep top max_threads
               → store raw in workdir/raw/<sha256(root-msgid)>.mbox
               → write workdir/manifest.json (the selected thread set)
        │
        ▼
[2] extract  — read the threads named in workdir/manifest.json (NOT a glob
                 of raw/), parse into Thread/Message/Patch models, then in
                 order: (a) exact path-glob + date refinement per thread,
                 (b) group series revisions (v1..vN) into Series units,
                 (c) drop Series below min_replies (summed across revisions)
               → write workdir/corpus.json
        │
        ▼
[3] render   — corpus.json → workdir/digests/<NNN>-<slug>.md
               (one file per series) + index.md summarizing the set
```

- **lore does the coarse filtering.** List, diff-filename (`dfn:` path
  tokens) and keywords go into the Xapian query so only candidate threads are
  downloaded. The query is deliberately broad (token-based `dfn:`, no date
  constraint); local filters then refine — exact path globs against the real
  diffstat, and date qualification across the whole thread (see Query
  semantics for why date is local).
- **Search hits are messages, not threads, and the ranking key is not in the
  hits.** A query filtered by `dfn:`/keywords only surfaces *matching*
  messages — a `Reviewed-by:` reply or a "this still races" objection carries
  no diff and usually none of the keywords, so it never appears as a hit.
  "Most-recent activity" computed from hits would therefore be biased toward
  recent *patches* and against recent *discussion* — the opposite of what we
  want. So fetch collapses hits to **candidate** threads by root msgid,
  downloads each candidate's `t.mbox.gz`, and only then ranks by the thread's
  true last-message date, keeping the top `max_threads`. This costs the
  bandwidth of downloading candidates we may drop; the breadth guard
  (`max_hits`, default 2,000) bounds that cost and turns an over-broad profile
  into a loud, fast failure ("query matched >max_hits messages; narrow the
  profile or raise --max-hits") rather than a multi-minute silent grind
  against lore.
- **One thread = one raw file**, named by sha256 of the root msgid (raw
  message-ids are not filesystem-safe). `index.json` in the workdir maps
  hash → msgid → last-message date → fetch timestamp, and is written
  atomically (temp + rename) so a killed run never leaves it inconsistent
  with `raw/`; if absent or stale it is rebuilt from the `raw/` files.
- **Cache vs. corpus membership are separate.** `raw/` is a content *cache*
  keyed by thread hash — it accumulates across runs and may hold threads that
  fell out of later selections. `manifest.json` is the *membership list* for
  one run: the exact thread set `extract` turns into the corpus. This keeps
  "same profile → same corpus" true across repeated runs even as the cache
  grows, and makes `max_threads` meaningful on every run, not just the first.
  Downloads write to a temp name and rename on completion, so a file's
  presence always means it is complete.
- **`run` subcommand** chains all three; individual subcommands exist for
  iteration.
- **Workdir** defaults to `./workdir/<list-name>/`, overridable with
  `--workdir`. All artifacts (raw mboxes, `index.json`, `manifest.json`,
  `corpus.json`, `digests/`) live under it.

## Components

| Module | Purpose |
|--------|---------|
| `profiles.py` | Load YAML profile, merge CLI overrides, produce validated `ExtractionSpec` |
| `lore.py` | Build Xapian query string; HTTP client for lore (paginated search under the `max_hits` guard → candidate thread roots → `/<list>/<msgid>/t.mbox.gz`); rank candidates by true last-message date; write `manifest.json` + atomic `index.json`; polite rate limiting |
| `parser.py` | mbox → models: MIME/charset decoding, patch detection, diffstat path parsing, quoted-text stripping, threading via `In-Reply-To`/`References` |
| `filters.py` | Post-fetch refinement in order: (a) exact path globs + date qualification per thread, (b) group patch-series revisions (v1/v2/v3) into a Series by normalized-subject + author + list + time window, (c) drop Series below `min_replies` (summed across revisions, so a sparsely-replied latest revision never strands a well-reviewed series) |
| `corpus.py` | Serialize models ↔ `corpus.json` |
| `render.py` | Corpus → markdown digests + index |
| `cli.py` | `fetch` / `extract` / `render` / `run` subcommands |

## Data models

Frozen dataclasses, mirrored 1:1 in the JSON corpus:

```
ExtractionSpec: list, since/until, path_globs, keywords, min_replies,
                max_threads, max_hits, refresh_days, series_window_days,
                max_digest_lines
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

Grouping is heuristic, because v1 and v2 of a series are *separate threads
with distinct message-ids and no `References` linkage* — only the subject
connects them. The grouping key is: **normalized subject** (strip the
`[PATCH vN M/K]` / `RFC` / `RESEND` prefix and the `vN` token, lowercase,
collapse whitespace) **+ same author + same list + within a bounded time
window** (`series_window_days`, default 120). Known failure modes the design
accepts: a series whose subject was reworded between revisions splits into
two `Series`; two unrelated patches with identical normalized subjects from
the same author merge. Both are bounded by the time window and pinned by
golden fixtures (see Testing) — a reworded-subject fixture documents the
split behavior so a future "fix" cannot regress it silently.

## Profile format

`profiles/mm-hugetlb.yaml`:

```yaml
list: linux-mm
paths: ["mm/hugetlb*", "include/linux/hugetlb*"]
keywords: ["race", "refcount"]   # optional
min_replies: 2                   # drop drive-by patches nobody reviewed
max_threads: 50                  # corpus membership cap (by recent activity)
max_hits: 2000                   # breadth guard; abort if search exceeds this
series_window_days: 120          # max span for grouping v1..vN of a series
```

CLI overrides any field: `lkml-review run --profile mm-hugetlb --since 2024-01`.

### Query semantics

- **Keywords** are OR'd with each other, then AND'd with the path tokens:
  `(race OR refcount) AND (dfn:…)`. A keyword may match any message in a
  thread, not only the patch. (Date is not part of the query — see below.)
- **Paths → `dfn:` tokens.** `dfn:` matches *tokenized* path components, not
  globs, so a profile glob cannot be passed through verbatim. The query uses
  the **longest literal path segment before the first wildcard** as the
  `dfn:` token (`mm/hugetlb*` → `dfn:hugetlb`, `drivers/net/foo*.c` →
  `dfn:foo`); multiple paths are OR'd (`dfn:hugetlb OR dfn:foo`). This token
  is deliberately broad — it over-selects — and the full glob is re-applied
  locally against each thread's real diffstat (lines above). A path that is
  all wildcard before any literal segment is a profile error, rejected at
  validation.
- **Date range is applied locally on whole threads, not in the query.** The
  `d:` filter is intentionally *omitted* from the Xapian query, because an
  AND'd `d:` would only return messages whose own date is in range — a series
  whose patch predates `--since` but whose review replies land in-range would
  produce no hits (replies carry no diff, so they fail `dfn:` too) and be
  missed entirely. Instead, candidates are gathered without a date constraint
  (bounded by `max_hits`), and a thread qualifies if **any** of its messages
  falls in range; qualifying threads are kept whole. This is the only way the
  "kept whole, qualifies on any message" promise is actually achievable.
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
via `max_digest_lines`). The cap is what makes "token-efficient" enforceable —
a 60-patch series otherwise blows any budget regardless of `max_threads`. The
v1 implementation enforces the cap by truncating the rendered digest to
`max_digest_lines` and appending a `_[digest truncated…]_` marker. (A future
refinement could elide more intelligently — largest patch bodies down to their
diffstat first, then oldest-revision discussion — but the blunt cap with a
visible marker is the shipped behavior.)

**Clean output.** `render` truncates `workdir/digests/` before writing, so the
directory always equals the current corpus exactly. Without this, a run that
produces fewer series leaves orphaned `<NNN>-*.md` files behind, and the
downstream agent — told to consume the digests directory — would silently
ingest stale series from a previous run mixed with the current set.

## Network behavior

- Single shared `httpx` client, sequential downloads with a small delay
  between thread fetches, honest `User-Agent`. No parallel requests — lore is
  community infrastructure.
- Search pagination is bounded by `max_hits`: if the result count exceeds it,
  fetch aborts before downloading anything and tells the user to narrow the
  profile or raise `--max-hits`. An over-broad query fails fast and loud, not
  with a silent multi-minute crawl.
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
- A malformed individual email never kills a run (lenient only toward
  third-party data we cannot fix): the stdlib email parser is tolerant and
  yields a best-effort `Message` rather than raising, and a thread whose
  download fails after retries is skipped and counted in the run summary
  (`failed: M`). The v1 implementation does not write a separate
  `workdir/errors/` quarantine dir — the tolerant parse plus skip-and-count is
  the shipped behavior.
- Zero search results is a normal outcome, reported with the final Xapian
  query string shown so the user can refine it — not an exception.
- Zero threads *after local filtering* (search matched, but path globs, date
  range, or `min_replies` removed everything) is likewise a clean outcome,
  reported with a count per filter stage ("12 candidates → 0 after path glob")
  so the user knows which criterion to loosen — not a silent empty corpus.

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
- **Series grouping is pinned by fixtures too**: a multi-revision series with
  a reworded subject between revisions (documents the accepted split), and two
  same-titled unrelated patches from one author (documents the merge bound by
  `series_window_days`). These lock the grouping heuristic's known failure
  modes so a later change cannot alter them unnoticed.
- The lore HTTP layer is tested against `respx`-mocked responses (search page
  + mbox.gz bytes). No live-network tests in CI.
- One optional `@pytest.mark.live` smoke test against lore for manual runs.
- Guardrails from the first commit: `ruff`, `ty`, `pytest`, `prek` hooks.

## Out of scope

- Calling any LLM API.
- Mirroring/cloning full public-inbox git archives.
- A long-lived local cache with invalidation beyond the raw-mbox workdir.
- Web UI or non-CLI interfaces.
