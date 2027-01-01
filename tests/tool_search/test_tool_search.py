# tests/tool_search/test_tool_search.py
# Purpose: Checks tool search offline with a tiny stand-in embedder: ranking, the index rebuilt when a skill's pinned version, text or the model changes, the keyword fallback, licence-area labels, the written lines and the planner's search_tools tool.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Nothing here runs the real model: the stand-in hashes words into a small vector, so a skill
# sharing a request's words is nearest it. The index is written in the test's own folder.

from __future__ import annotations

import array
import hashlib
import json
import math
import re

import pytest

from harness.entries import areas, manifest
from harness.haskap_agents import tool_search as ts
from harness.haskap_agents import tools
from harness.tool_search import library

DIM = 64


# A stand-in embedder: each word (lightly stemmed) adds 1 to a hashed bucket; unit length.
# It counts the texts it embedded, by kind.
class StandIn:
    def __init__(self, name: str = "stand-in@1"):
        self.name = name
        self.docs: list[str] = []
        self.queries: list[str] = []

    def __call__(self, texts, *, query: bool):
        (self.queries if query else self.docs).extend(texts)
        out = []
        for t in texts:
            v = [0.0] * DIM
            for w in ts.tokens(t):
                v[int(hashlib.sha256(w.encode()).hexdigest(), 16) % DIM] += 1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append(array.array("f", [x / n for x in v]))
        return out


def skill(sid: str, description: str, lines=(), pinned: str = "a" * 40, **kw) -> library.Skill:
    entry, name = sid.split("/")
    return library.Skill(id=sid, entry=entry, name=name, description=description,
                         path=f"catalog_upstream/{entry}/{name}/SKILL.md", pinned=pinned,
                         lines=tuple(lines), **kw)


LIB = [
    skill("games/tower-defense", "Designs tower defense games: waves, gold economy, towers.",
          ["People ask for this when late waves of their tower game are impossible."]),
    skill("docs/markdown-lint", "Checks Markdown files for heading and list style problems.",
          ["People ask for this when their README fails a style check."]),
    skill("sec/secret-scan", "Finds leaked passwords, API keys and tokens in a repository.",
          ["People ask for this when they fear a credential was committed."]),
    skill("papers/paper-review", "Reviews an academic manuscript as a journal referee would.",
          ["People ask for this when a manuscript needs a referee report."],
          area=areas.NON_FREE, licence="CC-BY-NC-4.0", licence_line="CC BY-NC 4.0 · non-free",
          allows="Free for non-commercial use only",
          question="Is your work non-commercial?"),
]


# The request's own words bring its skill first; each result has the fields the planner reads,
# best first, at most k.
def test_the_nearest_skill_comes_first_with_its_fields(tmp_path):
    e = StandIn()
    got = ts.search("my tower defense waves are impossible", 2, embed=e, skills=LIB,
                    index=tmp_path / "index.json")
    assert got.mode == ts.SEMANTIC and got.note == ""
    assert len(got) == 2 and got[0]["entry"] == "games" and got[0]["skill"] == "tower-defense"
    assert set(got[0]) == {"entry", "skill", "description", "area", "score"}
    assert got[0]["area"] == "main" and got[0]["score"] >= got[1]["score"]
    assert e.queries == ["my tower defense waves are impossible"]


# The index is built once, then only what changed is embedded again: a skill whose entry moved
# to another commit, a skill whose text changed, a new skill; a removed skill's row goes; another
# model rebuilds it all.
def test_the_index_is_rebuilt_only_for_what_changed(tmp_path):
    where = tmp_path / "index.json"
    e = StandIn()
    ts.search("secrets", embed=e, skills=LIB, index=where)
    assert len(e.docs) == len(LIB) and where.is_file()
    stored = json.loads(where.read_text(encoding="utf-8"))
    assert stored["model"] == "stand-in@1" and set(stored["rows"]) == {s.id for s in LIB}
    assert stored["rows"]["games/tower-defense"]["pinned"] == "a" * 40

    e.docs.clear()
    ts.search("secrets", embed=e, skills=LIB, index=where)
    assert e.docs == []

    moved = [skill("games/tower-defense", LIB[0].description, LIB[0].lines, pinned="b" * 40),
             skill("docs/markdown-lint", "Checks Markdown files and fixes them.", LIB[1].lines),
             LIB[3], skill("new/thing", "Something new.", ["People ask for this when new."])]
    ts.search("secrets", embed=e, skills=moved, index=where)
    assert sorted(e.docs) == sorted(s.document() for s in (moved[0], moved[1], moved[3]))
    rows = json.loads(where.read_text(encoding="utf-8"))["rows"]
    assert set(rows) == {s.id for s in moved} and rows["games/tower-defense"]["pinned"] == "b" * 40

    other = StandIn("another-model@2")
    ts.search("secrets", embed=other, skills=moved, index=where)
    assert len(other.docs) == len(moved)
    assert json.loads(where.read_text(encoding="utf-8"))["model"] == "another-model@2"


# More out-of-date skills than one search embeds: this search uses keywords and says why, and the
# index is rebuilt in the background.
def test_a_large_rebuild_runs_in_the_background(tmp_path, monkeypatch):
    monkeypatch.setattr(ts, "SYNC_LIMIT", 2)
    where = tmp_path / "index.json"
    e = StandIn()
    got = ts.search("leaked API keys", embed=e, skills=LIB, index=where)
    assert got.mode == ts.KEYWORD and "rebuilt" in got.note
    assert got[0]["skill"] == "secret-scan"
    ts._BUILD["thread"].join(timeout=30)
    assert len(e.docs) == len(LIB) and ts._BUILD["error"] == ""
    assert ts.search("leaked API keys", embed=e, skills=LIB, index=where).mode == ts.SEMANTIC


# Without the model, or when it cannot run, search matches keywords (BM25 over name,
# description and lines) and says it is in its simpler mode.
def test_without_the_model_search_matches_keywords_and_says_so(tmp_path, monkeypatch):
    got = ts.search("credential committed to the repository", embed=None, skills=LIB)
    assert got.mode == ts.KEYWORD and got[0]["skill"] == "secret-scan"
    assert got.note.startswith("Search is in its simpler mode (keyword matching)")

    def broken(texts, *, query):
        raise RuntimeError("no confinement here")

    got = ts.search("referee report", embed=broken, skills=LIB, index=tmp_path / "i.json")
    assert got.mode == ts.KEYWORD and "could not run here (no confinement here)" in got.note
    assert got[0]["skill"] == "paper-review"

    from harness.tool_search import runtime

    monkeypatch.setattr(runtime, "find", lambda: None)
    embed, why = ts.model_embedder()
    assert embed is None and "./setup.sh install tool-search" in why
    got = ts.search("referee report", skills=LIB)
    assert got.mode == ts.KEYWORD and "not installed" in got.note


# A non-free skill shows its licence, what it allows and the question asked before a plan uses
# it; a free one shows none of these.
def test_a_non_free_skill_shows_its_licence_and_question(tmp_path):
    got = ts.search("manuscript referee report", 4, embed=StandIn(), skills=LIB,
                    index=tmp_path / "index.json")
    nf = next(r for r in got if r["skill"] == "paper-review")
    assert nf["area"] == "non-free" and nf["licence"] == "CC BY-NC 4.0 · non-free"
    assert nf["allows"] == "Free for non-commercial use only"
    assert nf["ask_first"] == "Is your work non-commercial?"
    free = next(r for r in got if r["skill"] == "tower-defense")
    assert "licence" not in free and "ask_first" not in free


# The checkout's library: the listed entries' skills only, Academic Research Skills among them
# as non-free with its licence question; every skill has well-formed lines written for its
# entry's pinned commit.
def test_the_library_and_its_written_lines():
    lib = library.skills()
    ids = {s.id for s in lib}
    assert len(lib) > 300 and len(ids) == len(lib)
    # Only skill packs make the library: an orchestrator's or a program's own SKILL.md files are
    # its instructions for its own agents (Ralph's, Bernstein's, Codex's, Gas City's), not tools.
    from harness.entries import registry
    # (Or an own client's agent mode, whose pack offers its project's skill: browser-use's.)
    kinds = {i: ("skill-pack" if e.manifest.pack is not None else e.manifest.kind)
             for i, e in registry.entries().items()}
    assert {kinds[s.entry] for s in lib} == {"skill-pack"}
    assert not {"ralph-orchestrator", "bernstein", "codex", "gascity", "strix"} & {s.entry for s in lib}
    ars = [s for s in lib if s.entry == "academic-research-skills"]
    assert {s.name for s in ars} >= {"academic-paper", "deep-research", "sr-screener"}
    assert all(s.area == areas.NON_FREE and "non-free" in s.licence_line and s.question
               for s in ars)
    assert not any(s.entry == "ai-scientist-v3" for s in lib)     # unlisted: not offered
    assert library.stale() == []
    written = library.read_lines()["skills"]
    assert set(written) == ids
    assert all(not library.line_problem(v["lines"]) for v in written.values())
    assert all(s.lines and s.document().count("\n") >= 4 for s in lib)


# stale() names a skill whose entry moved to another commit, a skill with no lines, and lines
# for a skill no longer in the library; the script lists them and exits 1.
def test_stale_lines_are_listed(monkeypatch, capsys):
    real = library.read_lines()
    doc = {**real, "skills": dict(real["skills"])}
    first, second = sorted(doc["skills"])[:2]
    doc["skills"][first] = {**doc["skills"][first], "pinned": "0" * 40}
    del doc["skills"][second]
    doc["skills"]["gone/skill"] = {"pinned": "1" * 40, "lines": []}
    monkeypatch.setattr(library, "read_lines", lambda base=None: doc)
    got = {r["id"]: r["why"] for r in library.stale()}
    assert got[first].startswith("the entry moved from 000000000000 to ")
    assert got[second] == "no lines" and got["gone/skill"] == "not in the library"
    import scripts.tool_search_lines as script

    assert script.main([]) == 1
    out = capsys.readouterr().out
    assert f"{second}: no lines" in out and "3 skill(s) need lines" in out


# A line must start "People ask for this when"; three to five per skill.
def test_line_rules():
    good = ["People ask for this when a."] * 3
    assert library.line_problem(good) == ""
    assert "3 to 5" in library.line_problem(good[:2])
    assert "start with" in library.line_problem(good[:2] + ["Use it for b."])


# The SKILL.md front matter gives a skill's name and description; without it, the folder's
# name and the first paragraph that is not a heading.
def test_front_matter():
    assert library.front_matter("---\nname: x\ndescription: >\n  Does\n  things.\n---\nBody", "f") \
        == ("x", "Does things.")
    assert library.front_matter("# Title\n\n## Overview\n\nApply the  framework.\n\nMore", "f") \
        == ("f", "Apply the framework.")


# The light stemmer joins forms of a word.
def test_keyword_tokens():
    assert ts.tokens("Testing tests tested") == ["test", "test", "test"]
    assert ts.tokens("the policies of my app") == ["policy", "app"]


# The planner has search_tools beside list_agents; its answer carries the mode, the results and,
# with a non-free result, the reminder that the licence question comes first.
def test_search_tools_is_one_of_the_planners_tools(monkeypatch):
    from types import SimpleNamespace

    conv = SimpleNamespace(ask=None, propose_task=None, propose_workflow=None, invite_guest=None,
                           ask_researcher=None)
    names = [s.name for s in tools.planner_tools(conv, None)]
    # Right after the agent listings (the built-in agents, then the person's saved ones).
    assert names.index("search_tools") == names.index("list_saved_agents") + 1
    assert names.index("list_saved_agents") == names.index("list_agents") + 1
    spec = tools.search_tool()
    # (One need as query, or several as needs: neither alone is required.)
    assert "required" not in spec.schema and spec.schema["properties"]["needs"]["maxItems"] == 8
    seen = {}

    def fake(query, k=20, request=""):
        seen.update(query=query, k=k, request=request)
        return ts.Results([ts.row(LIB[3], 0.5), ts.row(LIB[0], 0.2)], ts.KEYWORD,
                          "Search is in its simpler mode (keyword matching): x.")

    monkeypatch.setattr(ts, "search", fake)
    text, error = spec.handler({"query": "review my paper", "k": 5})
    out = json.loads(text)
    assert not error and seen == {"query": "review my paper", "k": 5, "request": ""}
    assert out["mode"] == "keyword" and out["note"].startswith("Search is in its simpler mode")
    assert [r["skill"] for r in out["results"]] == ["paper-review", "tower-defense"]
    assert "ask_questions (sets: licence" in out["licence"]
    text, error = spec.handler({"query": "  "})
    assert error and "List what the job needs" in text


# A job that needs several things is searched per need: each its own best few, in order, a skill
# found for more than one need marked shared with the others, and the planner told to pick one
# for each need and say which one nothing covers.
def test_a_job_is_searched_need_by_need(monkeypatch):
    got = ts.search_needs(["check the readme style", "find a leaked password",
                           "check the readme style", " "], 2, embed=None, skills=LIB)
    assert got.mode == ts.KEYWORD and [g["need"] for g in got] == [
        "check the readme style", "find a leaked password"]
    assert got[0]["results"][0]["skill"] == "markdown-lint"
    assert got[1]["results"][0]["skill"] == "secret-scan"
    shared = ts.search_needs(["password tokens", "leaked keys"], 1, embed=None, skills=LIB)
    assert [r["shared"] for g in shared for r in g["results"]] == [["leaked keys"],
                                                                   ["password tokens"]]
    spec = tools.search_tool()
    text, error = spec.handler({"needs": ["check the readme style", "find a leaked password"]})
    out = json.loads(text)
    assert not error and [g["need"] for g in out["needs"]] == ["check the readme style",
                                                              "find a leaked password"]
    assert "Pick one skill or entry for each need" in out["choose"]


# A need's words can have several meanings; the person's whole request settles them: "a
# voiceover" in a video job finds the video's voice track before screen-reader testing, and a
# skill that does not fit the need stays out however well it fits the request (by keywords here;
# by the model the request is embedded with the need, and test_tool_choice_eval measures both).
# search_tools passes the request on.
def test_a_need_is_ranked_in_the_light_of_the_request(tmp_path, monkeypatch):
    lib = LIB + [
        skill("a11y/screen-reader-testing",
              "Tests a site with VoiceOver, the screen reader a blind user hears."),
        skill("video/media-use", "Adds a voiceover, music and captions to an animated video.",
              ["People ask for this when their explainer video needs a voice and sound."]),
        skill("video/editing", "Cuts and edits an animated explainer video.")]
    need = "a voiceover"
    request = ("Make a two-minute explainer video about our API, animated, with a voiceover and "
               "captions")
    alone = ts.search(need, 5, embed=None, skills=lib)
    assert [r["skill"] for r in alone] == ["screen-reader-testing", "media-use"]
    got = ts.search(need, 5, embed=None, skills=lib, request=request)
    assert [r["skill"] for r in got] == ["media-use", "screen-reader-testing"]
    e = StandIn()
    ts.search(need, 5, embed=e, skills=lib, index=tmp_path / "i.json", request=request)
    assert e.queries == [need, request]
    seen = []
    real = ts.search_needs

    def spy(needs, k, **kw):
        seen.append(kw.get("request"))
        return real(needs, k, embed=None, skills=lib, request=kw.get("request", ""))

    monkeypatch.setattr(ts, "search_needs", spy)
    out = json.loads(tools.search_tool().handler(
        {"needs": [need, "edit the video"], "request": request})[0])
    assert seen == [request] and out["needs"][0]["results"][0]["skill"] == "media-use"


# The planner's instructions tell it to search before it builds an agent or a workflow, and to
# choose from the results itself.
def test_the_planner_is_told_to_search_first():
    from harness.paths import harness_root

    text = (harness_root() / "harness/haskap_agents/skills/task_planner.md").read_text(encoding="utf-8")
    assert re.search(r"Search before you build a custom agent or a\s+workflow", text)
    assert "First list the separate things the job needs" in text
    assert re.search(r"the person's request in their words as\s+`request`", text)
    assert re.search(r"one entry covers it .* or it goes in `no_entry_fits`", text, re.DOTALL)
    assert "choose from the results yourself" in text
    agents = (harness_root() / "harness/haskap_agents/skills/guides/agents.md").read_text(encoding="utf-8")
    assert "`search_tools` for the skills that already do that job" in agents


# The shipped skills file is what the pinned sources give: each listed entry with a source has
# its row, made for the commit its upstream record pins (and its manifest), with its licence
# area; where the sources are fetched here, making it again changes nothing.
# A skill's path is where it stands in the checkout, also for a source fetched under
# $HASKAP_UPSTREAM_ROOT (a worktree sharing another checkout's sources, the Mac app's data).
def test_a_skill_path_is_its_place_in_the_checkout_wherever_its_source_was_fetched(
        tmp_path, monkeypatch):
    from harness.entries import registry, upstream

    here = registry.root() / "catalog_upstream" / "x" / "SKILL.md"
    assert registry.checkout_path(here) == "catalog_upstream/x/SKILL.md"
    monkeypatch.delenv(upstream.UPSTREAM_ROOT_ENV, raising=False)
    with pytest.raises(ValueError):
        registry.checkout_path(tmp_path / "catalog_upstream" / "x" / "SKILL.md")
    monkeypatch.setenv(upstream.UPSTREAM_ROOT_ENV, str(tmp_path))
    assert registry.checkout_path(tmp_path / "catalog_upstream" / "x" / "SKILL.md") == \
        "catalog_upstream/x/SKILL.md"
    with pytest.raises(ValueError):
        registry.checkout_path(tmp_path.parent / "elsewhere" / "SKILL.md")


# A source's skill files are taken in Linux's order of paths on every system (name by name, case
# kept), so the first of two skills of one name is the same skill on Windows, whose own order of
# paths is case-blind (frontend-slides' top SKILL.md before its plugin's copy).
def test_a_sources_skill_files_are_taken_in_one_order_on_every_system():
    from pathlib import Path

    names = ["a/plugins/x/SKILL.md", "a-b/SKILL.md", "a/capy/SKILL.md", "a/SKILL.md"]
    got = sorted((Path(n) for n in names), key=library._in_order)
    assert [p.as_posix() for p in got] == ["a/SKILL.md", "a/capy/SKILL.md",
                                           "a/plugins/x/SKILL.md", "a-b/SKILL.md"]


def test_the_shipped_skills_match_the_upstream_records():
    from harness.entries import registry, upstream

    shipped = library.read_skills()["entries"]
    for entry_id, e in registry.entries().items():
        m = e.manifest
        # Only skill packs make the library (and an own client's agent mode that offers skills).
        if e.source_dir is None or (m.kind != library.PACK
                                    and (m.pack is None or not m.pack.skills)):
            assert entry_id not in shipped, entry_id
            continue
        row = shipped[entry_id]
        assert row["pinned"] == upstream.read_record(e.source_dir)["commit"] \
            == e.manifest.upstream.commit, entry_id
        assert row["area"] == areas.area(e.manifest), entry_id
        # A pack whose skills are another entry's (pack.skills_from) lists them from that
        # entry's source.
        from harness.entries import packs

        # (And a non-free part's from its own copy: manifest nonfree_parts.)
        try:
            source = packs.skills_source(e)
        except ValueError as exc:
            # A fresh clone has not fetched every source yet (catalog_upstream/ holds
            # only the records): the pinned/area assertions above still hold, only the
            # path-prefix check needs the fetched tree, so skip just that entry's.
            if "source is not fetched yet" not in str(exc):
                raise
            continue
        roots = (registry.checkout_path(source),
                 *(manifest.part_path(m, p) for p in m.nonfree_parts))
        assert all(s["path"].startswith(roots) for s in row["skills"]), entry_id
    doc, behind = library.generate()
    assert behind == []
    assert doc["entries"] == shipped
    import scripts.tool_search_skills as script

    assert script.main(["--check"]) == 0


# The library comes from the shipped file, never the sources: with no source fetched it has
# every skill. Making the file where a source is missing keeps that entry's rows, and names it
# when they were made for another commit.
def test_the_library_needs_no_sources(monkeypatch):
    def no_source(e, root):
        return None

    with_sources = [s.id for s in library.skills()]
    monkeypatch.setattr(library, "from_source", no_source)
    assert [s.id for s in library.skills()] == with_sources and len(with_sources) > 300
    current = library.read_skills()
    doc, behind = library.generate(current=current)
    assert behind == [] and doc["entries"] == current["entries"]
    moved = {**current, "entries": {**current["entries"],
                                    "pm-claude-skills": {**current["entries"]["pm-claude-skills"],
                                                      "pinned": "0" * 40}}}
    _doc, behind = library.generate(current=moved)
    assert behind == ["pm-claude-skills"]


# A skill of an entry that is not installed (its source not fetched) is found, and search_tools
# marks it not installed with its measured size, so Haskap can ask before planning with it.
def test_a_skill_of_an_entry_not_installed_is_found_with_its_size(monkeypatch):
    from harness.entries import sizes, upstream

    real = upstream.missing_source
    monkeypatch.setattr(upstream, "missing_source",
                        lambda root: root.name == "academic-research-skills" or real(root))
    # Its own downloads (Pandoc, Tectonic) are not installed either.
    from harness.entries import install

    was = install.installed
    monkeypatch.setattr(install, "installed",
                        lambda e: None if e.id == "academic-research-skills" else was(e))

    def no_source(e, root):
        raise AssertionError("search read a source")

    monkeypatch.setattr(library, "from_source", no_source)
    monkeypatch.setattr(ts, "model_embedder", lambda: (None, "no model in this test"))
    monkeypatch.setattr(ts, "_LIB", {})
    text, error = tools.search_tool().handler(
        {"query": "screen titles and abstracts for my systematic review with PRISMA counts"})
    out = json.loads(text)
    assert not error and out["mode"] == "keyword"
    hit = next(r for r in out["results"] if r["skill"] == "sr-screener")
    assert hit["entry"] == "academic-research-skills" and hit["installed"] is False
    assert hit["size"] == sizes.estimate("academic-research-skills")["words"]
    assert hit["size"].startswith("about ")
    assert "sets: install" in out["install"]


# The model embeds the library's documents a batch to a request, each with its own time, so the
# whole index is never held to one request's; a request's text is a query, sent alone.
def test_the_index_is_embedded_a_batch_at_a_time(monkeypatch):
    from harness.tool_search import worker

    calls = []

    def embed(rt, texts, *, query, seconds):
        calls.append((len(texts), query, seconds))
        return [[float(i)] for i in range(len(texts))]
    monkeypatch.setattr(worker, "embed", embed)
    m = ts.ModelEmbedder(type("Rt", (), {"name": "m", "revision": "r"})())
    n = ts.DOCUMENTS_AT_ONCE * 2 + 5
    assert len(m([f"doc {i}" for i in range(n)], query=False)) == n
    assert calls == [(ts.DOCUMENTS_AT_ONCE, False, 600.0)] * 2 + [(5, False, 600.0)]
    calls.clear()
    m(["a query"], query=True)
    assert calls == [(1, True, 60.0)]


# A kept worker whose CPU time is used up at a request is followed by a new one, which answers it, so
# the library's index is made whole on a slow computer too; one that ends at its first request is not
# started again and again.
def test_a_worker_that_used_up_its_time_is_followed_by_a_new_one(monkeypatch):
    import base64

    from harness.tool_search import worker

    started, has = [], 2    # (Each worker answers two requests.)

    class Proc:
        def __init__(self):
            self.left = has

        def poll(self):
            return None

    def start(self):
        started.append(1)
        self.proc = Proc()

    def ask(self, req, seconds):
        if not self.proc.left:
            self.proc = None
            raise worker.WorkerEnded("the search model's worker ended: ")
        self.proc.left -= 1
        n = len(req["texts"])
        return {"ok": True, "dim": 1, "count": n, "vectors": base64.b64encode(bytes(4 * n)).decode()}
    monkeypatch.setattr(worker.Worker, "start", start)
    monkeypatch.setattr(worker.Worker, "_ask", ask)
    w = worker.Worker(type("Rt", (), {"home": "/none"})())
    for _ in range(5):
        assert len(w.embed(["a", "b"], query=False)) == 2
    assert len(started) == 3
    w.proc, has = None, 0
    with pytest.raises(worker.WorkerEnded):
        w.embed(["a"], query=False)
    assert len(started) == 4
    w.proc = None
