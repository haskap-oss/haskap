# tests/entries/test_entry_stars.py
# Purpose: Checks the catalog entries' stars (config/entry-stars.json, harness.entries.stars):
#   every listed entry has its star count and the day it was read, from its own repository; the
#   Catalog's order within a group (most stars first, unread last in the index's order); the
#   popular entries setup installs by default (at least DEFAULT_STARS, and each group's
#   most-starred); and scripts/entry_stars.py's batching of GitHub's search API (each query
#   within its 256 characters), its forges, and its cache (an entry read recently is not read
#   again), with the network replaced by a stand-in.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

from harness.entries import registry, stars

ROOT = Path(__file__).resolve().parents[2]


def _script():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import entry_stars
    finally:
        sys.path.pop(0)
    return entry_stars


def test_every_listed_entry_has_its_stars_and_the_day_they_were_read():
    d = json.loads(stars.DATA.read_text(encoding="utf-8"))
    assert d["read"] and d["note"]
    rows = d["entries"]
    entry_stars = _script()
    for i, e in registry.entries().items():
        assert i in rows, f"{i} has no stars: run scripts/entry_stars.py"
        row = rows[i]
        forge, name = entry_stars.where(e.manifest.upstream.repo)
        assert (row["forge"], row["repo"].lower()) == (forge, name.lower()), i
        assert isinstance(row["stars"], int) and row["stars"] >= 0, i
        dt.date.fromisoformat(row["read"])
    assert set(rows) <= set(registry.entries()), "stars of an entry no longer listed"


def test_a_vendor_requirement_has_no_stars_row_and_is_never_a_default():
    # The Android SDK is a vendor program an entry requires (adapters/index.yaml requirements),
    # not a card of its own, so it has no stars row, counts as unread, and setup never installs it
    # by default; no listed card is left without a repository.
    rows = json.loads(stars.DATA.read_text(encoding="utf-8"))["entries"]
    assert "android-sdk" not in rows
    assert stars.count("android-sdk") is None
    assert "android-sdk" not in stars.defaults(registry.entries())
    # A vendor's terms (MotherDuck's) name no repository: its card shows no stars.
    listed = registry.entries()
    assert all(v["forge"] is not None or listed[i].manifest.upstream.kind == "vendor-terms"
               for i, v in rows.items())
    assert stars.count("motherduck") is None and "motherduck" not in stars.defaults(listed)

def test_an_entry_whose_licence_limits_its_use_is_never_a_default():
    # Non-commercial or vendor-terms entries are installed only by name, never by default,
    # however many stars they have; Claude Code (the person's own plan) is not limited.
    from harness.entries import areas

    listed = registry.entries()
    popular = set(stars.defaults(listed))
    limited = {i for i, e in listed.items() if areas.question(e.manifest)}
    assert {"academic-research-skills", "android-skills"} <= limited
    # A free entry's non-free parts are asked about per plan (areas.part); the entry is not.
    assert "scientific-skills" not in limited
    assert not popular & limited
    assert "claude-code" in popular


def test_a_group_is_ordered_by_stars_most_first_and_unread_last(monkeypatch):
    monkeypatch.setattr(stars, "count", {"a": 10, "b": 300, "c": None, "d": 300, "e": None}.get)
    assert stars.order(["a", "b", "c", "d", "e"]) == ["b", "d", "a", "c", "e"]


class _M:
    def __init__(self, shelf, group):
        self.shelf, self.group = shelf, group


class _E:
    def __init__(self, shelf, group):
        self.manifest = _M(shelf, group)


def test_the_popular_entries_are_the_well_starred_and_each_group_s_first(monkeypatch):
    counts = {"big": 90_000, "mid": stars.DEFAULT_STARS, "small": 500, "lone": 40, "low": 30,
              "unread": None}
    monkeypatch.setattr(stars, "count", counts.get)
    entries = {"small": _E("s", "a"), "big": _E("s", "a"), "mid": _E("s", "a"),
               "low": _E("s", "b"), "lone": _E("s", "b"), "unread": _E("s", "c")}
    # Catalog order kept; the threshold is inclusive; a group with none above it keeps its
    # most-starred; an entry whose stars were not read is not installed by default.
    assert stars.defaults(entries) == ["big", "mid", "lone"]


def test_the_checkout_s_popular_entries_are_some_of_every_group():
    listed = registry.entries()
    popular = set(stars.defaults(listed))
    groups: dict = {}
    for i, e in listed.items():
        groups.setdefault((e.manifest.shelf, e.manifest.group), []).append(i)
    for g, ids in groups.items():
        assert popular & set(ids), f"no entry of {g} installs with Haskap"
    assert 0 < len(popular) < len(listed)


def test_the_script_batches_searches_within_github_s_query_limit():
    s = _script()
    names = [f"owner-{n:02d}/some-repository-name-{n:02d}" for n in range(40)]
    got = s.batches(names)
    assert [n for b in got for n in b] == names
    for b in got:
        q = " ".join(f"repo:{x}" for x in b) + " fork:true"
        assert len(q) <= s.QUERY_MAX
    assert len(got) < len(names) / 3
    assert s.where("https://github.com/a/b") == ("github", "a/b")
    assert s.where("https://codeberg.org/uzu/strudel.git") == ("codeberg", "uzu/strudel")
    assert s.where("https://gitlab.com/graphviz/graphviz") == ("gitlab", "graphviz/graphviz")
    assert s.where("https://example.org/x/y")[0] is None


def test_the_script_reads_only_what_is_stale_and_keeps_the_rest(tmp_path, monkeypatch):
    s = _script()
    listed = dict(list(registry.entries().items())[:3])
    monkeypatch.setattr(s.registry, "entries", lambda: listed)
    today = dt.datetime.now(dt.UTC).date().isoformat()
    first, second, third = list(listed)
    out = tmp_path / "stars.json"
    fresh = {"repo": s.where(listed[first].manifest.upstream.repo)[1], "forge": "github",
             "stars": 7, "read": today}
    out.write_text(json.dumps({"entries": {first: fresh}}), encoding="utf-8")
    asked: list[str] = []

    def search(batch):
        asked.extend(batch)
        return {n.lower(): 42 for n in batch}

    def one(forge, name):
        asked.append(f"{forge}:{name}")
        return 5

    monkeypatch.setattr(s, "search", search)
    monkeypatch.setattr(s, "one", one)
    monkeypatch.setattr(s.time, "sleep", lambda _s: None)
    assert s.main(["--out", str(out)]) == 0
    rows = json.loads(out.read_text(encoding="utf-8"))["entries"]
    assert rows[first] == fresh, "read today: kept, not read again"
    names = {i: s.where(listed[i].manifest.upstream.repo) for i in (second, third)}
    for i, (forge, name) in names.items():
        assert rows[i]["read"] == today and rows[i]["forge"] == forge
        assert rows[i]["stars"] == (42 if forge == "github" else 5)
    assert fresh["repo"] not in asked
    # --all reads it again.
    assert s.main(["--out", str(out), "--all"]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["entries"][first]["stars"] in (42, 5)


def test_the_script_stops_at_github_s_hourly_limit_and_keeps_what_it_read(tmp_path, monkeypatch):
    s = _script()
    listed = dict(list(registry.entries().items())[:2])
    monkeypatch.setattr(s.registry, "entries", lambda: listed)
    monkeypatch.setattr(s, "search", lambda batch: {})

    def one(forge, name):
        raise s.LimitReached(0)

    monkeypatch.setattr(s, "one", one)
    monkeypatch.setattr(s.time, "sleep", lambda _s: None)
    out = tmp_path / "stars.json"
    assert s.main(["--out", str(out)]) == 1
    assert json.loads(out.read_text(encoding="utf-8"))["entries"] == {}
