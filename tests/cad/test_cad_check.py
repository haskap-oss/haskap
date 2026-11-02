# tests/cad/test_cad_check.py
# Purpose: Checks Haskap's own CAD check: fresh on the submitted candidate commit, independent of the builder's report, and never reusing evidence of an earlier candidate.
# Used by: pytest (scripts/run_tests.py collects it).
# Journeys 11 and 12 (CAD part). The candidates are stand-in models (a parametric enclosure:
# base, lid with a hole, pin) committed to a disposable git repository, checked by the real
# CAD tools (harness.cad.check; the `cad` fixture skips without them, or fails with
# HASKAP_CAD_TESTS set). A correct candidate passes every criterion; a wrong dimension, a
# missing hole and fused parts each fail the criterion they break while a builder's report
# claims success; committed exports the source no longer makes are found; a new candidate gets
# no evidence until the check runs on it, and altered evidence is not used. The results reach
# the acceptance evidence (harness.decide.completeness) as objective checks. No model is asked.

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.support.cad_world import cad_fixture  # noqa: F401 - the `cad` fixture

CRITERIA = (
    "The assembly has exactly 3 separate parts: base, lid and pin.",
    "The base measures 60 x 40 x 30 mm.",
    "The lid has 1 hole of diameter 6 mm +/- 0.05.",
    "The radial clearance between the lid and the pin is 0.2 mm +/- 0.02.",
    "The lid and the pin do not overlap.",
    "The README says how to change the hole size.",
)
ITEMS = [(f"AC{i}", t) for i, t in enumerate(CRITERIA, 1)]

# The enclosure, parametric; flaws are made by changing PARAMS or the PARTS line.
MODEL = '''from build123d import Align, Box, Cylinder
PARAMS = dict(l=60.0, w=40.0, h=30.0, wall=2.0, lid_t=3.0, hole_r=3.0, clearance=0.2, pin_len=12.0)
P = PARAMS
UNITS = "mm"
base = Box(P["l"], P["w"], P["h"], align=Align.MIN)
pocket = Box(P["l"] - 2 * P["wall"], P["w"] - 2 * P["wall"], P["h"], align=Align.MIN)
base = base - pocket.translate((P["wall"], P["wall"], P["wall"]))
base.label = "base"
lid = Box(P["l"], P["w"], P["lid_t"], align=Align.MIN)
HOLE = Cylinder(P["hole_r"], P["lid_t"] * 3,
                align=(Align.CENTER, Align.CENTER, Align.MIN)).translate((P["l"] / 2, P["w"] / 2, 0))
lid = (lid - HOLE).translate((0, 0, P["h"]))
lid.label = "lid"
pin_r = P["hole_r"] - P["clearance"]
pin = Cylinder(pin_r, P["pin_len"], align=(Align.CENTER, Align.CENTER, Align.MIN))
pin = pin.translate((P["l"] / 2, P["w"] / 2, P["h"] - 4))
pin.label = "pin"
PARTS = [base, lid, pin]
ASSEMBLY = {"name": "enclosure"}
'''
FLAWS = {
    "wrong dimension": ('h=30.0', 'h=25.0'),
    "missing hole": ('lid = (lid - HOLE)', 'lid = (lid)'),
    "fused parts": ('PARTS = [base, lid, pin]', 'PARTS = [(base + lid), pin]\nPARTS[0].label = "base"'),
}
BUILDER_REPORT = ("Built the enclosure: base 60 x 40 x 30 mm, lid with one 6 mm hole, pin with "
                  "0.2 mm radial clearance; three separate parts; every criterion is met.")


# Runs git in repo with a fixed identity.
# Returns: its stdout, stripped.
def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@e",
                           *args], check=True, capture_output=True, text=True).stdout.strip()


# Commits files (path -> text; None removes) to repo, creating it on first use.
# Returns: The commit sha.
def _commit(repo: Path, files: dict, message: str = "candidate") -> str:
    if not (repo / ".git").exists():
        repo.mkdir(parents=True)
        _git(repo, "init", "-q", "-b", "main")
    for rel, text in files.items():
        p = repo / rel
        if text is None:
            p.unlink()
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text) if isinstance(text, bytes) else p.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


# Runs the CAD check on commit of repo, on that commit's files only.
# Returns: The record.
def _check(repo: Path, commit: str, run_dir: Path, cid: str, items=ITEMS) -> dict:
    from harness.cad import check
    from harness.review import tree_binding
    from harness.runtime import git_ops

    tree = git_ops.export_tree(repo / ".git", commit, run_dir / "trees" / commit[:16])
    return check.run(tree=tree, commit=commit, tree_sha=tree_binding.tree_of(repo, commit),
                     candidate_id=cid, run_dir=run_dir, items=items)


# Returns: {criterion id: result} of a record.
def _results(rec: dict) -> dict:
    return {cid: c["result"] for cid, c in rec["criteria"].items()}


# The correct candidate passes every check and every CAD criterion, its exports re-open, the
# views are rendered from its geometry, and the README criterion is left to other evidence.
def test_a_correct_candidate_passes_from_its_own_geometry(cad, tmp_path):
    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    commit = _commit(repo, {"cad/model.py": MODEL, "README.md": "x"})
    rec = _check(repo, commit, run_dir, "c1")
    assert rec["state"] == "passed", rec["checks"]
    assert _results(rec) == {f"AC{i}": "passed" for i in range(1, 6)}
    checks = {c["id"]: c["ok"] for c in rec["checks"]}
    assert checks["reopen"] is True and checks["export"] is True and checks["valid"] is True
    assert checks["drawing"] is True
    assert "same kernel" in rec["kernel"]["reopen"] and "build123d" in rec["kernel"]["reopen"]
    assert rec["candidate"]["commit"] == commit and len(rec["candidate"]["tree"]) == 40
    assert {v["name"] for v in rec["views"]} == {"iso", "front", "top", "right", "section"}
    out = run_dir / "cad" / commit[:12]
    assert all((out / v["path"]).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" for v in rec["views"])
    assert (out / "exports" / "assembly.step").read_bytes().startswith(b"ISO-10303-21")
    assert (out / "exports" / "drawing.svg").read_bytes().startswith(b"<svg")
    assert (out / "exports" / "drawing.pdf").read_bytes().startswith(b"%PDF-")
    manifest = json.loads((out / "exports" / "assembly.json").read_text())
    assert [p["name"] for p in manifest["parts"]] == ["base", "lid", "pin"]
    assert manifest["source"]["sha256"] == rec["source"]["sha256"]
    drawing = json.loads((out / "exports" / "drawing-elements.json").read_text())
    assert drawing["format"] == "haskap-cad-drawing-elements/1"
    assert drawing["source"] == "cad/model.py" and drawing["candidate"] == rec["candidate"]
    elements = {e["id"]: e for e in drawing["elements"]}
    dimension = elements["dimension-base-X"]["provenance"]
    assert dimension["parameter"] in {"l", "h"}
    assert {k: v for k, v in dimension.items() if k != "parameter"} == {
        "part": "base", "value": 60.0, "units": "mm", "source": "cad/model.py"}
    assert elements["hole-lid-1"]["provenance"]["parameter"] == "hole_r"
    assert elements["title-block"]["provenance"]["build"] == commit


# The SVG and PDF are live followers of the exact model version, with the drawing's resolved
# element map carried on each artifact version for review annotations.
def test_drawing_artifacts_follow_the_model_with_their_element_map(cad, tmp_path):
    from harness.cad import check
    from harness.record import artifacts

    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    commit = _commit(repo, {"cad/model.py": MODEL, "README.md": "x"})
    engine = SimpleNamespace(
        doc={"artifacts": {"current": {"candidate_id": "c1", "commit": commit}},
             "steps": {"s1": {"report": BUILDER_REPORT, "done": True}}},
        ticket=SimpleNamespace(acceptance_criteria=CRITERIA, definition_of_done=""),
        run_dir=run_dir, facts={},
        _tree_at=lambda c: _tree(repo, c, run_dir),
        _tree_sha=lambda c: _git(repo, "rev-parse", f"{c}^{{tree}}"))
    rec = check.for_engine(engine)
    assert rec["state"] == "passed", rec["checks"]
    rows = artifacts.listing(run_dir)
    model = next(a for a in rows if a["kind"] == "cad-model")
    elements = json.loads(
        (check.record_dir(run_dir, commit) / "exports" / "drawing-elements.json").read_text()
    )["elements"]
    drawings = [a for a in rows if a["kind"] == "cad-drawing"]
    assert {a["name"] for a in drawings} == {"drawing.svg", "drawing.pdf"}
    for drawing in drawings:
        assert drawing["from"] == model["id"] and drawing["from_kind"] == "cad-model"
        assert drawing["latest"]["source_artifact"] == model["id"]
        assert drawing["latest"]["source_version"] == model["latest_version"]
        assert drawing["latest"]["commit"] == commit
        assert drawing["latest"]["element_map"] == elements
        assert drawing["latest"]["snapshot"]
    events = [json.loads(line) for line in (run_dir / artifacts.FILE).read_text().splitlines()]
    for event in (e for e in events if e.get("kind") == "cad-drawing"):
        assert event["live"] is True and event["follows"] is True
        assert event["element_map"] == "engineering-drawing"


# The assembly manifest the check exports (assembly.json) keeps what STEP does not: the part
# names, the hierarchy with its sub-assemblies, the units and each part's transform, and it is
# bound to the candidate the check ran on; opened again from the STEP files with it, the model
# keeps the same names and hierarchy.
def test_the_assembly_manifest_keeps_the_hierarchy_units_transforms_and_candidate(cad, tmp_path):
    from harness.cad import confined

    nested = MODEL.replace('ASSEMBLY = {"name": "enclosure"}',
                           'ASSEMBLY = {"name": "enclosure", "parent": {"lid": "cover", '
                           '"pin": "cover", "cover": "enclosure"}}')
    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    commit = _commit(repo, {"cad/model.py": nested, "README.md": "x"})
    rec = _check(repo, commit, run_dir, "c7")
    assert rec["state"] == "passed", rec["checks"]
    out = run_dir / "cad" / commit[:12] / "exports"
    manifest = json.loads((out / "assembly.json").read_text())
    assert manifest["name"] == "enclosure" and manifest["units"] == "mm"
    assert {p["name"]: p["parent"] for p in manifest["parts"]} == {
        "base": "enclosure", "lid": "cover", "pin": "cover"}
    assert manifest["assemblies"] == [{"name": "cover", "parent": "enclosure"}]
    from harness.cad.check import _selection

    selected = _selection(out.parent)
    cover = next(p for p in selected if p["name"] == "cover")
    assert cover["kind"] == "assembly" and cover["children"] == ["lid", "pin"]
    base = next(p for p in selected if p["name"] == "base")
    assert base["geometry"]["volume"] > 0 and base["relations"]
    identity = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0],
                [0.0, 0.0, 0.0, 1.0]]
    assert all(p["transform"] == identity for p in manifest["parts"])
    assert manifest["candidate"] == rec["candidate"] == {
        "id": "c7", "commit": commit, "tree": rec["candidate"]["tree"]}
    # The record binds the manifest by its digest.
    assert rec["files"]["exports/assembly.json"] == _sha(out / "assembly.json")
    # Opened from the STEP files and the manifest (no source), the hierarchy is the same.
    (tmp_path / "w").mkdir()
    seen = confined.request({"op": "model", "steps": str(out)}, cwd=out, readable=[out],
                            writable=[tmp_path / "w"],
                            limits=confined.Limits(cpu_seconds=120, memory_mb=4096,
                                                   wall_seconds=180.0))
    assert seen["ok"] and seen["name"] == "enclosure" and seen["units"] == "mm", seen
    assert seen["parents"] == {"base": "enclosure", "lid": "cover", "pin": "cover",
                               "cover": "enclosure"}, seen


# Returns: The sha256 hex digest of a file.
def _sha(path: Path) -> str:
    import hashlib

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# Each flaw fails the criterion it breaks, whatever the builder's report says: the check reads
# the candidate's commit and the task's criteria, never the report (J11).
@pytest.mark.parametrize("flaw,broken", [("wrong dimension", "AC2"), ("missing hole", "AC3"),
                                         ("fused parts", "AC1")])
def test_a_flawed_candidate_fails_whatever_the_builder_reports(cad, tmp_path, flaw, broken):
    from harness.cad import check

    old, new = FLAWS[flaw]
    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    commit = _commit(repo, {"cad/model.py": MODEL.replace(old, new), "README.md": "x"},
                     message=BUILDER_REPORT)
    # The engine's view of the step: the builder's answer claims success.
    engine = SimpleNamespace(
        doc={"artifacts": {"current": {"candidate_id": "c1", "commit": commit}},
             "steps": {"s1": {"report": BUILDER_REPORT, "done": True}}},
        ticket=SimpleNamespace(acceptance_criteria=CRITERIA, definition_of_done=""),
        run_dir=run_dir, facts={},
        _tree_at=lambda c: _tree(repo, c, run_dir), _tree_sha=lambda c: _git(repo, "rev-parse",
                                                                             f"{c}^{{tree}}"))
    rec = check.for_engine(engine)
    assert rec["state"] == "failed"
    assert _results(rec)[broken] == "failed", rec["criteria"]
    assert engine.facts["cad_check"] == {"passed": False, "state": "failed", "commit": commit,
                                         "record": f"cad/{commit[:12]}/validation.json"}
    if flaw == "fused parts":
        assert _results(rec)["AC3"] == "no_result"      # there is no lid to measure


# A model that does not use Haskap's pinned CAD library through its source (another CAD
# package such as cadquery, directly or through the candidate's own module, a source without
# build123d, or one that loads code around the import system) is refused with the reason the
# builder is sent, and is never run; the pinned one passes this check.
@pytest.mark.parametrize("files,said", [
    ({"cad/model.py": "import cadquery as cq\nPARTS = [cq.Workplane().box(1, 1, 1)]\n"},
     ("cad/model.py uses cadquery: Haskap builds CAD models only with its pinned CAD library, "
      "build123d")),
    ({"cad/model.py": "from build123d import Box\nfrom cad.shapes import tube\nPARTS = [tube()]\n",
      "cad/__init__.py": "", "cad/shapes.py": "from OCP.BRepPrimAPI import X\n"},
     "cad/model.py uses OCP"),
    ({"cad/model.py": "import math\nPARTS = []\n"}, "cad/model.py does not import build123d"),
    ({"cad/model.py": "import sys\nsys.path.insert(0, '/x')\nfrom build123d import Box\n"},
     "cad/model.py changes sys.path"),
], ids=["cadquery", "ocp-in-own-module", "no-build123d", "sys-path"])
def test_a_model_off_the_pinned_cad_library_is_refused_unrun(cad, tmp_path, files, said):
    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    commit = _commit(repo, files)
    rec = _check(repo, commit, run_dir, "c1")
    assert rec["state"] == "failed"
    [lib] = [c for c in rec["checks"] if c["id"] == "pinned_library"]
    assert lib["ok"] is False and said in lib["detail"], lib
    assert "not allowed" in lib["detail"]
    assert [c["id"] for c in rec["checks"]] == ["pinned_library"] and not rec["exports"]
    good = _check(repo, _commit(repo, {"cad/model.py": MODEL}), tmp_path / "run2", "c2")
    assert next(c for c in good["checks"] if c["id"] == "pinned_library")["ok"] is True


# Returns: The files of commit exported for the engine stand-in.
def _tree(repo: Path, commit: str, run_dir: Path) -> Path:
    from harness.runtime import git_ops

    return git_ops.export_tree(repo / ".git", commit, run_dir / "loop" / "trees" / commit[:16])


# A candidate whose committed STEP files are an earlier version's (the source changed, the
# exports did not) is found: they are not what its source makes (J11, misleading report).
def test_committed_exports_the_source_no_longer_makes_are_found(cad, tmp_path):
    from harness.cad import confined

    work = tmp_path / "work"
    (work / "cad").mkdir(parents=True)
    (work / "cad" / "model.py").write_text(MODEL)
    exported = confined.request({"op": "export", "source": "cad/model.py",
                                 "out": str(work / "cad" / "export")}, cwd=work,
                                writable=[work / "cad" / "export"])
    assert exported["ok"], exported
    files = {str(p.relative_to(work)): p.read_bytes() for p in (work / "cad" / "export").rglob("*")
             if p.is_file()}
    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    first = _commit(repo, {"cad/model.py": MODEL, **files})
    rec = _check(repo, first, run_dir, "c1")
    assert {c["id"]: c["ok"] for c in rec["checks"]}["committed_exports"] is True
    second = _commit(repo, {"cad/model.py": MODEL.replace("hole_r=3.0", "hole_r=4.0")},
                     message="Moved to a 8 mm hole and re-exported")
    rec = _check(repo, second, run_dir, "c2")
    ce = next(c for c in rec["checks"] if c["id"] == "committed_exports")
    assert ce["ok"] is False and "not what the source makes now" in ce["detail"]
    assert "parts/lid.step" in ce["detail"] and "parts/base.step" not in ce["detail"]


# Evidence binds to one commit: a changed candidate has none until the check runs on it, the
# earlier candidate's record is never used for it, and a record whose files changed is not
# used at all (J12, stale evidence).
def test_evidence_of_an_earlier_candidate_is_never_used_for_changed_geometry(cad, tmp_path):
    from harness.cad import check

    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    first = _commit(repo, {"cad/model.py": MODEL})
    assert _check(repo, first, run_dir, "c1")["state"] == "passed"
    second = _commit(repo, {"cad/model.py": MODEL.replace("hole_r=3.0", "hole_r=4.0")})
    assert check.bound(run_dir, second) is None
    stale = check.objective_entries(run_dir, second, "c2", ITEMS)
    assert set(stale) == {"AC1", "AC2", "AC3", "AC4", "AC5"}
    assert {e["result"] for e in stale.values()} == {"no_result"}
    assert "has not run on this candidate" in stale["AC3"]["detail"]
    rec = _check(repo, second, run_dir, "c2")
    assert _results(rec)["AC3"] == "failed" and _results(rec)["AC4"] == "passed"
    assert check.objective_entries(run_dir, second, "c2", ITEMS)["AC3"]["result"] == "failed"
    # The first candidate's record stays its own, until one of its files is changed.
    assert check.bound(run_dir, first)["candidate"]["commit"] == first
    view = run_dir / "cad" / first[:12] / "views" / "iso.png"
    view.write_bytes(view.read_bytes() + b"\0")
    assert check.bound(run_dir, first) is None


# The check's results are the candidate's acceptance evidence: objective checks Haskap ran
# (verified), a failed one (failed), and a criterion it cannot read stays as other evidence
# leaves it; never verified by the builder's or a reviewer's account.
def test_the_results_are_objective_acceptance_evidence(cad, tmp_path):
    from harness.decide import completeness as cp
    from harness.models import Ticket

    old, new = FLAWS["missing hole"]
    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    commit = _commit(repo, {"cad/model.py": MODEL.replace(old, new), "README.md": "x"})
    _check(repo, commit, run_dir, "c1")
    build = SimpleNamespace(worktree_path=str(repo), candidate_id="c1", commit_sha=commit,
                            test_results=None, gate_diff=None)
    ticket = Ticket(id="T-1", problem="An enclosure", definition_of_done="d",
                    acceptance_criteria=CRITERIA)
    report = cp.evaluate_run(ticket=ticket, build=build, outcome=None, specialists=None,
                             run_dir=run_dir, round_no=1)
    rows = {c["id"]: c for c in report.criteria}
    assert cp.acceptance_class(rows["AC2"]["state"]) == "verified"
    assert rows["AC3"]["status"] == "failing" and cp.acceptance_class(rows["AC3"]["state"]) == "failed"
    [e] = [e for e in rows["AC3"]["evidence"] if e["kind"] == "objective"]
    assert e["verified_by"] == "haskap:cad-check" and "hole" in e["detail"]
    assert all(e["kind"] != "objective" for e in rows["AC6"]["evidence"])
    assert cp.acceptance_class(rows["AC6"]["state"]) != "verified"
    assert "AC3" in report.blocking


# A desk lamp joint as a real run made it: a base with two ears (a clevis) and a hole through
# both on one axis, and an arm turned 45 degrees about X between them. A plate with one through
# hole beside it.
JOINT = '''from build123d import Box, Cylinder, Pos, Rot
base = Box(60, 40, 10)
for x in (-20, 20):
    base = base + Pos(x, 0, 15) * Box(8, 30, 30)
base = base - Pos(0, 0, 20) * Rot(0, 90, 0) * Cylinder(2.575, 80)
base.label = "base"
TURN = Pos(0, 0, 60) * Rot(45, 0, 0)
arm = TURN * Box(10, 80, 10)
arm.label = "arm"
plate = Pos(0, 0, -40) * (Box(50, 30, 5) - Cylinder(3, 20))
plate.label = "plate"
PARTS = [base, arm, plate]
ASSEMBLY = {"name": "joint"}
'''
JOINT_CRITERIA = [
    ("AC1", "The base has 2 holes of diameter 5.15 mm, one through each ear."),
    ("AC2", "The arm measures 80 x 10 x 10 mm in its local coordinates."),
    ("AC3", "The arm measures 80 x 10 x 10 mm."),
    ("AC4", "The plate has 1 hole of diameter 6 mm."),
    ("AC5", "The arm measures 80 x 12 x 10 mm in its local coordinates."),
]


# Holes are counted by the kernel's faces: two coaxial holes, one through each ear of a clevis,
# with open space between them, are 2 holes (not one per axis), and a plate's one through hole
# is 1. A part turned in the model measures as it was made in its own coordinates (its minimal
# oriented box), where the sentence says so; a size that names no frame and meets only there is
# not failed but handed to the CAD Reviewer, with the reason; a wrong size fails in either frame.
def test_holes_count_by_faces_and_a_turned_part_measures_in_its_own_coordinates(cad, tmp_path):
    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    commit = _commit(repo, {"cad/model.py": JOINT})
    rec = _check(repo, commit, run_dir, "c1", items=JOINT_CRITERIA)
    got = rec["criteria"]
    assert _results(rec) == {"AC1": "passed", "AC2": "passed", "AC3": "to_reviewer",
                             "AC4": "passed", "AC5": "failed"}, got
    assert "2 hole(s) of diameter 5.15" in got["AC1"]["detail"]
    assert "in its local coordinates" in got["AC2"]["said"][0]
    assert "minimal oriented box" in got["AC2"]["detail"]
    assert "63.6" in got["AC3"]["detail"] and "CAD Reviewer judges it" in got["AC3"]["detail"]
    criteria = next(c for c in rec["checks"] if c["id"] == "criteria")
    assert criteria["ok"] is False and "not met: AC5" in criteria["detail"] \
        and "for the CAD Reviewer to judge: AC3" in criteria["detail"]
    parts = json.loads((run_dir / "cad" / commit[:12] / "measurements.json").read_text())["parts"]
    ears = parts["base"]["holes"]
    assert len(ears) == 2 and ears[0]["axis"] == ears[1]["axis"], ears
    assert ears[0]["span"][1] < ears[1]["span"][0], ears
    # Without the failing size, only the frame no sentence names is left to the reviewer: the
    # check passes.
    rec2 = _check(repo, commit, tmp_path / "run2", "c1", items=JOINT_CRITERIA[:4])
    assert rec2["state"] == "passed", rec2["checks"]


# A frame the model declares for a part (ASSEMBLY "frame") is the part's own coordinates: its
# manifest keeps it, and a length, width or height "in its local coordinates" is measured along
# that frame's axes.
def test_a_declared_frame_gives_a_parts_own_axes(cad, tmp_path):
    framed = JOINT.replace('ASSEMBLY = {"name": "joint"}',
                           'ASSEMBLY = {"name": "joint", "frame": {"arm": TURN}}')
    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    commit = _commit(repo, {"cad/model.py": framed})
    items = [("AC1", "The arm's width is 80 mm in its local coordinates."),
             ("AC2", "The arm's height is 10 mm in its local coordinates."),
             ("AC3", "The arm's height is 80 mm in its own coordinates.")]
    rec = _check(repo, commit, run_dir, "c1", items=items)
    assert _results(rec) == {"AC1": "passed", "AC2": "passed", "AC3": "failed"}, rec["criteria"]
    assert "the frame its model declares" in rec["criteria"]["AC1"]["detail"]
    manifest = json.loads((run_dir / "cad" / commit[:12] / "exports" / "assembly.json").read_text())
    arm = next(p for p in manifest["parts"] if p["name"] == "arm")
    assert len(arm["frame"]) == 4 and arm["frame"][3] == [0.0, 0.0, 0.0, 1.0]


# A one-part duct adapter: a 124 x 79 x 10 mm flange under a round outlet, 75 mm outside and
# 71 mm inside, 80 mm tall overall; its part is named duct_adapter, not as the criteria say.
ADAPTER = '''from build123d import Align, Box, Cylinder
flange = Box(124, 79, 10, align=(Align.CENTER, Align.CENTER, Align.MIN))
outlet = Cylinder(37.5, 70, align=(Align.CENTER, Align.CENTER, Align.MIN)).translate((0, 0, 10))
bore = Cylinder(35.5, 90, align=(Align.CENTER, Align.CENTER, Align.MIN))
adapter = flange + outlet - bore
adapter.label = "duct_adapter"
PARTS = [adapter]
ASSEMBLY = {"name": "duct_adapter"}
'''
ADAPTER_CRITERIA = [
    ("AC1", "The adapter has a height of 80 mm."),
    ("AC2", "The flange is 10 mm thick."),
    ("AC3", "The outlet has an outer diameter of 75 mm."),
    ("AC4", "The adapter has an inner diameter of 71 mm."),
    ("AC5", "The adapter has a height of 90 mm."),
]


# The sentences a person writes about a one-part model are measured on that part, whatever it
# is named: "has a height of" is a height (never a part named "a"), the outlet's outer diameter
# is its round end's, a feature's size the whole part does not show is for the CAD Reviewer with
# what was measured, and a wrong height fails.
def test_a_one_part_model_is_measured_as_the_criteria_name_it(cad, tmp_path):
    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    commit = _commit(repo, {"cad/model.py": ADAPTER})
    rec = _check(repo, commit, run_dir, "c1", items=ADAPTER_CRITERIA)
    got = rec["criteria"]
    assert _results(rec) == {"AC1": "passed", "AC2": "to_reviewer", "AC3": "passed",
                             "AC4": "passed", "AC5": "failed"}, got
    assert "no part named 'a'" not in json.dumps(got)
    assert "duct_adapter's height" in got["AC1"]["detail"] and "is 80 mm" in got["AC1"]["detail"]
    assert "'flange' may be a feature of duct_adapter" in got["AC2"]["detail"]
    # The outlet's outer rim, read on its flat end.
    assert "round end of diameter 75 mm" in got["AC3"]["detail"]
    rec2 = _check(repo, commit, tmp_path / "run2", "c1", items=ADAPTER_CRITERIA[:4])
    assert rec2["state"] == "passed", rec2["checks"]


# A builder's test that runs the CAD library (the shape a real CAD Builder wrote: runpy on
# cad/model.py; or pytest.importorskip) can only fail or be skipped in Haskap's tests, which
# cannot import it: the CAD check refuses it with the reason, naming the file, and still runs and
# measures the model. A test that only reads the source as text, and a test the run's base already
# held unchanged, are not refused.
RUNS_MODEL = '''import runpy

model = runpy.run_path("cad/model.py")


def test_parts():
    assert len(model["PARTS"]) == 3
'''
SKIPS = '''import pytest

build123d = pytest.importorskip("build123d")


def test_box():
    assert build123d
'''
READS = '''from pathlib import Path


def test_params_are_named():
    assert "PARAMS" in Path("cad/model.py").read_text()
'''


def test_a_builders_test_that_runs_the_cad_library_is_refused(cad, tmp_path):
    from harness.cad import check

    assert f"Write no test that imports {check.PINNED}" in check.CONTRACT
    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    commit = _commit(repo, {"cad/model.py": MODEL, "cad/test_model.py": RUNS_MODEL,
                            "tests/test_skips.py": SKIPS, "tests/test_reads.py": READS})
    rec = _check(repo, commit, run_dir, "c1")
    row = next(c for c in rec["checks"] if c["id"] == "cad_free_tests")
    assert row["ok"] is False and row["files"] == ["cad/test_model.py", "tests/test_skips.py"], row
    assert "cannot be imported" in row["detail"] and "cad/model.py" in row["detail"]
    assert rec["state"] == "failed"
    # The model was still run and measured: the criteria hold.
    assert _results(rec)["AC2"] == "passed"
    # Without them the check passes; held unchanged from the run's base, they are not the
    # candidate's to answer for.
    clean = _commit(repo, {"cad/test_model.py": None, "tests/test_skips.py": None})
    rec2 = _check(repo, clean, tmp_path / "run2", "c2")
    assert next(c for c in rec2["checks"] if c["id"] == "cad_free_tests")["ok"] is True
    from harness.review import tree_binding
    from harness.runtime import git_ops

    tree = git_ops.export_tree(repo / ".git", commit, tmp_path / "t3")
    rec3 = check.run(tree=tree, commit=commit, tree_sha=tree_binding.tree_of(repo, commit),
                     candidate_id="c3", run_dir=tmp_path / "run3", items=ITEMS, base=tree)
    assert next(c for c in rec3["checks"] if c["id"] == "cad_free_tests")["ok"] is True


# The recipes' shapes, as a CAD Builder makes them (harness/cad/recipes: lofts-and-transitions,
# sheet-metal-bracket): a hollow duct adapter lofted from a square to a circle (the loft's circles
# are freeform curves), and a bracket folded from a 2 mm sheet; the bracket again, lying another
# way in the model.
LOFT = '''from build123d import *
PARAMS = dict(sq=60.0, d=40.0, h=50.0, wall=2.0, flange_t=4.0, flange_extra=12.0)
P = PARAMS
UNITS = "mm"
w = P["wall"]
outer = loft([Rectangle(P["sq"], P["sq"]),
              Circle(P["d"] / 2).rotate(Axis.Z, 45).translate((0, 0, P["h"]))], ruled=True)
sq_in = Rectangle(P["sq"] - 2 * w, P["sq"] - 2 * w)
c_in = Circle(P["d"] / 2 - w).rotate(Axis.Z, 45)
inner = loft([sq_in, c_in.translate((0, 0, P["h"]))], ruled=True)
inner = inner + extrude(sq_in, -1) + extrude(c_in, 1).translate((0, 0, P["h"]))
fl = Rectangle(P["sq"] + P["flange_extra"], P["sq"] + P["flange_extra"]) - sq_in
adapter = outer - inner + extrude(fl, -P["flange_t"])
adapter.label = "adapter"
PARTS = [adapter]
'''
LOFT_CRITERIA = [
    ("AC1", "The adapter has an overall axial length of 54 mm +/- 0.1 mm."),
    ("AC2", "The adapter has an inner diameter of 36 mm +/- 0.1 mm at the round outlet."),
    ("AC3", "The adapter has an outer diameter of 40 mm at the round outlet."),
    ("AC4", "The adapter has an inner diameter of 30 mm at the round outlet."),
    ("AC5", "The flange is 4 mm thick."),
]
SHEET = '''from build123d import *
PARAMS = dict(t=2.0, r=2.0, leg_a=50.0, leg_b=35.0, width=30.0, hole_d=5.5)
P = PARAMS
UNITS = "mm"
t, r = P["t"], P["r"]
c = r + t
edges = [
    Polyline((c, 0), (P["leg_a"], 0), (P["leg_a"], t), (c, t)),
    CenterArc((c, c), r, 270, -90),
    Polyline((t, c), (t, P["leg_b"]), (0, P["leg_b"]), (0, c)),
    CenterArc((c, c), r + t, 180, 90),
]
bracket = extrude(Plane.XZ * make_face(edges), P["width"] / 2, both=True)
bracket -= Pos(15.0, 0, t / 2) * Cylinder(P["hole_d"] / 2, 4 * t)
bracket.label = "bracket"
PARTS = [bracket]
'''
SHEET_CRITERIA = [
    ("AC1", "The bracket has a uniform sheet thickness of 2 mm +/- 0.1 mm."),
    ("AC2", "The bracket has a width of 30 mm."),
    ("AC3", "The bracket is 3 mm thick."),
    ("AC4", "The bracket has 1 hole of diameter 5.5 mm."),
]


# The check fails a criterion only where it measured the fact with confidence (real kernel):
# a lofted outlet's diameters come from the rims of its flat end (inside: passed, a wrong one
# failed: the part has that one round opening); an axial length and a flange's thickness on a
# one-part adapter are for the CAD Reviewer, with what was measured, never "a part named
# 'axial'"; a bent sheet's thickness is the distance between its opposite faces (never its
# box's smallest extent), right or wrong; turned in the model, the bracket's width along
# another axis is for the CAD Reviewer, never failed.
def test_a_cad_fact_fails_only_where_the_check_measured_it_with_confidence(cad, tmp_path):
    repo, run_dir = tmp_path / "repo", tmp_path / "run"
    commit = _commit(repo, {"cad/model.py": LOFT})
    got = _check(repo, commit, run_dir, "c1", items=LOFT_CRITERIA)["criteria"]
    assert {k: v["result"] for k, v in got.items()} == {
        "AC1": "to_reviewer", "AC2": "passed", "AC3": "passed", "AC4": "failed",
        "AC5": "to_reviewer"}, got
    assert "own axis" in got["AC1"]["detail"] and "54" in got["AC1"]["detail"]
    assert "'axial'" not in json.dumps(got)
    assert "round opening of diameter 36 mm" in got["AC2"]["detail"]
    assert "round end of diameter 40 mm" in got["AC3"]["detail"]

    commit = _commit(repo, {"cad/model.py": SHEET})
    got = _check(repo, commit, tmp_path / "run2", "c2", items=SHEET_CRITERIA)["criteria"]
    assert {k: v["result"] for k, v in got.items()} == {
        "AC1": "passed", "AC2": "passed", "AC3": "failed", "AC4": "passed"}, got
    assert "sheet of one thickness" in got["AC1"]["detail"] and "2 mm" in got["AC1"]["detail"]
    assert "smallest extent" not in got["AC3"]["detail"]

    turned = SHEET.replace('PARTS = [bracket]',
                           'bracket = bracket.rotate(Axis.X, 90)\n'
                           'bracket.label = "bracket"\nPARTS = [bracket]')
    commit = _commit(repo, {"cad/model.py": turned})
    got = _check(repo, commit, tmp_path / "run3", "c3", items=SHEET_CRITERIA)["criteria"]
    assert got["AC2"]["result"] == "to_reviewer", got["AC2"]
    assert "Which direction its width runs" in got["AC2"]["detail"]
    assert got["AC1"]["result"] == "passed"
