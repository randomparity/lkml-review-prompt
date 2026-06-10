import gzip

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
    items = "".join(
        f'<entry><link href="{BASE}/linux-mm/{m}/"/><updated>{d}</updated></entry>'
        for m, d in entries
    )
    return f'<?xml version="1.0"?><feed {NS}>{items}</feed>'


THREAD = (
    b"From x\nFrom: Alice <a@e>\nMessage-ID: <p@x>\n"
    b"Subject: [PATCH] mm/hugetlb: fix race\nDate: Mon, 15 Jan 2024 10:00:00 +0000\n\n"
    b"Fix.\n\ndiff --git a/mm/hugetlb.c b/mm/hugetlb.c\n@@\n-old\n+new\n"
    b"\nFrom x\nFrom: Bob <b@e>\nMessage-ID: <r@x>\nIn-Reply-To: <p@x>\n"
    b"Subject: Re: [PATCH] mm/hugetlb: fix race\nDate: Mon, 15 Jan 2024 12:00:00 +0000\n\n"
    b"> +new\nThis races.\n"
)


@respx.mock
def test_run_end_to_end(tmp_path):
    respx.get(f"{BASE}/linux-mm/", params__contains={"x": "A"}).respond(
        text=_feed([("p@x", "2024-01-15T10:00:00Z")])
    )
    respx.get(f"{BASE}/linux-mm/p@x/t.mbox.gz").respond(content=gzip.compress(THREAD))
    profile = tmp_path / "p.yaml"
    profile.write_text(PROFILE)
    workdir = tmp_path / "wd"
    runner = CliRunner()
    result = runner.invoke(main, ["run", "--profile", str(profile), "--workdir", str(workdir)])
    assert result.exit_code == 0, result.output
    assert (workdir / "corpus.json").exists()
    assert (workdir / "digests" / "index.md").exists()
    assert "series" in result.output


@respx.mock
def test_empty_after_filter_reports_cleanly(tmp_path):
    respx.get(f"{BASE}/linux-mm/", params__contains={"x": "A"}).respond(
        text=_feed([("p@x", "2024-01-15T10:00:00Z")])
    )
    other = THREAD.replace(b"mm/hugetlb.c", b"mm/slab.c")
    respx.get(f"{BASE}/linux-mm/p@x/t.mbox.gz").respond(content=gzip.compress(other))
    profile = tmp_path / "p.yaml"
    profile.write_text(PROFILE)
    runner = CliRunner()
    result = runner.invoke(
        main, ["run", "--profile", str(profile), "--workdir", str(tmp_path / "wd")]
    )
    assert result.exit_code == 0
    assert "after path glob" in result.output or "0" in result.output
