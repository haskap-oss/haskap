# tests/entries/test_appearance_entries.py
# Purpose: The appearance pack ("check how it looks"): axe-core and Lighthouse CI run as
#   themselves (their pinned npm releases, unmodified, on the pinned Node, in the pinned
#   Chrome Headless Shell) through their adapters: their manifests (no model, every control,
#   each able to act as a check on its SARIF findings) and real runs in their own jails
#   through the broker, offline, on a tiny site with known problems: each finds them, writes
#   them as SARIF that decides a check by its threshold, and leaves the pages unchanged.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where its entry
#   is not installed or there is no sandbox.

from __future__ import annotations

import pytest

from harness.checks import findings
from harness.entries import install, registry
from tests.entries.test_scanner_entries import _tree, scan

ENTRIES = ("axe-core", "lighthouse-ci")
BAD = ("<!doctype html><html><head><title>Shop</title></head><body>"
       "<img src='logo.png'><a href='#'></a><input type='text'>"
       "<p style='color:#bbb;background:#fff'>Low contrast</p></body></html>")
GOOD = ("<!doctype html><html lang='en'><head><title>About</title>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'></head>"
        "<body><main><h1>About us</h1><p>We sell berries.</p></main></body></html>")


def _entry(eid: str):
    try:
        return registry.entries().get(eid)
    except ValueError:
        return None


def _ready(eid: str) -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = _entry(eid)
    return e is not None and install.installed(e) is not None and _bwrap_works()


@pytest.mark.parametrize("eid", ENTRIES)
def test_its_manifest_calls_no_model_and_can_act_as_a_check(eid):
    e = _entry(eid)
    if e is None:
        pytest.skip(f"{eid} is not listed")
    m = e.manifest
    assert m.models.protocol == "none" and m.risk.tier == "R0"
    assert m.install.method == "npm-ci" and m.sandbox.workspace == "ro"
    point = m.entry_points[0]
    assert point.check is not None and point.check.findings == "findings"
    assert any(d.to == "browser" for d in m.install.data)


def _site(tmp_path):
    ws = tmp_path / "site"
    ws.mkdir()
    (ws / "index.html").write_text(BAD)
    (ws / "about.html").write_text(GOOD)
    (ws / ".hidden").mkdir()
    (ws / ".hidden" / "skip.html").write_text(BAD)
    return ws


@pytest.mark.skipif(not _ready("axe-core"), reason="axe-core is not installed, or no sandbox")
def test_axe_core_finds_the_accessibility_violations_offline(tmp_path):
    ws = _site(tmp_path)
    before = _tree(ws)
    outcome, out, _gate = scan("axe-core", ws, tmp_path)
    assert outcome.status == "completed", outcome
    found, _total = findings.read(out / "findings.sarif.json")
    rules = {f["rule"]: f for f in found}
    assert {"image-alt", "html-has-lang"} <= set(rules), sorted(rules)
    assert rules["image-alt"]["level"] == "error" and rules["image-alt"]["where"] == "index.html"
    assert all(f["where"] in ("index.html", "about.html") for f in found)
    assert not findings.decide(found, "error")["passed"]
    assert _tree(ws) == before


@pytest.mark.skipif(not _ready("lighthouse-ci"),
                    reason="Lighthouse CI is not installed, or no sandbox")
def test_lighthouse_ci_scores_the_pages_and_asserts_them_offline(tmp_path):
    ws = _site(tmp_path)
    before = _tree(ws)
    outcome, out, _gate = scan("lighthouse-ci", ws, tmp_path)
    assert outcome.status == "completed", outcome
    import json

    scores = json.loads((out / "lighthouse.json").read_text())
    pages = {p["page"]: p["scores"] for p in scores["pages"]}
    assert {"index.html", "about.html"} <= set(pages), pages
    assert pages["about.html"]["accessibility"] > pages["index.html"]["accessibility"]
    found, _total = findings.read(out / "findings.sarif.json")
    assert any(f["rule"] == "image-alt" and f["where"] == "index.html" for f in found), found
    assert not findings.decide(found, "warning")["passed"]
    assert _tree(ws) == before
