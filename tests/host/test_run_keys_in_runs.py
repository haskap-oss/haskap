# tests/host/test_run_keys_in_runs.py
# Purpose: Checks the keys for runs in a host run (harness.host.graph with
#   harness.host.run_key_files), offline with the stand-in entries of tests/host/host_world.py:
#   the run's .env holds the keys it was given while its steps run, is never counted as its
#   change, and is gone once it ends; a step that works in the working copy may reach the keys'
#   services (run_entry's key_hosts), one with its own folder may not; and a change that writes
#   a key's value into the project fails Haskap's checks, naming the key, never its value.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

from harness.runtime import run_keys
from tests.host.host_world import FIXED, REVIEWER, TEST_COMMAND, TEST_ID, World, act
from tests.host.test_host_graph import CHECK, CODE, RESEARCH, _report, _wf

KEY = "sk-test-0123456789abcdefXYZ"


def _flow() -> dict:
    data = _wf([RESEARCH, CODE, CHECK],
               [{"from": "research", "to": "code"}, {"from": "code", "to": "check"},
                {"from": "check", "to": "end", "when": ["passed"]},
                {"from": "check", "to": "stuck"}])
    data["nodes"].append({"id": "stuck", "type": "end", "outcome": "external_blocker"})
    return data


def test_a_run_has_its_keys_in_env_while_it_runs_and_reaches_their_service(tmp_path,
                                                                            monkeypatch):
    run_keys.save("STRIPE_SECRET_KEY", KEY, "api.stripe.com")
    try:
        w = World(tmp_path, monkeypatch, git=True)
        seen = {}

        def code(_n):
            seen["env"] = (w.workspace / ".env").read_text()
            return act(workspace={"app.py": FIXED})
        w.script = {"researcher": _report, "claude-code": code}
        status = w.host(_flow(), tests=TEST_COMMAND, reviewers=(REVIEWER,),
                        fail_to_pass=(TEST_ID,), run_keys=("STRIPE_SECRET_KEY",)).start()
        assert status["status"] == "ended" and status["outcome"] == "completed", status
        assert seen["env"] == f"STRIPE_SECRET_KEY={KEY}\n"
        research, coding = w.calls[:2]
        assert "key_hosts" not in research["kw"]
        assert coding["kw"]["key_hosts"] == ("api.stripe.com",)
        assert not (w.workspace / ".env").exists()
        assert status["change_count"] == 1
    finally:
        run_keys.remove("STRIPE_SECRET_KEY")


def test_a_change_that_holds_a_key_s_value_fails_the_checks(tmp_path, monkeypatch):
    run_keys.save("STRIPE_SECRET_KEY", KEY, "api.stripe.com")
    try:
        w = World(tmp_path, monkeypatch, git=True)
        leaked = FIXED + f"STRIPE = '{KEY}'\n"
        w.script = {"researcher": _report,
                    "claude-code": lambda _n: act(workspace={"app.py": leaked})}
        status = w.host(_flow(), tests=TEST_COMMAND, reviewers=(REVIEWER,),
                        fail_to_pass=(TEST_ID,), run_keys=("STRIPE_SECRET_KEY",)).start()
        assert status["outcome"] != "completed", status
        assert all(KEY not in r["task"] for r in w.reviews())
        gate = next(e for e in w.audit.entries() if e.get("event") == "gate")
        assert "required_check:secrets_scan" in gate["failures"]
        said = next(f["detail"] for f in gate["findings"]
                    if f["check"] == "required_check:secrets_scan")
        assert "the value of your key STRIPE_SECRET_KEY" in said and KEY not in said
    finally:
        run_keys.remove("STRIPE_SECRET_KEY")


def test_a_key_a_step_printed_reaches_the_run_page_as_redacted(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from harness.ui import host_runs
    from harness.ui.server import UIState

    # A value no secret shape matches: only the saved key's exact value can remove it.
    plain = "kettle-harbor-meadow-4417"
    run_keys.save("DATA_SOURCE_TOKEN", plain, "data.example.com")
    try:
        printed = {"events": [{"id": "steps:0", "kind": "command", "text": f"cat .env\nDATA_SOURCE_TOKEN={plain}",
                               "detail": {"output": f"token is {plain}"}}],
                   "next": "steps:1", "more": False}
        monkeypatch.setattr(host_runs, "live", lambda *_: (200, printed))
        monkeypatch.setattr(host_runs, "view", lambda _s, _rid: (200, {"run_id": "r1", "summary": plain}))
        sent = []
        handler = SimpleNamespace(
            state=SimpleNamespace(page_cleaned=lambda p, **kw: UIState.page_cleaned(None, p, **kw),
                                  page_cleaner=UIState.page_cleaner),
            _session_header=lambda: "", _json=lambda status, body: sent.append((status, body)),
            _send=lambda status, text, _type: sent.append((status, json.loads(text))))
        assert host_runs.get(handler, "/api/entry-runs/r1/live", {"after": [""]})
        assert host_runs.get(handler, "/api/entry-runs/r1", {})
        (s1, live), (s2, page) = sent
        assert (s1, s2) == (200, 200)
        assert plain not in repr(live) and plain not in repr(page)
        assert "redacted" in live["events"][0]["detail"]["output"]
        assert live["next"] == "steps:1" and live["events"][0]["id"] == "steps:0"
        # The older part of what a long run did, which is written as text at once.
        (tmp_path / "risk-checks.jsonl").write_text(json.dumps(
            {"ts": "2026-11-18T10:00:00Z", "agent": "x", "decision": "allow", "action": {"command": f"echo {plain}"}}) + "\n")
        monkeypatch.setattr(host_runs, "run_dir", lambda _s, _rid: tmp_path)
        assert host_runs.get(handler, "/api/entry-runs/r1/live", {"before": ["risk.1~0"]})
        status, older = sent[2]
        assert status == 200 and [e["command"] for e in older["events"]] == ["echo [redacted known secret]"], older
    finally:
        run_keys.remove("DATA_SOURCE_TOKEN")
