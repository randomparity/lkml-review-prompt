import gzip

import respx
from click.testing import CliRunner

from lkml_review.cli import main

BASE = "https://lore.kernel.org"
NS = 'xmlns="http://www.w3.org/2005/Atom"'


def _feed(entries):
    items = "".join(
        f'<entry><link href="{BASE}/linux-mm/{m}/"/><updated>{d}</updated></entry>'
        for m, d in entries
    )
    return f'<?xml version="1.0"?><feed {NS}>{items}</feed>'


def _series_thread(mid, subject, date):
    return (
        f"From x\nFrom: Alice <a@e>\nMessage-ID: <{mid}>\nSubject: {subject}\n"
        f"Date: {date}\n\nFix.\n\ndiff --git a/mm/hugetlb.c b/mm/hugetlb.c\n@@\n-o\n+n\n"
        f"\nFrom x\nFrom: Bob <b@e>\nMessage-ID: <r-{mid}>\nIn-Reply-To: <{mid}>\n"
        f"Subject: Re: {subject}\nDate: {date}\n\n> +n\nThis races.\n"
    ).encode()


@respx.mock
def test_two_revisions_group_into_one_series(tmp_path):
    respx.get(f"{BASE}/linux-mm/", params__contains={"x": "A"}).respond(
        text=_feed([("v1@x", "2024-01-01T10:00:00Z"), ("v2@x", "2024-02-01T10:00:00Z")])
    )
    respx.get(f"{BASE}/linux-mm/v1@x/t.mbox.gz").respond(
        content=gzip.compress(
            _series_thread(
                "v1@x", "[PATCH] mm/hugetlb: fix race", "Mon, 01 Jan 2024 10:00:00 +0000"
            )
        )
    )
    respx.get(f"{BASE}/linux-mm/v2@x/t.mbox.gz").respond(
        content=gzip.compress(
            _series_thread(
                "v2@x", "[PATCH v2] mm/hugetlb: fix race", "Thu, 01 Feb 2024 10:00:00 +0000"
            )
        )
    )
    profile = tmp_path / "p.yaml"
    profile.write_text("list: linux-mm\npaths: ['mm/hugetlb*']\nmin_replies: 1\n")
    wd = tmp_path / "wd"
    result = CliRunner().invoke(main, ["run", "--profile", str(profile), "--workdir", str(wd)])
    assert result.exit_code == 0, result.output
    digests = sorted((wd / "digests").glob("0*.md"))
    assert len(digests) == 1  # v1 and v2 grouped into one series digest
    text = digests[0].read_text()
    assert "v1" in text and "v2" in text
