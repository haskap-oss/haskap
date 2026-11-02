# tests/support/cad_review_world.py
# Purpose: A CAD run for the reviewer's 3D tool and the run page's Model view: candidate commits of a parametric enclosure, their exports
#   made by the real CAD tools, and the CAD check's records.
# Used by: tests/review_gate/test_cad_review_tools.py, tests/ui/test_model_viewer.py.
#
# The model (source) is a box with a 2 mm wall, a 3 mm lid with a round hole of radius hole_r,
# and a pin of radius hole_r - CLEARANCE through the hole, so the lid and the pin are exactly
# CLEARANCE apart. Each candidate is a commit of cad/model.py in a git working copy; the run's
# records name the candidates as builds. Each candidate's record is made by Haskap's CAD check
# itself (harness.cad.check.run) on the installed CAD tools: its source run, exported, re-opened,
# measured and rendered by the real kernel. The tests take the CAD tools from the `cad` fixture
# (tests/support/cad_world.py).

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

CLEARANCE = 0.2
# The candidates' hole radii: a revision makes the hole larger.
HOLES = (3.5, 4.5)
SOURCE = '''from build123d import Align, Axis, Box, Color, Cylinder
HOLE_R = {hole_r}
PIN_R = HOLE_R - {clearance}
base = Box(60, 40, 30, align=Align.MIN)
base = base.fillet(3.0, base.edges().filter_by(Axis.Z))
base = base - Box(56, 36, 30, align=Align.MIN).translate((2, 2, 2))
lid = Box(60, 40, 3, align=Align.MIN)
lid = lid.fillet(3.0, lid.edges().filter_by(Axis.Z))
opening = Cylinder(HOLE_R, 9, align=(Align.CENTER, Align.CENTER, Align.MIN)).translate((30, 20, 0))
lid = (lid - opening).translate((0, 0, 30))
pin = Cylinder(PIN_R, 12, align=(Align.CENTER, Align.CENTER, Align.MIN)).translate((30, 20, 26))
base.label, base.color = "base", Color("#e8b024")
lid.label, lid.color = "lid", Color("#5b9bd5")
pin.label, pin.color = "pin", Color("#c0392b")
PARTS = [base, lid, pin]
PARAMS = {{"hole_r": HOLE_R, "pin_r": PIN_R}}
UNITS = "mm"
ASSEMBLY = {{"name": "enclosure"}}
'''


# Runs git with args in cwd and fails on a non-zero exit.
# Returns: its stripped stdout.
def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


# A CAD run: its records' folder, the working copy and the candidates ({id, branch, commit,
# tree, hole_r}) in round order.
@dataclass
class World:
    run_dir: Path
    copy: Path
    origin: Path
    cands: list[dict] = field(default_factory=list)

    # Returns: the CAD check's folder of candidate c.
    def record_dir(self, c: dict) -> Path:
        from harness.cad import check

        return check.record_dir(self.run_dir, c["commit"])


# Makes the working copy (its origin a bare repository beside it) with one candidate branch
# per hole radius, each committing cad/model.py, and the run's records naming them as the
# builds of rounds 1, 2, ...
# Returns: the World.
def make(tmp: Path, holes=HOLES, run_id: str = "run-1") -> World:
    from harness.record import events
    from tests.support import audit_fixture as af

    tmp = Path(tmp)
    origin, copy = tmp / "origin.git", tmp / "copies" / "enclosure"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(copy)], check=True, capture_output=True)
    git(copy, "config", "user.email", "t@example.com")
    git(copy, "config", "user.name", "t")
    (copy / "README.md").write_text("An enclosure with a lid and a pin.\n")
    git(copy, "add", "-A")
    git(copy, "commit", "-qm", "base")
    git(copy, "push", "-q", "origin", "main")
    base = git(copy, "rev-parse", "HEAD")
    world = World(run_dir=tmp / "runs" / run_id, copy=copy, origin=origin)
    for i, hole in enumerate(holes, 1):
        branch = f"harness/{run_id}/{i:010x}"
        git(copy, "checkout", "-q", "-b", branch, base)
        (copy / "cad").mkdir(exist_ok=True)
        (copy / "cad" / "model.py").write_text(SOURCE.format(hole_r=hole, clearance=CLEARANCE))
        git(copy, "add", "-A")
        git(copy, "commit", "-qm", f"enclosure, hole radius {hole}")
        world.cands.append({"id": f"cand-{i}", "branch": branch, "hole_r": hole,
                            "commit": git(copy, "rev-parse", "HEAD"),
                            "tree": git(copy, "rev-parse", "HEAD^{tree}")})
    git(copy, "checkout", "-q", "main")
    recs = [af.run_start(objective="Design an enclosure with a lid and a pin through it"),
            events.WorkingCopy(path=str(copy), origin=str(origin), base_sha=base, reused=False),
            events.Plan(tickets=[{"id": "T-1", "problem": "Design an enclosure with a lid and a pin",
                                  "definition_of_done": "the pin passes the lid with 0.2 mm clearance"}],
                        ticket_path="")]
    for i, c in enumerate(world.cands, 1):
        recs += [af.round_start(i), af.build(round=i, branch=c["branch"], candidate_id=c["id"],
                                             files=["cad/model.py"], lines_changed=14)]
    af.write(world.run_dir, *recs, af.outcome("completed", rounds_used=len(world.cands)),
             af.run_end())
    return world


# Runs Haskap's CAD check (harness.cad.check.run, the real CAD tools) on candidate c: a checkout
# of its commit, its source run, exported, re-opened, measured and rendered.
# Returns: the record folder.
# Errors: AssertionError when the check does not pass.
def check(world: World, c: dict) -> Path:
    from harness.cad import check as cad_check

    tree = world.run_dir.parent.parent / "trees" / c["commit"][:12]
    tree.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(["git", "archive", c["commit"]], cwd=world.copy, check=True,
                             capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(tree)], input=archive, check=True)
    rec = cad_check.run(tree=tree, commit=c["commit"], tree_sha=c["tree"], candidate_id=c["id"],
                        run_dir=world.run_dir)
    assert rec["state"] == "passed", rec
    return world.record_dir(c)
