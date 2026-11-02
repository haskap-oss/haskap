# harness/cad/check.py
# Purpose: Haskap's own CAD check of a submitted candidate: runs its source fresh, exports, re-opens, measures, renders and checks the task's CAD criteria.
# Used by: the loop engine's protected CAD check step (for_engine) and judge (generated_for),
#   harness.loop.steps (record_dispute, dispute_of), harness.decide.completeness
#   (objective_entries), harness.decide.criteria_plan and harness.agents.spec (cad_evidence,
#   cad_ticket), the CAD review tools (bound),
#   harness.github.publish (verified_exports), tests/cad/test_cad_check.py,
#   tests/review_gate/test_cad_exports_review.py.
#
# Not an agent and not the builder's report: it reads only the candidate's committed tree and
# the task's criteria. First, running nothing, the source's imports (and those of the
# candidate's own modules it imports) must use Haskap's pinned CAD library and no other CAD
# package (pinned_library); a source that does not is not run. No test file the candidate adds
# or changes may run that library (cad_free_tests: Haskap's tests cannot import it; read, never
# run, and the model is still measured). Then two confined runs
# (harness.cad.confined), so the model's source never runs beside the measurements:
#   1. the source runs fresh and its parts are exported by Haskap's driver: one STEP file per
#      part, the named multi-body assembly.step and assembly.json, into the record's exports/;
#   2. a new process, running no source at all, re-opens those STEP files with the kernel and
#      measures, validates and renders them.
#      The re-opening uses the same kernel (OCCT, through build123d's STEP reader), not an
#      independent one: the record says so. The successful export also includes drawing.svg/pdf.
# Then, here: the checks (CHECKS), the criteria whose words state a CAD fact
# (harness.cad.criteria), and whether the exports the candidate itself holds (beside every
# assembly.json in Haskap's format) are the ones its source makes; the record lists each one
# found the same (candidate_exports), and only those are shown to reviewers as one line and
# left out of the gate's size limits (verified_exports). The record, the exports and the views
# live in <run>/cad/<commit[:12]>/, bound to the candidate (id, commit, tree) and each file's
# sha256. bound() gives a record only for exactly that commit with its files unchanged:
# evidence of an earlier candidate is never used for changed geometry. A criterion whose frame
# or feature the check cannot tell (harness.cad.criteria: to_reviewer) never fails it: the CAD
# Reviewer judges it in 3D. A builder that disputes the check's failed criteria on its commit, with a
# reason, has its dispute kept beside the record (DISPUTE, record_dispute); the CAD Reviewer
# or the person on Approve decides it (objective_entries: result disputed).

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from harness.cad import confined
from harness.cad import criteria as cad_criteria

FORMAT = "haskap-cad-validation/1"
RECORD = "validation.json"
MEASUREMENTS = "measurements.json"
DISPUTE = "dispute.json"
DEFAULT_SOURCE = "cad/model.py"
NAME = "CAD check"
BY = "haskap:cad-check"
REOPEN_KERNEL = "the same kernel (OCCT through build123d's STEP reader), not an independent one"
# The checks, in order, with what each one shows.
CHECKS = (
    ("pinned_library", "The model's source uses Haskap's pinned CAD library (build123d)"),
    ("source_runs", "The model's source runs and builds its parts"),
    ("nonempty", "Every part has geometry and volume"),
    ("one_solid_per_part", "Every part is one solid (separate parts are not fused)"),
    ("valid", "Every part is a valid closed solid"),
    ("export", "Haskap exported STEP files of every part and the assembly"),
    ("drawing", "Haskap projected a parameter-linked engineering drawing as SVG and PDF"),
    ("reopen", "The exported STEP files re-open with the same parts, volumes and validity"),
    ("committed_exports", "The STEP files in the candidate are what its source makes"),
    ("cad_free_tests", "The candidate's tests do not import the CAD library"),
    ("criteria", "The task's CAD criteria hold on the re-opened geometry"),
)
# How far a part's volume may move when its STEP file is re-opened (relative): prismatic and
# turned parts move by 1e-8 or less; OCCT's knurled heat-set insert measures 1.7e-5 after its
# surfaces are re-read. The 5e-5 bound covers that kernel integration noise, not a changed feature.
REOPEN_TOL = 5e-5
_PHASE_LIMITS = confined.Limits(cpu_seconds=240, memory_mb=4096, wall_seconds=300.0)


# Returns: The record folder of a candidate commit in a run: <run>/cad/<commit[:12]>.
def record_dir(run_dir: Path, commit: str) -> Path:
    return Path(run_dir) / "cad" / (commit[:12] or "none")


# Returns: The sha256 hex digest of a file ("" when unreadable).
def _sha(path: Path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


# The time stamp a STEP file's header gives in its FILE_NAME entry (its second argument), the
# only part of the file that changes from one export of the same model to the next.
_STEP_STAMP = re.compile(rb"(?m)^(FILE_NAME\('(?:[^']|'')*',)'[0-9T:.+\-Z ]{0,40}'")


# Returns: The sha256 of a STEP file's normalised form: the whole file, with only the time
#   stamp in its header's FILE_NAME entry (_STEP_STAMP) emptied. Any other change, in the
#   header or the DATA section, gives another digest.
def step_digest(data: bytes) -> str:
    at = data.find(b"\nDATA;")
    head, rest = (data[:at], data[at:]) if at >= 0 else (data, b"")
    return hashlib.sha256(_STEP_STAMP.sub(rb"\1''", head, count=1) + rest).hexdigest()


# Returns: The ids git gives a file with these bytes: {"sha1": ..., "sha256": ...}, its blob's
#   object id in a SHA-1 and in a SHA-256 repository.
def _blob_ids(data: bytes) -> dict[str, str]:
    body = b"blob %d\0" % len(data) + data
    return {"sha1": hashlib.sha1(body).hexdigest(), "sha256": hashlib.sha256(body).hexdigest()}


# Writes JSON atomically (a temporary file beside it, then a rename).
def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w") as fh:
        json.dump(doc, fh, indent=1, default=str)
    os.replace(tmp, path)


# Finds the model's source in a candidate tree: the source an assembly.json of an export
# names, else cad/model.py, else the only .py file under cad/.
# Returns: (the source path relative to the tree, the export folder holding that
#   assembly.json or ""); ("", "") when there is none.
def find_source(tree: Path) -> tuple[str, str]:
    tree = Path(tree)
    for manifest in sorted(tree.rglob("assembly.json")):
        if ".git" in manifest.parts:
            continue
        try:
            doc = json.loads(manifest.read_text())
        except (OSError, ValueError):
            continue
        rel = str(((doc if isinstance(doc, dict) else {}).get("source") or {}).get("path") or "")
        if str(doc.get("format", "")).startswith("haskap-cad-assembly/") and rel \
                and (tree / rel).is_file() and (tree / rel).resolve().is_relative_to(tree.resolve()):
            return rel, str(manifest.parent.relative_to(tree))
    if (tree / DEFAULT_SOURCE).is_file():
        return DEFAULT_SOURCE, ""
    found = sorted(p for p in (tree / "cad").glob("*.py")) if (tree / "cad").is_dir() else []
    return (str(found[0].relative_to(tree)), "") if len(found) == 1 else ("", "")


# The CAD library Haskap pins (hash-locked official wheels, harness.cad.install). Direct OCP
# and other kernels/wrappers stay outside the model-source contract; OCP is used only by the
# trusted driver adapter and by build123d itself.
PINNED = "build123d"
FOREIGN = frozenset({"cadquery", "cadquery_ocp", "ocp", "occ", "occt", "pythonocc", "smlibpy",
                     "cq_warehouse", "cq_editor", "ocp_vscode", "freecad", "freecadgui",
                     "opencascade", "pyocct", "gmsh"})
# Names a model source may not use to load code around the import system (runpy.run_path of
# a file the candidate holds, named plainly, is read as that file).
_DYNAMIC = frozenset({"importlib", "site", "imp", "pkgutil", "zipimport"})


# Reads the imports of the model's source and of the candidate's own modules it imports
# (resolved beside the source and at the tree's top, transitively).
# Returns: (top-level module names imported, files read, why it loads code around the
#   import system or "" when it does not, a file that does not parse or "").
def _imports(tree: Path, source: str) -> tuple[set[str], list[str], str, str]:
    import ast

    root = tree.resolve()
    seen: list[str] = []
    names: set[str] = set()
    dynamic = broken = ""
    todo = [source]
    while todo:
        rel = todo.pop()
        if rel in seen or len(seen) >= 64:
            continue
        seen.append(rel)
        try:
            body = ast.parse((tree / rel).read_text(encoding="utf-8", errors="replace"))
        except (OSError, SyntaxError, ValueError):
            broken = broken or rel
            continue
        for node in ast.walk(body):
            mods: list[str] = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mods = [node.module]
            elif isinstance(node, ast.ImportFrom) and node.level and node.module:
                mods = ["." + node.module]
            elif isinstance(node, ast.Name) and node.id in ("__import__", "exec", "eval"):
                dynamic = dynamic or f"{rel} calls {node.id}"
            elif isinstance(node, ast.Attribute) and node.attr == "path" and isinstance(
                    node.value, ast.Name) and node.value.id == "sys":
                dynamic = dynamic or f"{rel} changes sys.path"
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and node.func.attr in ("run_path", "run_module"):
                arg = node.args[0] if node.args else None
                ran = (tree / arg.value) if isinstance(arg, ast.Constant) and isinstance(
                    arg.value, str) and node.func.attr == "run_path" else None
                if ran is not None and ran.is_file() and ran.resolve().is_relative_to(root):
                    todo.append(str(ran.resolve().relative_to(root)))
                else:
                    dynamic = dynamic or f"{rel} runs code it does not name plainly"
            for m in mods:
                top = m.lstrip(".").split(".")[0]
                parts = m.lstrip(".").split(".")
                local = [x for d in ((tree / rel).parent, tree) for k in range(len(parts), 0, -1)
                         for x in (d.joinpath(*parts[:k]).with_suffix(".py"),
                                   d.joinpath(*parts[:k], "__init__.py"))]
                mine = [x for x in local if x.is_file() and x.resolve().is_relative_to(root)]
                if mine:
                    todo += [str(x.resolve().relative_to(root)) for x in mine]
                    continue
                if m.startswith("."):
                    continue
                names.add(top)
                if top in _DYNAMIC:
                    dynamic = dynamic or f"{rel} imports {top}"
    return names, seen, dynamic, broken


# The pinned_library check: the model's source (and the candidate's modules it imports) use
# Haskap's pinned CAD library and no other CAD package, and load no code around the import
# system. The reason it gives goes back to the builder.
# Returns: the check row.
def _library(tree: Path, source: str) -> dict:
    names, read, dynamic, broken = _imports(tree, source)
    other = sorted(n for n in names if n.lower() in FOREIGN)
    rule = (f"Haskap builds CAD models only with its pinned CAD library, {PINNED}, from "
            f"{source} through the CAD tools (cad_run, cad_measure, cad_render); other CAD "
            "packages (cadquery, direct OCP, SMLib, FreeCAD and the like) are not allowed")
    if broken:
        return _check("pinned_library", False, f"{broken} does not parse as Python")
    if other:
        return _check("pinned_library", False, f"{source} uses {', '.join(other)}: {rule}. "
                      f"Write the model with {PINNED}.", files=read)
    if dynamic:
        return _check("pinned_library", False, f"{dynamic}: a model's source imports its "
                      f"modules plainly. {rule}.", files=read)
    if PINNED not in names:
        return _check("pinned_library", False, f"{source} does not import {PINNED}: {rule}. "
                      f"Write the model with {PINNED} (from {PINNED} import ...).", files=read)
    return _check("pinned_library", True, f"{source} uses {PINNED} and no other CAD package",
                  files=read)


# Calls that load code by a name or a path given as a string (a test that loads the model's
# source this way runs the CAD library).
_LOADERS = frozenset({"run_path", "spec_from_file_location", "SourceFileLoader", "exec_module",
                      "load_module", "import_module", "importorskip", "__import__", "exec"})


# Returns: Whether the Python file rel of tree runs the CAD library: it imports PINNED (itself
#   or through the candidate's modules and files it runs by a plain path, _imports), names it
#   in a loading call (pytest.importorskip("build123d")), or loads, by a path or name given as
#   a string, a file of the candidate that imports it (sources: their paths).
def _runs_cad(tree: Path, rel: str, sources: Sequence[str]) -> bool:
    import ast

    names, _read, _dynamic, _broken = _imports(tree, rel)
    if PINNED in names:
        return True
    try:
        body = ast.parse((tree / rel).read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return False
    words = [n.value for n in ast.walk(body) if isinstance(n, ast.Constant)
             and isinstance(n.value, str)]
    loads = {(n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", ""))
             for n in ast.walk(body) if isinstance(n, ast.Call)} & _LOADERS
    if not loads:
        return False
    if any(w.split(".")[0] == PINNED for w in words):
        return True
    ends = {f for src in sources for f in (src, PurePosixPath(src).name, PurePosixPath(src).stem)}
    return any(w in ends or any(w.endswith("/" + f) for f in ends) for w in words)


# The cad_free_tests check: no test file the candidate adds or changes (beside base, the run's
# base tree, when given) runs the CAD library (_runs_cad): Haskap's tests run where it cannot
# be imported, so such a test can only fail or be skipped. The model is measured by this
# check, and by the CAD tools while the builder works. The reason goes back to the builder.
# Returns: the check row (ok None when the candidate holds no test file).
def _cad_free_tests(tree: Path, source: str, base: Path | None) -> dict:
    from harness.decide.efficacy import is_test_file

    tree = Path(tree)
    root = tree.resolve()
    tests = sorted(p.relative_to(tree).as_posix() for p in tree.rglob("*.py")
                   if ".git" not in p.relative_to(tree).parts and not p.is_symlink()
                   and p.resolve().is_relative_to(root)
                   and (p.name == "conftest.py" or is_test_file(p.relative_to(tree).as_posix())))
    if not tests:
        return _check("cad_free_tests", None, "the candidate holds no test file")

    # Returns: Whether the test file rel is new or changed from the base tree.
    def changed(rel: str) -> bool:
        if base is None or not (Path(base) / rel).is_file():
            return True
        return (Path(base) / rel).read_bytes() != (tree / rel).read_bytes()
    sources = [p.relative_to(tree).as_posix() for p in tree.rglob("*.py")
               if ".git" not in p.relative_to(tree).parts and not p.is_symlink()
               and p.resolve().is_relative_to(root)
               and PINNED in _imports(tree, p.relative_to(tree).as_posix())[0]]
    bad = [t for t in tests if changed(t) and _runs_cad(tree, t, [s for s in sources if s != t])]
    if bad:
        return _check("cad_free_tests", False, (
            f"{', '.join(bad)} {'runs' if len(bad) == 1 else 'run'} {PINNED} (importing it, or "
            f"running {source} or another file that does): Haskap's tests run where {PINNED} "
            "cannot be imported (it runs only in Haskap's CAD runtime), so such a test can only "
            f"fail or be skipped. Remove {'it' if len(bad) == 1 else 'them'}, or the part that "
            "runs the CAD library: Haskap's CAD check measures the model, and cad_run, "
            "cad_measure and cad_render check it while you work."), files=bad)
    return _check("cad_free_tests", True, f"{len(tests)} test file(s); none runs {PINNED}")


# CAD export files: never a builder's to write (Haskap's CAD check makes the STEP files from the
# model's source; Haskap makes no other export).
EXPORT_SUFFIXES = (".step", ".stp", ".stl", ".glb", ".3mf", ".brep", ".iges", ".igs", ".obj")
# What a CAD step's builder is told before the task (its brief) and what a Design a CAD part task
# says of its files (cad_ticket): one model source on the pinned library, run through the CAD
# tools; Haskap exports, measures and keeps the STEP files.
CONTRACT = (f"CAD CONTRACT (Haskap's; it comes before the task below and wins over any file "
            f"or library the task names): write the whole model as Python source in "
            f"{DEFAULT_SOURCE} with {PINNED}, and run, measure and render it only with the "
            "CAD tools (cad_run, cad_measure, cad_render); your terminal cannot import "
            f"{PINNED} and has no network. Write no test that imports {PINNED} or runs "
            f"{DEFAULT_SOURCE}: Haskap's tests cannot import it, and its CAD check refuses such "
            "a test; Haskap's CAD check measures the model. Write no other model source, no "
            "copy of it and no STEP or other CAD export file: Haskap's CAD check exports the STEP files from "
            f"{DEFAULT_SOURCE} and keeps them with the candidate (cad_export only when the "
            "task asks for STEP files in the repository). Use no other CAD package. Mark a "
            "test or self-check `# covers: ACn` only when it checks what ACn states; a "
            "criterion Haskap's CAD check or the CAD Reviewer shows needs no test and no such "
            "mark.")


# Returns: (the ticket of a Design a CAD part task as its CAD step works on it, the changes, one
#   sentence each): DEFAULT_SOURCE among its files to create; no other Python source and no
#   CAD export among its files to create or change; no other CAD package among its external
#   names; criteria evidence "measure" for a criterion the CAD check measures (its words take
#   a form harness.cad.criteria reads) becomes "cad_check" when the task names no evaluator
#   and no rubric (only Haskap's CAD check can measure it then). A criterion stated for the CAD
#   check in words it cannot read (unread) stays so when the plan has a CAD review (reviewer:
#   criteria_plan.resolve reads it as the CAD Reviewer's, and the plan card says so), else it
#   becomes review_only (the person judges it on Approve). The ticket unchanged and [] when
#   nothing is to change.
def cad_ticket(ticket, *, reviewer: bool = True):
    def foreign_file(f: str) -> bool:
        low = str(f).strip().lower()
        return low != DEFAULT_SOURCE and (low.endswith(".py") or low.endswith(EXPORT_SUFFIXES))

    new = [f for f in getattr(ticket, "new_files", ()) or () if not foreign_file(f)]
    expected = [f for f in getattr(ticket, "expected_files", ()) or () if not foreign_file(f)]
    if DEFAULT_SOURCE not in new and DEFAULT_SOURCE not in expected:
        new.insert(0, DEFAULT_SOURCE)
    names = [x for x in getattr(ticket, "external_names", ()) or ()
             if str(x).strip().lower().split(".")[0] not in FOREIGN]
    dropped = [f for f in (*ticket.new_files, *ticket.expected_files) if foreign_file(f)]
    other = [x for x in ticket.external_names if x not in names]
    said = ([f"files Haskap makes or the contract forbids left out: {', '.join(dropped)}"]
            if dropped else []) + \
        ([f"other CAD packages left out: {', '.join(other)}"] if other else []) + \
        ([f"{DEFAULT_SOURCE} added as the model's source"]
         if DEFAULT_SOURCE not in (*ticket.new_files, *ticket.expected_files) else [])
    checks, moved = cad_evidence(ticket, unread_to="" if reviewer else "review_only")
    if moved:
        said.append(f"{', '.join(moved)}: shown by Haskap's CAD check, not an evaluator's "
                    "measurement")
    gone = unread(ticket)
    if gone and not reviewer:
        said.append(f"{', '.join(gone)}: {'its' if len(gone) == 1 else 'their'} words take no "
                    "form Haskap's CAD check reads, and the plan has no CAD review, so you judge "
                    f"{'it' if len(gone) == 1 else 'them'} on Approve")
    if not said:
        return ticket, []
    return ticket.model_copy(update={"new_files": tuple(new), "expected_files": tuple(expected),
                                     "external_names": tuple(names),
                                     "criteria_checks": checks}), said


# Returns: The ids of the task's criteria stated as shown by Haskap's CAD check whose words
#   take no form the check reads (harness.cad.criteria.parse finds no fact in them): the check
#   can never show them, so they are the CAD Reviewer's (cad_evidence), never a reason not to
#   start.
def unread(ticket) -> list[str]:
    from harness.decide.completeness import criteria_of

    text = {c.id: c.text for c in criteria_of(ticket)[0]}
    return list(dict.fromkeys(
        str(c.id).upper() for c in getattr(ticket, "criteria_checks", ()) or ()
        if c.verify_by == "cad_check" and str(c.id).upper() in text
        and not cad_criteria.parse(text[str(c.id).upper()])))


# Returns: (the ticket's criteria checks with each "measure" for a criterion the CAD check
#   measures made "cad_check" (the ids changed are returned), unchanged when the task names an
#   evaluator or a rubric (a measurement is theirs then); and each "cad_check" for a criterion
#   whose words the check cannot read (unread) made unread_to: records:cad_review (the CAD
#   Reviewer judges it in 3D) by default, review_only, or left as stated for "").
def cad_evidence(ticket, *, unread_to: str = "records:cad_review") -> tuple[tuple, list[str]]:
    from harness.decide.completeness import criteria_of

    checks = tuple(getattr(ticket, "criteria_checks", ()) or ())
    gone = set(unread(ticket)) if unread_to else set()
    if gone:
        checks = tuple(c.model_copy(update={"verify_by": unread_to})
                       if c.verify_by == "cad_check" and str(c.id).upper() in gone else c
                       for c in checks)
    if getattr(ticket, "evaluator", None) is not None or getattr(ticket, "rubric", ""):
        return _once(checks), []
    measured = {c.id for c in criteria_of(ticket)[0] if cad_criteria.parse(c.text)}
    out, moved = [], []
    for c in checks:
        cid = str(c.id).upper()
        if c.verify_by == "measure" and cid in measured:
            moved.append(cid)
            c = c.model_copy(update={"verify_by": "cad_check", "metric": ""})
        out.append(c)
    return _once(out), list(dict.fromkeys(moved))


# Returns: The criteria checks with a part stated twice after a change (measure and
#   cad_check, or cad_check and records:cad_review) kept once.
def _once(checks) -> tuple:
    seen: set = set()
    return tuple(c for c in checks if not ((str(c.id).upper(), c.verify_by) in seen
                                           or seen.add((str(c.id).upper(), c.verify_by))))


# Returns: {"id", "label", "ok", "detail"} for check cid.
def _check(cid: str, ok: bool | None, detail: str, **more) -> dict:
    label = dict(CHECKS)[cid]
    return {"id": cid, "label": label, "ok": ok, "detail": detail, **more}


# Runs the CAD check on a submitted candidate.
# Inputs: tree is the candidate commit's files (a checked-out tree, read only here); commit,
#   tree_sha and candidate_id identify it; run_dir is the run's folder; items are the task's
#   criteria as (id, text); source names the model's source (default: find_source); cancel
#   stops it;
#   base is the run's base tree (cad_free_tests reads only the test files changed from it).
# Returns: The record (also written to record_dir/validation.json, the measurements beside it):
#   {"format", "candidate": {id, commit, tree}, "source": {path, sha256}, "state":
#   "passed"|"failed"|"error"|"unavailable", "checks": [...], "criteria": {id: {result, detail,
#   said, checks}}, "exports": [{path, kind, sha256, bytes}], "candidate_exports": [{path,
#   sha256, blob: {sha1, sha256}, source}] (the candidate's own export files found the same as
#   these, _committed), "views": [{name, path, sha256}],
#   "measurements": "measurements.json", "reopen": {...}, "kernel": {...}, "seconds"}.
#   "unavailable" when the CAD tools are not installed (nothing ran); "error" when there is no
#   source or it did not build.
# Side effects: Replaces record_dir(run_dir, commit) whole; runs two confined processes.
def run(*, tree: Path, commit: str, tree_sha: str, candidate_id: str, run_dir: Path,
        items: Sequence[tuple[str, str]] = (), source: str = "",
        cancel: threading.Event | None = None, base: Path | None = None) -> dict:
    from harness.cad import runtime

    started = time.monotonic()
    tree = Path(tree)
    out = record_dir(run_dir, commit)
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    rec: dict = {"format": FORMAT, "candidate": {"id": candidate_id, "commit": commit,
                                                 "tree": tree_sha},
                 "source": {"path": "", "sha256": ""}, "state": "error", "checks": [],
                 "criteria": {}, "exports": [], "candidate_exports": [], "views": [],
                 "reopen": {}, "kernel": {}, "made_by": BY}
    rt = runtime.find()
    if rt is None:
        rec.update(state="unavailable", error=runtime.preflight(probe=False)["detail"])
        return _finish(rec, out, started)
    rec["kernel"] = {**rt.versions, "reopen": REOPEN_KERNEL}
    found = source or find_source(tree)[0]
    if not found or not (tree / found).is_file():
        rec["checks"].append(_check("source_runs", False, "the candidate holds no CAD source "
                                    f"({DEFAULT_SOURCE}, or the source an export's "
                                    "assembly.json names)"))
        return _finish(rec, out, started)
    rec["source"] = {"path": found, "sha256": _sha(tree / found)}
    lib = _library(tree, found)
    rec["checks"].append(lib)
    if not lib["ok"]:
        # Not run: Haskap runs only models on its pinned library.
        rec["state"] = "failed"
        return _finish(rec, out, started)
    # Read, never run: the model is still run and measured below either way.
    tests_row = _cad_free_tests(tree, found, base)
    exports = out / "exports"
    try:
        made = confined.request({"op": "export", "source": found, "out": str(exports),
                                 "candidate": rec["candidate"]},
                                cwd=tree, writable=[exports], limits=_PHASE_LIMITS, cancel=cancel)
    except confined.Unavailable as exc:
        rec.update(state="unavailable", error=str(exc))
        return _finish(rec, out, started)
    if not made.get("ok"):
        rec["checks"].append(_check("source_runs", False, str(made.get("error") or "")[:800],
                                    run=made.get("run")))
        return _finish(rec, out, started)
    rec["checks"].append(_check("source_runs", True, f"{found} built "
                                f"{len(made.get('parts') or {})} part(s) in "
                                f"{made['run']['seconds']} s", run=made.get("run")))
    rec["exports"] = [{**f, "path": f"exports/{f['path']}"} for f in made.get("files") or []]
    seen = confined.request({"op": "inspect", "steps": str(exports), "out": str(out),
                             "views": True},
                            cwd=out, writable=[out / "views"], readable=[exports],
                            limits=_PHASE_LIMITS, cancel=cancel)
    rec["checks"] += _geometry_checks(made, seen)
    if seen.get("ok"):
        rec["views"] = [{"name": v["name"], "path": str(Path(v["path"]).relative_to(out)),
                         "sha256": v["sha256"], **({"plane": v["plane"]} if v.get("plane") else {})}
                        for v in seen.get("views") or []]
        _write(out / MEASUREMENTS, {"format": "haskap-cad-measurements/1",
                                    "candidate": rec["candidate"], "units": "mm",
                                    "parts": seen.get("parts"), "pairs": seen.get("pairs"),
                                    "from": "the exported STEP files, re-opened"})
        rec["measurements"] = MEASUREMENTS
    committed, rec["candidate_exports"] = _committed(tree, found, rec["exports"], exports)
    rec["checks"].append(committed)
    rec["checks"].append(tests_row)
    rec["criteria"] = _criteria(items, seen if seen.get("ok") else {})
    bad = [cid for cid, c in rec["criteria"].items() if c["result"] == "failed"]
    asked = [cid for cid, c in rec["criteria"].items() if c["result"] == "to_reviewer"]
    rec["checks"].append(_check("criteria", None if not rec["criteria"] else not bad,
                                (f"{len(rec['criteria'])} CAD criteri"
                                 + ("on" if len(rec["criteria"]) == 1 else "a")
                                 + (f"; not met: {', '.join(bad)}" if bad else "; none failed")
                                 + (f"; for the CAD Reviewer to judge: {', '.join(asked)}"
                                    if asked else ""))
                                if rec["criteria"] else "the task states no CAD fact this check reads"))
    failed = [c["id"] for c in rec["checks"] if c["ok"] is False]
    rec["state"] = "failed" if failed else "passed"
    return _finish(rec, out, started)


# Returns: The record with its time and binding written (validation.json).
def _finish(rec: dict, out: Path, started: float) -> dict:
    rec["seconds"] = round(time.monotonic() - started, 3)
    rec["files"] = {p.relative_to(out).as_posix(): _sha(p) for p in sorted(out.rglob("*"))
                    if p.is_file() and p.name != RECORD and not p.name.startswith(".")}
    _write(out / RECORD, rec)
    return rec


# Returns: The checks of the geometry: nonempty, one solid per part, valid, export and reopen,
#   from the source run's facts (made) and the re-opened files' (seen).
def _geometry_checks(made: dict, seen: dict) -> list[dict]:
    built = made.get("parts") or {}
    empty = [n for n, f in built.items() if not (f.get("faces") and float(f.get("volume") or 0) > 0)]
    multi = {n: f.get("solids") for n, f in built.items() if f.get("solids") != 1}
    invalid = [n for n, f in built.items() if not f.get("valid")]
    files = made.get("files") or []
    steps = [f for f in files if f["path"].endswith(".step")]
    drawings = [f for f in files if f["path"] in ("drawing.svg", "drawing.pdf")]
    out = [_check("nonempty", not empty and bool(built), ("no geometry or no volume: "
                                                          + ", ".join(empty)) if empty else
                  f"{len(built)} part(s), each with volume"),
           _check("one_solid_per_part", not multi, ("parts that are not one solid: "
                                                     + ", ".join(f"{n} ({k} solids)"
                                                                 for n, k in multi.items()))
                  if multi else "every part is one solid"),
           _check("valid", not invalid, ("not valid: " + ", ".join(invalid)) if invalid else
                  "every part is a valid closed solid (the kernel's is_valid: closed, manifold, "
                  "positive volume; not a full geometric audit)"),
           _check("export", len(steps) == len(built) + 1,
                  f"{len(steps)} STEP file(s): assembly.step and one per part",
                  files=[f["path"] for f in files])]
    out.append(_check("drawing", len(drawings) == 2,
                      "drawing.svg and drawing.pdf projected with parameter-linked dimensions"
                      if len(drawings) == 2 else "the SVG/PDF engineering drawing was not generated"))
    if not seen.get("ok"):
        out.append(_check("reopen", False, "the exported files did not re-open: "
                          + str(seen.get("error") or "")[:600]))
        return out
    back = seen.get("parts") or {}
    differs = []
    for name, f in built.items():
        g = back.get(name)
        if g is None:
            differs.append(f"{name} is missing")
            continue
        tol = REOPEN_TOL * max(1.0, abs(float(f["volume"])))
        if abs(float(g["volume"]) - float(f["volume"])) > tol or g["valid"] != f["valid"] \
                or g["solids"] != f["solids"]:
            differs.append(f"{name}: volume {f['volume']} -> {g['volume']}, valid {f['valid']} "
                           f"-> {g['valid']}, solids {f['solids']} -> {g['solids']}")
    extra = sorted(set(back) - set(built))
    if extra:
        differs.append("parts only in the file: " + ", ".join(extra))
    out.append(_check("reopen", not differs, ("; ".join(differs)) if differs else
                      f"{len(back)} part(s) re-opened from assembly.step with the same names, "
                      f"volumes and validity (re-opened with {REOPEN_KERNEL})"))
    return out


# Returns: Every folder of the tree holding an assembly.json in Haskap's manifest format, with
#   the model source it names: [(folder relative to the tree, "" for its top; source path)].
def _manifests(tree: Path) -> list[tuple[str, str]]:
    out = []
    for manifest in sorted(Path(tree).rglob("assembly.json")):
        if ".git" in manifest.relative_to(tree).parts or manifest.is_symlink():
            continue
        try:
            doc = json.loads(manifest.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and str(doc.get("format", "")).startswith("haskap-cad-assembly/"):
            folder = manifest.parent.relative_to(tree).as_posix()
            out.append(("" if folder == "." else folder,
                        str((doc.get("source") if isinstance(doc.get("source"), dict) else {})
                            .get("path") or "")))
    return out


# Compares the STEP files the candidate holds beside every assembly.json in Haskap's format
# with Haskap's fresh exports of the checked source: the whole file, apart from the time stamp
# in its header (step_digest). A folder whose manifest names another source is not what this
# source makes.
# Inputs: source is the checked source; fresh the record's exports (made into exports).
# Returns: (the committed_exports check, ok None when the candidate holds no such folder; the
#   candidate's STEP files found the same: [{path, sha256, blob {sha1, sha256}, source}]).
def _committed(tree: Path, source: str, fresh: list[dict],
               exports: Path) -> tuple[dict, list[dict]]:
    tree = Path(tree)
    root = tree.resolve()
    folders = _manifests(tree)
    if not folders:
        return _check("committed_exports", None, "the candidate holds no exported STEP files"), []
    want: dict[str, str] = {}
    for f in fresh:
        rel = f["path"].removeprefix("exports/")
        if rel.endswith(".step") and (exports / rel).is_file():
            want[rel] = step_digest((exports / rel).read_bytes())
    same: list[dict] = []
    differ, missing, extra, other = [], [], [], []
    for folder, named in folders:
        theirs = tree / folder
        at = f"{folder}/" if folder else ""
        if named != source:
            other.append(f"{folder or '.'} (its assembly.json names {named or 'no source'})")
            continue
        for rel, digest in sorted(want.items()):
            p = theirs / rel
            if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(root):
                missing.append(at + rel)
                continue
            data = p.read_bytes()
            if step_digest(data) != digest:
                differ.append(at + rel)
                continue
            same.append({"path": at + rel, "sha256": hashlib.sha256(data).hexdigest(),
                         "blob": _blob_ids(data), "source": source})
        extra += sorted(at + p.relative_to(theirs).as_posix() for p in theirs.rglob("*")
                        if p.suffix.lower() in (".step", ".stp")
                        and p.relative_to(theirs).as_posix() not in want)
    ok = not (differ or missing or extra or other)
    said = "; ".join(x for x in (
        ("not what the source makes now: " + ", ".join(differ)) if differ else "",
        ("missing: " + ", ".join(missing)) if missing else "",
        ("no longer made by the source: " + ", ".join(extra)) if extra else "",
        (f"exports of another source than {source}: " + ", ".join(other)) if other else "") if x)
    return _check("committed_exports", ok, said or f"the {len(same)} STEP file(s) in "
                  f"{', '.join(f or '.' for f, _ in folders)} are what the source makes (the "
                  "same file as Haskap's export, apart from the time stamp in its header)",
                  folder=folders[0][0], folders=[f for f, _ in folders]), same


# Checks each criterion's CAD facts on the re-opened geometry (seen).
# Returns: {criterion id: {"result": passed|failed|no_result|to_reviewer, "detail", "said":
#   [...], "checks": [kinds]}} for the criteria that state a CAD fact; to_reviewer when a fact
#   is for the CAD Reviewer (harness.cad.criteria.evaluate) and none failed or had no result.
def _criteria(items: Sequence[tuple[str, str]], seen: dict) -> dict:
    out = {}
    for cid, text in items:
        reqs = cad_criteria.parse(text)
        if not reqs:
            continue
        if not seen:
            out[cid] = {"result": "no_result", "detail": "the model's geometry could not be "
                        "measured", "said": [r.said for r in reqs],
                        "checks": [r.kind for r in reqs]}
            continue
        results = [cad_criteria.evaluate(r, seen) for r in reqs]
        verdict = next((v for v in ("failed", "no_result", "to_reviewer")
                        if any(r == v for r, _ in results)), "passed")
        out[cid] = {"result": verdict, "detail": "; ".join(d for _, d in results)[:900],
                    "said": [r.said for r in reqs], "checks": [r.kind for r in reqs]}
    return out


# Returns: The CAD check record of exactly this commit in the run, with every file it lists
#   unchanged since; None when there is none, it is of another commit, or a file changed
#   (evidence of another candidate, or altered evidence, is never used).
def bound(run_dir: Path, commit: str) -> dict | None:
    if not commit:
        return None
    out = record_dir(run_dir, commit)
    try:
        rec = json.loads((out / RECORD).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(rec, dict) or rec.get("format") != FORMAT \
            or (rec.get("candidate") or {}).get("commit") != commit:
        return None
    for rel, digest in (rec.get("files") or {}).items():
        if _sha(out / rel) != digest:
            return None
    return rec


# The CAD exports of a candidate that Haskap's CAD check of exactly that candidate made: the
# only exports shown to reviewers as one line and left out of the gate's size limits.
# Inputs: run_dir is the run's folder; commit and tree_sha the candidate's commit and tree;
#   git runs git in a repository holding the commit (returns a CompletedProcess).
# Returns: {path: the model source} of each export the record (bound to this commit and tree)
#   lists in candidate_exports whose blob id equals the one the commit holds at that path;
#   {} when there is no such record (no CAD check ran on this candidate, or its record or the
#   candidate changed) or git cannot read the commit.
def verified_exports(run_dir: Path, commit: str, tree_sha: str, git) -> dict[str, str]:
    rec = bound(Path(run_dir), commit)
    if rec is None or not tree_sha or str((rec.get("candidate") or {}).get("tree") or "") != tree_sha:
        return {}
    rows = [r for r in rec.get("candidate_exports") or () if isinstance(r, dict)
            and r.get("path") and isinstance(r.get("blob"), dict)]
    if not rows:
        return {}
    proc = git("ls-tree", "-r", "-z", "--full-tree", "--end-of-options", commit)
    if getattr(proc, "returncode", 1) != 0:
        return {}
    held: dict[str, str] = {}
    for entry in str(proc.stdout or "").split("\0"):
        meta, _, path = entry.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[1] == "blob":
            held[path] = parts[2]
    kind = {40: "sha1", 64: "sha256"}
    return {str(r["path"]): str(r.get("source") or "")
            for r in rows if (oid := held.get(str(r["path"]), ""))
            and str(r["blob"].get(kind.get(len(oid), "")) or "") == oid}


# Returns: verified_exports of commit in the run, read from the git repository repo, as the
#   pairs Diff.generated holds: ((path, model source), ...) sorted; () for no commit.
def generated_for(run_dir: Path, repo: Path, commit: str) -> tuple[tuple[str, str], ...]:
    from harness.review import tree_binding
    from harness.runtime import host_git

    if not commit or not (record_dir(Path(run_dir), commit) / RECORD).is_file():
        return ()
    found = verified_exports(Path(run_dir), commit, tree_binding.tree_of(Path(repo), commit),
                             lambda *args: host_git.run(Path(repo), *args))
    return tuple(sorted(found.items()))


# Keeps a builder's dispute of the CAD check of its commit beside the record (DISPUTE): the
# failed criteria it disputes, its reason, who disputed and who decides ("review": the CAD
# Reviewer in 3D; "person": the person on Approve). Only a record bound to commit whose failed
# checks are its criteria alone can be disputed.
# Returns: The dispute kept; None when there is nothing to dispute (no bound record, a check
#   other than the criteria failed, or no criterion failed).
def record_dispute(run_dir: Path, commit: str, *, reason: str, by: str, to: str) -> dict | None:
    rec = bound(Path(run_dir), commit)
    ids = _disputable(rec)
    if not ids or not str(reason or "").strip():
        return None
    doc = {"candidate": dict(rec.get("candidate") or {}), "criteria": ids,
           "reason": str(reason).strip()[:1200], "by": str(by)[:120],
           "to": "review" if to == "review" else "person"}
    _write(record_dir(Path(run_dir), commit) / DISPUTE, doc)
    return doc


# Returns: The criteria a builder may dispute in rec (a bound record): the failed ones, when
#   the criteria are the only failed check; [] otherwise and for no record.
def _disputable(rec: dict | None) -> list[str]:
    if rec is None:
        return []
    failed = [c["id"] for c in rec.get("checks") or () if c.get("ok") is False]
    ids = [cid for cid, c in (rec.get("criteria") or {}).items() if c.get("result") == "failed"]
    return ids if failed == ["criteria"] else []


# Returns: True when the CAD check of exactly commit failed on its criteria alone, so a
#   builder may dispute it (record_dispute); nothing is written.
def disputable(run_dir: Path, commit: str) -> bool:
    return bool(_disputable(bound(Path(run_dir), commit)))


# Returns: The dispute kept for the CAD check of exactly commit (record_dispute), or None.
def dispute_of(run_dir: Path, commit: str) -> dict | None:
    if bound(Path(run_dir), commit) is None:
        return None
    try:
        doc = json.loads((record_dir(Path(run_dir), commit) / DISPUTE).read_text())
    except (OSError, ValueError):
        return None
    ok = isinstance(doc, dict) and (doc.get("candidate") or {}).get("commit") == commit
    return doc if ok else None


# The completeness entries of a candidate's CAD criteria (harness.decide.completeness,
# kind "objective"). A failed criterion the builder disputes (dispute_of) is "disputed": its
# detail says what the check measured and the builder's reason; the CAD Reviewer or the person
# decides it ("decides": review or person).
# Inputs: run_dir is the run's folder; commit and candidate_id identify the candidate.
# Returns: {criterion id: entry} from bound(run_dir, commit); when that has no record but the
#   run made one for another candidate (a CAD run), a no_result entry for each criterion
#   stating a CAD fact; {} in a run with no CAD check.
def objective_entries(run_dir: Path, commit: str, candidate_id: str,
                      items: Sequence[tuple[str, str]]) -> dict:
    rec = bound(run_dir, commit)
    source = (f"Haskap's CAD check of candidate {candidate_id or commit[:12]} "
              f"(commit {commit[:12]}): its source run fresh, the exports re-opened with "
              f"{REOPEN_KERNEL}")
    if rec is None:
        if not (Path(run_dir) / "cad").is_dir():
            return {}
        return {cid: {"kind": "objective", "name": NAME, "checks": [r.kind for r in reqs],
                      "said": "; ".join(r.said for r in reqs), "result": "no_result",
                      "detail": (f"Haskap's CAD check has not run on this candidate (commit "
                                 f"{commit[:12] or 'none'}); a check of another candidate is "
                                 "never used for it"), "source": source, "verified_by": BY}
                for cid, text in items if (reqs := cad_criteria.parse(text))}
    dispute = dispute_of(run_dir, commit) or {}
    disputed = set(dispute.get("criteria") or ())
    out = {}
    for cid, c in (rec.get("criteria") or {}).items():
        out[cid] = {"kind": "objective", "name": NAME, "checks": list(c.get("checks") or []),
                    "said": "; ".join(c.get("said") or []), "result": c["result"],
                    "detail": str(c.get("detail") or "")[:600], "source": source[:200],
                    "verified_by": BY}
        if cid in disputed and c["result"] == "failed":
            out[cid].update(result="disputed", decides=dispute.get("to") or "person",
                            dispute=str(dispute.get("reason") or "")[:600],
                            detail=(f"Haskap's CAD check found it not met ({str(c.get('detail') or '')[:400]}); "
                                    f"disputed by the builder: {str(dispute.get('reason') or '')[:400]}"))
    return out


# Returns the exact selectable assembly tree and geometry for one model version.
def _selection(out: Path) -> list[dict]:
    manifest_path = out / "exports" / "assembly.json"
    measurements_path = out / MEASUREMENTS
    if not manifest_path.is_file() or not measurements_path.is_file():
        return []
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    measured = json.loads(measurements_path.read_text(encoding="utf-8"))
    raw_parts = measured.get("parts") or ()
    if isinstance(raw_parts, dict):
        geometry = {str(p.get("name") or key): p for key, p in raw_parts.items()}
    else:
        geometry = {str(p.get("name") or ""): p for p in raw_parts}
    pairs = list(measured.get("pairs") or ())
    rows = []
    for part in manifest.get("parts") or ():
        name = str(part.get("name") or "")
        rows.append({"name": name, "kind": "part", "parent": str(part.get("parent") or ""),
                     "geometry": geometry.get(name) or {},
                     "relations": [r for r in pairs if name in (r.get("a"), r.get("b"))]})
    children: dict[str, list[str]] = {}
    for row in [*(manifest.get("parts") or ()), *(manifest.get("assemblies") or ())]:
        children.setdefault(str(row.get("parent") or ""), []).append(str(row.get("name") or ""))
    for group in manifest.get("assemblies") or ():
        name = str(group.get("name") or "")
        rows.append({"name": name, "kind": "assembly", "parent": str(group.get("parent") or ""),
                     "children": children.get(name) or []})
    return rows


# Records a successful CAD build's source, model, views and measurements in the shared journal.
def _record_artifacts(engine, rec: dict, commit: str) -> None:
    from harness.record import artifacts

    if rec.get("state") != "passed":
        return
    out = record_dir(engine.run_dir, commit)
    tree = str((rec.get("candidate") or {}).get("tree") or engine._tree_sha(commit))
    source = str((rec.get("source") or {}).get("path") or "")
    artifacts.record(engine.run_dir, name=source, kind="cad-source", step="build",
                     store="candidate:" + source, commit=commit, tree=tree,
                     sha256=str((rec.get("source") or {}).get("sha256") or ""))
    source_id = artifacts.artifact_id(source, "cad-source", "build")
    exports = {str(f.get("path") or ""): f for f in rec.get("exports") or ()}
    model = next((f for p, f in exports.items() if p.endswith("assembly.step")), None)
    if model is None:
        return
    store = str((out / str(model["path"])).relative_to(engine.run_dir))
    model_row = artifacts.record(engine.run_dir, name="assembly.step", kind="cad-model",
                                 step="build", store=store, commit=commit, tree=tree,
                                 sha256=str(model.get("sha256") or ""), source_artifact=source_id,
                                 source_version=1, parts=_selection(out), viewer=out.name)
    for path, kind in (("exports/assembly.json", "cad-assembly"),):
        export = exports.get(path)
        if export is not None:
            artifacts.record(engine.run_dir, name=Path(path).name, kind=kind, step="build",
                             store=str((out / path).relative_to(engine.run_dir)), commit=commit,
                             tree=tree, sha256=str(export.get("sha256") or ""),
                             source_artifact=model_row["id"], source_version=model_row["latest_version"])
    drawing_map = out / "exports" / "drawing-elements.json"
    try:
        elements = json.loads(drawing_map.read_text(encoding="utf-8")).get("elements") or []
    except (OSError, ValueError):
        elements = []
    for path in ("exports/drawing.svg", "exports/drawing.pdf"):
        export = exports.get(path)
        if export is not None:
            artifacts.record(engine.run_dir, name=Path(path).name, kind="cad-drawing", step="build",
                             store=str((out / path).relative_to(engine.run_dir)), commit=commit,
                             tree=tree, sha256=str(export.get("sha256") or ""),
                             source_artifact=model_row["id"], source_version=model_row["latest_version"],
                             elements=elements)
    for view in rec.get("views") or ():
        path = str(view.get("path") or "")
        if path:
            artifacts.record(engine.run_dir, name=Path(path).name, kind="cad-views", step="render",
                             store=str((out / path).relative_to(engine.run_dir)), commit=commit,
                             tree=tree, sha256=str(view.get("sha256") or ""),
                             source_artifact=model_row["id"], source_version=model_row["latest_version"])
    for path, kind in ((MEASUREMENTS, "cad-measurements"), (RECORD, "cad-validation")):
        artifacts.record(engine.run_dir, name=path, kind=kind, step="check",
                         store=str((out / path).relative_to(engine.run_dir)), commit=commit,
                         tree=tree, source_artifact=model_row["id"],
                         source_version=model_row["latest_version"])


# The loop engine's protected CAD check step: checks the current candidate.
# Inputs: engine is the loop engine (its doc's current candidate, _tree_at, _tree_sha, ticket,
#   run_dir and facts).
# Returns: The record.
# Side effects: facts["cad_check"] = {"passed", "state", "commit", "record"} (record relative to
#   the run's folder).
def for_engine(engine) -> dict:
    from harness.decide import completeness

    cur = engine.doc["artifacts"].get("current") or {}
    commit = str(cur.get("commit") or "")
    found, _ = completeness.criteria_of(engine.ticket)
    items = [(c.id, c.text) for c in found]
    base = engine.doc["artifacts"].get("base") or {}
    base = str(base.get("run_base") or base.get("commit") or "")
    if not commit:
        rec = {"state": "error", "error": "there is no candidate to check", "candidate": {}}
    else:
        rec = run(tree=engine._tree_at(commit), commit=commit, tree_sha=engine._tree_sha(commit),
                  candidate_id=str(cur.get("candidate_id") or ""), run_dir=engine.run_dir,
                  items=items, base=engine._tree_at(base) if base else None)
    engine.facts["cad_check"] = {
        "passed": rec.get("state") == "passed", "state": rec.get("state"), "commit": commit,
        "record": str(record_dir(engine.run_dir, commit).relative_to(engine.run_dir) / RECORD)
        if commit else ""}
    _record_artifacts(engine, rec, commit)
    return rec
