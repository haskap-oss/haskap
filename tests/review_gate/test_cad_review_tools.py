# tests/review_gate/test_cad_review_tools.py
# Purpose: Checks the CAD Reviewer's 3D tool: fresh pictures for the views it chooses, parts isolated and cut, exact
#   kernel measurements of a known dimension, captures bound to the candidate; no way to change the model or its
#   evidence; and no visual review by a model that is not sent images.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The model is real: a parametric enclosure exported by Haskap's CAD driver on the installed
# CAD tools (tests/support/cad_review_world.py), shown by three-cad-viewer in headless Chrome
# (SwiftShader) and measured by the CAD kernel, both confined. The calls are a SCRIPTED
# STAND-IN for a reviewer model's choices: these tests check what the tool does with each call,
# not any model's visual reasoning. No provider is contacted. Without the CAD tools the tests
# that need them skip (they fail with HASKAP_CAD_TESTS=required); the refusal for a model
# without images needs none.

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents import cad_view_tool as cvt
from harness.specialists import cad_viewer
from tests.support import cad_review_world as world
from tests.support.cad_world import cad_fixture  # noqa: F401 - the `cad` fixture

A = cvt.HaskapCadViewAction


# Returns: the sha256 of a file's bytes.
def _sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


# Returns: {relative path: sha256} of every file under root.
def _tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): _sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


# A tool executor over candidate c's CAD check record, with pictures sent to the model.
def _executor(w, c, findings: Path, **kw) -> cvt.CadViewExecutor:
    params = cvt.review_params(w.run_dir, c, findings, **kw)
    assert params is not None
    ex = cvt.CadViewExecutor(params)
    ex.images = True
    return ex


# Returns: the observation's text, after checking it is not an error.
def _ok(obs) -> str:
    assert not obs.is_error, obs.text
    return obs.text


# One reviewer's session, as a scripted stand-in would make it: every view it asks for comes
# back as a new picture of that view; it lists the parts, isolates the lid, cuts the model
# through the pin and picks the pin; the distance between lid and pin and the pin's radius come
# from the kernel and equal the design's (0.2 mm clearance, radius hole_r - 0.2); a capture is
# kept with the candidate's id, commit, tree and the export's digest.
def test_reviewer_views_isolates_cuts_picks_and_measures_the_candidate_exactly(cad, tmp_path):
    w = world.make(tmp_path, holes=(3.5,))
    c = w.cands[0]
    rec = world.check(w, c)
    findings = tmp_path / "findings"
    ex = _executor(w, c, findings)
    try:
        listed = _ok(ex(A(op="parts")))
        assert all(f"{n}: valid solid" in listed for n in ("base", "lid", "pin")), listed
        pics = []
        for a in (A(op="view", view="iso"), A(op="view", view="top"),
                  A(op="show", mode="isolate", parts=["lid"]),
                  A(op="section", axis="y", at=20),
                  A(op="view", view="rear", zoom=3, target=[30, 20, 31])):
            obs = ex(a)
            _ok(obs)
            # One new picture per change of view, returned to the model as an image.
            content = obs.to_llm_content
            assert sum(1 for p in content if type(p).__name__ == "ImageContent") == 1, content
            from PIL import Image

            im = Image.open(obs.view_path)
            assert im.size == (960, 720)
            # Something is drawn: not one flat colour.
            lo, hi = im.convert("L").getextrema()
            assert hi - lo > 40, (lo, hi)
            pics.append(_sha(Path(obs.view_path)))
        assert len(set(pics)) == len(pics), "each view gives a picture of its own"
        assert "hidden: base, pin" in ex(A(op="show", mode="isolate", parts=["lid"])).text
        assert "kept where y <= 20" in ex(A(op="section", axis="y", at=20)).text
        # Picking: the top view of the whole model looks down the pin's axis at its centre.
        _ok(ex(A(op="show", mode="all")))
        _ok(ex(A(op="section", off=True)))
        _ok(ex(A(op="view", view="top")))
        picked = _ok(ex(A(op="pick", x=480, y=360)))
        assert "part pin" in picked and "point [30.0, 20.0, 38.0]" in picked, picked
        # Exact measurements from the kernel, of the design's known dimensions.
        gap = _ok(ex(A(op="measure", what="distance", a="lid", b="pin")))
        assert abs(float(gap.split(": ")[1].split(" mm")[0]) - world.CLEARANCE) < 1e-4, gap
        radii = [ex(A(op="measure", what="radius", a=f"pin/f{i}")) for i in range(3)]
        found = [float(r.text.split(": ")[1].split(" mm")[0]) for r in radii if not r.is_error]
        assert found and abs(found[0] - (c["hole_r"] - world.CLEARANCE)) < 1e-6, [r.text for r in radii]
        assert "no radius" in next(r.text for r in radii if r.is_error)
        assert "passed" in _ok(ex(A(op="check", id="interference")))
        cap = ex(A(op="capture", name="pin from above", note="the pin is centred in the hole"))
        _ok(cap)
    finally:
        ex.close()
    doc = json.loads((findings / cvt.CAPTURES).read_text())
    bound = json.loads((rec / "validation.json").read_text())
    model_sha = next(x["sha256"] for x in bound["exports"] if x["path"] == "exports/assembly.step")
    assert bound["candidate"] == doc["candidate"]
    assert doc["candidate"] == {k: c[k] for k in ("id", "commit", "tree")}
    assert doc["model_sha256"] == model_sha
    shot = doc["captures"][0]
    assert shot["id"] == "V1" and shot["sha256"] == _sha(findings / shot["path"])
    assert shot["view"]["camera"] and shot["view"]["shown"] == {"base": True, "lid": True, "pin": True}
    assert [m["what"] for m in doc["measurements"]][:1] == ["distance"]


# The candidate and its evidence cannot be changed through the tool: every operation, with
# arguments that name the record's files, leaves the CAD check's folder and the working copy
# exactly as they were, and writes only into the reviewer's findings folder. The viewer and
# kernel processes cannot write the record's folder either (their confinement). An export
# changed after the check is refused, never shown as the candidate's; one changed while a review
# is open does not change what that review shows or measures.
def test_the_review_cannot_change_the_candidate_or_its_evidence(cad, tmp_path):
    w = world.make(tmp_path, holes=(3.5,))
    c = w.cands[0]
    rec = world.check(w, c)
    findings = tmp_path / "findings"
    before, run_before = _tree(rec), _tree(w.run_dir)
    head = world.git(w.copy, "rev-parse", c["branch"])
    ex = _executor(w, c, findings, max_calls=60)
    hostile = "../../cad/" + c["commit"][:12] + "/exports/assembly.step"
    try:
        for a in (A(op="parts"), A(op="view", view="front"), A(op="view", azimuth=30, elevation=10, zoom=2, pan=[0.1, 0.1]),
                  A(op="frame", part="lid"), A(op="frame", part=hostile),
                  A(op="show", mode="hide", parts=["pin"]), A(op="show", mode="isolate", parts=[hostile]),
                  A(op="section", normal=[1, 1, 0], at=5), A(op="section", off=True),
                  A(op="pick", x=10, y=10), A(op="pick", x=99999, y=0),
                  A(op="measure", what="volume", a="base"), A(op="measure", what="distance", a=hostile, b="lid"),
                  A(op="checks"), A(op="check", id="valid"), A(op="check", id=hostile),
                  A(op="capture", name=hostile, note=hostile), A(op="capture", name="x" * 500)):
            ex(a)
        # The kernel's and viewer's processes as the tool runs them: confined to their scratch.
        (ex.review.work / "probe").mkdir()
        probe = cad_viewer.Worker("write probe", [str(cad_viewer.cad_python()), "-I", "-c", (
            "import json, sys\n"
            "out = {}\n"
            f"for p in {[str(rec / 'exports' / 'assembly.step'), str(rec / 'validation.json'), str(rec / 'planted.txt')]!r}:\n"
            "    try:\n"
            "        open(p, 'a').write('x')\n"
            "        out[p] = 'written'\n"
            "    except OSError as e:\n"
            "        out[p] = type(e).__name__\n"
            "print(json.dumps({'ready': True, 'out': out}), flush=True)\n")],
            ex.review.work / "probe", readable=[rec, *cad_viewer._runtime_places()])
        probe.stop()
        assert set(probe.ready["out"].values()) == {"PermissionError"}, probe.ready
    finally:
        ex.close()
    assert _tree(rec) == before
    assert world.git(w.copy, "rev-parse", c["branch"]) == head
    assert world.git(w.copy, "status", "--porcelain") == ""
    new = sorted(set(_tree(w.run_dir)) - set(run_before))
    assert new == [], new
    written = sorted(p.relative_to(findings).as_posix() for p in findings.rglob("*") if p.is_file())
    assert written and all(p == cvt.CAPTURES or p.startswith(cvt.VIEWS_DIR + "/") for p in written), written
    # A review open while the export changes goes on with the bytes it checked; after the
    # change the CAD check's record binds nothing, so no new review is opened on it.
    step = rec / "exports" / "assembly.step"
    ex2 = _executor(w, c, tmp_path / "findings-2")
    try:
        assert not ex2(A(op="parts")).is_error
        step.write_text(step.read_text().replace("pin", "pip"))
        assert "pin:" in _ok(ex2(A(op="parts")))
    finally:
        ex2.close()
    assert cvt.review_params(w.run_dir, c, tmp_path / "findings-3") is None
    # Nor does a review whose parameters were made before the change show the changed file.
    late = cvt.CadViewExecutor({"candidate": {k: c[k] for k in ("id", "commit", "tree")},
                                "run": str(w.run_dir), "artifacts": str(tmp_path / "findings-4")})
    late.images = True
    try:
        refused = late(A(op="view", view="iso"))
    finally:
        late.close()
    assert refused.is_error and "no record of this candidate" in refused.text, refused.text
    assert not (tmp_path / "findings-4").exists()


# Where a review runs: inside a run's sandbox (bubblewrap, the host's system places only, a
# private /tmp), the tool still opens the viewer and the kernel, confined in turn, draws the
# model, measures it and keeps its capture in the findings folder the sandbox may write.
def test_a_review_runs_inside_a_run_sandbox(cad, tmp_path):
    import os
    import subprocess
    import sys
    import tempfile

    from harness.cad import runtime
    from harness.runtime import sandbox, toolchains

    if not sandbox.available()[0]:
        pytest.skip("no bubblewrap sandbox here")
    w = world.make(tmp_path, holes=(3.5,))
    c = w.cands[0]
    world.check(w, c)
    findings = tmp_path / "findings"
    findings.mkdir()
    inside = (
        "import json\n"
        "from harness.agents import cad_view_tool as t\n"
        f"ex = t.CadViewExecutor(t.review_params({str(w.run_dir)!r}, {c!r}, {str(findings)!r}))\n"
        "ex.images = True\n"
        "A = t.HaskapCadViewAction\n"
        "out = [ex(A(op='view', view='iso')), ex(A(op='measure', what='distance', a='lid', b='pin')),\n"
        "       ex(A(op='capture', name='in a run sandbox'))]\n"
        "ex.close()\n"
        "print(json.dumps([[o.is_error, o.text] for o in out]))\n")
    b = sandbox.Binds()
    b.add_ro(sandbox.HARNESS_ROOT)
    sandbox.add_interpreter(b)
    toolchains.bind(b)
    runtime.bind(b)
    b.add_ro(w.run_dir)
    b.add_rw(findings)
    private = Path(tempfile.mkdtemp(prefix="haskap-sandbox-"))
    root = Path(__file__).resolve().parents[2]
    argv = sandbox.bwrap_argv([sys.executable, "-c", inside], b, private_tmp=private, cwd=root)
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=300, check=False,
                           env={**os.environ, "PYTHONPATH": str(root)})
    finally:
        import shutil

        shutil.rmtree(private, ignore_errors=True)
        for side in (".passwd", ".group", ".empty"):
            private.with_name(private.name + side).unlink(missing_ok=True)
    assert p.stdout.strip(), p.stderr[-2000:]
    got = json.loads(p.stdout.strip().splitlines()[-1])
    assert [e for e, _ in got] == [False, False, False], got
    assert "distance of lid and pin: 0.2 mm" in got[1][1]
    assert json.loads((findings / cvt.CAPTURES).read_text())["captures"][0]["name"] == "in a run sandbox"


# A model client that is not sent images cannot review the model visually with this tool: every
# operation is refused, saying so and asking for cannot_verify, and nothing is started or
# written. Its record binding: a record of another commit or tree gives no review at all.
def test_a_model_without_images_gets_every_call_refused_and_nothing_starts(tmp_path, monkeypatch):
    from harness.cad import check

    cand = {"id": "cand-1", "commit": "a" * 40, "tree": "b" * 40}
    rec = check.record_dir(tmp_path, cand["commit"])
    (rec / "exports").mkdir(parents=True)
    (rec / "exports" / "assembly.step").write_text("ISO-10303-21;\n")
    sha = _sha(rec / "exports" / "assembly.step")
    (rec / "validation.json").write_text(json.dumps({
        "format": check.FORMAT, "candidate": cand, "files": {"exports/assembly.step": sha},
        "exports": [{"path": "exports/assembly.step", "kind": "cad-model", "sha256": sha}]}))
    started = []
    monkeypatch.setattr(cad_viewer, "Worker", lambda *a, **k: started.append(a) or pytest.fail("a worker started"))
    params = cvt.review_params(tmp_path, cand, tmp_path / "findings")
    assert params is not None
    # A text-only client: the agent's model client says it takes no images.
    holder = SimpleNamespace(agent=SimpleNamespace(llm=SimpleNamespace(vision_is_active=lambda: False)))
    tool = cvt.HaskapCadViewTool.create(holder, review=params)[0]
    assert tool.executor.images is False
    for op in cvt.OPS:
        obs = tool.executor(A(op=op, view="iso", parts=["lid"], mode="isolate", axis="z", at=1.0,
                              x=1, y=1, what="volume", a="lid", id="valid", name="v"))
        assert obs.is_error and obs.text == cvt.NO_IMAGES, (op, obs.text)
    assert started == [] and not (tmp_path / "findings").exists()
    # Bound to exactly one candidate: another commit, tree or id gives no review.
    for other in ({**cand, "commit": "c" * 40}, {**cand, "tree": "d" * 40}, {**cand, "id": "cand-2"}):
        assert cvt.review_params(tmp_path, other, tmp_path / "f") is None


# On a subscription route (the plan path: Claude Code, Codex, Kimi Code) the CAD review step's
# reviewer is served the 3D viewer too: run_role_on_plan hands the step's review parameters to
# the agent whose tools Haskap serves the runtime. The served tool list is captured where the
# tool server would start, so no runtime starts and nothing is sent.
def test_a_cad_review_on_a_subscription_route_is_served_the_3d_viewer(tmp_path, monkeypatch):
    import asyncio

    from harness.agents.cad_view_tool import CAD_VIEW_TOOL
    from harness.cad import check
    from harness.config import ModelSpec, load_config
    from harness.loop.schemas import CritiqueOut
    from harness.models import Role
    from harness.subscription import plan_role, tool_server

    cand = {"id": "cand-1", "commit": "a" * 40, "tree": "b" * 40}
    rec = check.record_dir(tmp_path, cand["commit"])
    (rec / "exports").mkdir(parents=True)
    (rec / "exports" / "assembly.step").write_text("ISO-10303-21;\n")
    sha = _sha(rec / "exports" / "assembly.step")
    (rec / "validation.json").write_text(json.dumps({
        "format": check.FORMAT, "candidate": cand, "files": {"exports/assembly.step": sha},
        "exports": [{"path": "exports/assembly.step", "kind": "cad-model", "sha256": sha}]}))
    params = cvt.review_params(tmp_path, cand, tmp_path / "findings")
    assert params is not None
    served: list[list[str]] = []

    # Where the plan path would serve the agent's tools to the runtime.
    class Stop(Exception):
        pass

    def server(conversation, **_kw):
        served.append([t.name for t in conversation.agent.tools])
        raise Stop

    monkeypatch.setattr(tool_server, "ToolServer", server)
    ws = tmp_path / "ws"
    ws.mkdir()
    root = Path(__file__).resolve().parents[2]
    config = load_config(root / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs", "repo_path": tmp_path})
    spec = ModelSpec(model="anthropic/claude-sonnet-5-5", api_key_env="ANTHROPIC_API_KEY")
    for review in (params, None):
        with pytest.raises(Stop):
            asyncio.run(plan_role.run_role_on_plan(
                role=Role.EVALUATOR, spec=spec, message="Review the model in 3D.",
                response_schema=CritiqueOut, config=config, config_path=root / "config/pipeline.yaml",
                workspace=ws, provider="claude-code", cad_review=review))
    assert CAD_VIEW_TOOL in served[0], served[0]
    assert CAD_VIEW_TOOL not in served[1], "no viewer without a CAD review step"
