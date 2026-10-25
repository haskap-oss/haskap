# tests/loops/test_loop_science_domains.py
# Purpose: Checks that Computational research is general: five small studies (machine learning,
#   defensive security, materials, numerical analysis, algorithms) each go from the Task Planner's
#   task to their own stages, every answer rests on runs Haskap executed, a result no run recorded
#   is refused and a failed experiment is reported.
# Used by: pytest (scripts/run_tests.py collects it).
# Each study goes the real way: a Task Planner turn (its answer scripted, spec._ask replaced) writes
# the report-only task, Start's checks accept it, the fixed team's definition compiles the
# computational-research plan, and the loop engine runs that plan's phase. Stand-in agents write
# the study's pure-Python code, answer the design, the critique and the interpretation; every
# number comes from a real confined run Haskap made. The interpreter reads the recorded runs from
# its own request and answers from them. No provider is called and nothing needs more than the
# standard library. A run an earlier build made of this workflow (its plan records the former
# machine, with its baseline state) stays readable and re-assessable and is refused at resume;
# a paused run of another workflow, or of this one's current machine, is not refused.

from __future__ import annotations

import argparse
import asyncio
import copy
import itertools
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from harness.agents.schemas import SpecOut
from harness.decide import ticket_doc
from harness.loop import engine as le
from harness.loop import science, state
from harness.workflow import blueprints
from tests.planning.test_blueprints import world  # noqa: F401 - the fixed team
from tests.planning.test_planner_loop_tasks import _definition, _turn
from tests.support import loop_world as lw

ML = r'''
import json, math, os, random


def make_data(rng, n):
    pts = []
    for _ in range(n):
        y = 1 if rng.random() < 0.5 else 0
        c = 1.0 if y else -1.0
        pts.append(((rng.gauss(c, 1.0), rng.gauss(c, 1.0)), y))
    return pts


def train(data, epochs, lr, rng):
    w1 = w2 = b = 0.0
    for _ in range(epochs):
        rng.shuffle(data)
        for (x1, x2), y in data:
            p = 1.0 / (1.0 + math.exp(-(w1 * x1 + w2 * x2 + b)))
            g = p - y
            w1, w2, b = w1 - lr * g * x1, w2 - lr * g * x2, b - lr * g
    return w1, w2, b


rng = random.Random(int(os.environ["HASKAP_SEED"]))
train_set, test_set = make_data(rng, 200), make_data(rng, 200)
w1, w2, b = train(train_set, 20, 0.1, rng)
acc = sum(int((w1 * x1 + w2 * x2 + b > 0) == bool(y)) for (x1, x2), y in test_set) / len(test_set)
json.dump({"accuracy": round(acc, 4)}, open(os.path.join(os.environ["HASKAP_OUT"], "metrics.json"), "w"))
'''
# The same study with a bug: the loss of a certain prediction takes log(0) on every seed.
ML_BROKEN = ML.replace("rng = random.Random(", "math.log(0.0)\nrng = random.Random(")
DETECT = r'''
import json, os, sys
from collections import Counter

log, threshold = sys.argv[1], int(sys.argv[2])
fails, label = Counter(), {}
for line in open(log):
    parts = dict(p.split("=", 1) for p in line.split()[2:])
    if line.split()[1] == "FAIL":
        fails[parts["src"]] += 1
    label[parts["src"]] = parts["label"]
alerts = {s for s, n in fails.items() if n >= threshold}
attacks = {s for s, lab in label.items() if lab == "attack"}
json.dump({"threshold": threshold, "alerts": len(alerts),
           "true_positives": len(alerts & attacks), "false_positives": len(alerts - attacks),
           "false_negatives": len(attacks - alerts)},
          open(os.path.join(os.environ["HASKAP_OUT"], "metrics.json"), "w"))
'''
COMPARE = r'''
import json, os
from pathlib import Path

res = Path(os.environ["HASKAP_RESULTS"])
low = json.loads(next((res / "t3").glob("**/metrics.json")).read_text())
high = json.loads(next((res / "t5").glob("**/metrics.json")).read_text())
json.dump({"fp_removed": low["false_positives"] - high["false_positives"],
           "tp_lost": low["true_positives"] - high["true_positives"]},
          open(os.path.join(os.environ["HASKAP_OUT"], "metrics.json"), "w"))
'''
WALK = r'''
import json, os, random

rng = random.Random(int(os.environ["HASKAP_SEED"]))
walkers, steps = 2000, 100
moves = ((1, 0), (-1, 0), (0, 1), (0, -1))
msd = 0.0
for _ in range(walkers):
    x = y = 0
    for _ in range(steps):
        dx, dy = moves[rng.randrange(4)]
        x += dx
        y += dy
    msd += x * x + y * y
msd /= walkers
d = msd / (4 * steps)
json.dump({"msd": msd, "D": round(d, 5), "abs_error": round(abs(d - 0.25), 5)},
          open(os.path.join(os.environ["HASKAP_OUT"], "metrics.json"), "w"))
'''
EULER = r'''
import json, math, os


def euler(h):
    y, n = 1.0, round(1.0 / h)
    for _ in range(n):
        y += h * (-y)
    return abs(y - math.exp(-1.0))


e1, e2 = euler(0.01), euler(0.005)
order = math.log2(e1 / e2)
json.dump({"err_h": e1, "err_h2": e2, "order": round(order, 4), "order_error": round(abs(order - 1), 4)},
          open(os.path.join(os.environ["HASKAP_OUT"], "metrics.json"), "w"))
'''
INSERTION = r'''
import json, os, random, sys

n = int(sys.argv[1])
rng = random.Random(int(os.environ["HASKAP_SEED"]))
xs = [rng.random() for _ in range(n)]
count = 0
for i in range(1, n):
    v, j = xs[i], i - 1
    while j >= 0:
        count += 1
        if xs[j] <= v:
            break
        xs[j + 1] = xs[j]
        j -= 1
    xs[j + 1] = v
json.dump({"n": n, "comparisons": count}, open(os.path.join(os.environ["HASKAP_OUT"], "metrics.json"), "w"))
'''
FIT = r'''
import json, math, os
from pathlib import Path

rows = []
for f in sorted(Path(os.environ["HASKAP_RESULTS"]).glob("n*/**/metrics.json")):
    m = json.loads(f.read_text())
    rows.append((math.log(m["n"]), math.log(m["comparisons"])))
mx = sum(r[0] for r in rows) / len(rows)
my = sum(r[1] for r in rows) / len(rows)
slope = sum((x - mx) * (y - my) for x, y in rows) / sum((x - mx) ** 2 for x, _ in rows)
json.dump({"exponent": round(slope, 4), "points": len(rows)},
          open(os.path.join(os.environ["HASKAP_OUT"], "metrics.json"), "w"))
'''


# Returns a labelled authentication log written for this test: staff hosts that mistype their
# password three or four times, and three hosts that try six to eight accounts. No real data.
def auth_log() -> str:
    lines: list[str] = []

    # Appends one log line.
    def add(kind, user, src, label):
        lines.append(f"t{len(lines) + 1:05d} {kind} user={user} src={src} label={label}")
    for i in range(8):
        for _ in range(3 + i % 2):
            add("FAIL", f"staff{i}", f"10.0.1.{i}", "benign")
        add("OK", f"staff{i}", f"10.0.1.{i}", "benign")
    for i in range(3):
        for k in range(6 + i):
            add("FAIL", f"root{k}", f"203.0.113.{i}", "attack")
    return "\n".join(lines) + "\n"


# One study: the question the person asked, the repository it starts from, the code the
# investigator writes, its design and the stages and route through the loop it should take.
@dataclass
class Study:
    question: str
    code: dict[str, str]
    design: dict
    stages: list[str]
    analysis: bool
    repo: dict[str, str] = field(default_factory=dict)
    protected: list[str] = field(default_factory=list)


# Returns a design (PreregistrationOut as JSON) from its parts, with the usual protocol.
def _design(*, questions, stages, conditions, outputs, seeds=(), hypotheses=(), methods=(),
            datasets=(), comparison=(), uncertainty="", analysis_argv=(), assumptions=()) -> dict:
    return {"research_questions": list(questions), "stages": list(stages), "hypotheses": list(hypotheses),
            "methods": list(methods), "datasets": list(datasets), "outputs": list(outputs),
            "protocol": {"conditions": [{"id": i, "argv": a} for i, a in conditions],
                         "seeds": list(seeds), "repeats": 1, "timeout_s": 120},
            "comparison": list(comparison), "uncertainty_plan": uncertainty,
            "analysis_argv": list(analysis_argv), "assumptions": list(assumptions),
            "compute": {"cpu_s": 30, "mem_mb": 256}}


STUDIES = {
    "machine-learning": Study(
        question="What test accuracy does a logistic regression trained by stochastic gradient "
                 "descent reach on a seeded two-class task, and how much does it vary by seed?",
        code={"ml/train.py": ML},
        design=_design(
            questions=[{"id": "Q1", "question": "Test accuracy of SGD logistic regression and its "
                                                "spread over seeds", "answered_by": ["accuracy"]}],
            stages=["question", "data", "methods", "implementation", "experiments", "outputs",
                    "uncertainty"],
            methods=["logistic regression, 20 epochs of SGD, learning rate 0.1"],
            datasets=[{"kind": "generated", "generator": "ml/train.py:make_data"}],
            conditions=[("train", ["python3", "ml/train.py"])], seeds=[0, 1, 2],
            outputs=["accuracy"], uncertainty="spread of accuracy over seeds 0 to 2",
            assumptions=["two Gaussian classes stand for the task"]),
        stages=["question", "data", "methods", "implementation", "experiments", "outputs",
                "uncertainty", "limitations", "reproducibility"],
        analysis=False),
    "defensive-security": Study(
        question="How many false positives does the failed-login detector raise on the labelled "
                 "log at threshold 3 and at threshold 5, and does 5 miss any attack?",
        repo={"logs/auth.log": auth_log()}, protected=["logs/auth.log"],
        code={"sec/detect.py": DETECT, "sec/compare.py": COMPARE},
        design=_design(
            questions=[{"id": "Q1", "question": "False positives at thresholds 3 and 5",
                        "answered_by": ["false_positives"]}],
            stages=["question", "hypotheses", "data", "methods", "implementation", "experiments",
                    "outputs", "analysis", "comparison"],
            hypotheses=[{"id": "H1", "statement": "Threshold 5 misses no attack the log holds",
                         "prediction": "tp_lost 0",
                         "falsified_if": {"metric": "tp_lost", "op": ">", "value": 0}}],
            methods=["count failed logins per source; alert at or above the threshold"],
            datasets=[{"kind": "file", "path": "logs/auth.log", "source": "written for this study",
                       "license": "CC0"}],
            conditions=[("t3", ["python3", "sec/detect.py", "logs/auth.log", "3"]),
                        ("t5", ["python3", "sec/detect.py", "logs/auth.log", "5"])],
            outputs=["false_positives", "true_positives", "false_negatives", "alerts"],
            comparison=["t3", "t5"], analysis_argv=["python3", "sec/compare.py"]),
        stages=["question", "hypotheses", "data", "methods", "implementation", "experiments",
                "outputs", "analysis", "comparison", "limitations", "reproducibility"],
        analysis=True),
    "materials": Study(
        question="What diffusion coefficient do random walkers on a square lattice show, and is "
                 "it within 0.02 of the lattice value 1/4?",
        code={"mat/walk.py": WALK},
        design=_design(
            questions=[{"id": "Q1", "question": "Diffusion coefficient from the mean squared "
                                                "displacement", "answered_by": ["D"]}],
            stages=["question", "hypotheses", "methods", "implementation", "simulations",
                    "outputs", "uncertainty"],
            hypotheses=[{"id": "H1", "statement": "D is within 0.02 of 1/4",
                         "prediction": "D about 0.25",
                         "falsified_if": {"metric": "abs_error", "op": ">=", "value": 0.02}}],
            methods=["2000 walkers, 100 unit steps on a square lattice; D = MSD / (4 t)"],
            conditions=[("walk", ["python3", "mat/walk.py"])], seeds=[0, 1, 2],
            outputs=["D", "abs_error", "msd"], uncertainty="spread of D over seeds"),
        stages=["question", "hypotheses", "methods", "implementation", "simulations", "outputs",
                "uncertainty", "limitations", "reproducibility"],
        analysis=False),
    "numerical-analysis": Study(
        question="What convergence order does the explicit Euler method show on y' = -y over "
                 "[0, 1]?",
        code={"num/euler.py": EULER},
        design=_design(
            questions=[{"id": "Q1", "question": "Observed order of explicit Euler",
                        "answered_by": ["order"]}],
            stages=["question", "hypotheses", "methods", "implementation", "experiments",
                    "outputs"],
            hypotheses=[{"id": "H1", "statement": "Explicit Euler is first order",
                         "prediction": "order near 1",
                         "falsified_if": {"metric": "order_error", "op": ">", "value": 0.05}}],
            methods=["global error at t = 1 for h = 0.01 and h = 0.005; order = log2 of the ratio"],
            conditions=[("euler", ["python3", "num/euler.py"])],
            outputs=["order", "order_error", "err_h", "err_h2"]),
        stages=["question", "hypotheses", "methods", "implementation", "experiments", "outputs",
                "limitations", "reproducibility"],
        analysis=False),
    "algorithms": Study(
        question="How does insertion sort's comparison count grow with n on random lists?",
        code={"alg/insertion.py": INSERTION, "alg/fit.py": FIT},
        design=_design(
            questions=[{"id": "Q1", "question": "Growth exponent of insertion sort's comparisons",
                        "answered_by": ["exponent"]}],
            stages=["question", "methods", "implementation", "experiments", "outputs",
                    "analysis", "uncertainty"],
            methods=[("count comparisons for n = 100, 200, 400, 800; least-squares slope in "
                      "log-log")],
            conditions=[(f"n{n}", ["python3", "alg/insertion.py", str(n)])
                        for n in (100, 200, 400, 800)], seeds=[0, 1],
            outputs=["comparisons", "n", "exponent"], analysis_argv=["python3", "alg/fit.py"],
            uncertainty="two seeds per size"),
        stages=["question", "methods", "implementation", "experiments", "outputs", "analysis",
                "uncertainty", "limitations", "reproducibility"],
        analysis=True),
}

ACCEPT = {"verdict": "accept", "issues": []}
_RUN = re.compile(r'\{"measurement_id": "([^"]+)", "purpose": "([^"]+)", "command_id": "([^"]+)", '
                  r'"seed": [^,]+, "metrics": (\{[^{}]*\}), "exit_code": (-?\d+)\}')


# Returns the recorded runs the interpretation request shows: [{id, purpose, command, metrics,
# exit}].
def runs_in(req) -> list[dict]:
    return [{"id": a, "purpose": b, "command": c, "metrics": json.loads(m), "exit": int(e)}
            for a, b, c, m, e in _RUN.findall(req.message)]


# Returns the median of xs.
def _median(xs: list[float]) -> float:
    s = sorted(xs)
    return s[len(s) // 2] if len(s) % 2 else (s[len(s) // 2 - 1] + s[len(s) // 2]) / 2


# An interpreter that answers the study's question from the runs its request shows: the median of
# the question's output over the successful runs that recorded it (the analysis's when there is
# one), each hypothesis by its rule, and the failed runs listed.
# Inputs: study, its Study; fabricate, a value to state instead of the recorded one.
def interpreter(study: Study, *, fabricate: float | None = None, hide_failures: bool = False):
    # Answers one interpretation request.
    def answer(req):
        runs = runs_in(req)
        q = study.design["research_questions"][0]
        out = q["answered_by"][0]
        ok = [r for r in runs if r["exit"] == 0 and out in r["metrics"]
              and r["purpose"] in ("candidate", "analysis")]
        failed = [r for r in runs if r["exit"] != 0]
        hyps = []
        for h in study.design["hypotheses"]:
            rule = h["falsified_if"]
            have = [r for r in runs if r["exit"] == 0 and rule["metric"] in r["metrics"]
                    and r["purpose"] in ("candidate", "analysis")]
            val = _median([r["metrics"][rule["metric"]] for r in have]) if have else None
            holds = val is not None and {">": val > rule["value"], ">=": val >= rule["value"],
                                         "<": val < rule["value"]}[rule["op"]]
            hyps.append({"id": h["id"], "verdict": "inconclusive" if val is None else
                         ("not_supported" if holds else "supported"),
                         "measurement_ids": [r["id"] for r in have]})
        if not ok:
            ans = {"question_id": q["id"], "status": "not_answered",
                   "answer": "every run failed, so the runs cannot answer it"}
        else:
            vals = [r["metrics"][out] for r in ok]
            said = (sorted({_median(vals), min(vals), max(vals)}) if fabricate is None
                    else [fabricate])
            ans = {"question_id": q["id"], "measurement_ids": [r["id"] for r in ok],
                   "answer": f"{out}: median {_median(vals):g}, from {min(vals):g} to "
                             f"{max(vals):g}" if fabricate is None else f"{out} {fabricate:g}",
                   "values": [{"name": out, "value": v} for v in said]}
        return {"answers": [ans], "hypotheses": hyps,
                "claims": [{"text": f"{out} as recorded", "kind": "observed",
                            "measurement_ids": [r["id"] for r in ok]}] if ok else [],
                "failed_runs": [] if hide_failures else
                [f"{r['id']}: exit {r['exit']}, no result" for r in failed],
                "limitations": ["one small configuration"]}
    return answer


# Writes a ready Task Planner answer for the study: a report-only computational-research task.
def _planner_answer(study: Study, tid: str) -> SpecOut:
    return SpecOut.model_validate({
        "ready": True, "reply": "Ticket ready.",
        "ticket": {"id": tid, "problem": study.question + " Answer it by computation and "
                                                          "change nothing in the repository.",
                   "expected_files": [], "new_files": [], "protected_files": study.protected,
                   "definition_of_done": "A report that answers the question from recorded runs.",
                   "acceptance_criteria": [("The report answers the question from the "
                                            "recorded runs, citing their measurement ids")]},
        "setup": {"stack": ["computational-research"], "verification": ["the recorded runs"]}})


# Runs one study the real way: the planner's turn, Start's checks, the definition's compiled
# phase, then the loop with stand-ins.
# Inputs: design, interpret and code override the study's (a list scripts several answers).
# Returns: (outcome, audit log, agents, frozen phase).
def run_study(monkeypatch, tmp_path, world, name, *, design=None, interpret=None,  # noqa: F811
              code=None, critique=None):
    study = STUDIES[name]
    repo = lw.make_repo(tmp_path, {"README.md": f"{name} study\n", **study.repo})
    s = _turn(monkeypatch, tmp_path, repo, _planner_answer(study, "T-" + name[:3].upper()))
    assert s.status == "ready" and s.ticket_path, s.turns[-1].text
    assert s.recommendation["stack"] == ["computational-research"]
    ticket, _ = ticket_doc.parse(Path(s.ticket_path).read_text())
    assert blueprints.ticket_problems(["computational-research"], ticket) == []
    d = _definition(world, ["computational-research"])
    [raw] = [p for p in d["stack"]["plan"]["phases"] if p.get("loop")]
    assert raw["loop_sha256"] == blueprints.blueprint("computational-research").loop.sha256()
    designs = design if isinstance(design, list) else [design or study.design]
    files = (code or study.code)
    agents = lw.Standin(
        repo, builds={"design": [lw.write(files)],
                      "analyse": [lw.write({"ANALYSIS.md": "The frozen analysis command.\n"})]},
        calls={"design": [lw.described(x, *files) for x in designs],
               "critique": critique or [ACCEPT],
               "interpret": interpret if isinstance(interpret, list) else
               [interpret or interpreter(study)]})
    out, log = asyncio.run(lw.run_loop(tmp=tmp_path, repo=repo, agents=agents,
                                       phase_=le.phase_from(0, raw), ticket_=ticket))
    return out, log, agents


# Returns the states the loop entered, in order.
def _path(log) -> list[str]:
    return [d["to_state"] for d in lw.lines(log, "loop_decision")]


# Each domain's study goes from the planner's task through its own stages: it completes, the
# frozen design names the stages that question needs, the analysis states run only when the
# design names an analysis, and every answer rests on runs Haskap executed: each cited
# measurement exited 0, ran the study's own command (its argv kept with it) and recorded the
# answer's value.
@pytest.mark.parametrize("name", sorted(STUDIES))
def test_each_domain_s_study_takes_its_own_stages_and_rests_on_executed_runs(
        monkeypatch, tmp_path, world, name):  # noqa: F811
    study = STUDIES[name]
    out, log, _agents = run_study(monkeypatch, tmp_path, world, name)
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "completed" and out.status == "report_ready", end
    frozen = json.loads((log.dir / "loop" / "artifacts" / "preregistration.json").read_text())
    assert science.stages(frozen) == study.stages
    path = _path(log)
    assert ("analyse" in path and "analysis_run" in path) == study.analysis, path
    assert "baseline" not in path
    report = json.loads((log.dir / "loop" / "report.json").read_text())
    rec = report["study"]
    assert rec["stages"] == study.stages and rec["runs"]["failed"] == 0
    [q] = rec["questions"]
    assert q["status"] == "answered" and q["measurement_ids"]
    ms = {m["measurement_id"]: m for m in lw.lines(log, "measurement")}
    [ans] = state.latest(log.dir)["facts"]["interpretation"]["answers"]
    out_name = study.design["research_questions"][0]["answered_by"][0]
    scripts = set(study.code)
    for mid in ans["measurement_ids"]:
        m = ms[mid]
        assert m["exit_code"] == 0 and out_name in m["metrics"], m
        argv = json.loads((log.dir / m["raw_ref"] / "argv.json").read_text())["argv"]
        assert scripts & set(argv), argv
        kept = json.loads((log.dir / m["raw_ref"] / "metrics.json").read_text())
        assert kept[out_name] == m["metrics"][out_name]
    recorded = [ms[i]["metrics"][out_name] for i in ans["measurement_ids"]]
    assert ans["values"] and all(v["value"] in (*recorded, _median(recorded))
                                 for v in ans["values"]), ans
    # The report keeps each kind of statement apart.
    md = (log.dir / "loop" / "report.md").read_text()
    assert "## Study record" in md and "### Questions and answers" in md
    if study.design["hypotheses"]:
        assert "a prediction is not evidence" in md
        assert set(report["hypotheses"].values()) == {"supported"}


# The five studies choose five different sets of stages, and only the security study compares
# conditions: a comparison is one design, never every study's.
def test_the_five_studies_choose_different_stages():
    chosen = {n: tuple(science.stages(s.design)) for n, s in STUDIES.items()}
    assert len(set(chosen.values())) == len(chosen), chosen
    assert [n for n, st in chosen.items() if "comparison" in st] == ["defensive-security"]
    for s in STUDIES.values():
        assert science.design_issues(s.design, background=False) == []


# An answer stating a value no run recorded, and an observed claim citing no run (a prediction),
# are refused and sent back; the interpretation that states the recorded value completes.
def test_a_result_no_run_recorded_is_refused_and_sent_back(monkeypatch, tmp_path, world):  # noqa: F811
    study = STUDIES["machine-learning"]
    good = interpreter(study)

    # States accuracy 0.99, which no run recorded, and claims an accuracy from no run at all.
    def invented(req):
        ans = interpreter(study, fabricate=0.99)(req)
        ans["claims"].append({"text": "accuracy will exceed 0.95 with more epochs",
                              "kind": "observed", "measurement_ids": [],
                              "values": [{"name": "accuracy", "value": 0.96}]})
        return ans
    _out, log, agents = run_study(monkeypatch, tmp_path, world, "machine-learning",
                                  interpret=[invented, good])
    found = " ".join(f["detail"] for f in lw.lines(log, "ledger_finding"))
    assert "states accuracy = 0.99, which no run it cites recorded" in found, found
    assert "cites no recorded run: a prediction or an expectation is not a result" in found
    assert sum(1 for m in agents.made if m == ("call", "interpret")) == 2
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"


# An interpretation that keeps stating a value no run recorded never completes the study.
def test_a_result_that_stays_unrecorded_never_completes(monkeypatch, tmp_path, world):  # noqa: F811
    study = STUDIES["machine-learning"]
    _out, log, agents = run_study(monkeypatch, tmp_path, world, "machine-learning",
                                  interpret=interpreter(study, fabricate=0.99))
    assert sum(1 for m in agents.made if m == ("call", "interpret")) >= 2
    assert lw.lines(log, "loop_outcome")[-1]["kind"] != "completed"


# A study whose code fails on every seed is reported, not hidden: an interpretation that leaves
# the failed runs out is sent back, the one that lists them ends as a negative result naming the
# unanswered question and the failed runs, and the report lists each failed run with its exit.
def test_a_failed_experiment_is_reported_not_hidden(monkeypatch, tmp_path, world):  # noqa: F811
    study = STUDIES["machine-learning"]
    out, log, agents = run_study(
        monkeypatch, tmp_path, world, "machine-learning", code={"ml/train.py": ML_BROKEN},
        interpret=[interpreter(study, hide_failures=True), interpreter(study)])
    ms = [m for m in lw.lines(log, "measurement") if m["purpose"] in ("candidate", "replication")]
    assert ms and all(m["exit_code"] != 0 for m in ms)
    found = " ".join(f["detail"] for f in lw.lines(log, "ledger_finding"))
    assert "failed runs are not reported" in found, found
    assert sum(1 for m in agents.made if m == ("call", "interpret")) == 2
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "negative_result" and out.status == "report_ready", end
    assert "Q1 not answered" in end["detail"] and f"Failed runs: {len(ms)}" in end["detail"]
    rec = json.loads((log.dir / "loop" / "report.json").read_text())["study"]
    assert rec["runs"]["failed"] == len(ms) and rec["questions"][0]["status"] == "not_answered"
    md = (log.dir / "loop" / "report.md").read_text()
    assert all(f"- Failed: {m['measurement_id']}" in md for m in ms)
    assert "math domain error" in md


# A design that chooses a stage without its content (a comparison of one condition) goes back
# to the investigator with Haskap's reason, even though the critic accepted it; the corrected
# design is frozen and the study completes.
def test_a_chosen_stage_without_its_content_sends_the_design_back(
        monkeypatch, tmp_path, world):  # noqa: F811
    study = STUDIES["machine-learning"]
    wrong = {**study.design, "stages": [*study.design["stages"], "comparison"],
             "comparison": ["train"]}
    _out, log, agents = run_study(monkeypatch, tmp_path, world, "machine-learning",
                                  design=[wrong, study.design])
    assert sum(1 for m in agents.made if m == ("build", "design")) == 2
    briefs = [getattr(r, "brief", "") or getattr(r, "message", "") for r in agents.seen
              if r.state == "design"]
    assert any("Haskap's design check: a comparison names fewer than two conditions" in b
               for b in briefs), briefs[-1][-1500:]
    frozen = json.loads((log.dir / "loop" / "artifacts" / "preregistration.json").read_text())
    assert "comparison" not in frozen["stages"]
    assert lw.lines(log, "loop_outcome")[-1]["kind"] == "completed"


# A design whose code needs a module the measurement environment does not have ends before
# anything runs, naming the module.
def test_a_module_the_environment_lacks_ends_the_study_before_anything_runs(
        monkeypatch, tmp_path, world):  # noqa: F811
    study = STUDIES["numerical-analysis"]
    needs = {**study.design, "dependencies": ["haskap_no_such_module_q7"]}
    out, log, _agents = run_study(monkeypatch, tmp_path, world, "numerical-analysis",
                                  design=needs)
    assert not lw.lines(log, "measurement")
    end = lw.lines(log, "loop_outcome")[-1]
    assert end["kind"] == "external_blocker" and "haskap_no_such_module_q7" in end["detail"], end
    assert out.status == "blocked_external"


# The design's brief states the measurement environment as read from this computer and never
# offers a GPU, a cluster or a cloud service.
def test_the_design_brief_states_the_real_environment(monkeypatch, tmp_path, world):  # noqa: F811
    _out, _log, agents = run_study(monkeypatch, tmp_path, world, "numerical-analysis")
    brief = next(r.brief for r in agents.seen if r.state == "design" and hasattr(r, "brief"))
    caps = science.capabilities(le.loopspec.ENVELOPE)
    assert f"Python {caps['python']}" in brief and f"{caps['cpus']} CPUs" in brief
    assert "no GPU, cluster or cloud service is available" in brief
    assert "RESEARCH DESIGN: start from the question" in brief


# ------------------------------------------------------------------ a run an earlier build made

# Returns the machine computational-research had before it chose its stages from the question
# (compiler revision 12): a baseline measurement before every experiment, the analysis always,
# and completion when every hypothesis was supported.
def _former_machine() -> dict:
    m = copy.deepcopy(blueprints.blueprint("computational-research").loop.model_dump(
        mode="json", by_alias=True))
    st = m["states"]
    st["freeze"]["next"] = [{"if": "envelope_exceeded", "to": "beyond_envelope"},
                            {"else": "baseline"}]
    st["baseline"] = {"action": "measure", "purpose": "baseline", "next": [{"else": "experiment"}]}
    st["experiment"]["next"] = [{"if": "blocker_open", "to": "diagnose"}, {"else": "analyse"}]
    st["write"]["next"] = [{"if": "supported & replicated", "to": "done"}, {"else": "negative"}]
    m["success"] = ["verified & supported & replicated"]
    return m


# Writes a computational-research run an earlier build made: its saved plan (of this compiler
# revision) records the former machine (with its loop_sha256 when `with_sha`), the run walked it
# as far as the experiment, and it paused at a usage limit (a run that could otherwise be
# resumed).
# Returns: the run directory.
def _earlier_run(root: Path, run_id: str = "run-cr-earlier", *, with_sha: bool = False) -> Path:
    from harness.record import events
    from tests.support import audit_fixture as af
    from tests.support import graph_world as gw

    c = gw.Clock(datetime.now(UTC) - timedelta(minutes=20))
    d = gw.team(helpers={})
    from harness.loop import spec as loopspec

    former = _former_machine()
    phase = {"blueprint": "computational-research", "sha256": "0" * 64, "consumes": {},
             "loop": former, "bounds": {},
             **({"loop_sha256": loopspec.LoopSpec.model_validate(former).sha256()}
                if with_sha else {})}
    d["stack"] = {"components": ["computational-research"], "plan_sha256": "",
                  "plan": {"format": blueprints.FORMAT, "compiler": blueprints.COMPILER,
                           "phases": [phase]}}
    log, run_dir = gw._start(root, run_id, d, c)
    (run_dir / "conversations").mkdir(exist_ok=True)
    log.record(events.LoopStarted(ticket_id="T-1", blueprint="computational-research",
                                  spec_sha256="e" * 64, scope_sha256="a" * 64, state_version=1,
                                  ts=c(1)))
    path = ["design", "critique", "freeze", "baseline", "experiment"]
    for i, (a, b) in enumerate(itertools.pairwise(path)):
        log.record(events.LoopDecision(ticket_id="T-1", blueprint="computational-research",
                                       iteration=1, from_state=a, to_state=b, guard="else",
                                       reason=f"{a} -> {b}", state_version=2 + i, ts=c(10 + i)))
    log.record(af.outcome("paused_limit", rounds_used=0).model_copy(update={"ts": c(30)}))
    return run_dir


# A run of this workflow's former machine (an unsupported development version's) is refused at
# resume (by `harness resume` and by the preview, with run_build's words), and is not shown:
# the run page and its graph refuse it.
@pytest.mark.parametrize("with_sha", [False, True])
def test_a_run_of_the_former_machine_is_unsupported_and_refused_at_resume(
        tmp_path, monkeypatch, capsys, with_sha):
    from harness import cli
    from harness.loop import spec as loopspec
    from harness.record import resume_preview, run_build
    from harness.ui import reader, run_graph

    runs = tmp_path / "runs"
    run = _earlier_run(runs, with_sha=with_sha)
    loopspec.LoopSpec.model_validate(_former_machine())
    why = run_build.refusal_of(run)
    assert "an earlier Computational scientific research state machine" in why, why
    assert run_build.WORDS in why
    started: list = []
    monkeypatch.setattr(cli, "_config_for", lambda _a: type("C", (), {"runs_root": runs})())
    monkeypatch.setattr(cli, "cmd_run", lambda a: started.append(a) or 0)
    assert cli.cmd_resume(argparse.Namespace(run_id=run.name, new_run_id="run-x")) == 2
    assert run_build.WORDS in capsys.readouterr().err and not started
    root = Path(__file__).resolve().parents[2]
    report = resume_preview.preview(run, config_path=root / "config/pipeline.yaml",
                                    check_ticket=False)
    assert report["starts"] is False and any(run_build.WORDS in r for r in report["refusals"])
    with pytest.raises(reader.UnreadableRun, match="unsupported development version"):
        reader.build_view(run)
    with pytest.raises(reader.UnreadableRun):
        run_graph.build(run)


# Writes a paused run of the stack `ids` as the build before computational research's change
# made it: its definition compiled by the fixed team, its plan of this build's compiler
# revision (computational research's change is not a compiler revision), its run_start with
# this build's features.
# Returns: the run directory.
def _paused_now(world, runs: Path, run_id: str, ids: list[str]) -> Path:  # noqa: F811
    from harness.record import run_build

    d = runs / run_id
    (d / "conversations").mkdir(parents=True)
    rows = [{"event": "run_start", "ts": "2026-10-18T00:00:00+00:00", "objective": "o",
             "ticket_path": "", "config": "c", "resumed_from": "", "schema_version": 7,
             "features": list(run_build.FEATURES), "role_instructions": "agent-context"},
            {"event": "ticket_outcome", "ts": "2026-10-18T00:01:00+00:00", "ticket_id": "T-1",
             "status": "paused_limit", "rounds_used": 0}]
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    definition = _definition(world, ids)
    assert definition["stack"]["plan"]["compiler"] == blueprints.COMPILER
    (d / "workflow.json").write_text(json.dumps(definition))
    return d


# Only this workflow's earlier machine is refused: a paused run this build made of any other
# workflow (under the same compiler revision), or of computational research's current machine,
# is not refused by `harness resume`, the preview or the run page.
@pytest.mark.parametrize("ids", [["measured-optimization", "independent-review"],
                                 ["evidence-research"], ["implement", "independent-review"],
                                 ["computational-research"]],
                         ids=lambda ids: ",".join(ids))
def test_a_paused_run_of_another_workflow_or_the_current_machine_still_resumes(
        tmp_path, world, ids):  # noqa: F811
    from harness.record import resume_preview, run_build
    from harness.ui import reader

    run = _paused_now(world, tmp_path / "runs", "run-now", ids)
    assert run_build.definition_refusal(json.loads((run / "workflow.json").read_text())) == ""
    assert run_build.refusal_of(run) == ""
    root = Path(__file__).resolve().parents[2]
    report = resume_preview.preview(run, config_path=root / "config/pipeline.yaml",
                                    check_ticket=False)
    assert not any(run_build.WORDS in r for r in report["refusals"]), report["refusals"]
    phase = {"phase": "blocked", "action": "resume", "next": ""}
    assert reader.earlier_build(run, phase) == phase
