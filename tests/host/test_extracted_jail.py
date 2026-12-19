# tests/host/test_extracted_jail.py
# Purpose: Checks, for real (bubblewrap, the installed mini-swe-agent entry), that a host
#   workflow's extracted node runs mini-swe-agent's extracted agent as its spec says in the
#   entry's own jail under the run's controls: its model requests go out through the run's
#   relay (to the scripted stand-in) with its extracted prompts and tool unmodified, its
#   refused command is stopped by Haskap's real risk check (recorded, not run, the model
#   told why), no command it runs sees the grant token's variables, its change is made in
#   the run's working copy, its trajectory is collected as
#   a typed output, its provenance is recorded (host_extracted) before its adapter_*
#   events, and its messages are exactly those of the reference executor given the same
#   script.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Template

from harness.entries import broker, install, registry
from harness.extract import agentspec, executor, fidelity, standin
from harness.host import extracted as hx
from harness.host import graph
from harness.host import workflow as hw
from harness.record import events
from harness.record.audit import AuditLog
from harness.runtime import socket_path
from tests.entries.test_run_entry import _bwrap_works
from tests.support import grant_probe

AGENT = "mini-swe-agent.solve"
# A risky form that goes to the safety model on the run's connection, which refuses it.
# (A download fed to a shell never reaches the model: it is refused by rule.)
REFUSED_COMMAND = "pip install http://example.invalid/tool.whl"
# Whether a command sees the variables the model client reads the grant token from (only
# whether: nothing of a value is printed).
GRANT_PROBE = ('for v in OPENAI_API_KEY ANTHROPIC_API_KEY; do '
               'eval "test -n \\"\\${$v+x}\\"" && echo "$v present" || echo "$v absent"; done')
SCRIPT = [
    {"bash": ["cat app.py"]},
    {"bash": [GRANT_PROBE + "; " + grant_probe.command()]},
    {"bash": [REFUSED_COMMAND]},
    {"bash": ["sed -i \"s/'hello'/'hello, world'/\" app.py && cat app.py"]},
    {"bash": ["printf 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\\ngreet fixed\\n'"]},
]
TASK = "Make greet() in app.py return 'hello, world'."


def _installed() -> bool:
    e = registry.get("mini-swe-agent")
    return e is not None and install.installed(e) is not None


pytestmark = [
    pytest.mark.skipif(not _bwrap_works(), reason="bubblewrap cannot start a sandbox here"),
    pytest.mark.skipif(not _installed(), reason="mini-swe-agent is not installed as pinned"),
]


class _RefusingShell(executor.LocalShell):
    """The reference executor's shell as the jail's checked one answers REFUSED_COMMAND,
    with the reason the run's risk check gave."""

    def __init__(self, reason: str, **kw) -> None:
        super().__init__(**kw)
        self.reason = reason

    def run(self, command, **kw):
        from harness.host import extracted_injail as inj

        if command == REFUSED_COMMAND:
            return {"output": inj.REFUSED.format(reason=self.reason),
                    "returncode": 1, "exception_info": inj.REFUSED_INFO}
        return super().run(command, **kw)


def test_the_extracted_agent_runs_in_its_entrys_jail_under_the_runs_controls(tmp_path,
                                                                             monkeypatch):
    from harness.runtime import proxy as proxy_mod

    # (The reference executor below runs here: its probe must see what the jail's does.)
    for v in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    root = Path(tempfile.mkdtemp(prefix="hxe-", dir=tmp_path))
    run_dir = root / "host-extracted"
    ws = run_dir / graph.HOST_DIR / "workspace"
    ws.mkdir(parents=True)
    (ws / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    audit = AuditLog(root, "host-extracted")
    b = broker.Broker(Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp")) / broker.SOCKET_NAME,
                      private_tmp=Path(socket_path.SHORT_DIR), writable=[run_dir]).start()
    monkeypatch.setenv(broker.SOCKET_ENV, str(b.path))
    # The run's safety model is asked on the run's own connection, through the run's proxy
    # (harness.runtime.risk_model.RunConnectionCaller). The proxy here is the stand-in, which
    # answers only the agent's script: the safety model's request gets no answer (503), and
    # the check fails closed.
    from harness.runtime import risk_model

    monkeypatch.setattr(risk_model, "_post", lambda *_a, **_k: (503, None))
    wf = hw.parse({"format": hw.FORMAT, "name": "extracted", "start": "fix",
                   "nodes": [{"id": "fix", "type": "extracted", "entry": "mini-swe-agent",
                              "agent": AGENT, "task": TASK, "settings": {"step_limit": 6}},
                             {"id": "bad", "type": "end", "outcome": "external_blocker"}],
                   "edges": [{"from": "fix", "to": "end", "when": ["completed"]},
                             {"from": "fix", "to": "bad"}]})
    minted: list[dict] = []
    try:
        with standin.StandIn(SCRIPT, "openai/gpt-x") as model:
            state = proxy_mod.ProxyState({}, generations={})
            mint = state.mint

            def spy(**kw):
                minted.append(kw)
                return mint(**kw)

            state.mint = spy
            proxy = SimpleNamespace(state=state, base_url=f"http://127.0.0.1:{model.port}")
            run = graph.HostRun(run_dir=run_dir, run_id="host-extracted", workflow=wf,
                                route="openai", model="openai/gpt-x", record=audit.record,
                                proxy=proxy, workspace=ws)
            status = graph.Host(run).start()
            requests = [r["body"] for r in model.requests]
    finally:
        b.stop()
    result = graph.Host(run).results()["fix"]
    assert status["outcome"] == "completed", (status, result)
    assert result["status"] == "completed" and result["shared"] is True
    # The change, made in the run's copy by the jailed command.
    assert (ws / "app.py").read_text(encoding="utf-8") == "def greet():\n    return 'hello, world'\n"
    # Its model requests went out on a grant of the run's proxy, the extracted prompts and
    # tool unmodified.
    assert len(requests) == len(SCRIPT)
    assert minted and minted[0]["entry_id"] == "mini-swe-agent" and minted[0]["rehost"] == ""
    # The refused command's safety check: one grant of its own on the run's connection.
    assert [m["entry_id"] for m in minted[1:]] == ["risk-checker:mini-swe-agent"]
    doc = agentspec.load(hx.find("mini-swe-agent", AGENT).path)
    meta = doc["metadata"]["haskap"]
    first = requests[0]["messages"]
    assert first[0] == {"role": "system",
                        "content": Template(meta["templates"]["system_template"]).render()}
    assert TASK in first[1]["content"] and "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in \
        first[1]["content"]
    assert requests[0]["tools"] == [doc["$referenced_components"]["bash"]["metadata"][
        "haskap"]["wire_schema"]]
    # The refused command: decided by Haskap's risk check, recorded, never run, the model told.
    checks = [json.loads(line) for line in (run_dir / "risk-checks.jsonl").read_text(encoding="utf-8")
              .splitlines()]
    blocked = [c["action"]["command"] for c in checks if c["decision"] != "allow"]
    assert blocked == [REFUSED_COMMAND], checks
    assert {c["agent"] for c in checks} == {"mini-swe-agent"}
    assert len(checks) == len(SCRIPT), checks
    # The grant token reached no command it ran.
    probed = requests[2]["messages"][-1]["content"]
    assert "OPENAI_API_KEY absent" in probed and "ANTHROPIC_API_KEY absent" in probed, probed
    # Nor anywhere else a command could look: every process's /proc environ, cmdline, memory.
    assert grant_probe.found(probed) == "none", probed
    told = requests[3]["messages"][-1]
    assert told["role"] == "tool" and "did not allow this command" in told["content"]
    # Typed outputs, credit and provenance.
    assert result["agent_outputs"] == {"exit_status": "Submitted",
                                       "submission": "greet fixed\n"}
    assert result["credit"]["prompts"] == "extracted, unmodified"
    assert result["credit"]["commit"] == "a83fcae82d2a08f0ee0c688f9d137b3566c097f8"
    traj_out = next(o for o in result["outputs"] if o["name"] == "trajectory")
    traj = json.loads((run_dir / traj_out["path"]).read_text(encoding="utf-8"))
    evs = events.parse_all(
        [events.RunStart(objective="o", ticket_path="", config="",
                         resumed_from="").to_record("host-extracted"), *audit.entries()])
    kinds = [type(e).__name__ for e in evs]
    assert kinds.index("HostExtracted") < kinds.index("AdapterStarted") \
        < kinds.index("AdapterFinished") < kinds.index("HostStep")
    prov = next(e for e in evs if isinstance(e, events.HostExtracted))
    assert prov.agent == AGENT and prov.licence == "MIT" and not prov.modified
    assert prov.staged["harness/extract/executor.py"] == hx._sha256(
        Path(executor.__file__).read_bytes())
    step = next(e for e in evs if isinstance(e, events.HostStep))
    assert step.node_type == "extracted" and step.outcome == "completed"
    # The same messages the reference executor gives for the same script.
    ref_ws = tmp_path / "ref"
    ref_ws.mkdir()
    (ref_ws / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    reason = next(c for c in checks if c["decision"] != "allow")["reason"]
    ref = executor.run(doc, standin.ScriptedModel(SCRIPT, "openai/gpt-x"), {"task": TASK},
                       ref_ws, settings={"step_limit": 6}, shell=_RefusingShell(reason),
                       process_env={})
    assert ref.exit_status == traj["info"]["exit_status"] == "Submitted"
    assert fidelity.normalize(traj["messages"]) == fidelity.normalize(ref.messages)
    assert (ref_ws / "app.py").read_text(encoding="utf-8") == (ws / "app.py").read_text(encoding="utf-8")
