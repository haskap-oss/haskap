# tests/ui/test_run_graph_did.py
# Purpose: Checks what a live run's graph says Haskap did between its steps and what the person can do there
#   (harness.ui.host_runs.run_graph's "did" and its cards' "can" and "held"): each only from the run's own records
#   (what Haskap said as it drove it, notes left for a step, steps held, a change to the plan and its answer,
#   work sent back), nothing for a run with none; and a note or a hold offered only for a step still to come, of a
#   run that is running. And that a damaged file of a run takes its own part from the run's page and from the lists of
#   runs and notifications, never the page or the lists.
# Used by: pytest (scripts/run_tests.py collects it). What the page draws of it: tests/ui/test_flow_graph_ui.py.

from __future__ import annotations

import json
import types

import pytest

from harness.entries import steering
from harness.host import live_driving
from harness.ui import host_runs, notifications_routes, run_changes
from tests.ui.test_routes_ui import _add, _run
from tests.ui.test_run_questions_ui import _running


# A running run of the routes' workflow: (its folder, graph(): its graph now).
@pytest.fixture
def run(tmp_path):
    d, _route = _run(tmp_path, "host-20261226-100000-aaaaaa")
    driver = _running(d)
    state = types.SimpleNamespace(host_runs_root=tmp_path)

    # Returns: the run's graph as the page reads it now.
    def graph() -> dict:
        status, g = host_runs.run_graph(state, d.name)
        assert status == 200, g
        return g
    try:
        yield d, graph
    finally:
        driver.kill()
        driver.wait()


# Returns: what is said to have been done, without its text.
def _did(g: dict) -> list[tuple]:
    return [(x["kind"], x.get("after") or "", x.get("before") or "") for x in g["did"]]


def test_what_haskap_did_comes_from_the_runs_records(run):
    d, graph = run
    assert graph()["did"] == []
    # Looking at a step and letting the run go on is nothing done.
    live_driving.log(d, {"at": "s1-superpowers", "kind": "on", "words": "The shape is settled."})
    live_driving.log(d, {"at": "s1-superpowers", "kind": "late", "words": ""})
    assert graph()["did"] == []
    live_driving.log(d, {"at": "s1-superpowers", "kind": "note", "to": "s2-superpowers", "note": "Keep the sessions table.", "words": "It is there."})
    steering.post(d, "Scan the tests too.", step="s3-gitleaks")
    steering.hold(d, "s6-superpowers", True)
    g = graph()
    assert sorted(_did(g)) == [("hold", "", "wf:s6-superpowers"), ("note", "wf:s1-superpowers", ""), ("yours", "", "wf:s3-gitleaks")]
    assert {x["kind"]: x["text"] for x in g["did"]} == {"note": "Keep the sessions table.", "yours": "Scan the tests too.", "hold": ""}
    steering.hold(d, "s6-superpowers", False)
    assert ("hold", "", "wf:s6-superpowers") not in _did(graph())
    # Haskap's own notes to a step it drives are said once: by what it did, not as the person's.
    steering.post(d, "Mind the cookie.", by="haskap", step="s3-gitleaks")
    assert sorted(k for k, *_ in _did(graph())) == ["note", "yours"]


# A change to the plan is on the line it was thought of on: waiting for the person's answer, then made; none once kept.
@pytest.mark.parametrize("status,kinds", [("open", ["hold"]), ("approved", ["plan"]), ("not_now", [])])
def test_a_change_to_the_plan_is_said_by_its_answer(run, status, kinds):
    d, graph = run
    rec = run_changes.propose_plan(d, {"at": "s1-superpowers", "next": "s2-superpowers", "trail": ["s1-superpowers"]},
                                   [{"kind": "drop", "step": "s5-superpowers", "name": "How to sign in"}], "Nobody asked for it.")
    live_driving.log(d, {"at": "s1-superpowers", "kind": "plan", "id": rec["id"], "words": "Leave the docs out."})
    f = d / "host" / run_changes.PROPOSALS
    f.write_text(json.dumps([{**rec, "status": status}]), encoding="utf-8")
    g = graph()
    assert [x["kind"] for x in g["did"]] == kinds and all(x["after"] == "wf:s1-superpowers" for x in g["did"])


# Haskap looking at a step shows while it does, and only then.
def test_looking_shows_while_it_looks(run):
    d, graph = run
    ask = {"n": 1, "at": "s1-superpowers", "type": "entry", "status": "completed", "outcome": "completed", "next": "s2-superpowers", "trail": ["s1-superpowers"]}
    folder = live_driving._dir(d)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "1.json").write_text(json.dumps(ask), encoding="utf-8")
    assert graph()["did"] == []
    assert live_driving.claim(d, 1)
    assert _did(graph()) == [("now", "wf:s1-superpowers", "")]
    (folder / "1.json").unlink()
    assert graph()["did"] == []


def test_only_a_step_still_to_come_takes_a_note_or_is_held(run):
    d, graph = run
    by = {n["id"]: n for n in graph()["nodes"]}
    ahead = [n for n in by.values() if n["kind"] == "agent" and n["state"] == "planned"]
    assert ahead and all({"note", "hold"} <= set(n["can"]) for n in ahead), ahead
    begun = [n for n in by.values() if n["state"] in ("completed", "working")]
    assert begun and not any({"note", "hold"} & set(n.get("can", ())) for n in begun), begun
    # Not Haskap's checks, your decision, or what goes in and out.
    assert not any("can" in n for n in by.values() if n["kind"] in ("io", "human", "check") and "gitleaks" not in n["id"])
    steering.hold(d, ahead[0]["id"][3:], True)
    assert [n["id"] for n in graph()["nodes"] if n.get("held")] == [ahead[0]["id"]]
    # Ended, nothing can be done on its lines.
    (d / "host" / "status.json").write_text(json.dumps({"status": "ended", "outcome": "completed", "detail": ""}), encoding="utf-8")
    _add(d, {"ts": "2026-12-26T10:00:00+00:00", "event": "host_step", "node": "end", "node_type": "end", "outcome": "completed"})
    (d / "host" / "live.json").unlink()
    assert not any("can" in n or "held" in n for n in graph()["nodes"])


# What a value of a file is replaced by: another kind of thing, and one nested as deep as no reader goes.
DEEP = json.loads("[" * 900 + "]" * 900)
ODD = [[], {"a": []}, 7, "\ud800", DEEP]


# Every place of JSON value ``v`` in turn, with ``other`` there. Yields: The whole value each time.
def _with(v, other):
    yield other
    if isinstance(v, dict | list):
        for k in v if isinstance(v, dict) else range(len(v)):
            was = v[k]
            for one in _with(was, other):
                v[k] = one
                yield v
            v[k] = was


# A file of a run that is damaged, whole or in any value of it: its page is drawn with every step that its workflow has.
def test_a_damaged_file_takes_its_own_part_from_a_runs_page(run):
    d, graph = run
    live_driving.log(d, {"at": "s1-superpowers", "kind": "note", "to": "s2-superpowers", "note": "Mind it."})
    steering.post(d, "Scan the tests too.", step="s3-gitleaks")
    steering.hold(d, "s6-superpowers", True)
    (d / "host" / "run.json").write_text(json.dumps({**json.loads((d / "host" / "run.json").read_text()), "modifiers": [
        {"kind": "model", "step": "s1-superpowers", "settings": {"model": "openai/gpt-6-luna"}}]}), encoding="utf-8")
    cards = [n["id"] for n in graph()["nodes"]]
    files = [p for p in sorted(d.rglob("*.json*")) if p.name != "workflow.json"]
    assert {"run.json", "status.json", "audit.jsonl", "log.jsonl"} <= {p.name for p in files}, files
    for path in files:
        kept = path.read_bytes()
        for damaged in (b"\xff\xfe{", b"", b"{", b"[]", b"[" * 100000, b'{"a":' * 5000 + b"1" + b"}" * 5000):
            path.write_bytes(damaged)
            assert [n["id"] for n in graph()["nodes"]] == cards, (path, damaged[:9])
        lines = kept.decode().splitlines() if path.suffix == ".jsonl" else [kept.decode()]
        for k, line in enumerate(lines[:5]):
            for other in ODD:
                for one in _with(json.loads(line), other):
                    path.write_text("\n".join([*lines[:k], json.dumps(one), *lines[k + 1:]]) + "\n", encoding="utf-8")
                    assert [n["id"] for n in graph()["nodes"]] == cards, (path, line, one)
        path.write_bytes(kept)
    assert [x["kind"] for x in graph()["did"]], "all of it is there again"


# One run's damaged file: the others are listed and looked over as ever, and nothing is opened for that run on a guess.
@pytest.mark.parametrize("name", ["host/publish/journal.jsonl", "host/publish/watch.json", "host/status.json", "host/run.json",
                                  "host/live.json", "audit.jsonl"])
def test_one_damaged_file_never_empties_the_list_of_runs(tmp_path, monkeypatch, name):
    from harness.ui import run_finish

    watched = []
    monkeypatch.setattr(run_finish, "watch", lambda _s, rid: watched.append(rid))
    bad, good = "host-20261226-100000-aaaaaa", "host-20261226-110000-bbbbbb"
    for rid in (bad, good):
        _run(tmp_path, rid)
        (tmp_path / ".ui" / rid).mkdir(parents=True)
        (tmp_path / ".ui" / rid / "finish.json").write_text('{"open_pr": true}', encoding="utf-8")
    state = types.SimpleNamespace(host_runs_root=tmp_path)
    (tmp_path / bad / name).parent.mkdir(exist_ok=True)
    for damaged in (b"\xff\xfe{", b"[" * 100000, b'{"number": [], "phase": {}, "status": [], "pid": [], "pr": 7, "before": 3}'):
        (tmp_path / bad / name).write_bytes(damaged)
        watched.clear()
        assert good in [r["run_id"] for r in host_runs.listing(state)["runs"]], damaged[:9]
        assert good in watched and (bad in watched) is (name != "host/publish/journal.jsonl" or damaged[:1] != b"\xff")
        assert good in notifications_routes._runs(state)
