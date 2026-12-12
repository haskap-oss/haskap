# tests/host/test_host_modifiers.py
# Purpose: Each run modifier's effect on a host run (harness.host.modifiers), offline with the
#   host's stand-in entries (tests/host/host_world.py) and everything else real: a step's model,
#   time limit, spending cap and hold after its own step reach its entry's run; a checkpoint
#   waits for the person before its step (go on runs it, anything else ends the run there);
#   spread reviewers and tests that must pass set the run's reviewers and tests; this run's
#   approval mode is the one the approval decides by; where deliverables go (kept in the run,
#   or copied to a folder). Modifiers are checked when attached (kind, scope, step, settings,
#   the entry's support) and recorded with the run, never in its workflow.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import itertools
import json
import os
from types import SimpleNamespace

import pytest

from harness.entries import run as entry_run
from harness.host import apply, graph, modifiers
from harness.host import workflow as hw
from tests.host.host_world import World, act

CODE = {"id": "code", "type": "entry", "entry": "coder", "entry_point": "solve",
        "task": "Fix it."}
RESEARCH = {"id": "research", "type": "entry", "entry": "researcher", "entry_point": "report",
            "task": "Find out."}


def _wf(*nodes) -> dict:
    edges = [{"from": a["id"], "to": b["id"]} for a, b in itertools.pairwise(nodes)]
    edges.append({"from": nodes[-1]["id"], "to": "end"})
    return {"format": hw.FORMAT, "name": "t", "start": nodes[0]["id"], "nodes": list(nodes),
            "edges": edges}


def _mods(*given) -> tuple:
    return tuple({"kind": k, "scope": "step" if s else "run", "step": s, "settings": st,
                  "words": ""} for k, s, st in given)


def _seen(w: World, monkeypatch) -> list[dict]:
    seen: list[dict] = []
    inner = w._run_entry

    def record(entry_id, entry_point_id, **kw):
        seen.append({"entry": entry_id, **kw})
        return inner(entry_id, entry_point_id, **kw)

    monkeypatch.setattr(entry_run, "run_entry", record)
    return seen


def test_a_steps_model_time_limit_cap_and_hold_reach_its_entry(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    seen = _seen(w, monkeypatch)
    w.script = {"researcher": lambda n: act(outputs={"report": ("report", "report.md", "# r\n")})}
    mods = _mods(("model", "research", {"model": "openai/gpt-6-luna"}),
                 ("time_limit", "research", {"seconds": 60}),
                 ("spending_cap", "research", {"max_usd": 0.5, "max_requests": 9}),
                 ("checkpoint", "code", {"question": "", "after_own": "agent"}))
    status = w.host(_wf(RESEARCH, CODE), modifiers=mods).start()
    assert status["outcome"] == "completed", status
    research, code = seen
    assert research["model"] == "openai/gpt-6-luna" and research["provider"] == "openai"
    assert research["timeout_s"] == 60
    assert research["cap"] == {"max_usd": 0.5, "max_requests": 9}
    assert research["stops"] == ()
    # The step's steering mailbox, for its notes.
    assert research["steering"].step == "research"
    assert code["model"] == w.host(_wf(CODE)).run.model and code["stops"] == ("agent",)
    assert code["timeout_s"] is None and code["cap"] is None


def test_a_checkpoint_asks_before_its_step(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch)
    w.script = {"researcher": lambda n: act(outputs={"report": ("report", "report.md", "# r\n")})}
    mods = _mods(("checkpoint", "code", {"question": "Look at the research first?",
                                         "after_own": ""}))
    status = w.host(_wf(RESEARCH, CODE), modifiers=mods).start()
    assert status["status"] == "waiting" and status["node"] == "code"
    assert status["question"] == "Look at the research first?"
    assert w.ran("coder") == 0 and w.ran("researcher") == 1
    status = w.host(_wf(RESEARCH, CODE), modifiers=mods).resume({"decision": "approve"})
    assert status["outcome"] == "completed" and w.ran("coder") == 1
    # Said no: the run ends before the step, which never runs.
    w2 = World(tmp_path / "two", monkeypatch)
    w2.host(_wf(CODE), modifiers=mods).start()
    status = w2.host(_wf(CODE), modifiers=mods).resume({"decision": "reject", "note": "no"})
    assert status["outcome"] == "external_blocker" and "checkpoint" in status["detail"]
    assert w2.ran("coder") == 0


def test_spread_reviewers_and_tests_that_must_pass_set_the_runs_checks(tmp_path, monkeypatch):
    from harness.checks import review as rv

    monkeypatch.setattr(rv, "connected", lambda: ["claude-code/claude-haiku-5-5",
                                                  "chatgpt/gpt-6-luna"])
    run = SimpleNamespace(model="claude-code/claude-opus-5-5", reviewers=(), tests="",
                          fail_to_pass=("a::b",),
                          modifiers=_mods(("spread_reviewers", "", {"models": ["openai/o9"]}),
                                          ("tests_must_pass", "", {
                                              "command": "pytest -q",
                                              "fail_to_pass": ["t::x"]})))
    modifiers.apply_to_run(run)
    assert run.reviewers == ("openai/o9", "chatgpt/gpt-6-luna")
    assert run.tests == "pytest -q" and run.fail_to_pass == ("a::b", "t::x")


def test_this_runs_approval_mode_decides(tmp_path, monkeypatch):
    from harness.runtime import approval_settings

    asked: list[str] = []
    real_decide = approval_settings.decide
    monkeypatch.setattr(approval_settings, "mode_at", lambda _t: "ask")
    monkeypatch.setattr(approval_settings, "decide", lambda mode, **kw: asked.append(mode) or {
        "approve": False, "why": "asked"})
    monkeypatch.setattr(apply, "risk_of", lambda run: ("R1", []))
    monkeypatch.setattr(apply, "checks_of", lambda *a, **k: (True, ""))
    run = SimpleNamespace(host_dir=tmp_path, record=lambda e: None,
                          modifiers=_mods(("approval_mode", "", {"mode": "full_auto"})))
    node = SimpleNamespace(id="approve")
    apply.mode_decision(run, node, 1, {}, change=False)
    assert asked == ["full_auto"]
    assert modifiers.approval_mode(SimpleNamespace(modifiers=()), "auto_checks") == "auto_checks"
    assert modifiers.stricter("ask", "full_auto") and not modifiers.stricter("full_auto", "ask")
    # Real-world actions still always ask, whatever this run's mode.
    assert real_decide("full_auto", checks_passed=True, risk="R3")["approve"] is False


def test_where_deliverables_go(tmp_path, monkeypatch):
    run = SimpleNamespace(modifiers=_mods(("deliverables_to", "", {"to": "run_only",
                                                                   "folder": "", "branch": ""})),
                          run_id="r1", run_dir=tmp_path, host_dir=tmp_path / "host")
    kept = apply.apply_change(run, "approve", by="you")
    assert kept["ok"] and kept["kept"] == "run_only" and kept["branch"] == ""
    out = tmp_path / "out"
    (tmp_path / "nodes").mkdir()
    (tmp_path / "nodes" / "report.md").write_text("# hi\n", encoding="utf-8")
    results = {"research": {"outputs": [{"path": "nodes/report.md"}]}}
    got = apply.deliver_to_folder(run, ["research"], results, str(out))
    assert got == [str(out / "research" / "report.md")]
    # Never over a file already there.
    again = apply.deliver_to_folder(run, ["research"], results, str(out))
    assert again == [str(out / "research" / "report-2.md")]


def _check(given, nodes=None):
    wf = hw.parse(_wf(*(nodes or [
        {"id": "scan", "type": "entry", "entry": "gitleaks", "entry_point": "scan",
         "workspace": "shared"},
        {"id": "fix", "type": "entry", "entry": "mini-swe-agent", "entry_point": "solve"}])))
    return modifiers.check(given, wf, "chatgpt/gpt-6-luna")


def test_modifiers_are_checked_when_attached():
    got = _check([{"kind": "time_limit", "step": "fix", "settings": {"seconds": 120}},
                  {"kind": "approval_mode", "settings": {"mode": "ask"}},
                  {"kind": "tests_must_pass", "settings": {"command": "pytest -q"}},
                  {"kind": "deliverables_to", "settings": {"to": "pull_request",
                                                           "branch": "haskap/sprites"}}])
    assert [g["kind"] for g in got] == ["time_limit", "approval_mode", "tests_must_pass",
                                        "deliverables_to"]
    assert got[0]["scope"] == "step" and got[0]["words"] == "This step stops after 120 s"
    for given, words in [
        ([{"kind": "teleport"}], "no modifier"),
        ([{"kind": "machine", "step": "fix", "settings": {"machine": "gpu"}}],
         "no machine named"),
        ([{"kind": "model", "settings": {"model": "openai/x"}}], "one step"),
        ([{"kind": "approval_mode", "step": "fix", "settings": {"mode": "ask"}}],
         "the whole run"),
        ([{"kind": "model", "step": "scan", "settings": {"model": "openai/x"}}],
         "calls no model"),
        ([{"kind": "tests_must_pass", "step": "scan", "settings": {"command": "x"}}],
         "no change to your files"),
        ([{"kind": "time_limit", "step": "nowhere", "settings": {"seconds": 60}}],
         "not an entry"),
        ([{"kind": "time_limit", "step": "fix", "settings": {"seconds": 1}}],
         "settings are not right"),
        ([{"kind": "spending_cap", "step": "fix", "settings": {}}], "dollars or model"),
        ([{"kind": "checkpoint", "step": "fix", "settings": {"after_own": "agent"}}],
         "not a point between"),
        # (A full path outside the home folder: /etc, or on Windows C:\etc.)
        ([{"kind": "deliverables_to", "settings": {"to": "folder",
                                                   "folder": os.path.abspath("/etc")}}],
         "inside your home"),
        ([{"kind": "deliverables_to", "settings": {"to": "branch", "branch": "../x"}}],
         "plain branch name"),
        ([{"kind": "time_limit", "step": "fix", "settings": {"seconds": 60}}] * 2, "twice"),
    ]:
        with pytest.raises(modifiers.ModifierError, match=words):
            _check(given)


def test_they_are_recorded_with_the_run_never_in_its_workflow(tmp_path, monkeypatch):
    from harness.host import cli
    from harness.record import events

    wf = tmp_path / "wf.json"
    wf.write_text(json.dumps(_wf({"id": "scan", "type": "entry", "entry": "gitleaks",
                                  "entry_point": "scan", "workspace": "shared"})), encoding="utf-8")
    started: list = []

    class FakeHost:
        def __init__(self, run):
            self.run = run

        def start(self):
            started.append(self.run)
            return {"status": "ended", "outcome": "completed"}

    import contextlib

    monkeypatch.setattr(cli, "services", lambda *a, **k: contextlib.nullcontext(None))
    monkeypatch.setattr(graph, "Host", FakeHost)
    mods = [{"kind": "time_limit", "step": "scan", "settings": {"seconds": 90}}]
    rc = cli.cmd_host(cli_args(wf, tmp_path, json.dumps(mods)))
    assert rc == 0
    run_dir = next((tmp_path / "runs").iterdir())
    saved = json.loads((run_dir / "host" / "run.json").read_text(encoding="utf-8"))
    assert saved["modifiers"][0]["settings"] == {"seconds": 90}
    assert started[0].modifiers[0]["kind"] == "time_limit"
    rows = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    rec = next(events.parse(r) for r in rows if r["event"] == "host_modifiers")
    assert rec.modifiers[0]["words"] == "This step stops after 90 s" and rec.by == "haskap"
    # Refused before anything is made.
    bad = cli.cmd_host(cli_args(wf, tmp_path, json.dumps([{"kind": "teleport"}]), "r2"))
    assert bad == 2 and not (tmp_path / "runs" / "r2").exists()


def cli_args(wf, tmp_path, mods: str, run_id: str = "r1"):
    import argparse

    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd")
    from harness.host import cli

    cli.add_parser(sub)
    return p.parse_args(["host", "run", str(wf), "--model", "anthropic/claude-haiku-5-5",
                         "--runs-root", str(tmp_path / "runs"), "--run-id", run_id,
                         "--modifiers", mods])
