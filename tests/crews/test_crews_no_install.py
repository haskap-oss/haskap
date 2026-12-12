# tests/crews/test_crews_no_install.py
# Purpose: A crew whose rule says nobody waits for an install (the default: "When someone's
#   Haskap doesn't have a step's entry", Use what's installed): a step given to someone whose
#   Haskap doesn't have its entry uses an entry like it that theirs has (a coding agent for a
#   coding agent), or goes to the host's Haskap or a member's that has it, saying whom it was
#   asked for; and a step that reaches a Haskap without its entry when it runs goes on the same
#   way at once, waiting for an install only when nobody else can run it.
# Covers: harness.crews.planning (stand_in, owners, note), harness.crews.rules
#   (missing_entry), harness.crews.runs (_elsewhere). (The plan card's words for it:
#   tests/crews/test_crews_routes.py and test_crews_ui.py.)

from __future__ import annotations

import json

from harness.crews import planning
from harness.crews import rules as crew_rules
from harness.host import crew_step
from tests.crews.conftest import can, notices, until
from tests.crews.step_world import Step, crew_with_steps, step_state

# ------------------------------------------------------------------ the rule and stand-ins

def test_the_rule_and_its_words():
    view = {r["key"]: r for r in crew_rules.view(crew_rules.factory())}
    rule = view["missing_entry"]
    assert rule["value"] == "use"
    assert [c["words"] for c in rule["choices"]] == ["Use what's installed",
                                                     "Ask them to install it"]
    # A crew started before the rule existed reads as its default.
    assert crew_rules.checked({"plan_change": "everyone"})[0]["missing_entry"] == "use"


def test_a_coding_agent_stands_in_for_another_and_nothing_else_does():
    assert planning.stand_in("codex", "change", {"ruff", "claude-code"}) == "claude-code"
    # The first in the catalog's order of those it has.
    assert planning.stand_in("codex", "change", {"gemini-cli", "claude-code"}) == "claude-code"
    assert planning.stand_in("claude-code", "change", {"codex"}) == "codex"
    # Theirs already: no stand-in; nothing like it there; not an entry point that stands in.
    assert planning.stand_in("codex", "change", {"codex"}) == ""
    assert planning.stand_in("codex", "change", {"ruff", "bandit"}) == ""
    assert planning.stand_in("goose", "solve", {"openhands"}) == ""
    # Another group's entry points share names without doing the same thing.
    assert planning.stand_in("ruff", "check", {"shellcheck"}) == ""
    assert planning.stand_in("no-such-entry", "change", {"codex"}) == ""


# ------------------------------------------------------------------ the plan

def _steps(*entries):
    raw = [{"entry": e, "entry_point": "change", "does": f"step {n}", "owner": o}
           for n, (e, o) in enumerate(entries, 1)]
    steps = [{"n": n, "entry": s["entry"], "entry_point": "change", "does": s["does"],
              "credit": {}, "works_here": True} for n, s in enumerate(raw, 1)]
    return raw, steps


def test_a_step_for_someone_without_its_entry_uses_one_like_it_that_they_have(
        haskaps, monkeypatch):
    ray, sam, _ana, cid, crew_id = crew_with_steps(haskaps, monkeypatch)
    ray.node.peers[sam.id]["can"] = ["claude-code"]
    raw, steps = _steps(("codex", "Sam"))
    assert planning.owners(ray.conv(cid), raw, steps) == []
    step = steps[0]
    assert step["entry"] == "claude-code" and step["entry_point"] == "change"
    assert step["owner"] == {"id": sam.id, "name": "Sam", "crew": crew_id,
                             "instead_of": {"entry": "codex", "name": "Codex CLI"}}
    assert step["credit"]["name"] == "Claude Code" and "works_here" not in step
    assert "needs_install" not in step["owner"] and "asked_for" not in step


def test_without_one_like_it_it_runs_where_its_entry_is_installed(haskaps, monkeypatch):
    ray, sam, ana, cid, crew_id = crew_with_steps(haskaps, monkeypatch)
    ray.node.peers[sam.id]["can"] = ["researcher"]
    ray.node.peers[ana.id]["can"] = ["codex"]
    # The host's Haskap has it: it runs there.
    can(ray, "codex")
    raw, steps = _steps(("codex", "Sam"))
    assert planning.owners(ray.conv(cid), raw, steps) == []
    assert "owner" not in steps[0] and steps[0]["entry"] == "codex"
    assert steps[0]["asked_for"] == {"id": sam.id, "name": "Sam", "entry_name": "Codex CLI",
                                     "on": {"id": ray.id, "name": "Ray"}}
    # Not the host's: Ana's, whose Haskap has it.
    can(ray)
    raw, steps = _steps(("codex", "Sam"))
    planning.owners(ray.conv(cid), raw, steps)
    assert steps[0]["owner"] == {"id": ana.id, "name": "Ana", "crew": crew_id}
    assert steps[0]["asked_for"]["on"] == {"id": ana.id, "name": "Ana"}
    # Nobody's: the host's Haskap runs it, and its Start offers the install as for any plan.
    ray.node.peers[ana.id]["can"] = []
    raw, steps = _steps(("codex", "Sam"))
    planning.owners(ray.conv(cid), raw, steps)
    assert "owner" not in steps[0] and steps[0]["asked_for"]["on"]["id"] == ray.id
    # A Haskap that has not said what it has: the step is theirs, as asked.
    del ray.node.peers[sam.id]
    raw, steps = _steps(("codex", "Sam"))
    planning.owners(ray.conv(cid), raw, steps)
    assert steps[0]["owner"]["id"] == sam.id and "asked_for" not in steps[0]


def test_the_crew_note_says_what_the_rule_does(haskaps, monkeypatch):
    ray, _sam, _ana, cid, crew_id = crew_with_steps(haskaps, monkeypatch)
    note = planning.note(ray.conv(cid))
    assert "nobody in this crew is asked to install anything" in note
    assert "a coding agent for a coding agent" in note
    ray.node.set_rules(crew_id, {"missing_entry": "install"})
    note = planning.note(ray.conv(cid))
    assert "their Haskap asks them to install it" in note
    assert "nobody in this crew" not in note


# ------------------------------------------------------------------ when it runs

def test_an_offer_without_its_entry_runs_on_the_host_at_once(haskaps, monkeypatch, tmp_path):
    from tests.host.host_world import FIXED, act

    ray, sam, _ana, cid, crew_id = crew_with_steps(haskaps, monkeypatch)
    can(sam, "researcher")                       # no coder on Sam's Haskap
    can(ray, "coder")
    run = Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    run.world.script["coder"] = lambda _n: act(workspace={"app.py": FIXED})
    status = run.done(ray.node, sam.node)
    assert status["outcome"] == "completed", status
    assert (run.world.workspace / "app.py").read_text(encoding="utf-8") == FIXED
    assert run.world.ran("coder") == 1            # by the host's own run, with no wait
    assert json.loads((run.folder / crew_step.LOCAL).read_text(encoding="utf-8"))["why"].startswith(
        "Sam's Haskap doesn't have Coder for the step “Fix greet”")
    assert ("Sam's Haskap doesn't have Coder for the step “Fix greet”: it runs on Ray's "
            "Haskap instead." in notices(ray, cid))
    assert not any("waits up to" in line for line in notices(ray, cid))
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id)[0]["state"])[-1]
          == "cancelled")


def test_an_offer_without_its_entry_moves_to_a_teammate_who_has_it(haskaps, monkeypatch,
                                                                    tmp_path):
    ray, sam, ana, cid, crew_id = crew_with_steps(haskaps, monkeypatch)
    can(sam, "researcher")
    can(ray)                                     # not the host's either; Ana's has it
    run = Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(),
                   json.loads((run.folder / "sent.json").read_text(encoding="utf-8")).get("to")
                   if (run.folder / "sent.json").exists() else "")[-1] == ana.id)
    sent = json.loads((run.folder / "sent.json").read_text(encoding="utf-8"))
    assert sent["tried"] == [sam.id] and sent["moved_from"] == sam.id
    assert ("Sam's Haskap doesn't have Coder for the step “Fix greet”: it moves to Ana's "
            "Haskap." in notices(ray, cid))
    until(lambda: (ray.node.deliver(), ana.node.runs.offers(crew_id))[-1])
    assert ana.node.runs.offers(crew_id)[0]["state"] == "asked"


def test_when_nobody_else_can_run_it_it_waits_for_its_owner(haskaps, monkeypatch, tmp_path):
    ray, sam, ana, cid, crew_id = crew_with_steps(haskaps, monkeypatch)
    can(sam, "researcher")
    can(ray)
    ray.node.peers[ana.id]["can"] = []
    run = Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(), step_state(run))[-1] == "needs_install")
    until(lambda: "Sam's Haskap needs Coder installed to run the step “Fix greet”: it waits "
                  "up to 1 hour for them." in notices(ray, cid))
    assert not (run.folder / crew_step.LOCAL).exists()
    assert json.loads((run.folder / "sent.json").read_text(encoding="utf-8"))["to"] == sam.id
