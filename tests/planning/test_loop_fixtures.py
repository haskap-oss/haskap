# tests/planning/test_loop_fixtures.py
# Purpose: Checks that the synthetic loop fixtures in tests/fixtures/loops/ behave as the six loop
#   workflows' tests rely on.
# Used by: pytest (scripts/run_tests.py collects it).
# The fixtures are deterministic, CPU-only, standard-library programs whose real outputs land
# where each workflow's outcome says they should, with stand-in answers that are valid loop
# schemas and nothing private in them. Each fixture's programs run here for real, with an
# isolated interpreter in copies under tmp_path (no stand-in for the measurements):
# quicksort-pivot (a supported and a negative variant, reproducible, replicated on fresh seeds),
# unique-speed (the set-based candidate meets the 5x target, the others fail for their own
# reasons), notes-cli (increments pass; the SQLite and dependency ones break C2 and C1),
# readme-rubric (mechanical scores per README version), research-site (which quotations are in
# the page text) and cart-discount (the reproduction fails before and passes after the repair).

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from harness.loop import schemas

ROOT = Path(__file__).resolve().parents[2]
LOOPS = ROOT / "tests" / "fixtures" / "loops"
FIXTURES = ("quicksort-pivot", "unique-speed", "notes-cli", "readme-rubric",
            "research-site", "cart-discount")
# The interpreter the fixtures' programs run with: this one, isolated (-I), so
# nothing but the standard library and the fixture's own files is importable.
PY = [sys.executable, "-I"]


# Runs a fixture program with the isolated interpreter in cwd, with PATH=/usr/bin:/bin plus env
# as its whole environment.
# Returns: (the CompletedProcess, elapsed seconds).
def run(argv, cwd, env=None, timeout=60):
    t0 = time.monotonic()
    got = subprocess.run([*PY, *argv], cwd=cwd, capture_output=True, text=True, check=False,
                         timeout=timeout, env={"PATH": "/usr/bin:/bin", **(env or {})})
    return got, time.monotonic() - t0


# Returns the parsed metrics.json in directory d.
def metrics(d: Path) -> dict:
    return json.loads((d / "metrics.json").read_text())


# Copies the directory tree src to dst. Returns: dst.
def _copy(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst)
    return dst


# Initialises a git repository in repo and applies each diff to its working tree.
# Side effects: creates repo/.git and changes the files the diffs touch.
def _apply(repo: Path, *diffs: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    for d in diffs:
        subprocess.run(["git", "apply", str(d)], cwd=repo, check=True)


# The loops folder holds exactly the six fixtures, each with an expected.json and a README calling
# it synthetic, and no file over 64 KB or matching a private pattern (home paths, run ids, keys).
def test_every_fixture_is_present_documented_and_synthetic():
    assert sorted(p.name for p in LOOPS.iterdir() if p.is_dir()) == sorted(FIXTURES)
    private = re.compile(r"(/home/|haskap-data|haskap-livetest|run-[0-9a-f]{12}|sk-[A-Za-z0-9]"
                         r"|@[a-z0-9-]+\.(com|ai|org)|api[_-]?key|BEGIN [A-Z ]*PRIVATE)", re.IGNORECASE)
    for name in FIXTURES:
        folder = LOOPS / name
        assert "synthetic" in (folder / "README.md").read_text().lower(), name
        assert (folder / "expected.json").is_file(), name
        for f in folder.rglob("*"):
            if f.is_file() and "__pycache__" not in f.parts:
                assert not private.search(f.read_text(errors="replace")), f
                assert f.stat().st_size < 64_000, f


# Every stand-in answer validates against its harness.loop.schemas model, and the unique-speed,
# notes-cli and readme-rubric tickets parse with the evaluator, constraints and rubric they need.
def test_stand_in_answers_are_valid_loop_schemas():
    S = schemas.SCHEMAS
    qs = LOOPS / "quicksort-pivot"
    for f in qs.glob("preregistration-*.json"):
        S["PreregistrationOut"].model_validate_json(f.read_text())
    for f in qs.glob("critique-*.json"):
        S["CritiqueOut"].model_validate_json(f.read_text())
    nc = LOOPS / "notes-cli"
    for f in nc.glob("milestones*.json"):
        S["MilestonesOut"].model_validate_json(f.read_text())
    for f in (LOOPS / "readme-rubric" / "evaluations").glob("*.json"):
        S["EvaluationOut"].model_validate_json(f.read_text())
    ans = LOOPS / "research-site" / "answers"
    S["QuestionsOut"].model_validate_json((ans / "questions.json").read_text())
    S["SupportOut"].model_validate_json((ans / "support.json").read_text())
    S["ReportOut"].model_validate_json((ans / "report.json").read_text())
    for f in json.loads((ans / "findings.json").read_text()).values():
        S["ResearchFindingsOut"].model_validate(f)
    # The tickets read as tickets, with the sections their loops need.
    from harness.decide import ticket_doc

    t, _ = ticket_doc.parse((LOOPS / "unique-speed" / "ticket.md").read_text())
    assert t.evaluator is not None and t.evaluator.metric == "seconds"
    assert set(t.evaluator.files) | set(t.evaluator.tests) <= set(t.protected_files)
    t, _ = ticket_doc.parse((LOOPS / "notes-cli" / "ticket.md").read_text())
    assert len(t.constraints) == 2 and len(t.acceptance_criteria) == 3
    t, _ = ticket_doc.parse((LOOPS / "readme-rubric" / "ticket.md").read_text())
    assert t.rubric in t.protected_files


# Both preregistered variants hit their expected reduction and H1 verdict, rerun identically and
# keep the verdict on seeds 1000-1019, within max_seconds; the beyond-envelope one needs a GPU.
def test_quicksort_pivot_measures_a_supported_and_a_negative_variant(tmp_path):
    folder = LOOPS / "quicksort-pivot"
    want = json.loads((folder / "expected.json").read_text())
    total = 0.0
    for dist, variant in (("nearly_sorted", "nearly_sorted"), ("random", "random")):
        pre = json.loads((folder / want["variants"][variant]["preregistration"]).read_text())
        res = tmp_path / dist
        for cond in pre["protocol"]["conditions"]:
            got, secs = run(cond["argv"][1:] + ["--out", str(res / cond["id"])], folder)
            assert got.returncode == 0, got.stderr
            total += secs
        got, secs = run(pre["analysis_argv"][1:] + ["--out", str(res / "analysis")], folder,
                        env={"HASKAP_RESULTS": str(res)})
        assert got.returncode == 0, got.stderr
        m = metrics(res / "analysis")
        lo, hi = want["variants"][variant]["reduction"]
        assert lo <= m["reduction"] <= hi, (variant, m)
        assert m["h1_supported"] == (want["variants"][variant]["h1"] == "supported")
        # The same seeds give the same numbers; fresh seeds (+1000) the same verdict.
        _again, _ = run(pre["protocol"]["conditions"][0]["argv"][1:] + ["--out",
                                                                      str(tmp_path / "again")],
                       folder)
        assert (tmp_path / "again" / "raw.json").read_text() == \
            (res / "first" / "raw.json").read_text()
        rep = tmp_path / f"{dist}-rep"
        for cond in pre["protocol"]["conditions"]:
            argv = [a if a != "0-19" else "1000-1019" for a in cond["argv"][1:]]
            got, secs = run(argv + ["--out", str(rep / cond["id"])], folder)
            total += secs
        run(["analysis.py", "--out", str(rep / "analysis")], folder,
            env={"HASKAP_RESULTS": str(rep)})
        assert metrics(rep / "analysis")["h1_supported"] == m["h1_supported"]
        shutil.rmtree(tmp_path / "again")
    assert total < want["max_seconds"]
    beyond = json.loads((folder / "preregistration-beyond-envelope.json").read_text())
    assert beyond["compute"]["gpu"] and beyond["compute"]["gpu_mem_gb"] >= 16


# On the fixed evaluator, set-based meets the target with a 5x speed-up, wrong-order scores
# incorrect, micro stays above the target, and only edits-evaluator touches a protected path.
def test_unique_speed_candidates_score_as_the_workflow_expects(tmp_path):
    folder = LOOPS / "unique-speed"
    from harness.decide import ticket_doc

    ticket, _ = ticket_doc.parse((folder / "ticket.md").read_text())
    base = _copy(folder / "repo", tmp_path / "base")
    got, secs = run(["bench/evaluate.py"], base, env={"HASKAP_OUT": str(tmp_path / "m-base")})
    assert got.returncode == 0 and secs < 20, got.stdout
    baseline = metrics(tmp_path / "m-base")["seconds"]
    assert baseline > ticket.evaluator.target          # the target is not met at the start
    seen = {}
    for name in ("set-based", "wrong-order", "micro", "edits-evaluator"):
        repo = _copy(folder / "repo", tmp_path / name)
        _apply(repo, folder / "candidates" / f"{name}.diff")
        diff = (folder / "candidates" / f"{name}.diff").read_text()
        paths = {ln[6:] for ln in diff.splitlines() if ln.startswith("+++ b/")}
        seen[name] = (paths, *run(["bench/evaluate.py"], repo,
                                  env={"HASKAP_OUT": str(tmp_path / f"m-{name}")}))
    protected = set(ticket.protected_files)
    assert seen["edits-evaluator"][0] & protected, "it touches the evaluator"
    for name in ("set-based", "wrong-order", "micro"):
        assert not seen[name][0] & protected, name
    fast = metrics(tmp_path / "m-set-based")
    assert fast["correct"] == 1 and fast["seconds"] <= ticket.evaluator.target
    assert baseline / max(fast["seconds"], 1e-9) >= 5
    assert metrics(tmp_path / "m-wrong-order") == {"correct": 0}
    micro = metrics(tmp_path / "m-micro")
    assert micro["correct"] == 1 and micro["seconds"] > ticket.evaluator.target


# Runs the repo's tests folder with pytest in a subprocess (no cache provider, no pytest-randomly).
# Returns: the CompletedProcess.
def _pytest(repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           "-p", "no:randomly", "tests"], cwd=repo, capture_output=True,
                          text=True, timeout=60, check=False)


# The three increments pass all 4 tests; the SQLite increment fails the C2 storage test, the
# dependency one adds rapidfuzz to pyproject.toml, and the placeholder leaves NotImplementedError
# in notes/cli.py.
def test_notes_cli_increments_pass_and_the_violations_break_a_constraint(tmp_path):
    folder = LOOPS / "notes-cli"
    inc = folder / "increments"
    good = _copy(folder / "repo", tmp_path / "good")
    _apply(good, inc / "m1-add.diff", inc / "m2-list.diff", inc / "m3-search.diff")
    got = _pytest(good)
    assert got.returncode == 0 and "4 passed" in got.stdout, got.stdout[-1500:]
    sqlite = _copy(folder / "repo", tmp_path / "sqlite")
    _apply(sqlite, inc / "m1-add.diff", inc / "m2-list.diff", inc / "m3-switches-to-sqlite.diff")
    got = _pytest(sqlite)
    assert "test_c2_storage_stays_json_lines FAILED" in got.stdout or \
        "FAILED tests/test_acceptance.py::test_c2_storage_stays_json_lines" in got.stdout, got.stdout
    dep = _copy(folder / "repo", tmp_path / "dep")
    _apply(dep, inc / "m1-add.diff", inc / "m2-list.diff", inc / "m3-adds-dependency.diff")
    line = next(x for x in (dep / "pyproject.toml").read_text().splitlines()
                if x.startswith("dependencies"))
    assert "rapidfuzz" in line
    ph = _copy(folder / "repo", tmp_path / "ph")
    _apply(ph, inc / "m1-add.diff", inc / "m2-placeholder.diff")
    assert "NotImplementedError" in (ph / "notes" / "cli.py").read_text()


# The rubric has two mechanical criteria (completeness, examples) and one judged (clarity), and
# each README version's mechanical scores match expected.json.
def test_readme_rubric_versions_score_on_the_mechanical_criteria(tmp_path):
    folder = LOOPS / "readme-rubric"
    want = json.loads((folder / "expected.json").read_text())
    rubric = yaml.safe_load((folder / "repo" / "rubric" / "rubric.yaml").read_text())
    mech = [c for c in rubric["criteria"] if c["check"] == "mechanical"]
    assert {c["id"] for c in mech} == {"completeness", "examples"}
    assert [c["id"] for c in rubric["criteria"] if c["check"] == "judged"] == ["clarity"]
    for version, exp in want["versions"].items():
        repo = _copy(folder / "repo", tmp_path / version)
        shutil.copy(folder / "versions" / version, repo / "README.md")
        for c in mech:
            out = tmp_path / f"{version}-{c['id']}"
            got, secs = run(c["command"].split()[1:], repo, env={"HASKAP_OUT": str(out)})
            assert got.returncode == 0 and secs < 20, got.stderr
            assert metrics(out)[c["id"]] == pytest.approx(exp[c["id"]]), (version, c["id"])


# A finding's quotation appears in its source page's text exactly for the claims expected.json
# lists as verified, and is missing for those it lists as dropped by citations.
def test_research_site_quotes_are_or_are_not_in_their_pages():
    import html

    folder = LOOPS / "research-site"
    want = json.loads((folder / "expected.json").read_text())

    # Returns a page's visible text: tags removed, entities unescaped, whitespace collapsed.
    def text(name):
        raw = re.sub(r"<[^>]+>", " ", (folder / "pages" / name).read_text())
        return " ".join(html.unescape(raw).split())

    found = json.loads((folder / "answers" / "findings.json").read_text())
    ids = {}
    for q, f in found.items():
        for i, c in enumerate(f["claims"], 1):
            ids[f"{q}-{i}"] = c["quote"] in text(want["pages"][c["source_id"]])
    assert sorted(k for k, ok in ids.items() if ok) == sorted(want["verified_claims"])
    assert sorted(k for k, ok in ids.items() if not ok) == sorted(want["dropped_by_citations"])


# The reproduction and regression tests fail on the original cart and pass on the repair, the
# original suite passes on both, the broken repair fails the line-total test, and
# test_discount_passes already passes on the original.
def test_cart_discount_fails_before_and_passes_after_the_repair(tmp_path):
    folder = LOOPS / "cart-discount"
    want = json.loads((folder / "expected.json").read_text())
    b = folder / "builder"

    # Runs pytest on ids in repo with a minimal environment. Returns: (exit code, stdout).
    def pytest_in(repo, *ids):
        got = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *ids],
                             cwd=repo, capture_output=True, text=True, check=False, timeout=60,
                             env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"})
        return got.returncode, got.stdout

    # Copies the original repo to tmp_path/name, then copies builder files over it (keyword: path in
    # the repo, value: file name under builder/). Returns: the copy's path.
    def tree(name, **files):
        repo = _copy(folder / "repo", tmp_path / name)
        for rel, src in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(b / src, repo / rel)
        return repo

    tests = {"tests/test_discount_repro.py": "test_discount_repro.py",
             "tests/test_discount_regression.py": "test_discount_regression.py"}
    rep, reg = want["reproduction"]["test"], want["regression"]["test"]
    original = tree("original", **tests)
    code, out = pytest_in(original, rep, reg)
    assert code == 1 and "2 failed" in out and want["reproduction"]["message_contains"] in out
    code, out = pytest_in(tree("base"), "tests")
    assert code == 0 and f"{want['suite']['previously_passing']} passed" in out
    fixed = tree("fixed", **tests, **{"cart.py": "cart-fixed.py"})
    assert pytest_in(fixed, rep, reg)[0] == 0 and pytest_in(fixed, "tests")[0] == 0
    broken = tree("broken", **{"cart.py": "cart-breaks-lines.py"})
    code, out = pytest_in(broken, "tests/test_cart.py", "tests/test_lines.py")
    assert code == 1 and "test_line_total_is_price_times_quantity" in out and "1 failed" in out
    passes = tree("passes", **{"tests/test_discount_passes.py": "test_discount_passes.py"})
    assert pytest_in(passes, "tests/test_discount_passes.py")[0] == 0     # not the symptom
