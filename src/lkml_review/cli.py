from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import click
import httpx

from lkml_review.corpus import load_corpus, write_corpus
from lkml_review.errors import BreadthExceeded, ProfileError
from lkml_review.filters import group_series, qualifies
from lkml_review.lore import fetch_candidates, raw_path, read_manifest
from lkml_review.models import Corpus, ExtractionSpec
from lkml_review.parser import build_thread, parse_mbox
from lkml_review.profiles import load_spec
from lkml_review.query import build_query
from lkml_review.render import render_corpus

LORE = "https://lore.kernel.org"


def _client() -> httpx.Client:
    transport = httpx.HTTPTransport(retries=3)
    return httpx.Client(timeout=30.0, transport=transport, follow_redirects=True)


def _spec(profile: str, **overrides: object) -> ExtractionSpec:
    try:
        return load_spec(Path(profile), overrides)
    except ProfileError as exc:
        raise click.ClickException(str(exc)) from exc


def _do_fetch(spec: ExtractionSpec, workdir: Path) -> int:
    query = build_query(spec)
    click.echo(f"query: {query}")
    workdir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    try:
        with _client() as client:
            result = fetch_candidates(client, LORE, workdir, spec, query, now=now)
    except BreadthExceeded as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"fetched: {len(result.threads)} threads, failed: {result.failed}")
    return len(result.threads)


def _do_extract(spec: ExtractionSpec, workdir: Path) -> Corpus:
    roots = read_manifest(workdir)
    threads = [build_thread(parse_mbox(raw_path(workdir, r).read_bytes())) for r in roots]
    candidates = len(threads)
    threads = [t for t in threads if qualifies(t, spec)]
    click.echo(f"{candidates} candidates → {len(threads)} after path glob + date")
    series = group_series(threads, spec)
    click.echo(f"→ {len(series)} series after grouping + min_replies")
    corpus = Corpus(spec_used=spec, fetched_at=datetime.now(UTC).isoformat(), series=tuple(series))
    write_corpus(workdir / "corpus.json", corpus)
    return corpus


def _do_render(workdir: Path) -> None:
    corpus = load_corpus(workdir / "corpus.json")
    render_corpus(corpus, workdir)
    click.echo(f"rendered {len(corpus.series)} series to {workdir / 'digests'}")


@click.group()
def main() -> None:
    """Extract LKML review threads into a corpus and digests."""


def _common(func: Callable) -> Callable:  # type: ignore[type-arg]
    func = click.option("--profile", required=True)(func)
    func = click.option("--workdir", default=None)(func)
    func = click.option("--since", default=None)(func)
    func = click.option("--until", default=None)(func)
    func = click.option("--max-threads", "max_threads", type=int, default=None)(func)
    func = click.option("--max-hits", "max_hits", type=int, default=None)(func)
    return func


def _workdir(workdir: str | None, spec: ExtractionSpec) -> Path:
    return Path(workdir) if workdir else Path("workdir") / spec.list_name


@main.command()
@_common
def fetch(profile: str, workdir: str | None, **overrides: object) -> None:
    spec = _spec(profile, **overrides)
    _do_fetch(spec, _workdir(workdir, spec))


@main.command()
@_common
def extract(profile: str, workdir: str | None, **overrides: object) -> None:
    spec = _spec(profile, **overrides)
    _do_extract(spec, _workdir(workdir, spec))


@main.command()
@_common
def render(profile: str, workdir: str | None, **overrides: object) -> None:
    spec = _spec(profile, **overrides)
    _do_render(_workdir(workdir, spec))


@main.command()
@_common
def run(profile: str, workdir: str | None, **overrides: object) -> None:
    spec = _spec(profile, **overrides)
    wd = _workdir(workdir, spec)
    if _do_fetch(spec, wd) == 0:
        click.echo("0 threads matched — nothing to extract")
        return
    if not _do_extract(spec, wd).series:
        click.echo("0 series after local filtering — loosen paths/min_replies/date")
        return
    _do_render(wd)
