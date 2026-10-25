# tests/ui/test_context_view.py
# Purpose: Checks the run page's context and long-running progress views, all read from
#   the run's own records (harness/ui/context_view.py).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The views are the Context section of an agent's details, Activity's loop and context
# lines, the Graph's small marks and the run's loop strip.
# Every fact the Context section shows equals the run-state field or the audit event it
# comes from; a context size is the runtime's report, an estimate from what Haskap
# supplied, or "not reported", and never a request count or quota. Activity says each
# loop and context event in the log's order. The Graph gains no node: its tabs count the
# events, its strip shows the approved plan's states with the visits the decisions
# record, and a change to any annotation is a new version (never a stale 304). No GET
# asks a model or starts a runtime; every route needs the owner's session; Pause is
# refused cross-site and asks the loop engine to pause at its next safe point.
# The records are SIMULATED (tests/support/context_world.py): no agent ran.

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

import pytest

from harness.loop import state as loop_state
from harness.record import events
from harness.ui import context_view as cv
from tests.support import context_world as cw
from tests.support import signin

ROOT = Path(__file__).resolve().parents[2]


# A finished simulated long-horizon run with a blocker.
# Returns: its run folder.
@pytest.fixture
def run(tmp_path) -> Path:
    return cw.long_horizon_run(tmp_path / "runs", running=False, blocker=True)


# Returns the run's audit.jsonl rows as dicts.
def _audit(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]


# --------------------------------------------------------- the Context section

# Reads the Context section's facts straight from the run state and audit, independently
# of context_view.
# Returns: a dict of goal, state, iteration, milestone, verified and unresolved items,
# blocker, last checkpoint, builder-a's sessions and supplied briefs, and each agent's
# usage.
def _recorded(run_dir: Path) -> dict:
    st = loop_state.latest(run_dir)
    audit = _audit(run_dir)
    items = st["ledger"]["items"]
    findings = {f["id"]: f for f in st["ledger"]["findings"]}
    cps = [e for e in audit if e["event"] == "state_checkpoint"]
    sessions = [e for e in audit if e["event"] == "session_continued" and e["agent"] == "builder-a"]
    usage = {e["agent"]: e for e in audit if e["event"] == "context_usage"}
    return {
        "goal": st["goal"]["title"],
        "state": st["workflow"]["state"], "iteration": st["workflow"]["iteration"],
        "milestone": st["workflow"]["milestone"],
        "verified": [(i["id"], i["verified"]["by"]) for i in items if i["status"] == "verified"],
        "unresolved": [(i["id"], findings.get(i["last_finding"], {}).get("detail", ""))
                       for i in items if i["status"] not in ("verified", "waived")],
        "blocker": st["blockers"][-1]["detail"] if st["blockers"] else None,
        "checkpoint": (cps[-1]["version"], cps[-1]["reason"]),
        "sessions": [(e["reason"], e["checkpoint_version"]) for e in sessions],
        "supplied": [e["brief_sha256"] for e in audit
                     if e["event"] == "context_supplied" and e["agent"] == "builder-a"],
        "usage": {a: (e["measured_by"], e["last_input_tokens"], e["context_window"]) for a, e in usage.items()},
    }


# Returns the same facts as _recorded, taken from context_view's view v.
def _shown(v: dict) -> dict:
    r, b = v["run"], v["agents"]["builder-a"]
    return {
        "goal": r["goal"], "state": r["state"], "iteration": r["iteration"], "milestone": r["milestone"],
        "verified": [(x["id"], x["by"]) for x in r["verified"]],
        "unresolved": [(x["id"], x["finding"]) for x in r["unresolved"]],
        "blocker": r["blocker"]["detail"] if r["blocker"] else None,
        "checkpoint": (r["last_checkpoint"]["version"], r["last_checkpoint"]["reason"]),
        "sessions": [(x["reason"], x["checkpoint_version"]) for x in b["sessions"]],
        "supplied": [x["brief_sha256"] for x in b["supplied"]],
        "usage": {a: (x["usage"]["source"], x["usage"]["last_input_tokens"], x["usage"]["context_window"])
                  for a, x in v["agents"].items() if x["usage"]},
    }


# Each Context section fact equals the one read from the records.
@pytest.mark.parametrize("fact", ["goal", "state", "iteration", "milestone", "verified", "unresolved",
                                  "blocker", "checkpoint", "sessions", "supplied", "usage"])
def test_every_fact_the_context_section_shows_is_the_recorded_one(run, fact):
    assert _shown(cv.view(run))[fact] == _recorded(run)[fact]


# After a new state version and checkpoint are written, the section shows the new
# verified item, iteration, blocker and checkpoint.
def test_a_changed_record_changes_what_is_shown(run):
    prev = loop_state.latest(run)
    items = [dict(i) for i in prev["ledger"]["items"]]
    for i in items:
        if i["id"] == "AC2":
            i.update(status="verified", verified={"by": "evaluator:evaluator@openai/gpt-6.1-sol"})
    loop_state.write(run, loop_state.advance(prev, ledger={**prev["ledger"], "items": items},
                                             workflow={**prev["workflow"], "state": "verify",
                                                       "iteration": 3}, blockers=[]), "transition")
    cw.af.write(run, events.StateCheckpoint(ticket_id="T-1", version=5, sha256="0" * 64,
                                            path="state/v000005.json", reason="pause"))
    v = cv.view(run)
    assert _shown(v)["verified"] == _recorded(run)["verified"]
    assert [x["id"] for x in v["run"]["verified"]] == ["AC1", "AC2"]
    assert v["run"]["verified"][1]["by_words"].startswith("the Evaluator (")
    assert v["run"]["blocker"] is None and v["run"]["iteration"] == 3
    assert v["run"]["last_checkpoint"]["reason"] == "pause"


# Context sizes read as the runtime's report, Haskap's estimate or "not reported", and
# never include request counts, quota or a zero for a missing number.
def test_the_size_is_reported_estimated_or_not_reported_and_never_requests_or_quota(run):
    v = cv.view(run)
    said = {a: x["size"] for a, x in v["agents"].items()}
    assert said["builder-a"] == ("Reported by Claude Code: 84,120 input tokens in the last request, "
                                 "of a 200,000-token window")
    assert said["test-engineer"].startswith("Estimate: about 12,000 tokens supplied by Haskap")
    assert said["security-reviewer"] == "Not reported by this runtime"
    # Whatever else a usage record might carry, only the context fields are read.
    noisy = {"source": "runtime", "runtime": "codex", "last_input_tokens": 5000, "context_window": None,
             "window_source": "none", "supplied_chars": 0, "requests": 412, "quota_used_pct": 37,
             "remaining": 9999}
    words = cv.size_words(noisy)
    assert words == "Reported by Codex: 5,000 input tokens in the last request"
    for n in ("412", "37", "9,999", "9999", "%", "quota"):
        assert n not in words
    assert cv.size_words({"source": "runtime", "runtime": "kimi-code", "last_input_tokens": 10,
                          "context_window": 262144, "window_source": "catalogue"}).endswith(
        "of a 262,144-token window (the window from Haskap's model catalogue)")
    # A runtime that says "runtime" but gives no number is not reported, not zero.
    assert cv.size_words({"source": "runtime", "last_input_tokens": None}) == "Not reported by this runtime"


# Neither the view nor the loop strip states progress as a percentage.
def test_no_percentage_of_progress_is_produced(run):
    text = json.dumps(cv.view(run)) + json.dumps(cv.loop_strip(run))
    assert "%" not in text and "percent" not in text.lower()


# The view and every agent carry the UNSEEN statement of what Haskap cannot see.
def test_haskap_says_what_it_cannot_see(run):
    v = cv.view(run)
    assert v["unseen"] == cv.UNSEEN
    for said in ("what it supplied", "what the runtime reports", "internal context", "is not visible"):
        assert said in v["unseen"]
    assert all(a["unseen"] == cv.UNSEEN for a in v["agents"].values())


# ------------------------------------------------------------------ the brief

# context_view.brief serves only a brief the run's events name, redacted, and refuses a
# stray file, a path, a short id and a symlink out of the folder.
def test_a_brief_is_shown_redacted_and_only_one_this_run_supplied(run, tmp_path):
    status, got = cv.brief(run, cw.sha(cw.BRIEF_1))
    assert status == 200 and "CONSTRAINTS" in got["text"] and cw.FAKE_KEY not in got["text"]
    assert "[redacted" in got["text"]
    # A file in the folder that no event names is not opened.
    stray = "f" * 64
    (run / "loop" / "briefs" / f"{stray}.txt").write_text("not supplied")
    assert cv.brief(run, stray)[0] == 404
    # Nor a path, a short id, or a link out of the folder.
    assert cv.brief(run, "../audit.jsonl")[0] == 404
    assert cv.brief(run, "abc")[0] == 404
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    link = cw.sha(cw.BRIEF_2)
    (run / "loop" / "briefs" / f"{link}.txt").unlink()
    (run / "loop" / "briefs" / f"{link}.txt").symlink_to(outside)
    assert cv.brief(run, link)[0] == 404


# ------------------------------------------------------------------ Activity

FIVE = ("state_checkpoint", "context_condensed", "session_continued", "context_restored",
        "handoff_supplied")


# Activity lists each loop and context event once, in the log's order, in plain words
# without state ids.
def test_activity_says_each_loop_and_context_event_in_the_logs_order(run):
    from harness.ui import reader

    tl = cv.with_names(reader.live_view(run), run)["timeline"]
    loop = [o for o in tl if o.get("event") == "loop"]
    # Their order is the log's.
    assert [o["record"] for o in loop] == sorted(o["record"] for o in loop)
    words = {o["loop_event"]: [] for o in loop}
    for o in loop:
        words[o["loop_event"]].append(o["words"])
    for kind in (*FIVE, "loop_decision", "ledger_finding", "loop_outcome"):
        assert words.get(kind), kind
    assert "Checkpoint saved (version 3) before a new session for Lead Builder." in words["state_checkpoint"]
    assert words["context_condensed"] == [
        "Context condensed by Claude Code for Lead Builder (automatic, 156,000 tokens before)."]
    assert words["session_continued"] == [
        "Lead Builder continued in a new session for the next milestone, from checkpoint 3."]
    assert words["context_restored"][0].startswith("Context restored after restart from checkpoint 1:")
    assert words["handoff_supplied"][0].startswith("Handoff supplied to GPT-6.1 Sol")
    # States in the plan's plain words, never their ids.
    assert "Iteration 2: Checks and reviews → Repair. AC2 is not met." in words["loop_decision"]
    assert not any("_" in w for ws in words.values() for w in ws if "test_" not in w)
    assert words["ledger_finding"][0].startswith("Completion rejected: Not verified: AC2")
    assert words["loop_outcome"][0].startswith("Bounds reached:")
    # One line per recorded event (checkpoints written on every transition are the
    # decision's own record), so the counts are the log's.
    audit = _audit(run)
    counted = Counter(e["event"] for e in audit if e["event"] in cv.ACTIVITY_EVENTS
                      and not (e["event"] == "state_checkpoint" and e["reason"] in ("transition", "start"))
                      and not (e["event"] == "ledger_verified" and e["status"] == "proposed"))
    assert Counter(o["loop_event"] for o in loop) == counted


# Consecutive measurements of one purpose are one Activity line with their count and
# value.
def test_measurements_are_one_line_per_run_of_the_same_purpose(tmp_path):
    from harness.ui import reader

    rd = cw.measurements(tmp_path / "runs")
    loop = [o for o in reader.live_view(rd)["timeline"] if o.get("event") == "loop"]
    assert [o["words"] for o in loop] == ["2 measurements: baseline seconds 0.0612 ± 0.0001.",
                                          "3 measurements: candidate b-r2 seconds 0.0121 ± 0.0004."]
    assert loop[1]["measurements"] == ["m3", "m4", "m5"]


# ------------------------------------------------------------------ Graph

# Annotating the graph adds no node or edge, and the builder's tab counts its recorded
# sessions, condensations and hand-offs.
def test_the_graph_gains_no_node_and_its_tabs_count_the_events(run):
    from harness.ui import run_graph

    plain = run_graph.build(run)
    marked = cv.annotate(run_graph.build(run), run)
    assert [n["id"] for n in marked["nodes"]] == [n["id"] for n in plain["nodes"]]
    assert {n["kind"] for n in marked["nodes"]} == {n["kind"] for n in plain["nodes"]}
    assert len(marked["edges"]) == len(plain["edges"])
    audit = _audit(run)
    node = next(n for n in marked["nodes"] if n["id"] == "agent:builder-a")
    of = lambda kind: sum(1 for e in audit if e["event"] == kind and e.get("agent") == "builder-a")
    assert node["context"]["sessions"] == of("session_continued") == 1
    assert node["context"]["condensed"] == of("context_condensed") == 1
    assert node["context"]["handoffs"] == of("handoff_supplied") == 1
    assert node["context"]["tab"] == "1 new session · condensed 1 · 1 handoff"
    assert node["loop"] == "Iteration 2 · Repair · M1 verified · blocker: module pytest_timeout not installed"


# A helper's usage recorded under its own label with the lead's role does not change the
# lead's card.
def test_an_agent_known_only_by_its_role_never_takes_another_agents_card(run):
    from harness.ui import run_graph

    cw.af.write(run, events.ContextUsage(ticket_id="T-1", agent="builder-a--builder-helper", role="builder",
                                         conversation_id="h1", runtime="api", measured_by="unavailable",
                                         window_source="none", supplied_chars=0))
    g = cv.annotate(run_graph.build(run), run)
    node = next(n for n in g["nodes"] if n["id"] == "agent:builder-a")
    assert node["context"]["agent"] == "builder-a"
    assert node["context"]["tab"] == "1 new session · condensed 1 · 1 handoff"


# The loop strip lists the approved plan's states with the visits the decisions record,
# in plain words.
def test_the_strip_is_the_plans_states_with_the_recorded_visits(run):
    strip = cv.loop_strip(run)
    saved = json.loads((run / "workflow.json").read_text())
    plan = saved["stack"]["plan"]["phases"][0]["loop"]["states"]
    assert {s["id"] for s in strip["states"]} == set(plan)
    decisions = [e for e in _audit(run) if e["event"] == "loop_decision"]
    visits = Counter(e["to_state"] for e in decisions)
    visits[decisions[0]["from_state"]] += 1
    assert {s["id"]: s["visits"] for s in strip["states"]} == {k: visits.get(k, 0) for k in plan}
    assert strip["states"][0]["id"] == "plan" and strip["states"][-1]["id"] in ("done", "exhausted")
    assert strip["outcome"]["kind"] == "resources_exhausted"
    # Each in plain words: the workflow graph's titles, the id kept beside it.
    labels = {s["id"]: s["label"] for s in strip["states"]}
    assert labels["check_plan"] == "Coverage checked"
    assert labels["exhausted"] == "Bounds reached" and labels["increment"] == "Increment"
    assert not any("_" in w for w in labels.values())


# The graph's version stays the same when nothing changes and changes when a context
# event is recorded.
def test_an_annotation_that_changes_is_a_new_version(run):
    from harness.ui import run_graph

    # Returns the version of the annotated, restamped graph.
    def served():
        g = run_graph.build(run)
        cv.annotate(g, run)
        return run_graph.restamp(g)["version"]
    before = served()
    assert served() == before                      # nothing changed: the same version
    cw.af.write(run, events.ContextCondensed(ticket_id="T-1", agent="builder-a", role="builder",
                                             conversation_id="conv-3", runtime="codex", trigger="auto",
                                             observed_by="runtime_event"))
    assert served() != before


# ------------------------------------------------------- the routes (server)

# A UI server on a free port over a running and an ended long-horizon run.
# Returns: yields the base URL, runs root, a signed-in owner session and the port; shuts
# the server down afterwards.
@pytest.fixture
def served(tmp_path):
    from harness.config import load_config
    from harness.ui import server

    root = tmp_path / "ctx-ui" / "runs"
    cw.long_horizon_run(root, "run-ctx-live", running=True)
    cw.long_horizon_run(root, "run-ctx-ended", running=False)
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(update={"runs_root": root})
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "ctx-ui" / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        yield {"base": base, "root": root, "session": signin.owner_session(base), "port": srv.server_address[1]}
    finally:
        srv.shutdown()
        srv.server_close()


# Sends a request to base + path, with the session and extra headers, and a JSON body
# for POST.
# Returns: (status, response headers, decoded JSON body), for error statuses too.
def _call(base: str, path: str, *, session: str = "", method: str = "GET", body=None,
          headers: dict | None = None) -> tuple[int, dict, dict]:
    h = {**(signin.headers(session) if session else {}), **(headers or {})}
    data = None
    if method == "POST":
        data = json.dumps(body or {}).encode()
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(base + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, dict(r.headers), json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), json.loads(exc.read() or b"{}")


# Makes every route to a model fail the test: broker and proxy sessions, starting a
# claude, codex, kimi or node runtime, and any connection to a host other than this
# computer.
# Returns: the list of attempts, which stays empty when nothing tried.
@pytest.fixture
def no_models(monkeypatch):
    from harness.runtime import proxy
    from harness.subscription import broker

    asked = []

    # Returns a stand-in that records what and raises AssertionError.
    def refuse(what):
        # Records the attempt and raises AssertionError.
        def f(*a, **kw):
            asked.append(what)
            raise AssertionError(f"a model request was attempted: {what}")
        return f
    monkeypatch.setattr(broker.Session, "__init__", refuse("broker session"))
    monkeypatch.setattr(broker.Broker, "__init__", refuse("broker"))
    monkeypatch.setattr(broker, "session", refuse("broker.session"))
    monkeypatch.setattr(proxy.ProxyState, "__init__", refuse("proxy"))
    real_popen = subprocess.Popen

    # Fails on starting a model runtime; starts any other process with the real Popen.
    def popen(argv, *a, **kw):
        exe = os.path.basename(str(argv[0] if isinstance(argv, list | tuple) else argv).split()[0])
        if any(x in exe for x in ("claude", "codex", "kimi", "node")):
            asked.append(exe)
            raise AssertionError(f"a runtime was started: {exe}")
        return real_popen(argv, *a, **kw)
    monkeypatch.setattr(subprocess, "Popen", popen)
    real_connect = socket.socket.connect

    # Fails on a connection to a non-local host; connects otherwise.
    def connect(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if isinstance(host, str) and host not in ("127.0.0.1", "::1", "localhost") and not host.startswith("/"):
            asked.append(host)
            raise AssertionError(f"a connection out was attempted: {address}")
        return real_connect(self, address)
    monkeypatch.setattr(socket.socket, "connect", connect)
    return asked


# Every GET route of a running and an ended run answers 200 without asking a model,
# starting a runtime or connecting out.
def test_no_get_asks_a_model_or_starts_a_runtime(served, no_models):
    base, sess = served["base"], served["session"]
    for rid in ("run-ctx-live", "run-ctx-ended"):
        for path in (f"/api/run/{rid}/context", f"/api/run/{rid}/context/brief/{cw.sha(cw.BRIEF_1)}",
                     f"/api/run/{rid}/graph", f"/api/run/{rid}/live", f"/api/run/{rid}"):
            status, _h, body = _call(base, path, session=sess)
            assert status == 200, (path, status, body)
    assert no_models == []


# The context routes and Pause answer 401 without a session, Pause from another origin
# is refused with 403 and writes nothing, and the brief route serves the redacted brief
# or 404.
def test_the_routes_need_the_owner_and_pause_is_refused_cross_site(served):
    base, sess = served["base"], served["session"]
    sha = cw.sha(cw.BRIEF_1)
    for path in ("/api/run/run-ctx-live/context", f"/api/run/run-ctx-live/context/brief/{sha}"):
        status, _h, body = _call(base, path)
        assert status == 401 and body.get("locked") is True, path
        assert "CONSTRAINTS" not in json.dumps(body)
    assert _call(base, "/api/run/run-ctx-live/pause", method="POST")[0] == 401
    status, _h, _b = _call(base, "/api/run/run-ctx-live/pause", session=sess, method="POST",
                           headers={"Origin": "https://evil.example"})
    assert status == 403
    assert not (served["root"] / "run-ctx-live" / "pause.json").exists()
    # The brief through the route: redacted, as the module gives it.
    status, _h, body = _call(base, f"/api/run/run-ctx-live/context/brief/{sha}", session=sess)
    assert status == 200 and cw.FAKE_KEY not in body["text"]
    assert _call(base, "/api/run/run-ctx-live/context/brief/" + "0" * 64, session=sess)[0] == 404
    assert _call(base, "/api/run/run-ctx-live/context/other", session=sess)[0] == 404


# A steering instruction is refused (409) for an ended run, 404 for an unknown one, and
# kept for a running run.
def test_an_instruction_is_taken_only_by_a_running_run(served):
    base, sess = served["base"], served["session"]
    note = {"action": "note", "text": "keep the public API unchanged"}
    status, _h, body = _call(base, "/api/run/run-ctx-ended/steer", session=sess, method="POST",
                             body=note)
    assert status == 409, body
    assert not (served["root"] / "run-ctx-ended" / "steering.jsonl").exists()
    assert _call(base, "/api/run/run-nowhere/steer", session=sess, method="POST",
                 body=note)[0] == 404
    status, _h, body = _call(base, "/api/run/run-ctx-live/steer", session=sess, method="POST",
                             body=note)
    assert status == 200 and body["instruction"]["text"] == note["text"]
    kept = served["root"] / "run-ctx-live" / "steering.jsonl"
    assert kept.exists()
    kept.unlink()  # the module's other tests read this run as it was made


# Pause is refused for an ended run and, on a running loop, writes the pause request the
# live view then reports.
def test_pause_asks_the_engine_for_a_safe_point_only_on_a_running_loop(served):
    base, sess = served["base"], served["session"]
    status, _h, body = _call(base, "/api/run/run-ctx-ended/pause", session=sess, method="POST")
    assert status == 409 and body["paused"] is False
    assert not (served["root"] / "run-ctx-ended" / "pause.json").exists()
    live = _call(base, "/api/run/run-ctx-live/live", session=sess)[2]
    assert live["loop"]["blueprint"] == "long-horizon" and live["loop"]["pause_requested"] is False
    status, _h, body = _call(base, "/api/run/run-ctx-live/pause", session=sess, method="POST")
    assert status == 200 and body["paused"] is True, body
    req = json.loads((served["root"] / "run-ctx-live" / "pause.json").read_text())
    assert req.get("by") == "owner"
    live = _call(base, "/api/run/run-ctx-live/live", session=sess)[2]
    assert live["loop"]["pause_requested"] is True


# The graph route serves the annotations with an ETag of their version, and after a new
# context event answers 200 with a new ETag, never 304.
def test_the_graph_route_serves_the_annotations_with_their_version(served):
    base, sess = served["base"], served["session"]
    status, headers, g = _call(base, "/api/run/run-ctx-live/graph", session=sess)
    assert status == 200 and headers["ETag"] == f'"{g["version"]}"'
    assert g["loop"]["states"][0]["id"] == "plan"
    assert any(n.get("context", {}).get("tab") for n in g["nodes"])
    # A new context event: a new version, never a 304 for the old one.
    run_dir = served["root"] / "run-ctx-live"
    cw.af.write(run_dir, events.HandoffSupplied(
        ticket_id="T-1", agent="builder-a", role="builder", from_model="openai/gpt-6.1-sol",
        from_route="openai", to_model="anthropic/claude-opus-5-5", to_route="claude-code",
        brief_sha256=cw.sha(cw.BRIEF_3), state_version=4, conversation_id="conv-4", validated=True))
    status, headers2, g2 = _call(base, "/api/run/run-ctx-live/graph", session=sess,
                                 headers={"If-None-Match": headers["ETag"]})
    assert status == 200 and headers2["ETag"] != headers["ETag"]
    node = next(n for n in g2["nodes"] if n["id"] == "agent:builder-a")
    assert node["context"]["handoffs"] == 2


# ------------------------------------------- a definition the compiler made

from tests.planning.test_blueprints import (  # noqa: F401 - the fixed team
    _definition,
    world,
)


# Whether an event names the loop's agent key or its slot, the context marks land on the
# one state card the graph draws for that agent, and Activity names it as the graph
# does.
@pytest.mark.parametrize("agent", ["builder", "builder-a"])
def test_a_compiled_loop_definition_puts_the_marks_on_its_agents_node(world, tmp_path, agent):  # noqa: F811
    from harness.ui import run_graph
    from harness.workflow import definition as wf

    d = _definition(world, ["long-horizon", "independent-review"])
    keys = {r["key"]: r["slots"] for ph in d["stack"]["plan"]["phases"] for r in ph.get("roles") or []}
    assert keys.get("builder") == ["builder-a"], keys
    run_dir = tmp_path / "runs" / "run-ctx-compiled"
    run_dir.mkdir(parents=True)
    sha = wf.save(run_dir, d)
    cw.af.write(run_dir, cw.af.run_start(objective="notes (simulated)", workflow_sha256=sha),
                events.LoopStarted(ticket_id="T-1", blueprint="long-horizon", spec_sha256="e" * 64,
                                   scope_sha256="a" * 64, state_version=1),
                events.LoopDecision(ticket_id="T-1", blueprint="long-horizon", iteration=1, from_state="plan",
                                    to_state="check_plan", guard="else", reason="plan -> check_plan: no earlier "
                                    "condition held", state_version=2),
                events.SessionContinued(ticket_id="T-1", agent=agent, role="builder", from_conversation="c1",
                                        to_conversation="c2", reason="milestone", checkpoint_version=2,
                                        validated=True),
                events.ContextCondensed(ticket_id="T-1", agent=agent, role="builder", conversation_id="c2",
                                        runtime="codex", trigger="auto", observed_by="runtime_event"))
    g = cv.annotate(run_graph.build(run_dir), run_dir)
    marked = [n for n in g["nodes"] if n.get("context")]
    # The run's graph is its process: the agent's card is the state
    # it served, the builder slot's own.
    assert [(n["id"], n["agent"]) for n in marked] == [("state:long-horizon:plan", "builder-a")]
    assert marked[0]["context"]["tab"] == "1 new session · condensed 1"
    # The strip is the compiled plan's machine.
    plan = d["stack"]["plan"]["phases"][0]["loop"]["states"]
    assert {s["id"] for s in g["loop"]["states"]} == set(plan)
    assert next(s for s in g["loop"]["states"] if s["id"] == "check_plan")["visits"] == 1
    # The Activity words name it as the graph does, and drop the engine's restatement.
    from harness.ui import reader

    lv = cv.with_names(reader.live_view(run_dir), run_dir)
    said = [o["words"] for o in lv["timeline"] if o.get("event") == "loop"]
    assert "Iteration 1: Plan → Coverage checked." in said
    label = marked[0]["label"]
    assert any(w.startswith(f"{label} continued in a new session") for w in said), (label, said)


# An event naming only a two-slot key marks no card; one naming a slot marks the shared
# state card.
def test_events_of_one_of_two_builders_are_never_guessed_onto_a_node(world, tmp_path):  # noqa: F811
    from harness.ui import run_graph
    from harness.workflow import definition as wf

    d = _definition(world, ["measured-optimization", "independent-review"], builders=2)
    slots = next(r["slots"] for ph in d["stack"]["plan"]["phases"] for r in ph.get("roles") or []
                 if r["key"] == "builders")
    assert len(slots) == 2, slots
    run_dir = tmp_path / "runs" / "run-ctx-two"
    run_dir.mkdir(parents=True)
    sha = wf.save(run_dir, d)

    # Returns a ContextCondensed event for agent.
    def condensed(agent):
        return events.ContextCondensed(ticket_id="T-1", agent=agent, role="builder", conversation_id="c",
                                       runtime="codex", trigger="auto", observed_by="runtime_event")
    cw.af.write(run_dir, cw.af.run_start(objective="speed (simulated)", workflow_sha256=sha),
                condensed("builders"))
    g = cv.annotate(run_graph.build(run_dir), run_dir)
    assert not [n["id"] for n in g["nodes"] if n.get("context")]
    cw.af.write(run_dir, condensed(slots[1]))
    g = cv.annotate(run_graph.build(run_dir), run_dir)
    # The process draws the two builders as one state card (its own words say
    # how many work in parallel): the slot named marks it.
    assert [n["id"] for n in g["nodes"] if n.get("context")] == ["state:measured-optimization:propose"]


# Every loop workflow's states have distinct plain-word labels without ids.
def test_every_state_of_every_workflow_has_plain_words():
    from harness.workflow import blueprints as bp

    for b in bp.blueprints().values():
        if b.loop is None:
            continue
        labels = cv.state_labels(b.loop.model_dump(mode="json", by_alias=True))
        assert set(labels) == set(b.loop.states), b.id
        assert not [w for w in labels.values() if "_" in w or not w], (b.id, labels)
        assert len(set(labels.values())) == len(labels), (b.id, labels)


# A workflow made agent by agent names its states by its steps: the run header's loop line
# and the loop strip say the step the run is at by its label or agent's name (never its id,
# "s2"), two steps at once by both names, and two steps of one agent by their numbers.
def test_agent_steps_are_named_by_their_steps_in_the_header_and_the_strip(tmp_path):
    import itertools

    from harness.workflow import composed
    from harness.workflow import definition as wf
    from tests.support import audit_fixture as af
    from tests.support import graph_world as gw

    steps = [{"id": "s1", "agent": "research", "agent_name": "Edge-case finder", "mode": "read"},
             {"id": "s2", "agent": "research", "agent_name": "Caller reader", "mode": "read", "with": "s1"},
             {"id": "s3", "agent": "builder", "label": "Page fixer", "mode": "write",
              "outputs": [{"kind": "candidate"}]},
             {"id": "s4", "agent": "builder", "agent_name": "Builder", "mode": "write",
              "outputs": [{"kind": "candidate"}]},
             {"id": "s5", "agent": "builder", "agent_name": "Builder", "mode": "write",
              "outputs": [{"kind": "candidate"}]}]
    rd = tmp_path / "runs" / "run-steps"
    rd.mkdir(parents=True)
    d = gw.team(helpers={})
    d["stack"] = {"components": [composed.COMPONENT], "plan_sha256": "", "plan": {"phases": [
        {"blueprint": composed.COMPONENT, "loop": composed.machine(steps),
         "steps": composed.step_table(steps)}]}}
    sha = wf.save(rd, d)
    path = ["together-s1", "s3", "s4"]
    recs = [af.run_start(workflow_sha256=sha),
            events.LoopStarted(ticket_id="T-1", blueprint=composed.COMPONENT, spec_sha256="e" * 64,
                               scope_sha256="a" * 64, state_version=1)]
    recs += [events.LoopDecision(ticket_id="T-1", blueprint=composed.COMPONENT, iteration=1, from_state=a,
                                 to_state=b, guard="else", reason="", state_version=2 + i)
             for i, (a, b) in enumerate(itertools.pairwise(path))]
    af.write(rd, *recs)
    assert cv.loop_of(rd)["state_label"] == "Builder (step 4)"
    labels = cv.state_labels(cv._plan_spec(rd, composed.COMPONENT), composed.COMPONENT)
    assert {k: labels[k] for k in ("s1", "s2", "together-s1", "s3", "s4", "s5")} == {
        "s1": "Edge-case finder", "s2": "Caller reader",
        "together-s1": "At once: Edge-case finder and Caller reader", "s3": "Page fixer",
        "s4": "Builder (step 4)", "s5": "Builder (step 5)"}, labels
