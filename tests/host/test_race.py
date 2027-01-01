# tests/host/test_race.py
# Purpose: Checks a step two agents try at the same time (harness.host.race): each on its own copy from the
#   same point; how the winner is picked (one finished, one passed its checks, the same change, a
#   reviewer's comparison that is not told who made which, the person), what goes on to the next step and
#   what is kept of the other; both failing; the run's limits counted for both; a pause, a crash and a
#   resume mid-race; a race inside a route and one of an agent that leads a team; the second model; and
#   the workflows it is refused in.
# Used by: pytest.

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from harness.host import race, refusals, subcycle
from harness.host import workflow as hw
from harness.record import events
from harness.runtime import pause_request
from tests.host.host_world import (
    CATALOG,
    MODEL,
    REVIEWER,
    World,
    _entry,
    _point,
    act,
    answering,
)

OTHER = "chatgpt/gpt-6.1-sol"
AUTO = ({"kind": "approval_mode", "scope": "run", "step": "", "settings": {"mode": "full_auto"}, "words": ""},)
CHECKS = ({**AUTO[0], "settings": {"mode": "auto_checks"}},)
ASK = ({**AUTO[0], "settings": {"mode": "ask"}},)
# The project's own test, which one attempt breaks.
TESTS = {"app.py": "value = 1\n", "check.py": "import app\n\nassert app.value == 2, f'value is {app.value}'\n"}


# Returns: A workflow whose step "fix" (coder) two agents try, then "last".
def _wf(**race_) -> dict:
    return {"format": "haskap-host/1", "name": "A race", "start": "fix", "nodes": [
        {"id": "fix", "type": "entry", "entry": "coder", "entry_point": "solve", "task": "Fix the login.",
         "label": "Fix the login", "race": race_},
        {"id": "last", "type": "entry", "entry": "third", "entry_point": "solve", "task": "go on",
         "inputs": ["fix"]},
        {"id": "blocked", "type": "end", "outcome": "external_blocker", "detail": "stopped"}],
        "edges": [{"from": "fix", "to": "last", "when": ["completed"]}, {"from": "fix", "to": "blocked"},
                  {"from": "last", "to": "end"}]}


RIVAL = {"entry": "rival", "entry_point": "solve"}


@pytest.fixture
def world(tmp_path, monkeypatch):
    for eid in ("rival", "third", "left"):
        monkeypatch.setitem(CATALOG, eid, _entry(
            eid, "own-client", _point("solve", ("change", "files", True, ""))))
    monkeypatch.setattr(subcycle.Cycle, "listed", lambda self: [OTHER])
    monkeypatch.setattr(subcycle.Cycle, "_works", lambda self, ref: True)
    w = World(tmp_path, monkeypatch)
    for name, text in TESTS.items():
        (w.workspace / name).write_text(text)
    w.result_answer = _better("good")
    return w


# Returns: A reviewer that finds the attempt better whose change holds ``word``, and says so by letter.
def _better(word: str):
    def answer(user: str) -> str:
        a, b = user.split("# Attempt [A]", 1)[1].split("# Attempt [B]", 1)
        letter = "A" if any(x.startswith("+") and word in x for x in a.splitlines() if x[:3] != "+++") else "B"
        assert word in (a if letter == "A" else b)
        return json.dumps({"better": letter, "reasoning": f"[{letter}] also covers an empty password."})
    return answer


def _writes(files: dict):
    return lambda _n: act(workspace=files)


def _decided(w) -> list[events.HostRace]:
    return [e for e in w.events() if isinstance(e, events.HostRace)]


def _routes(w) -> list[tuple[str, str]]:
    return [(e.route, e.status) for e in w.events() if isinstance(e, events.HostRoute) and e.race]


# Both at once, each on its own copy from the same point; the reviewer is not told who made which, its
# choice goes on to the next step, and the other's work is kept whole.
def test_two_agents_try_a_step_and_the_better_goes_on(world):
    meet = threading.Barrier(2, timeout=20)

    def go(name):
        def run(_n):
            meet.wait()
            return act(workspace={f"{name}.txt": f"a {name} fix\n", "app.py": "value = 2\n"})
        return run

    world.script = {"coder": go("good"), "rival": go("poor")}
    wf = _wf(**RIVAL)
    out = world.host(wf, modifiers=AUTO, reviewers=(REVIEWER,), tests="python3 check.py").start()
    assert (out["status"], out["outcome"], out["trail"]) == ("ended", "completed", ["fix", "last"]), out
    assert (world.workspace / "good.txt").exists() and not (world.workspace / "poor.txt").exists()
    places = {c["entry"]: c["workspace"] for c in world.calls}
    assert len({places["coder"], places["rival"], world.workspace}) == 3 and places["third"] == world.workspace
    # (The winner's copy is merged and removed; the other's stays.)
    assert not places["coder"].exists() and (places["rival"] / "poor.txt").read_text() == "a poor fix\n"
    folder = world.run_dir / "host" / "races" / "fix-1"
    assert "a poor fix" in (folder / "try2.patch").read_text()
    got = world.host(wf).results()["fix"]
    assert got["race"]["winner"] == "try1" and got["race"]["by"] == "compared" and got["entry"] == "coder"
    assert [a["files"] for a in got["race"]["attempts"]] == [["app.py", "good.txt"], ["app.py", "poor.txt"]]
    assert all({c["check"]: c["status"] for c in a["checks"]}["tests"] == "passed"
               for a in got["race"]["attempts"])
    [ev] = _decided(world)
    assert ev.reviewer == REVIEWER and "Coder" in ev.why and "covers an empty password" in ev.why
    assert "[A]" not in ev.why and "[B]" not in ev.why
    [asked] = world.result_asks
    assert "Fix the login." in asked["user"] and MODEL.split("/")[1] not in asked["user"]
    assert OTHER.split("/")[1] not in asked["user"]
    assert _routes(world)[-1] == ("try1", "merged")
    # The attempts are not steps of the run: it took two.
    assert [e.node for e in world.events() if isinstance(e, events.HostStep)
            and "try" not in e.node] == ["fix", "last"]


# The second attempt is by default the same agent on a model of another family; one named is used.
@pytest.mark.parametrize("named", ["", "openai/gpt-6-luna"])
def test_the_same_agent_on_another_model(world, named):
    world.script["coder"] = lambda n: act(workspace={"a.txt": f"good {n}\n"})
    world.result_answer = lambda user: json.dumps({"better": "A", "reasoning": "It is simpler."})
    out = world.host(_wf(**({"model": named} if named else {})), modifiers=AUTO).start()
    assert out["outcome"] == "completed", out
    assert {c["model"] for c in world.calls if c["entry"] == "coder"} == {MODEL, named or OTHER}
    [ev] = _decided(world)
    names = [a["name"] for a in ev.attempts]
    assert names[0] != names[1] and all(n.startswith("Coder (") for n in names)


# One that fails its checks never beats one that passes them, and no model is asked.
@pytest.mark.parametrize("mods", [AUTO, CHECKS])
def test_the_one_that_passes_its_checks_wins(world, mods):
    world.script = {"coder": _writes({"app.py": "value = 3\n"}), "rival": _writes({"app.py": "value = 2\n"})}
    out = world.host(_wf(**RIVAL), modifiers=mods, tests="python3 check.py").start()
    assert out["outcome"] == "completed", out
    assert (world.workspace / "app.py").read_text() == "value = 2\n"
    [ev] = _decided(world)
    assert (ev.winner, ev.by) == ("try2", "checks") and "value is 3" in ev.why
    assert not world.result_asks


def test_a_secret_or_a_protected_file_fails_an_attempt(world):
    world.script = {"coder": _writes({"check.py": "assert True\n"}), "rival": _writes({"b.txt": "b\n"})}
    out = world.host(_wf(**RIVAL), modifiers=AUTO, protected=("*.PY",)).start()
    assert out["outcome"] == "completed", out
    [ev] = _decided(world)
    # (The file, and the entry it falls under.)
    assert (ev.winner, ev.by) == ("try2", "checks") and "it changed check.py (*.PY)" in ev.why, ev.why


# One that fails or stops leaves it to the other; the person is not asked.
@pytest.mark.parametrize("ends", ["failed", "stopped"])
def test_one_that_does_not_finish_loses(world, ends):
    world.script = {"coder": lambda _n: act(ends, note="no luck"), "rival": _writes({"b.txt": "b\n"})}
    out = world.host(_wf(**RIVAL), modifiers=ASK).start()
    assert out["outcome"] == "completed" and (world.workspace / "b.txt").exists(), out
    [ev] = _decided(world)
    assert (ev.winner, ev.by) == ("try2", "only") and ev.attempts[0]["detail"]


def test_when_both_fail_the_step_fails_with_both_reasons(world):
    world.script = {"coder": lambda _n: act("failed", note="no key"),
                    "rival": lambda _n: act("failed", note="no network")}
    out = world.host(_wf(**RIVAL), modifiers=AUTO).start()
    assert (out["status"], out["outcome"]) == ("ended", "external_blocker"), out
    got = world.host(_wf(**RIVAL)).results()["fix"]
    assert got["status"] == "failed" and "no key" in got["detail"] and "no network" in got["detail"]
    assert world.ran("third") == 0 and _decided(world)[0].by == "none"


# Two changes that are the same are not compared.
def test_the_same_change_is_not_compared(world):
    world.script = {"coder": _writes({"a.txt": "a\n"}), "rival": _writes({"a.txt": "a\n"})}
    assert world.host(_wf(**RIVAL), modifiers=AUTO).start()["outcome"] == "completed"
    assert _decided(world)[0].by == "same" and not world.result_asks


# With no comparison to be had, the step's own agent's work goes on in Full auto, and that is said.
def test_no_comparison_leaves_the_steps_own_agent(world):
    world.script = {"coder": _writes({"a.txt": "good\n"}), "rival": _writes({"a.txt": "poor\n"})}
    world.result_answer = lambda user: None
    assert world.host(_wf(**RIVAL), modifiers=AUTO).start()["outcome"] == "completed"
    [ev] = _decided(world)
    assert (ev.winner, ev.by) == ("try1", "own") and "could compare them" in ev.why


# The person sees both with what the checks said, and picks: the one Haskap would take, or the other.
@pytest.mark.parametrize("picks", ["Coder", "Rival"])
def test_the_person_picks(world, picks):
    world.script = {"coder": _writes({"a.txt": "good\n", "app.py": "value = 2\n"}),
                    "rival": _writes({"a.txt": "poor\n"})}
    wf = _wf(**RIVAL)
    label = f"Take {picks} ({ {'Coder': refusals.model_name(MODEL), 'Rival': refusals.model_name(OTHER)}[picks]})'s work"
    asked = answering(world.run_dir, label)
    out = world.host(wf, modifiers=ASK, tests="python3 check.py").start()
    assert out["outcome"] == "completed", out
    [q] = asked
    assert q["step"] == "fix" and "Two agents tried" in q["question"] and not q["other"]
    details = {c["label"].split(" ")[1]: c["detail"] for c in q["choices"]}
    assert "tests among them" in details["Coder"] and "value is 1" in details["Rival"]
    assert (world.workspace / "a.txt").read_text() == ("good\n" if picks == "Coder" else "poor\n")
    [ev] = _decided(world)
    assert (ev.by, ev.winner) == ("person", "try1" if picks == "Coder" else "try2")


# "Approved for you when the checks pass" asks when the winner did not pass them.
def test_a_winner_that_failed_its_checks_is_the_persons_to_take(world):
    world.script = {"coder": _writes({"a.txt": "good\n"}), "rival": _writes({"a.txt": "poor\n"})}
    asked = answering(world.run_dir, f"Take Rival ({refusals.model_name(OTHER)})'s work")
    out = world.host(_wf(**RIVAL), modifiers=CHECKS, tests="python3 check.py").start()
    assert out["outcome"] == "completed" and len(asked) == 1, out
    assert (world.workspace / "a.txt").read_text() == "poor\n"


# What both spend is the run's, and a cap on the step is for both together.
def test_limits_count_both_attempts(world):
    world.cost = 0.5
    world.script = {"coder": _writes({"a.txt": "a\n"}), "rival": _writes({"a.txt": "a\n"})}
    cap = {"kind": "spending_cap", "scope": "step", "step": "fix", "words": "",
           "settings": {"max_usd": 3.0, "max_requests": 41}}
    assert world.host(_wf(**RIVAL), modifiers=(*AUTO, cap)).start()["outcome"] == "completed"
    assert world.ledger.summary()["usd"] == pytest.approx(1.5)
    assert [m["settings"] for m in race._modifiers(
        SimpleNamespace(modifiers=(cap,)), hw.parse(_wf(**RIVAL)).node("fix"),
        hw.race_workflow(hw.parse(_wf(**RIVAL)), hw.parse(_wf(**RIVAL)).node("fix"))[0])] == [
            {"max_usd": 1.5, "max_requests": 20}] * 2


# An allowance used up while neither is done waits with the run; raised, both go on.
def test_a_used_up_allowance_waits_with_the_run(world):
    world.script = {"coder": _writes({"a.txt": "a\n"}), "rival": _writes({"a.txt": "a\n"})}
    world.ledger.charge(stage="build", role="builder", cost_usd=5.0)
    wf = _wf(**RIVAL)
    out = world.host(wf, modifiers=AUTO).start()
    assert out["status"] == "waiting" or out["status"] == "paused", out
    world.raise_allowance(20.0)
    assert world.host(wf, modifiers=AUTO).resume()["outcome"] == "completed"
    assert world.ran("coder") == world.ran("rival") == 1, [e.model_dump() for e in world.events()]


# One that is done and passed its checks does not wait for the other's allowance.
def test_a_finished_attempt_does_not_wait_for_the_others_allowance(world):
    world.script = {"coder": _writes({"a.txt": "a\n"}),
                    "rival": lambda _n: act("failed", refused="the run's allowance is used up")}
    out = world.host(_wf(**RIVAL), modifiers=AUTO).start()
    assert out["outcome"] == "completed", out
    [ev] = _decided(world)
    assert (ev.winner, ev.by) == ("try1", "only")


# Paused mid-race: the attempt that ended is not run again; the other goes on.
def test_a_pause_mid_race_goes_on(world):
    def pausing(n):
        if not n:
            pause_request.request_pause(world.run_dir)
        return act(workspace={"a.txt": "good\n"})

    first = threading.Event()

    def later(n):
        first.set()
        return act(workspace={"a.txt": "poor\n"})

    world.script = {"coder": pausing, "rival": later}
    wf = _wf(**RIVAL)
    out = world.host(wf, modifiers=AUTO, reviewers=(REVIEWER,)).start()
    assert out["status"] == "paused", out
    out = world.host(wf, modifiers=AUTO, reviewers=(REVIEWER,)).resume()
    assert out["outcome"] == "completed", out
    assert world.ran("coder") == world.ran("rival") == 1 and len(_decided(world)) == 1


# A crash in one attempt: resumed, only that one is run again.
def test_a_crash_resumes_only_the_attempt_that_crashed(world):
    world.script = {"coder": _writes({"a.txt": "good\n"}), "rival": _writes({"a.txt": "poor\n"})}
    world.crash["rival"] = RuntimeError("the machine went away")
    wf = _wf(**RIVAL)
    with pytest.raises(RuntimeError):
        world.host(wf, modifiers=AUTO, reviewers=(REVIEWER,)).start()
    out = world.host(wf, modifiers=AUTO, reviewers=(REVIEWER,)).resume()
    assert out["outcome"] == "completed", out
    assert world.ran("coder") == 1 and world.ran("rival") == 1


# A merge cut short is finished, not made or compared again.
def test_a_merge_cut_short_is_finished(world, monkeypatch):
    from harness.host import route_copies

    world.script = {"coder": _writes({"a.txt": "good\n"}), "rival": _writes({"a.txt": "poor\n"})}
    real = route_copies.Copies._git

    def cut(self, repo, ws, *args, **kw):
        if args[:2] == ("read-tree", "-m"):
            monkeypatch.setattr(route_copies.Copies, "_git", real)
            raise KeyboardInterrupt
        return real(self, repo, ws, *args, **kw)

    monkeypatch.setattr(route_copies.Copies, "_git", cut)
    wf = _wf(**RIVAL)
    with pytest.raises(KeyboardInterrupt):
        world.host(wf, modifiers=AUTO, reviewers=(REVIEWER,)).start()
    assert not (world.workspace / "a.txt").exists()
    out = world.host(wf, modifiers=AUTO, reviewers=(REVIEWER,)).resume()
    assert out["outcome"] == "completed" and (world.workspace / "a.txt").read_text() == "good\n", out
    assert len(world.result_asks) == 1


# A race inside a route, beside another route.
def test_a_race_inside_a_route(world):
    world.script = {"coder": _writes({"a.txt": "good\n"}), "rival": _writes({"a.txt": "poor\n"}),
                    "left": _writes({"l.txt": "l\n"})}
    wf = _wf(**RIVAL)
    wf["start"] = "both"
    wf["nodes"] += [{"id": "both", "type": "routes", "routes": [
        {"id": "a", "title": "Login", "start": "fix"}, {"id": "b", "title": "Page", "start": "side"}]},
        {"id": "side", "type": "entry", "entry": "left", "entry_point": "solve", "task": "side"}]
    wf["edges"] = [{"from": "fix", "to": "join", "when": ["completed"]}, {"from": "fix", "to": "blocked"},
                   {"from": "side", "to": "join"}, {"from": "both", "to": "last", "when": ["completed"]},
                   {"from": "both", "to": "blocked"}, {"from": "last", "to": "end"}]
    out = world.host(wf, modifiers=AUTO, reviewers=(REVIEWER,)).start()
    assert out["outcome"] == "completed", out
    assert (world.workspace / "a.txt").read_text() == "good\n" and (world.workspace / "l.txt").exists()
    assert world.host(wf).results()["fix"]["race"]["winner"] == "try1"
    assert "fix-try1" not in world.host(wf).results()


# A round that comes back to the step races it again.
def test_a_second_round_races_again(world):
    world.script = {"coder": lambda n: act(workspace={"a.txt": f"good {n}\n"}),
                    "rival": lambda n: act(workspace={"a.txt": f"poor {n}\n"})}
    wf = _wf(**RIVAL)
    wf["edges"] = [{"from": "fix", "to": "fix", "max": 1}, {"from": "fix", "to": "last"},
                   {"from": "last", "to": "end"}]
    wf["nodes"].pop()
    out = world.host(wf, modifiers=AUTO, reviewers=(REVIEWER,)).start()
    assert out["outcome"] == "completed", out
    assert (world.workspace / "a.txt").read_text() == "good 1\n" and len(_decided(world)) == 2


# The attempts of a step whose agent leads a team each lead a team of their own.
def test_the_attempts_of_a_lead_have_teams_of_their_own():
    wf = {"format": "haskap-host/1", "name": "t", "start": "boss", "nodes": [
        {"id": "boss", "type": "agent", "agent": "claude-code", "task": "lead", "race": {},
         "team": [{"id": "m", "title": "Pages", "start": "p1"}]},
        {"id": "p1", "type": "entry", "entry": "coder", "entry_point": "solve"},
        {"id": "p2", "type": "entry", "entry": "coder", "entry_point": "solve", "inputs": ["p1"]}],
        "edges": [{"from": "boss", "to": "end"}, {"from": "p1", "to": "p2"}, {"from": "p2", "to": "join"}]}
    got = hw.parse(wf)
    inner, fork = hw.race_workflow(got, got.node("boss"))
    assert [r.start for r in fork.routes] == ["boss-try1", "boss-try2"]
    for t in hw.TRIES:
        one = hw.route_workflow(inner, next(r for r in fork.routes if r.id == t), 9)
        assert {n.id for n in one.nodes} == {f"boss-{t}", f"p1-{t}", f"p2-{t}"}
        assert one.node(f"boss-{t}").team[0].start == f"p1-{t}" and one.node(f"p2-{t}").inputs == [f"p1-{t}"]
    tries = hw.attempts(wf)
    assert hw.step_of(tries, "p2-try2") == "p2" and hw.step_of(tries, "boss-try1") == "boss"
    assert hw.step_of(tries, "p2") == "p2"


@pytest.mark.parametrize("race_, says", [
    ({"entry_point": "solve"}, "not the entry it is of"),
    ({"entry": "rival", "agent": "x", "entry_point": "solve"}, "give one of them"),
    ({"model": "gpt"}, "route/model"),
])
def test_a_race_that_says_nothing_clear_is_refused(race_, says):
    with pytest.raises(hw.HostWorkflowError, match=says):
        hw.parse(_wf(**race_))
