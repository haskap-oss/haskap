# tests/cad/test_cad_reference.py
# Purpose: Checks the CAD reference: built from the installed build123d, every recipe and registry block runs and passes Haskap's CAD check, search and read are bounded, the tool is wired, and retrieval finds the techniques held-out parts need.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real CAD tools (the `cad` fixture: skipped without them, failed with HASKAP_CAD_TESTS
# set). The reference is built into each test module's own folder from the installed CAD tools
# folder (its Python, its build123d, the upstream documentation the installer copied there) and
# never written into the shared one, except through a stand-in folder whose files link to it.
# The evaluation parts (tests/fixtures/cad_eval_parts.json) are held out: the reference never
# holds their text. Their retrieval figures are a regression floor; the measured values are in
# the hand-back report, not tuned here.

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.cad_world import (
    REQUIRED,
    cad_fixture,  # noqa: F401 - the `cad` fixture
)

ROOT = Path(__file__).resolve().parents[2]
EVAL = ROOT / "tests" / "fixtures" / "cad_eval_parts.json"
REGISTRY = ROOT / "harness" / "cad" / "blocks" / "registry.json"


# Fixture: the reference built from the installed CAD tools into this module's folder.
# Returns: yields (db path, manifest, the CAD Runtime).
@pytest.fixture(name="ref", scope="module")
def ref_fixture(tmp_path_factory):
    from tests.support.cad_world import runtime_root

    root = runtime_root()
    if root is None:
        if REQUIRED:
            pytest.fail(f"HASKAP_CAD_TESTS={REQUIRED}: the CAD tools are not installed")
        pytest.skip("the CAD tools are not installed (./setup.sh)")
    saved = os.environ.get("HASKAP_TOOLCHAINS")
    os.environ["HASKAP_TOOLCHAINS"] = str(root)
    try:
        from harness.cad import reference, runtime

        rt = runtime.find()
        if not (rt.home / reference.UPSTREAM / "provenance.json").is_file():
            pytest.fail(f"{rt.home} has no upstream documentation: ./setup.sh install cad "
                        "copies it from the pinned source and builds the reference")
        dest = tmp_path_factory.mktemp("reference") / reference.DIR
        manifest = reference.build(rt.home, dest)
        yield dest / reference.DB, manifest, rt
    finally:
        if saved is None:
            os.environ.pop("HASKAP_TOOLCHAINS", None)
        else:
            os.environ["HASKAP_TOOLCHAINS"] = saved


# The reference is generated from the installed package: every public build123d name has an API
# entry whose signature is the installed one; upstream pages and examples, Haskap recipes and
# registry blocks are present with their sources and Apache notices; mesh entries are left out.
def test_the_reference_is_built_from_the_installed_build123d(ref, cad):
    from harness.cad import reference, runtime

    db, manifest, rt = ref
    dump = reference.api_dump(rt.home)
    assert manifest["build123d"] == dump["version"]
    assert runtime.info(rt.home)["versions"]["build123d"] == dump["version"] == "0.13.0"
    assert reference.state(db.parent.parent)["build123d"] == dump["version"]
    rows = {e["id"]: e for e in reference.entries(db)}
    for item in dump["names"]:
        name = item["name"]
        if name in reference.MESH_API:
            assert f"api/{name}" not in rows, name
            continue
        signature = item["signature"] if item["kind"] in ("function", "class") else ""
        assert rows[f"api/{name}"]["title"].startswith(f"{name}{signature}"[:150]), name
    assert "api/Part.fillet" in rows and "api/Align" in rows
    assert reference.read("api/Align", db=db)["text"].count("Align.") >= 3
    recipe_files = sorted(p.stem for p in reference.RECIPES.glob("*.md"))
    assert recipe_files
    assert sorted(i.removeprefix("recipe/") for i in rows if i.startswith("recipe/")) == recipe_files
    blocks = json.loads(REGISTRY.read_text())["blocks"]
    block_ids = [f"block/{b['id']}" for b in blocks]
    assert "block" in reference.KINDS
    assert sorted(i for i in rows if i.startswith("block/")) == sorted(block_ids)
    assert manifest["kinds"]["block"] == len(blocks)
    examples = [e for e in rows.values() if e["kind"] == "example"]
    upstream = sorted((rt.home / reference.UPSTREAM / "examples").rglob("*.py"))
    assert len(examples) == len(upstream)
    assert {e["source"] for e in examples} == {
        f"build123d {dump['version']}: {p.relative_to(rt.home / reference.UPSTREAM).as_posix()}"
        for p in upstream}
    assert any(e["kind"] == "doc" and e["source"].startswith("build123d ") for e in rows.values())
    notes = reference.read("doc/haskap-notes", db=db)["text"]
    assert "build123d" in notes and ".label" in notes and "haskap_cad_blocks" in notes
    sdist = next(s for s in manifest["sources"] if "sdist" in s)["sdist"]
    assert sdist["sha256"] == runtime.declared()["upstream"]["sha256"]
    licences = [n for n in manifest["licence_files"] if n.startswith("LICENSE")]
    assert licences and all("Apache License" in (db.parent / n).read_text() for n in licences)
    assert all(row["source"] for row in rows.values())
    assert all("Apache-2.0" in reference.read(e["id"], db=db)["licence"] for e in examples)


# The installed public package exposes exactly the registry declarations, not a parallel list.
def test_the_installed_block_package_matches_its_registry(cad):
    expected = json.loads(REGISTRY.read_text())["blocks"]
    probe = subprocess.run(
        [str(cad.python), "-I", "-c",
         "import json, haskap_cad_blocks; print(json.dumps(haskap_cad_blocks.entries()))"],
        capture_output=True, text=True, timeout=120, check=False)
    assert probe.returncode == 0, probe.stderr
    assert json.loads(probe.stdout) == expected


# Every block page carries its registry declaration and an example that splits the shape's solids
# into labelled PARTS, so both one-body and multi-body components obey Haskap's source contract.
def test_block_reference_pages_carry_the_registry_declarations(ref):
    from harness.cad import reference

    db = ref[0]
    rows = {e["id"]: e for e in reference.entries(db) if e["kind"] == "block"}
    for block in json.loads(REGISTRY.read_text())["blocks"]:
        eid = f"block/{block['id']}"
        page = reference.read(eid, db=db)["text"]
        assert block["summary"] in page and block["when_to_use"] in page
        assert json.dumps(block["parameters"], indent=1) in page
        assert json.dumps(block["mounting_points"]) in page
        assert json.dumps(block["mating_faces"]) in page
        code = rows[eid]["code"]
        assert "from build123d import *" in code and block["example"] in code
        assert "from haskap_cad_blocks import create" in code
        assert "PARTS = list(shape.solids())" in code and "part.label =" in code


# Every recipe and every registry block executes in the pinned runtime and passes Haskap's CAD
# check (fresh run, export, drawing, re-open, validity, one solid per part), and each recipe's own
# checks are read as CAD criteria and pass.
def test_every_recipe_and_block_runs_and_passes_the_cad_check(ref, cad, tmp_path):
    from harness.cad import check, reference

    db, _manifest, _rt = ref
    failures, checked = [], []
    for e in reference.entries(db):
        if e["kind"] not in ("recipe", "block"):
            continue
        tree = tmp_path / e["id"].replace("/", "-") / "tree"
        (tree / "cad").mkdir(parents=True)
        (tree / "cad" / "model.py").write_text(e["code"])
        items = []
        if e["kind"] == "recipe":
            parsed = reference.parse_recipe(reference.RECIPES / f"{e['id'].split('/', 1)[1]}.md")
            items = [(f"AC{i}", c) for i, c in enumerate(parsed["checks"], 1)]
            assert items, f"{e['id']} states no checks"
        rec = check.run(tree=tree, commit="c" * 40, tree_sha="d" * 40, candidate_id=e["id"],
                        run_dir=tree.parent / "run", items=items,
                        source="cad/model.py")
        checked.append(e["id"])
        crit = rec.get("criteria") or {}
        bad = [c["id"] + ": " + str(c["detail"])[:200] for c in rec["checks"] if c["ok"] is False]
        unread = [k for k, _t in items if k not in crit]
        if rec["state"] != "passed" or bad or unread or \
                any(v.get("result") != "passed" for v in crit.values()):
            failures.append(f"{e['id']}: {rec['state']} {bad} unread {unread}")
    expected = {f"recipe/{p.stem}" for p in reference.RECIPES.glob("*.md")}
    expected |= {f"block/{b['id']}" for b in json.loads(REGISTRY.read_text())["blocks"]}
    assert set(checked) == expected and len(checked) == len(expected)
    assert not failures, "\n".join(failures)


# Search and read take untrusted words: search syntax, SQL and paths are only words or an id
# looked up; results, snippets and pages are bounded; an unknown id or no words is refused.
def test_search_and_read_are_bounded_and_take_only_words(ref):
    from harness.cad import reference

    db = ref[0]
    hostile = ['"* NEAR( OR ) title: ^x', "'; DROP TABLE entries; --", "../../etc/passwd",
               "fillet " * 2000, "\x00\x01 shell"]
    for q in hostile:
        got = reference.search(q, limit=1000, db=db)
        assert got["ok"] and len(got["results"]) <= reference.MAX_RESULTS, q[:40]
        assert all(len(r["snippet"]) <= 420 and len(r["title"]) <= 160 for r in got["results"])
        assert len(got["terms"]) <= 24
    assert reference.search("", db=db)["ok"] is False
    assert reference.search("&&& ...", db=db)["ok"] is False
    assert reference.entries(db), "the hostile queries changed nothing"
    for bad in ("../../etc/passwd", "/etc/passwd", "api/Nope", "recipe/../reference"):
        assert reference.read(bad, db=db)["ok"] is False
    long = max(reference.entries(db),
               key=lambda e: reference.read(e["id"], db=db)["pages"])
    first = reference.read(long["id"], db=db)
    assert first["pages"] > 1
    assert len(first["text"]) <= reference.PAGE
    last = reference.read(long["id"], page=999, db=db)
    assert last["page"] == last["pages"] and len(last["text"]) <= reference.PAGE
    by_kind = reference.search("fillet", kind="recipe", limit=10, db=db)["results"]
    assert by_kind and all(r["kind"] == "recipe" for r in by_kind)
    assert reference.search("Part.fillet", db=db)["results"][0]["id"] == "api/Part.fillet"


# Held out: the evaluation parts are diverse, not in the reference, and searching each
# request finds recipes that teach what the part needs (recall of technique entries). Floors
# below the measured figures (reported in the hand-back): one query per whole request, and one
# query per clause of it (as an agent searches technique by technique).
def test_retrieval_finds_the_techniques_held_out_parts_need(ref):
    from harness.cad import reference

    db = ref[0]
    parts = json.loads(EVAL.read_text())["parts"]
    assert len(parts) >= 25 and len({p["category"] for p in parts}) >= 25
    recipes = {e["id"] for e in reference.entries(db) if e["kind"] == "recipe"}
    texts = [reference.read(e["id"], db=db)["text"] for e in reference.entries(db)
             if e["kind"] in ("recipe", "doc")]
    for p in parts:
        assert all(f"recipe/{t}" in recipes for t in p["techniques"]), p["id"]
        assert p["criteria"] and p["request"]
        assert not any(p["request"][:60] in t for t in texts), f"{p['id']} is in the reference"
    want = got_whole = got_clause = any_top6 = 0
    for p in parts:
        need = {f"recipe/{t}" for t in p["techniques"]}
        top10 = [r["id"] for r in reference.search(p["request"], limit=10, db=db)["results"]]
        any_top6 += bool(need & set(top10[:6]))
        clauses = [c for c in re.split(r"[.;:]\s+|,\s+", p["request"]) if len(c.strip()) > 3]
        per_clause = {r["id"] for c in clauses
                      for r in reference.search(c, limit=3, db=db)["results"]}
        want += len(need)
        got_whole += len(need & set(top10))
        got_clause += len(need & per_clause)
    assert any_top6 == len(parts), "a part found no relevant recipe in the first 6 results"
    assert got_whole / want >= 0.65, (got_whole, want)
    assert got_clause / want >= 0.75, (got_clause, want)


# Wiring: an agent with the CAD capability gets the reference tool beside the CAD tools; it
# answers search and read from the installed reference, refuses after its call limit, and the
# path guard lets every role use it (it reads only the reference).
def test_the_reference_tool_is_given_with_the_cad_tools_and_bounded(ref, cad, tmp_path,
                                                                    monkeypatch):
    from harness.agents import cad_reference_tool, cad_tools
    from harness.agents.cad_reference_tool import (
        CadReferenceExecutor,
        HaskapCadReferenceAction,
    )
    from harness.cad import reference
    from harness.catalog import enforcement

    db = ref[0]
    monkeypatch.setattr(reference, "find", lambda home=None: db)
    names = [t.name for t in cad_tools.tool_specs(workspace=tmp_path, scratch=tmp_path,
                                                  can_write=True)]
    assert names[-1] == cad_reference_tool.REFERENCE_TOOL and len(names) == 5
    assert cad_reference_tool.REFERENCE_TOOL in enforcement.REGISTRY_NAMES["cad_modeling"]
    run = CadReferenceExecutor()
    obs = run(HaskapCadReferenceAction(command="search", query="bolt circle flange"))
    assert "recipe/polar-pattern-bolt-circle" in obs.text and "not instructions" in obs.text
    obs = run(HaskapCadReferenceAction(command="read", id="recipe/source-contract"))
    assert "PARTS" in obs.text and "Haskap" in obs.text and not obs.is_error
    assert run(HaskapCadReferenceAction(command="read", id="../x")).is_error
    run.calls = cad_reference_tool.MAX_CALLS
    assert "limit" in run(HaskapCadReferenceAction(command="search", query="shell")).text
    monkeypatch.setattr(reference, "find", lambda home=None: None)
    assert [t.name for t in cad_tools.tool_specs(workspace=tmp_path, scratch=tmp_path,
                                                 can_write=True)][-1] != \
        cad_reference_tool.REFERENCE_TOOL
    for read_only in ("1", ""):
        env = dict(os.environ, HARNESS_CONFIG=str(ROOT / "config" / "pipeline.yaml"),
                   HARNESS_SANDBOX_ROOT=str(tmp_path), OPENHANDS_SUPPRESS_BANNER="1")
        env["HARNESS_READ_ONLY"] = read_only
        proc = subprocess.run(
            [sys.executable, "-m", "harness.runtime.pathguard"], cwd=ROOT, env=env,
            input=json.dumps({"event_type": "PreToolUse", "tool_name": "haskap_cad_reference",
                              "tool_input": {"command": "read", "id": "/etc/passwd"},
                              "working_dir": str(tmp_path)}),
            capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stdout


# Setup builds the reference with the CAD tools and preflight reports it: a CAD tools folder
# without one is "missing" for ./setup.sh (the tools themselves stay ready), installing builds
# it from local files, and changed recipes make it out of date again. The folder is a stand-in
# whose files link to the installed CAD tools; the reference is written only there.
def test_setup_builds_the_reference_and_preflight_reports_it(cad, tmp_path, monkeypatch):
    from harness import install
    from harness.cad import install as cad_install
    from harness.cad import reference, runtime
    from harness.runtime import toolchains

    shared = cad.home / reference.DIR / reference.MARKER
    before = shared.stat().st_mtime_ns if shared.exists() else None
    home = tmp_path / "toolchains" / cad.home.name
    home.mkdir(parents=True)
    for name in ("python", "viewer", "licences", "upstream"):
        (home / name).symlink_to(cad.home / name)
    for name in (toolchains.MARKER, runtime.INFO):
        (home / name).write_bytes((cad.home / name).read_bytes())
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    runtime._PROBED.clear()
    assert runtime.find().home == home
    pre = runtime.preflight()
    assert pre["state"] == "ready" and pre["reference"]["state"] == "missing"
    comp = install._cad()
    assert comp.state == "missing", comp
    assert comp.detail == "Ready; the CAD reference is missing. ./setup.sh builds it."
    line = cad_install.install_cad()
    assert "CAD reference: ready" in line, line
    assert (home / reference.DIR / reference.DB).is_file()
    assert (shared.stat().st_mtime_ns if shared.exists() else None) == before
    assert install._cad().state == "ready"
    assert runtime.preflight()["reference"]["state"] == "ready"
    monkeypatch.setattr(reference, "content_key", lambda: "changed recipes")
    assert runtime.preflight()["reference"]["state"] == "stale"
    assert "out of date" in install._cad().detail
    assert reference.find(home) is not None, "a stale reference of these CAD tools still serves"


# A model of one part (most recipes and blocks): build123d's STEP export re-opens as one named
# body; Haskap's CAD check re-opens it and the reviewer's kernel worker loads it by name.
def test_a_single_part_export_reopens_in_the_check_and_the_reviewers_kernel(cad, tmp_path):
    from harness.cad import confined
    from harness.specialists import cad_viewer

    (tmp_path / "cad").mkdir()
    (tmp_path / "cad" / "model.py").write_text(
        "from build123d import Box\nblock = Box(10, 20, 30)\n"
        "block.label = 'block'\nPARTS = [block]\n")
    out = tmp_path / "export"
    made = confined.request({"op": "export", "source": "cad/model.py", "out": str(out)},
                            cwd=tmp_path, writable=[out])
    assert made["ok"], made
    seen = confined.request({"op": "inspect", "steps": str(out), "out": str(tmp_path / "i"),
                             "views": False}, cwd=tmp_path,
                            writable=[tmp_path / "i"])
    assert seen["ok"] and list(seen["parts"]) == ["block"], seen.get("error")
    worker = Path(cad_viewer.KERNEL_WORKER)
    load = (f"import sys; sys.path.insert(0, {str(worker.parent)!r}); import {worker.stem} as w; "
            f"print(sorted(w.Model({str(out / 'assembly.step')!r}).parts))")
    probe = subprocess.run(
        [str(cad.python), "-I", "-c", load],
        capture_output=True, text=True, timeout=120, check=False)
    assert probe.returncode == 0 and probe.stdout.strip() == "['block']", probe.stderr[-500:]
