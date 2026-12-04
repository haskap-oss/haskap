# tests/crews/test_crews_installs.py
# Purpose: A crew's step whose owner's Haskap does not have its entry, or cannot start it yet:
#   the plan still gives it to them (marked), their Haskap asks them to install it (or installs
#   it when they let the crew's plans do so), and the step waits for them as long as the crew's
#   rule says, then runs on the host's Haskap, moves to someone who can run it, or ends, each
#   said in the crew's chat. The host can run a waiting step here, or give it to someone, at
#   any time; and give a plan's step to someone else (a new plan version, asked again).
# Covers: harness.crews.runs (the wait, after_wait, run_here, give, install, NeedsInstall,
#   Blocked), harness.host.crew_step (local.json) with harness.host.graph, harness.crews.planning
#   (install_waits, mine_to_install, reown), harness.haskap_agents.planner.reown_step,
#   harness.crews.rules (wait_start, after_wait).

from __future__ import annotations

import json
import time

import pytest

from harness.crews import chat, planning, store
from harness.crews import rules as crew_rules
from harness.crews import runs as runs_mod
from harness.host import crew_step
from tests.crews.conftest import until
from tests.crews.test_crews_steps import _crew, _member_runs, _Step


def _lines(ray, cid) -> list[str]:
    return [m["text"] for m in ray.conv(cid)["messages"] if m.get("crew_notice")]


def _can(h, *entries):
    h.node.capabilities = lambda: {"can": list(entries), "connections": ["codex"]}


def _status(run) -> str:
    try:
        return json.loads((run.folder / "status.json").read_text())["state"]
    except (OSError, ValueError):
        return ""


# A crew whose rule asks someone whose Haskap doesn't have a step's entry to install it.
ASKING = {"missing_entry": "install"}


def _later(h, seconds):
    real = time.time
    h.node.clock = lambda: real() + seconds


# ------------------------------------------------------------------ the rules

def test_the_wait_rules_and_their_words():
    assert crew_rules.wait_seconds({}) == 3600.0
    assert crew_rules.wait_seconds({"wait_start": "15m"}) == 900.0
    assert crew_rules.wait_seconds({"wait_start": "nonsense"}) == 3600.0
    view = {r["key"]: r for r in crew_rules.view(crew_rules.factory())}
    assert [c["words"] for c in view["after_wait"]["choices"]] == [
        "Run it on the host's Haskap", "Give it to someone who can run it", "End it"]
    with pytest.raises(ValueError):
        crew_rules.changed(crew_rules.factory(), {"wait_start": "1y"})


# ------------------------------------------------------------------ a member's Haskap

def test_an_offer_whose_entry_is_not_installed_asks_to_install_it_then_runs(
        haskaps, monkeypatch, tmp_path):
    from tests.host.host_world import FIXED

    ray, sam, _ana, cid, crew_id = _crew(haskaps, monkeypatch, rules=ASKING)
    started = _member_runs(sam, tmp_path, monkeypatch, {"app.py": FIXED})
    _can(sam, "researcher")                       # no coder on Sam's Haskap
    asked, jobs = [], {"coder": "installing"}
    monkeypatch.setattr(sam.node.runs, "_install_request",
                        lambda eid: asked.append(eid) or (202, {"state": "queued"}))
    monkeypatch.setattr(sam.node.runs, "_install_state", lambda eid: (jobs[eid], ""))
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id)
                   and sam.node.runs.offers(crew_id)[0]["state"] == "needs_install")[-1])
    off = sam.node.runs.offers_view(crew_id)[0]
    assert off["open"] and off["entry"] == "coder"
    # The host hears what it waits for, once, in the crew's chat.
    until(lambda: _status(run) == "needs_install")
    until(lambda: "Sam's Haskap needs Coder installed to run the step “Fix greet”: it waits "
                  "up to 1 hour for them." in _lines(ray, cid))
    with pytest.raises(store.CrewsError, match="Install what it needs first"):
        sam.node.runs.accept(off["step"])
    # Install and run: it installs, the host hears, and once installed it starts.
    sam.node.runs.install(off["step"])
    assert asked == ["coder"]
    assert sam.node.runs.offers(crew_id)[0]["state"] == "installing"
    until(lambda: (ray.node.deliver(), "Sam is installing Coder for the step “Fix greet”."
                   in _lines(ray, cid))[-1])
    jobs["coder"] = "installed"
    _can(sam, "researcher", "coder")
    status = run.done(ray.node, sam.node)
    assert started and status["outcome"] == "completed", status
    assert sam.node.runs.offers(crew_id)[0]["state"] == "sent"


def test_letting_the_crews_plans_install_installs_without_asking(haskaps, monkeypatch, tmp_path):
    from tests.host.host_world import FIXED

    ray, sam, _ana, cid, crew_id = _crew(haskaps, monkeypatch, rules=ASKING)
    started = _member_runs(sam, tmp_path, monkeypatch, {"app.py": FIXED})
    sam.node.runs.set_mode(crew_id, "auto_checks")
    view = sam.node.runs.set_auto_install(crew_id, True)
    assert view["auto_install"] is True
    with pytest.raises(store.CrewsError, match="member"):
        ray.node.runs.set_auto_install(crew_id, True)
    _can(sam)
    asked = []
    monkeypatch.setattr(sam.node.runs, "_install_request",
                        lambda eid: asked.append(eid) or (202, {"state": "queued"}))
    # (Installed: this Haskap's catalog says so from then on.)
    monkeypatch.setattr(sam.node.runs, "_install_state",
                        lambda eid: (_can(sam, eid), ("installed", ""))[-1])
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    status = run.done(ray.node, sam.node)
    assert asked == ["coder"] and started and status["outcome"] == "completed"
    # (Started by Sam's Crew work mode once installed, not by an Install and run.)
    assert sam.node.runs.offers(crew_id)[0]["auto"] is True


def test_a_failed_install_asks_again_saying_why(haskaps, monkeypatch, tmp_path):
    ray, sam, _ana, cid, crew_id = _crew(haskaps, monkeypatch, rules=ASKING)
    _member_runs(sam, tmp_path, monkeypatch, {})
    _can(sam)
    monkeypatch.setattr(sam.node.runs, "_install_request", lambda eid: (202, {}))
    monkeypatch.setattr(sam.node.runs, "_install_state",
                        lambda eid: ("failed", "Not enough free space (2.1 GB needed)."))
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    step = sam.node.runs.offers(crew_id)[0]["step"]
    until(lambda: sam.node.runs.offers(crew_id)[0]["state"] == "needs_install")
    sam.node.runs.install(step)
    until(lambda: (sam.node.deliver(), sam.node.runs.offers(crew_id)[0]["state"])[-1]
          == "needs_install")
    assert "free space" in sam.node.runs.offers(crew_id)[0]["why"]
    # A refused install request says why and changes nothing.
    monkeypatch.setattr(sam.node.runs, "_install_request",
                        lambda eid: (409, {"error": "It cannot run on this computer."}))
    with pytest.raises(store.CrewsError, match="cannot run on this computer"):
        sam.node.runs.install(step)
    assert sam.node.runs.offers(crew_id)[0]["state"] == "needs_install"
    sam.node.runs.decline(step, "no room")
    run.done(ray.node, sam.node)


def test_an_entry_installed_meanwhile_lets_the_step_go_on(haskaps, monkeypatch, tmp_path):
    from tests.host.host_world import FIXED

    ray, sam, _ana, cid, crew_id = _crew(haskaps, monkeypatch, rules=ASKING)
    started = _member_runs(sam, tmp_path, monkeypatch, {"app.py": FIXED})
    sam.node.runs.set_mode(crew_id, "auto_checks")
    _can(sam)
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id)
                   and sam.node.runs.offers(crew_id)[0]["state"] == "needs_install")[-1])
    _can(sam, "coder")                            # installed from the Catalog
    status = run.done(ray.node, sam.node)
    assert started and status["outcome"] == "completed"


def test_something_to_do_first_waits_instead_of_failing(haskaps, monkeypatch, tmp_path):
    from tests.host.host_world import FIXED

    ray, sam, _ana, cid, crew_id = _crew(haskaps, monkeypatch)
    _member_runs(sam, tmp_path, monkeypatch, {"app.py": FIXED})
    real = sam.node.runs._start
    monkeypatch.setattr(sam.node.runs, "_start", lambda off, doc: (_ for _ in ()).throw(
        runs_mod.Blocked("Sign in to Codex in Settings, Models first.")))
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    step = sam.node.runs.offers(crew_id)[0]["step"]
    with pytest.raises(runs_mod.Blocked):
        sam.node.runs.accept(step)
    off = sam.node.runs.offers(crew_id)[0]
    assert off["state"] == "blocked" and "Sign in to Codex" in off["why"]
    until(lambda: (ray.node.deliver(),
                   "The step “Fix greet” waits for Sam: Sign in to Codex in Settings, Models "
                   "first (up to 1 hour)." in _lines(ray, cid))[-1])
    assert not (run.folder / "result").exists()   # not failed: it waits
    # Signed in: Try again (Accept) starts it.
    monkeypatch.setattr(sam.node.runs, "_start", real)
    sam.node.runs.accept(step)
    status = run.done(ray.node, sam.node)
    assert status["outcome"] == "completed"


# ------------------------------------------------------------------ the host's wait

def test_a_step_that_waits_too_long_runs_on_the_hosts_haskap(haskaps, monkeypatch, tmp_path):
    from tests.host.host_world import FIXED, act

    ray, sam, _ana, cid, crew_id = _crew(haskaps, monkeypatch)
    _can(ray, "coder")
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    run.world.script["coder"] = lambda _n: act(workspace={"app.py": FIXED})
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    wait = json.loads((run.folder / "wait.json").read_text())
    assert wait["owner"] == sam.id
    # Before the crew's rule (1 hour) nothing happens.
    _later(ray, 3000)
    ray.node.deliver()
    assert not (run.folder / crew_step.LOCAL).exists()
    view = ray.node.crew_view(crew_id)["waiting"]
    assert [(w["owner"]["name"], w["state"], w["here"]) for w in view] == [("Sam", "offered", True)]
    assert view[0]["until"] - view[0]["since"] == 3600.0
    # Past it: the host's Haskap takes it back and runs it itself, as any of its steps.
    _later(ray, 3700)
    status = run.done(ray.node, sam.node)
    assert status["outcome"] == "completed", status
    assert (run.world.workspace / "app.py").read_text() == FIXED
    assert json.loads((run.folder / crew_step.LOCAL).read_text())["why"].startswith(
        "Sam's Haskap did not start the step “Fix greet” within 1 hour")
    assert sam.node.runs.offers(crew_id)[0]["state"] == "cancelled"
    assert ("Sam's Haskap did not start the step “Fix greet” within 1 hour: it runs on Ray's "
            "Haskap instead." in _lines(ray, cid))
    journal = (run.world.run_dir / "host" / "loop" / "journal.jsonl").read_text()
    assert '"crew_local": true' in journal
    assert run.world.ran("coder") == 1            # here, by the host's own run
    assert not ray.node.crew_view(crew_id)["waiting"]


def test_waiting_too_long_moves_it_or_ends_it_by_the_crews_rule(haskaps, monkeypatch, tmp_path):
    from tests.host.host_world import FIXED

    ray, sam, ana, cid, crew_id = _crew(haskaps, monkeypatch,
                                        rules={"after_wait": "move", "wait_start": "15m"})
    _member_runs(ana, tmp_path, monkeypatch, {"app.py": FIXED})
    _can(ray)
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    _later(ray, 1000)
    until(lambda: (ray.node.deliver(), ana.node.runs.offers(crew_id))[-1])
    sent = json.loads((run.folder / "sent.json").read_text())
    assert sent["to"] == ana.id and sent["tried"] == [sam.id]
    # Ana's wait starts anew.
    assert json.loads((run.folder / "wait.json").read_text())["owner"] == ana.id
    assert ("Sam's Haskap did not start the step “Fix greet” within 15 minutes: it moves to "
            "Ana's Haskap." in _lines(ray, cid))
    # Ana does not start it either, and no one else (nor the host) can run it: it ends.
    _later(ray, 3000)
    status = run.done(ray.node, ana.node, sam.node)
    assert status["outcome"] == "external_blocker"
    got = json.loads((run.folder / "result" / "result.json").read_text())
    assert "Ana's Haskap did not start the step “Fix greet” within 15 minutes" in got["detail"]
    assert ("Ana's Haskap did not start the step “Fix greet” within 15 minutes: no one else "
            "could run it, so it ended." in _lines(ray, cid))


def test_end_it_ends_it_and_pause_all_stops_the_clock(haskaps, monkeypatch, tmp_path):
    ray, sam, _ana, cid, crew_id = _crew(haskaps, monkeypatch, rules={"after_wait": "end"})
    _can(ray, "coder")
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    ray.node.pause(crew_id, "all", True)
    _later(ray, 4000)
    ray.node.deliver()
    assert not (run.folder / "result").exists()   # everything is paused: no clock
    ray.node.pause(crew_id, "all", False)
    status = run.done(ray.node, sam.node)
    assert status["outcome"] == "external_blocker"   # the host could run it, but the rule ends it


def test_a_started_step_has_no_deadline(haskaps, monkeypatch, tmp_path):
    from tests.host.host_world import FIXED

    ray, sam, _ana, cid, crew_id = _crew(haskaps, monkeypatch)
    _member_runs(sam, tmp_path, monkeypatch, {"app.py": FIXED}, budget=True)
    _can(ray, "coder")
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    sam.node.runs.accept(sam.node.runs.offers(crew_id)[0]["step"])
    until(lambda: _status(run) == "accepted")
    _later(ray, 100_000)
    ray.node.deliver()
    assert not (run.folder / crew_step.LOCAL).exists() and not (run.folder / "result").exists()
    (run.folder / "result").mkdir()
    (run.folder / "result" / "result.json").write_text(json.dumps({"status": "failed"}))
    run.done(ray.node)


def test_the_host_runs_a_waiting_step_here_or_gives_it_to_someone(
        haskaps, monkeypatch, tmp_path):
    from tests.host.host_world import FIXED, act

    ray, sam, ana, cid, crew_id = _crew(haskaps, monkeypatch)
    _member_runs(ana, tmp_path, monkeypatch, {"app.py": FIXED})
    _can(ray)
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    step = run.step
    with pytest.raises(store.CrewsError, match="isn't installed on this Haskap"):
        ray.node.runs.run_here(crew_id, step)
    with pytest.raises(store.CrewsError, match="someone in the crew"):
        ray.node.runs.give(crew_id, step, ray.id)
    with pytest.raises(store.CrewsError, match="theirs already"):
        ray.node.runs.give(crew_id, step, sam.id)
    with pytest.raises(PermissionError):
        sam.node.runs.give(crew_id, step, ana.id)
    view = ray.node.runs.give(crew_id, step, ana.id)
    until(lambda: (ana.node.runs.offers(crew_id)))
    until(lambda: sam.node.runs.offers(crew_id)[0]["state"] == "cancelled")
    assert view["waiting"][0]["owner"]["name"] == "Ana"
    assert "Ray gave the step “Fix greet” to Ana's Haskap." in _lines(ray, cid)
    # Ray installs coder meanwhile, and runs it here after all.
    _can(ray, "coder")
    run.world.script["coder"] = lambda _n: act(workspace={"app.py": FIXED})
    ray.node.runs.run_here(crew_id, step)
    status = run.done(ray.node, ana.node, sam.node)
    assert status["outcome"] == "completed"
    assert "The step “Fix greet” runs on Ray's Haskap instead." in _lines(ray, cid)
    assert ana.node.runs.offers(crew_id)[0]["state"] == "cancelled"
    with pytest.raises(store.CrewsError, match="no longer waiting"):
        ray.node.runs.run_here(crew_id, step)


# ------------------------------------------------------------------ the plan

def _plan(ray, cid, crew_id, sam, *, needs=True):
    from harness.haskap_agents import planner

    owner = {"id": sam.id, "name": "Sam", "crew": crew_id, **({"needs_install": True}
                                                               if needs else {})}
    # (A real catalog entry: the plan's workflow is checked against the catalog.)
    plan = [{"n": 1, "entry": "codex", "entry_point": "change", "does": "Fix greet",
             "uses": [], "credit": {}, "owner": owner},
            {"n": 2, "entry": "codex", "entry_point": "change", "does": "Test it",
             "uses": [], "credit": {}}]
    task = {"version": 1, "title": "Greet", "goal": "Say hello", "kill_criteria": ["x"]}
    wf = planner.plan_to_workflow(task, plan)
    chat.edit(ray.conversations, cid, lambda c: c.update(task=task, plan=plan, workflow=wf,
                                                          state="proposed"))
    return plan


def test_the_plan_card_says_who_needs_to_install_what(haskaps, monkeypatch):
    ray, sam, ana, cid, crew_id = _crew(haskaps, monkeypatch)
    ray.node.peers[sam.id]["can"] = ["researcher"]
    ray.node.peers[ana.id]["can"] = ["codex"]
    plan = _plan(ray, cid, crew_id, sam)
    rec = ray.node.place.crew_doc(crew_id)
    _can(ray)
    waits = planning.install_waits(rec, ray.node, plan)
    assert waits == [{"n": 1, "entry": "codex", "entry_name": "Codex CLI",
                      "owner": {"id": sam.id, "name": "Sam"},
                      "others": [{"id": ana.id, "name": "Ana"}], "here": False, "stuck": False,
                      "wait": "1 hour", "after": "Run it on the host's Haskap"}]
    # No one else has it, nor the host: stuck if Sam does not install it.
    ray.node.peers[ana.id]["can"] = []
    assert planning.install_waits(rec, ray.node, plan)[0]["stuck"] is True
    _can(ray, "codex")
    assert planning.install_waits(rec, ray.node, plan)[0]["here"] is True
    # Sam installed it: nothing is said.
    ray.node.peers[sam.id]["can"] = ["codex"]
    assert planning.install_waits(rec, ray.node, plan) == []
    # On Sam's copy: their step needs coder installed there.
    _can(sam)
    srec = sam.node.place.crew_doc(crew_id)
    assert planning.mine_to_install(srec, sam.node, plan) == [1]
    _can(sam, "codex")
    assert planning.mine_to_install(srec, sam.node, plan) == []
    sam.node.capabilities = dict                  # cannot say: nothing claimed
    assert planning.mine_to_install(srec, sam.node, plan) == []


def test_the_host_gives_a_plan_step_to_someone_else_as_a_new_version(haskaps, monkeypatch):
    ray, sam, ana, cid, crew_id = _crew(haskaps, monkeypatch)
    _plan(ray, cid, crew_id, sam)
    ray.node.peers[ana.id]["can"] = ["codex"]
    view = planning.reown(ray.node, crew_id, 1, 1, ana.id)
    conv = ray.conv(cid)
    assert conv["task"]["version"] == 2 and conv["state"] == "proposed"
    assert conv["plan"][0]["owner"] == {"id": ana.id, "name": "Ana", "crew": crew_id}
    node = next(n for n in conv["workflow"]["nodes"] if n.get("label") == "Fix greet")
    assert node["crew"]["owner"] == ana.id
    assert [r["version"] for r in conv.get("plan_history") or []] == [1]
    assert "Ray gave step 1 to Ana's Haskap: plan version 2." in _lines(ray, cid)
    # The yes is asked again, of the people the new version affects (Ana).
    until(lambda: ray.node.place.crew_doc(crew_id)["votes"]["version"] == 2)
    assert ray.node.place.crew_doc(crew_id)["votes"]["needed"] == [ana.id]
    assert view["role"] == "host"
    # Run it here: no owner.
    planning.reown(ray.node, crew_id, 2, 1, "")
    conv = ray.conv(cid)
    assert conv["task"]["version"] == 3 and "owner" not in conv["plan"][0]
    assert "Ray gave step 1 to Ray's Haskap: plan version 3." in _lines(ray, cid)
    # Refused: an old version, a step that is not there, someone not in the crew, a member.
    with pytest.raises(store.CrewsError, match="no longer the current one"):
        planning.reown(ray.node, crew_id, 1, 1, sam.id)
    with pytest.raises(store.CrewsError, match="no step 9"):
        planning.reown(ray.node, crew_id, 3, 9, sam.id)
    with pytest.raises(store.CrewsError, match="someone in the crew"):
        planning.reown(ray.node, crew_id, 3, 1, "e" * 64)
    with pytest.raises(store.CrewsError, match="host"):
        planning.reown(sam.node, crew_id, 3, 1, ana.id)
    # Given to someone whose Haskap does not have it: marked so.
    ray.node.peers[sam.id]["can"] = []
    planning.reown(ray.node, crew_id, 3, 1, sam.id)
    assert ray.conv(cid)["plan"][0]["owner"]["needs_install"] is True


def test_a_member_sees_what_their_steps_need_installed(haskaps, monkeypatch):
    ray, sam, _ana, cid, crew_id = _crew(haskaps, monkeypatch)
    _plan(ray, cid, crew_id, sam)
    ray.node.deliver()
    until(lambda: (ray.node.deliver(), sam.conv(sam.crew(crew_id)["conversation"]).get("plan"))[-1])
    _can(sam)
    assert sam.node.crew_view(crew_id)["to_install"] == [
        {"n": 1, "entry": "codex", "name": runs_mod._entry_name("codex")}]
    _can(sam, "codex")
    assert sam.node.crew_view(crew_id)["to_install"] == []
    assert ray.node.crew_view(crew_id)["to_install"] == []
