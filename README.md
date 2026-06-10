Linux Kernel Mailing List Review Prompt Generator
=================================================
When humans review code, the best reviewers are most often subject matter
experts (SMEs) who've "seen things" and know where the subtle bugs lie through
hard won experience. This is in contrast to most "generic" code review prompts
which often target vague areas like "security vulnerability". These generic
code review patterns may find things the developer missed but may miss the
real issues that require historical context to be found.

This project attempts to bridge that gap by providing tools to an LLM agent
to extract the top areas of concern for a particular code base or subsystem
and craft a more specific review prompt in line with one an OSS maintainer
might perform by aggregating actual review threads from various LKML mailing
lists, tied to specific technologies/subsystems, and raise the review level
to that of a project maintainer.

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
