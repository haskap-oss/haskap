# tests/ui/test_turned_off_words.py
# Purpose: Checks that Troubleshooting says a connection turned off in Model providers, and an
#   entry the API spending limit did not admit, as what they were: never as an expired sign-in,
#   refused credentials or a limit; and that a helper's move is listed once, in plain words.
# Used by: pytest (scripts/run_tests.py collects it).
# The records are synthetic, shaped as a run records them (harness.agents.chain, the billing
# record and the pause's checkpoint) when a Research helper's chain ran out on the Claude
# subscription turned off and a Kimi Platform backup the spending limit did not admit.

from __future__ import annotations

import json
from pathlib import Path

TS = "2026-10-21T01:31:16.31Z"
OFF = {"class": "unavailable", "kind": "route_unavailable", "code": "permitted",
       "label": "Turned off in Model providers.", "reset_at": None, "confirmed": True,
       "route_state": "not_permitted"}
SPEND = {"class": "unavailable", "kind": "constraint", "code": "spending",
         "label": "Your approved allowance for this run is used up.", "reset_at": None,
         "confirmed": True}
ENTRIES = [
    {"index": 0, "route": "claude-code", "model": "anthropic/claude-sonnet-5", "outcome": "skipped",
     "reason": OFF["label"], "cause": OFF, "problem": "not_permitted", "failed_checks": ["permitted"]},
    {"index": 1, "route": "kimi", "model": "kimi/kimi-k3", "outcome": "skipped",
     "reason": SPEND["label"], "cause": SPEND, "problem": "other", "failed_checks": ["spending"]}]
# The pause's failure as harness.agents.chain.exhausted recorded it before its code had a label.
FAILURE = {"code": "permitted", "confirmed": True, "detail": OFF["label"], "http_status": None,
           "kind": "auth_expired", "label": "Sign-in expired", "reset_at": None}
DETAIL = ("Research helper cannot continue (Claude subscription: turned off in Model providers; "
          "Kimi Platform API: not usable); no connection in Research helper's chain can be used")


# Writes `rows` as the run's audit.jsonl (after a run_start), `billing` as billing.jsonl and
# `checkpoint` as checkpoints/1.json.
def _run(run_dir: Path, rows: list[dict], billing: list[dict] = (), checkpoint: dict | None = None):
    (run_dir / "checkpoints").mkdir(parents=True)
    start = {"ts": "2026-10-21T01:31:07Z", "event": "run_start", "schema_version": 7,
             "run_id": run_dir.name, "root_run": run_dir.name, "mode": "balanced"}
    (run_dir / "audit.jsonl").write_text("".join(json.dumps({"run_id": run_dir.name, **r}) + "\n"
                                                 for r in [start, *rows]))
    (run_dir / "billing.jsonl").write_text("".join(json.dumps(b) + "\n" for b in billing))
    if checkpoint is not None:
        (run_dir / "checkpoints" / "1.json").write_text(json.dumps(checkpoint))


# Returns Troubleshooting's summary of the run, with the words a person reads.
def _summary(run_dir: Path) -> dict:
    from harness.ui import run_troubleshooting as ts

    return ts.build_run(run_dir)["summary"]


# A helper's chain ran out on a turned-off connection and a backup the spending limit did not
# admit: the chain's section says the run paused for those two reasons (no limit was among
# them), the problem names them, and no row says "Sign-in expired" or refused credentials.
def test_a_turned_off_connection_and_a_spending_refusal_are_said_as_they_were(tmp_path):
    run = tmp_path / "run-a"
    _run(run, [
        {"ts": TS, "event": "chain_exhausted", "agent_id": "research.helper",
         "profile": "research-helper", "role": "helper", "stage": "compare", "entries": ENTRIES,
         "action": "paused", "reset_at": None, "reason": "credentials", "ticket_id": "T-1",
         "builder_id": "rnd_compare.d1"},
        {"ts": TS, "event": "billing_transition", "billed_from": "plan", "billed_to": "paused",
         "reason": "credentials_refused", "role": "helper", "model": "anthropic/claude-sonnet-5",
         "policy": "chains", "allowance_usd": 40.0, "detail": DETAIL},
        {"ts": TS, "event": "budget_checkpoint", "ticket_id": "T-1", "round": 0, "stage": "compare",
         "checkpoint_id": "cp1-x", "path": "checkpoints/1.json", "detail": DETAIL},
        {"ts": TS, "event": "budget_exceeded", "ticket_id": "T-1", "stage": "compare",
         "detail": DETAIL, "round": 0},
        {"ts": TS, "event": "ticket_outcome", "ticket_id": "T-1", "status": "paused_limit",
         "rounds_used": 0}],
        billing=[{"at": 1792546276.31, "from": "plan", "to": "paused", "reason": "credentials_refused",
                  "role": "helper", "model": "anthropic/claude-sonnet-5", "route": "claude-code",
                  "policy": "chains", "detail": DETAIL, "failure": FAILURE}],
        checkpoint={"kind": "plan_limit", "reason": "credentials", "provider": "claude-code",
                    "model": "claude-sonnet-5", "role": "helper", "failure": FAILURE,
                    "chain": {"agent": "research.helper", "entries": ENTRIES, "limit": False}})
    s = _summary(run)
    [x] = s["chain_exhausted"]
    assert x["limit"] is False and x["action"] == "paused"
    assert x["left_plain"] == ("turned off in Model providers; your approved allowance for this "
                               "run is used up")
    [p] = [p for p in s["what_failed"] if p.get("source") == "chain_exhausted"]
    assert p["label"] == ("No connection in the agent's chain can be used now: turned off in Model "
                          "providers; your approved allowance for this run is used up"), p
    said = json.dumps({k: s[k] for k in ("transitions", "limits", "what_failed")})
    assert "Sign-in expired" not in said and "credentials were refused" not in said
    assert "credentials refused" not in said
    titles = [lim.get("title") for lim in s["limits"]]
    assert "Turned off in Model providers" in titles, titles


# A helper that moved from its turned-off primary to a backup is recorded by its chain and by the
# delegation: Troubleshooting lists the move once, with its checks, and says why in plain words.
def test_a_helpers_move_is_listed_once_in_plain_words(tmp_path):
    run = tmp_path / "run-b"
    _run(run, [
        {"ts": TS, "event": "chain_transition", "agent_id": "research.helper",
         "profile": "research-helper", "role": "helper", "stage": "compare", "from_index": 0,
         "from_route": "claude-code", "from_model": "anthropic/claude-sonnet-5", "to_index": 1,
         "to_route": "kimi", "to_model": "kimi/kimi-k3", "outcome": "switched", "cause": OFF,
         "constraints": {"permitted": {"ok": True, "applies": True, "reason": ""}},
         "allowance_admitted": True, "ticket_id": "T-1", "builder_id": "rnd_compare.d1"},
        {"ts": TS, "event": "delegation_routed", "node_id": "d1", "agent": "research.helper",
         "route": "kimi", "model": "kimi/kimi-k3", "reason": "route_unavailable",
         "in_chain": True, "position": 1}])
    s = _summary(run)
    moves = [t for t in s["transitions"] if t["kind"] in ("chain", "helper")]
    assert [t["title"] for t in moves] == ["Moved to the next connection"], moves
    assert "route unavailable" not in json.dumps(s["transitions"])
    assert moves[0]["why_plain"].startswith("the connection could not be used"), moves[0]
