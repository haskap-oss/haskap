# tests/providers/test_model_evidence.py
# Purpose: Checks the local model evidence (harness.providers.model_evidence) and the cautious
#   ranking nudge it allows.
# Used by: pytest (scripts/run_tests.py collects it).
# What it must hold, as behaviour, over synthetic run records written by the test:
# - infrastructure failures (limits, used-up plans, refused keys, outages, Haskap's request bound)
#   never count against a model's competence;
# - under MIN_SAMPLES results nothing moves; with enough, a model moves at most one place and only
#   within its suitability tier, never across tiers;
# - routine successes never promote a model for hard work; hard results are compared only with
#   hard results; a run of unknown difficulty moves nothing;
# - an independent verdict counts for the builder's model, an invalid review for the reviewer's;
# - each finished run counts once, an unfinished one not yet; the store holds ids and numbers
#   only (no task text, finding, file name or conversation) and is private to this computer.

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from harness.providers import model_evidence
from harness.runtime import profile_defaults as pd
from tests.providers.test_ranking_independence import row, world

SONNET, GLM, HAIKU = "anthropic/claude-sonnet-5-5", "glm-coding/glm-5.3", "anthropic/claude-haiku-5-5"
ROUTE = {SONNET: "claude-code", GLM: "glm-coding", HAIKU: "claude-code"}
SECRET = "Private task text: fix /home/someone/secret_repo/app.py"


# Returns an ISO time stamp seconds after a fixed start.
def ts(seconds: float) -> str:
    return (datetime(2026, 10, 1, tzinfo=UTC) + timedelta(seconds=seconds)).isoformat()


# Writes a run folder under root with audit records and its workflow parameters' difficulty.
# Inputs: calls is a list of (model, outcome, failure); ended False leaves out run_end.
# Returns: The run folder.
def make_run(root: Path, name: str, calls, *, difficulty: str | None = "routine",
             ended: bool = True, extra=()) -> Path:
    d = root / name
    d.mkdir(parents=True)
    params = {"agents": {"builder": {"profile": "builder"}}, "objective": SECRET}
    if difficulty:
        params["requirements"] = {"difficulty": difficulty, "work": ["coding"]}
    (d / "workflow.json").write_text(json.dumps({"version": 4, "parameters": params}), encoding="utf-8")
    rows = [{"event": "run_start", "ts": ts(0), "objective": SECRET}]
    for i, (model, outcome, failure) in enumerate(calls):
        ident = {"stage": "build", "role": "builder", "ticket_id": "T-1", "builder_id": "b1",
                 "candidate_id": None, "round": i}
        rows.append({"event": "role_started", "ts": ts(10 * i), **ident})
        rows.append({"event": "plan_call", "ts": ts(10 * i + 7), **ident, "model": model,
                     "route": ROUTE[model], "agent_id": "builder", "outcome": outcome,
                     "failure": failure, "call_id": f"plan-{i}", "provider": "x"})
    rows += list(extra)
    if ended:
        rows.append({"event": "run_end", "ts": ts(999), "spend": {}})
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return d


# Writes n runs of one call each for model with outcome and failure; returns their folders.
def runs(root: Path, tag: str, model: str, n: int, outcome="ok", failure="", **kw) -> list[Path]:
    return [make_run(root, f"run-{tag}-{i:03d}", [(model, outcome, failure)], **kw)
            for i in range(n)]


# Infrastructure failures are kept apart: they never count as results of the model, so a model
# that only met limits and outages has no evidence and nothing moves.
def test_infrastructure_failures_never_count_against_a_model(tmp_path):
    for i, kind in enumerate(("rate_limited", "allowance_exhausted", "auth_expired",
                              "provider_outage", "connection_ambiguous", "request_bound")):
        runs(tmp_path, f"infra{i}", SONNET, 5, outcome="error", failure=kind)
    model_evidence.scan([tmp_path], budget_s=30)
    s = model_evidence.stats("claude-code", SONNET, "code", "routine")
    assert (s["n"], s["infra"], s["competence"], s["confidence"]) == (0, 30, 0, "none")
    assert model_evidence.nudge(pd.ORDERS["code"], "code", "routine") == pd.ORDERS["code"]


# Fewer than MIN_SAMPLES results move nothing; with enough on both sides a model moves one place,
# within its tier only, and a model of a later tier never enters the first.
def test_few_results_move_nothing_and_enough_move_one_place_within_the_tier(tmp_path):
    runs(tmp_path, "glm-ok", GLM, 19)
    runs(tmp_path, "son-bad", SONNET, 25, outcome="error", failure="role_failed")
    runs(tmp_path, "haiku-ok", HAIKU, 60)
    model_evidence.scan([tmp_path], budget_s=30)
    code = pd.ORDERS["code"]
    assert model_evidence.nudge(code, "code", "routine") == code, "19 results are too few"
    assert model_evidence.stats("", GLM, "code", "routine")["line"] == "Few Haskap runs here."
    runs(tmp_path, "glm-more", GLM, 6)
    model_evidence.scan([tmp_path], budget_s=30)
    got = model_evidence.nudge(code, "code", "routine")
    assert got[0][:2] == (GLM, SONNET) and got[0][2:] == code[0][2:], "one place, nothing else"
    assert [set(t) for t in got] == [set(t) for t in code], "never across tiers"
    assert HAIKU not in got[0]
    s = model_evidence.stats("", GLM, "code", "routine")
    assert s["line"] == ("Finished 25 steps here and did not do 0; steps that failed for a reason Haskap cannot tell "
                         "are not counted.")
    assert "best" not in s["line"].lower()


# Routine successes say nothing about hard work: they move the routine ranking only. A run of
# unknown difficulty is kept but moves nothing.
def test_routine_successes_never_promote_a_model_for_hard_work(tmp_path):
    runs(tmp_path, "glm-ok", GLM, 30)
    runs(tmp_path, "son-bad", SONNET, 30, outcome="error", failure="role_failed")
    runs(tmp_path, "glm-unknown", GLM, 30, difficulty=None)
    model_evidence.scan([tmp_path], budget_s=60)
    code = pd.ORDERS["code"]
    assert model_evidence.nudge(code, "code", "routine")[0][:2] == (GLM, SONNET)
    assert model_evidence.nudge(code, "code", "hard") == code
    assert model_evidence.nudge(code, "code", "unknown") == code
    assert model_evidence.stats("", GLM, "code", "unknown")["n"] == 30


# The proposal on the Agent profiles page uses the evidence within the tier only: the builder's
# routine work moves GLM-5.3 ahead of Sonnet; the result says how much evidence there is.
def test_the_profile_proposal_moves_one_place_with_enough_evidence(tmp_path, monkeypatch):
    runs(tmp_path, "glm-ok", GLM, 30)
    runs(tmp_path, "son-bad", SONNET, 30, outcome="error", failure="role_failed")
    rts = world(monkeypatch, "all")
    before = pd.for_profiles(rts, saved={}, evidence=False)
    assert row(before, "builder")["proposed"][0]["model"] == SONNET
    # (Counted whole first: the summary counts within a short budget, the rest at the next view,
    # and a virus scanner's first read of each new file can outlast that budget.)
    assert model_evidence.scan([tmp_path], budget_s=120)["stopped"] is False
    out = pd.summary(rts, runs_roots=[tmp_path])
    b = row(out["proposal"], "builder")
    # GLM-5.3 moves ahead; the reviewers then begin on Claude, so no writer's position holds it.
    assert b["proposed"][0]["model"] == GLM
    assert all(not e["model"].startswith("anthropic/") for e in b["proposed"])
    assert b["positions"][0]["confidence"]["line"] == (
        "Finished 30 steps here and did not do 0; steps that failed for a reason Haskap cannot tell are not counted.")
    assert b["positions"][0]["confidence"]["label"] == "medium"
    # Independence is still kept around the moved builder: the reviewers begin outside every
    # writer's family, now GLM's too.
    fams = out["proposal"]["families"]
    assert "zai" in fams["writers"] and not set(fams["reviewers"]) & set(fams["writers"])


# An independent verdict counts once for the builder's model (accepted or blocked), not as a
# plain completion; an answer invalid twice counts for the reviewer's model.
def test_verdicts_count_for_the_builder_and_invalid_reviews_for_the_reviewer(tmp_path):
    extra = [{"event": "build", "ts": ts(50), "ticket_id": "T-1", "round": 0, "branch": "b",
              "candidate_id": "C1", "builder_id": "b1", "model": GLM, "family": "zai"},
             {"event": "verdict", "ts": ts(60), "ticket_id": "T-1", "round": 0,
              "candidate_id": "C1", "role": "security_reviewer", "verdict": "pass",
              "model": SONNET, "family": "anthropic", "reasoning": SECRET,
              "findings": [SECRET]},
             {"event": "verdict", "ts": ts(61), "ticket_id": "T-1", "round": 0,
              "candidate_id": "C1", "role": "architecture_reviewer", "verdict": "block",
              "model": SONNET, "family": "anthropic", "reasoning": SECRET},
             {"event": "plan_call", "ts": ts(70), "stage": "review",
              "role": "security_reviewer", "model": SONNET, "route": "claude-code",
              "agent_id": "reviewer-security", "outcome": "ok", "failure": ""},
             {"event": "review_invalid", "ts": ts(80), "ticket_id": "T-1", "round": 0,
              "role": "security_reviewer", "model": SONNET, "attempt": 2,
              "reasons": [SECRET], "outcome": "incomplete", "response": {"x": SECRET}}]
    d = make_run(tmp_path, "run-judged", [(GLM, "ok", "")], extra=extra)
    assert model_evidence.record_run(d) == 3
    b = model_evidence.stats("glm-coding", GLM, "code", "routine")
    assert (b["completed"], b["accepted"], b["blocked"]) == (0, 0, 1), "one candidate, blocked once"
    r = model_evidence.stats("claude-code", SONNET, "deep", "routine")
    assert (r["completed"], r["invalid"]) == (1, 1)


# Each finished run counts once; an unfinished one is not counted until it ends; the store holds
# ids and numbers only, private to this computer.
def test_each_run_counts_once_and_the_store_holds_no_text(tmp_path):
    done = make_run(tmp_path, "run-done", [(GLM, "ok", "")] * 3)
    going = make_run(tmp_path, "run-going", [(GLM, "ok", "")], ended=False)
    assert model_evidence.record_run(going) == 0
    assert model_evidence.record_run(done) == 3
    assert model_evidence.record_run(done) == 0, "counted once"
    assert model_evidence.scan([tmp_path], budget_s=30)["recorded"] == 0
    s = model_evidence.stats("glm-coding", GLM, "code", "routine")
    assert (s["completed"], s["median_s"]) == (3, 7)
    path = model_evidence._path()
    text = path.read_text(encoding="utf-8")
    assert SECRET not in text and "secret_repo" not in text and "T-1" not in text
    assert "run-done" not in text and "builder" not in text.split("|")[0]
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert oct(path.stat().st_mode & 0o777) == "0o600"
    data = json.loads(text)
    ident = re.compile(r"^[a-z0-9][a-z0-9._/-]*$")
    for key, counts in data["rows"].items():
        assert all(ident.match(part) for part in key.split("|")), key
        assert all(isinstance(v, int) or (isinstance(v, list) and all(isinstance(x, int)
                                                                      for x in v))
                   for v in counts.values())
    assert all(re.fullmatch(r"[0-9a-f]{16}", m) for m in data["runs"])


# A damaged store reads as empty and nothing moves; it is never sent anywhere (no network use).
def test_a_damaged_store_reads_as_empty(tmp_path):
    p = model_evidence._path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not json", encoding="utf-8")
    assert model_evidence.load() == {"version": 1, "runs": [], "rows": {}, "host_runs": {}}
    assert model_evidence.nudge(pd.ORDERS["deep"], "deep", "hard") == pd.ORDERS["deep"]


# Refuses every network connection for each test (the evidence never leaves this computer);
# Unix sockets stay usable.
@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    import socket

    # Refuses any non-Unix socket connection: the evidence never leaves this computer.
    def refuse(sock, address, *a, **k):
        if sock.family != socket.AF_UNIX:
            raise AssertionError(f"network use: {address}")
        return real(sock, address, *a, **k)

    real = socket.socket.connect
    monkeypatch.setattr(socket.socket, "connect", refuse)
