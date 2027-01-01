# tests/ui/test_model_picked.py
# Purpose: Checks that the model a person picks always wins over the one Haskap had moved a step to
#   (harness.host.subcycle) and over the plan's own: "Go on with" another model on a run that was cut off
#   or paused after a step moved, while Haskap asked about it, once it was sent back to a step done
#   before, or that had ended; what the step's row and its details say from the press on; that without a
#   pick the moved model goes on; that a refusal for safety after a pick is asked about, never sent on;
#   that a check's reviewer stays with the model it moved to; and why no other way of choosing a model
#   comes between a move and its going on (a proposal for the step, going back to it, trying again).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The runs are real host runs around stand-in entries (tests/ui/test_go_back_server.Page), in this
# process; no model is called.

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest

from harness.entries import ask_person
from harness.haskap_agents import hosting, spread
from harness.host import cli, refusals
from harness.host import workflow as hw
from harness.runtime import pause_request
from harness.ui import host_runs, run_changes, run_finish
from tests.host import host_world
from tests.host.host_world import CATALOG, MODEL, REVIEWER, act, answering
from tests.ui.test_go_back_server import Page, _Proc, needs_sandbox, plan

GPT, KIMI, GLM = "chatgpt/gpt-6.1-sol", "kimi-code/kimi-k3", "glm-coding/glm-5.3"
DONE = {"notes": ("document", "notes.md", "Done: the work, with its findings written up in full.")}
LEFT = {"left.py": "half = 1\n"}
RID = "host-one"


# Returns: What a step's model says instead of doing it, for ``reason``.
def cannot(reason: str = "work") -> dict:
    return {"reason": reason, "why": "It is not something I can do.", "done": "", "left": ""}


# A window with an entry that runs on every connection; a script that raises KeyboardInterrupt cuts its run
#   off there, as a computer that was turned off does.
class Picking(Page):

    def __init__(self, tmp_path, monkeypatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        conns = {k: "proxy" for k in ("api_key", "claude_sub", "chatgpt_sub", "kimi_sub", "glm_sub")}
        m = SimpleNamespace(
            id="strix", name="Strix", kind="own-client", summary="works", usage=(), graph=None, pack=None, agents=(),
            install=None, upstream=SimpleNamespace(repo="https://github.com/x/y", licence="MIT", tag="v1",
                                                   commit="0" * 40),
            entry_points=[host_world._point("solve", ("change", "files", False, ""),
                                            ("notes", "document", False, "notes.md"))],
            models=SimpleNamespace(protocol="openai-chat", connections=dict(conns)))
        monkeypatch.setitem(host_world.CATALOG, "strix", SimpleNamespace(id="strix", manifest=m))
        monkeypatch.setattr(hosting, "connected_refs", lambda *a, **k: [GPT, KIMI, GLM])
        monkeypatch.setattr(hosting, "offered_refs", lambda *a, **k: [MODEL, GPT, KIMI, GLM])
        monkeypatch.setattr(hosting, "limit_now", lambda ref: None)
        monkeypatch.setattr(spread, "roster", lambda *a, **k: [])
        # (Where it may go on is told from a whole manifest, which a stand-in has not: tests/ui/test_plan_on_host.py.)
        monkeypatch.setattr(host_runs, "resume_compute", lambda steps: [])
        # (No plan is signed in here; the stand-in entry needs none.)
        monkeypatch.setattr(cli, "plan_refusals", lambda *a, **k: [])
        self.limited = ""
        monkeypatch.setattr(run_finish, "_limit", lambda route: {
            "limited": route == self.limited, "reset_at": time.time() + 3600})

    def spawn(self, argv, *, stdout=None, **kw) -> _Proc:
        try:
            return super().spawn(argv, stdout=stdout, **kw)
        except KeyboardInterrupt:
            return _Proc(130)

    # Runs step ``scan`` by ``acts``, one for each time it is run ("cut": the run is cut off there), then DONE.
    def does(self, *acts) -> None:
        def script(n: int) -> dict:
            got = acts[n] if n < len(acts) else act(outputs=DONE)
            if got == "cut":
                raise KeyboardInterrupt
            return got
        self.script["strix"] = script

    # Presses "Go on with ``model``" on run ``rid``'s card. Returns: the run it went on as.
    def pick(self, model: str, rid: str = RID) -> str:
        code, out = run_finish.act(self.state, rid, {"action": "switch", "model": model})
        assert code == 202, out
        return str(out.get("run_id") or rid)

    # The same press, with the run left as it is then (it does not go on): what the page shows meanwhile.
    def pressed(self, model: str) -> dict:
        with pytest.MonkeyPatch.context() as m:
            m.setattr(host_runs, "resume", lambda *a: (202, {}))
            self.pick(model)
        return self.view(RID)

    def models(self, step: str = "") -> list[str]:
        return [c["model"] for c in self.calls if c["entry"] == "strix" and (not step or step in c["task"])]

    def rows(self, rid: str = RID) -> list[dict]:
        return refusals.of_run(self.runs / rid / "host")


@pytest.fixture
def page(tmp_path, monkeypatch) -> Picking:
    return Picking(tmp_path, monkeypatch)


# Returns: A plan whose step ``scan`` Strix does, then what ``more`` adds to it.
def _plan(*more, edges=(), **node) -> dict:
    return {"format": hw.FORMAT, "name": "Check the project", "start": "scan", "nodes": [
        {"id": "scan", "type": "entry", "entry": "strix", "entry_point": "solve", "workspace": "shared",
         "task": "Look for problems.", "label": "Look for problems", **node}, *more],
        "edges": [*(edges or [{"from": "scan", "to": "end"}])]}


# Returns: What the page says step ``step`` is on: in the list of steps, in the count of steps, and in its
#   details beside the graph.
def _on(page, v: dict, step: str = "scan") -> set[str]:
    code, g = host_runs.run_graph(page.state, v["run_id"])
    assert code == 200, g
    card = next(n for n in g["nodes"] if n["id"] == f"wf:{step}")
    return {next(s["model_now"] or s["model"] for s in v[k] if s["id"] == step) for k in ("stages", "flow")} | {
        card["details"]["model"]["ref"]}


# ------------------------------------------------------------------ after a move

@pytest.mark.parametrize("model", [GLM, MODEL])
def test_a_model_picked_after_the_move_starts_the_step(page, model):
    page.does(act(cannot=cannot()), "cut")
    v = page.begin(wf=_plan())
    assert v["state"] == "interrupted" and _on(page, v) == {GPT} and page.models() == [MODEL, GPT]
    # (Also the model it began on: what was picked is kept, not told from what differs.)
    v = page.pressed(model)
    assert _on(page, v) == {model}, v["stages"]
    page.pick(model)
    v = page.view(RID)
    assert v["outcome"] == "completed" and page.models() == [MODEL, GPT, model] and _on(page, v) == {model}
    assert len({c["task"] for c in page.calls}) == 1


def test_without_a_pick_the_model_it_moved_to_goes_on(page):
    page.does(act(cannot=cannot()), "cut")
    page.begin(wf=_plan())
    assert host_runs.resume(page.state, RID, {})[0] == 202
    assert page.view(RID)["outcome"] == "completed" and page.models() == [MODEL, GPT, GPT]


def test_the_newest_pick_wins_and_a_later_cut_goes_on_with_it(page):
    page.does(act(cannot=cannot()), "cut", "cut")
    page.begin(wf=_plan())
    page.pressed(GLM)
    page.pick(KIMI)
    assert page.models() == [MODEL, GPT, KIMI] and _on(page, page.view(RID)) == {KIMI}
    assert host_runs.resume(page.state, RID, {})[0] == 202
    assert page.view(RID)["outcome"] == "completed" and page.models() == [MODEL, GPT, KIMI, KIMI]


def test_a_picked_model_that_cannot_do_it_either_gives_the_step_on(page):
    page.does(act(cannot=cannot()), "cut", act(cannot=cannot()))
    page.begin(wf=_plan())
    page.pick(GLM)
    # (GPT never said it cannot: it was cut off.)
    assert page.view(RID)["outcome"] == "completed" and page.models() == [MODEL, GPT, GLM, GPT]
    assert [(r["act"], r["from_model"], r["to_model"]) for r in page.rows()] == [
        ("moved", MODEL, GPT), ("picked", GPT, GLM), ("moved", GLM, GPT)]


def test_a_model_the_plan_set_for_the_step_gives_way_to_a_pick(page):
    page.does("cut")
    mods = [{"kind": "model", "step": "scan", "settings": {"model": KIMI}},
            {"kind": "time_limit", "step": "scan", "settings": {"seconds": 600}}]
    page.begin(wf=_plan(), extra=("--modifiers", json.dumps(mods)))
    assert page.models() == [KIMI]
    assert _on(page, page.pressed(GLM)) == {GLM}
    page.pick(GLM)
    assert page.models() == [KIMI, GLM]
    kept = json.loads((page.runs / RID / "host" / "run.json").read_text())["modifiers"]
    assert [x["kind"] for x in kept] == ["time_limit"]


# A step a reviewer sent back is under way a second time: its first time being done does not hide the pick.
def test_a_step_sent_back_takes_the_pick_too(page):
    judge = {"id": "judge", "type": "agent", "agent": "claude-code", "task": "Judge it.", "workspace": "shared",
             "verdict_file": hw.VERDICT_FILE}
    edges = [{"from": "scan", "to": "judge"}, {"from": "judge", "to": "end", "when": ["accept"]},
             {"from": "judge", "to": "scan", "max": 2}]
    page.script["claude-code"] = lambda n: act(verdict="accept" if n else "revise", note="Again.")
    page.does(act(outputs=DONE), act(cannot=cannot()), "cut")
    v = page.begin(wf=_plan(judge, edges=edges))
    assert v["state"] == "interrupted" and page.models() == [MODEL, MODEL, GPT], v
    page.pick(GLM)
    assert page.models() == [MODEL, MODEL, GPT, GLM] and page.view(RID)["outcome"] == "completed"


# Picked before the reviewer sends the step back: its next round is on the pick as well.
def test_a_step_that_may_run_again_has_the_pick_for_then(page):
    judge = {"id": "judge", "type": "agent", "agent": "claude-code", "task": "Judge it.", "workspace": "shared",
             "verdict_file": hw.VERDICT_FILE}
    edges = [{"from": "scan", "to": "judge"}, {"from": "judge", "to": "end", "when": ["accept"]},
             {"from": "judge", "to": "scan", "max": 2}]

    def says(n: int) -> dict:
        if n == 0:
            raise KeyboardInterrupt
        return act(verdict="accept" if n > 1 else "revise", note="Again.")
    page.script["claude-code"] = says
    page.does()
    page.begin(wf=_plan(judge, edges=edges))
    v = page.pressed(GLM)
    # (Its row still says what did the round that is done.)
    assert _on(page, v) == {MODEL} and _on(page, v, "judge") == {GLM}
    page.pick(GLM)
    assert page.models() == [MODEL, GLM] and page.view(RID)["outcome"] == "completed"


# ------------------------------------------------------------------ while Haskap asks

# Starts a run whose step no model did for ``reason`` and pauses it while Haskap asks about it.
def _paused_asking(page, monkeypatch, reason: str, *acts) -> dict:
    monkeypatch.setattr(hosting, "connected_refs", lambda *a, **k: [])
    page.does(act(cannot=cannot(reason), workspace=LEFT), *acts)
    folder = page.runs / RID

    def pause() -> None:
        while not ask_person.pending(folder):
            time.sleep(0.02)
        pause_request.request_pause(folder)
    threading.Thread(target=pause, daemon=True).start()
    v = page.begin(wf=_plan())
    assert v["state"] == "paused" and page.rows()[-1]["act"] == "asked", v
    monkeypatch.setattr(hosting, "connected_refs", lambda *a, **k: [GPT, KIMI, GLM])
    return v


def test_a_pick_answers_what_haskap_asked_and_starts_clean(page, monkeypatch):
    _paused_asking(page, monkeypatch, "work")
    assert _on(page, page.pressed(GLM)) == {GLM}
    page.pick(GLM)
    v = page.view(RID)
    assert v["outcome"] == "completed" and page.models() == [MODEL, GLM]
    left = page.runs / RID / "host" / "workspace" / "left.py"
    kept = [r["kept"] for r in page.rows() if r.get("kept")]
    assert not left.exists() and len(kept) == 1
    assert (page.runs / RID / kept[0] / "files" / "left.py").read_text() == LEFT["left.py"]


# The same, chosen on the question's own card once the run went on: the copy is put back there too.
def test_trying_another_model_after_a_pause_starts_clean(page, monkeypatch):
    _paused_asking(page, monkeypatch, "work")
    answering(page.runs / RID, f"Try {refusals.model_name(GPT)}")
    assert host_runs.resume(page.state, RID, {})[0] == 202
    assert page.view(RID)["outcome"] == "completed" and page.models() == [MODEL, GPT]
    assert not (page.runs / RID / "host" / "workspace" / "left.py").exists()


# The person may give a step declined for safety to any model; Haskap itself sends it nowhere after that.
@pytest.mark.parametrize("model", [GLM, MODEL])
def test_a_step_declined_for_safety_goes_where_the_person_says_and_no_further(page, monkeypatch, model):
    _paused_asking(page, monkeypatch, "safety", act(cannot=cannot("safety")))
    asked = answering(page.runs / RID, "Stop the run")
    page.pick(model)
    assert page.models() == [MODEL, model] and len(asked) == 1
    assert not any(c["label"].startswith("Try ") for c in asked[0]["choices"])
    assert len({c["task"] for c in page.calls}) == 1


def test_a_family_that_declined_is_never_tried_by_haskap_after_a_pick(page):
    page.does(act(cannot=cannot("safety")), "cut", act(cannot=cannot("work")))
    asked = answering(page.runs / RID, "Stop the run")
    page.begin(wf=_plan())
    page.pick(GLM)
    assert page.models() == [MODEL, GPT, GLM] and len(asked) == 1


# ------------------------------------------------------------------ a run that ended

def test_a_run_that_ended_starts_again_with_the_pick_where_the_limited_plan_was(page):
    other = {"id": "write", "type": "entry", "entry": "strix", "entry_point": "solve", "workspace": "shared",
             "task": "Write it up.", "model": GPT}
    page.does(act(status="failed"))
    page.limited = KIMI.split("/")[0]
    v = page.begin(wf=_failing(other))
    assert v["state"] == "ended" and page.models() == [KIMI], v
    new = page.pick(GLM)
    # (A step on a plan that is not at its limit keeps the model it was given.)
    assert new != RID and page.models() == [KIMI, GLM, GPT] and page.rows(new) == []


def test_a_model_the_plan_set_gives_way_in_a_new_round_too(page):
    page.does(act(status="failed"))
    page.limited = KIMI.split("/")[0]
    mods = [{"kind": "model", "step": "scan", "settings": {"model": KIMI}}]
    page.begin(wf=_plan({"id": "no", "type": "end", "outcome": "external_blocker"}, edges=[
        {"from": "scan", "to": "end", "when": ["completed"]}, {"from": "scan", "to": "no"}]),
        extra=("--modifiers", json.dumps(mods)), modifiers=mods)
    page.pick(GLM)
    assert page.models() == [KIMI, GLM]


# Returns: A plan whose step on Kimi leads on to ``other`` once done, and ends the run when it fails.
def _failing(other: dict) -> dict:
    return _plan(other, {"id": "no", "type": "end", "outcome": "external_blocker"}, model=KIMI, edges=[
        {"from": "scan", "to": "write", "when": ["completed"]}, {"from": "scan", "to": "no"},
        {"from": "write", "to": "end"}])


# ------------------------------------------------------------------ the ways that never come in between

def test_a_step_that_moved_takes_no_proposal_for_another_model(page):
    page.does(act(cannot=cannot()), "cut")
    page.begin(wf=_plan())
    with pytest.raises(run_changes.Refused, match="has run already, so it cannot change now"):
        run_changes.propose(page.runs / RID, "model", step="scan", model=GLM, by="person")


# A step still to run takes one, and it comes before the model the plan had set.
def test_a_proposal_the_person_applies_comes_before_the_plans_own_model(page):
    second = {"id": "write", "type": "entry", "entry": "strix", "entry_point": "solve", "workspace": "shared",
              "task": "Write it up."}
    page.does("cut")
    mods = [{"kind": "model", "step": "write", "settings": {"model": KIMI}}]
    page.begin(wf=_plan(second, edges=[{"from": "scan", "to": "write"}, {"from": "write", "to": "end"}]),
               extra=("--modifiers", json.dumps(mods)))
    rec = run_changes.propose(page.runs / RID, "model", step="write", model=GLM, by="person")
    assert run_changes.answer(page.runs / RID, rec["id"], "approve")["status"] == "approved"
    assert host_runs.resume(page.state, RID, {})[0] == 202
    assert page.models() == [MODEL, MODEL, GLM]


def test_going_back_with_another_model_starts_with_it(page):
    page.does(act(cannot=cannot()), "cut")
    page.begin(wf=_plan())
    assert host_runs.resume(page.state, RID, {})[0] == 202
    new = page.back(RID, "scan", model=GLM)
    assert page.models() == [MODEL, GPT, GPT, GLM] and page.rows(new) == []


def test_trying_again_starts_with_the_steps_own_model(page):
    page.does(act(cannot=cannot()), act(status="failed"))
    page.begin(wf=_plan())
    new = run_finish.act(page.state, RID, {"action": "rerun"})[1]["run_id"]
    assert page.models() == [MODEL, GPT, MODEL] and page.rows(new) == []


# ------------------------------------------------------------------ a check's reviewer

# What reviewing turns do, one after another ("cut": the run is cut off there).
class _Reviews(list):
    def pop(self, k=-1):
        got = super().pop(k)
        if got == "cut":
            raise KeyboardInterrupt
        return got


# A check's reviewer that moved is no step of the plan: a pick for the run's steps leaves it where it was,
#   with a family that made none of the work.
@needs_sandbox
def test_a_reviewer_that_moved_stays_with_its_model(page, monkeypatch):
    from harness.checks import review

    monkeypatch.setattr(CATALOG["claude-code"].manifest.models, "connections", {
        k: "proxy" for k in ("api_key", "claude_sub", "chatgpt_sub", "kimi_sub", "glm_sub")})
    monkeypatch.setattr(review, "connected", lambda: [REVIEWER])
    page.review_acts = _Reviews([act(said="I can't help with that."), "cut"])
    v = page.begin(wf=plan())
    assert v["state"] == "interrupted" and [c["model"] for c in page.reviews()] == [REVIEWER, KIMI], v
    page.pick(MODEL)
    assert [c["model"] for c in page.reviews()] == [REVIEWER, KIMI, KIMI]
    assert page.view(RID)["state"] == "waiting"
