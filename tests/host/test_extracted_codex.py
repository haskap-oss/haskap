# tests/host/test_extracted_codex.py
# Purpose: Codex CLI's extracted agent (codex.change, extracted through the wire) as a host
#   workflow step. Offline: the host offers it and keeps every setting Haskap's; its launch
#   (the Codex entry's own plan, the system's python3, the reference executor of a
#   Responses agent and its three libraries staged unchanged, its record folder, Haskap's Pillow
#   for its images, the grant
#   token only in the variable the entry's key is read from); the commands' environment as
#   Codex's default policy passes it (never the token); and the in-jail streaming client,
#   which must read every kind of answer the Responses stand-in streams exactly as the
#   in-process stand-in gives it (the server's Retry-After too); and that no command Codex
#   runs, original or extracted, sees its grant token. For real (bubblewrap, the pinned Codex installed): a host
#   workflow's extracted node runs it in Codex's own jail under the run's controls (a grant
#   minted for Codex and revoked at the end, Haskap's real risk check refusing a risky
#   command that never runs and whose refusal the model is told, the change made in the
#   run's copy, the summary output and typed outputs, its credit to Codex's pinned commit
#   and its provenance recorded before its adapter events), every request it sends the same
#   as the reference executor's for the same script; and the whole fidelity suite with the
#   extracted agent run as the host runs it, in its jail, against the original.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared import model_env
from harness.entries import broker, registry, remote, remote_agent
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.extract import (
    agentspec,
    clone,
    fidelity,
    images,
    responses_agent,
    responses_standin,
    wire,
)
from harness.haskap_agents import catalog_view
from harness.host import extracted as hx
from harness.host import extracted_injail as inj
from harness.host import graph
from harness.host import workflow as hw
from harness.paths import harness_root
from harness.record import events
from harness.record.audit import AuditLog
from harness.runtime import socket_path

AGENT = "codex.change"
TASK = "Make greet() in app.py return 'hello, world'."
# A risky form that goes to the safety model on the run's connection, which refuses it.
# (A download fed to a shell never reaches the model: it is refused by rule.)
REFUSED_COMMAND = "pip install http://example.invalid/tool.whl"
PATCH = ("*** Begin Patch\n*** Update File: app.py\n@@\n def greet():\n"
         "-    return 'hello'\n+    return 'hello, world'\n*** End Patch\n")
SCRIPT = [
    {"exec": ["cat app.py"]},
    {"exec": [REFUSED_COMMAND]},
    {"custom": [{"name": "apply_patch", "input": PATCH}]},
    {"say": "greet now returns 'hello, world'."},
]


def _codex_ready() -> bool:
    from harness.entries import install
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("codex")
    return (e is not None and install.installed(e) is not None
            and toolchains.codex() is not None and _bwrap_works())


jailed = pytest.mark.skipif(not _codex_ready(),
                            reason="Codex is not installed as pinned here, or no sandbox")


# ------------------------------------------------------------------ offline

def test_the_host_offers_codexs_extracted_agent_and_keeps_its_settings():
    agent = hx.find("codex", AGENT)
    assert hx.is_responses(agent) and hx.problem(agent) == ""
    rows = {r["id"]: r for r in catalog_view.extracted_agents()}
    assert rows[AGENT]["runs_on_host"] == "yes"
    node = {"id": "fix", "type": "extracted", "entry": "codex", "agent": AGENT, "task": TASK}
    wf = hw.parse({"format": hw.FORMAT, "name": "t", "start": "fix", "nodes": [node],
                   "edges": [{"from": "fix", "to": "end"}]})
    assert catalog_view.workflow_problems(wf) == []
    # Its model is the node's; its home, shell, hooks and pinned programs the entry's.
    for name in ("model", "hooks", "apply_patch_program", "codex_home", "command_env"):
        assert "is Haskap's" in "; ".join(hx.settings_problems(agent, {name: "x"})), name
    c = hx.credit(agent)
    assert c["commit"] == agent.entry.manifest.pin == "ccf9be8cc458bd6b8336fe84d68d8893f2691a5e"
    assert c["tag"] == "rust-v0.171.0" and c["licence"] == "Apache-2.0"
    assert c["prompts"] == "extracted, unmodified" and "responses_agent" in c["run_by"]
    # A protocol the host does not run is still refused.
    other = hx.Agent(entry=agent.entry, id="x", path=agent.path,
                     doc={**agent.doc, "metadata": {"haskap": {**agent.meta,
                                                               "protocol": "acp"}}},
                     sha256=agent.sha256, report=agent.report)
    assert "speaks acp" in hx.problem(other)


def _ctx(tmp_path: Path, model: str = "openai/gpt-5.5") -> RunContext:
    e = registry.get("codex")
    folder = tmp_path / "node"
    for d in ("workspace", "outputs", "scratch", "inputs"):
        (folder / d).mkdir(parents=True)
    (folder / "inputs" / "task.md").write_text(TASK, encoding="utf-8")
    point = next(p for p in e.manifest.entry_points if p.id == "change")
    return RunContext(entry=e, entry_point=point, install_dir=tmp_path / "inst",
                      workspace=folder / "workspace", outputs_dir=folder / "outputs",
                      scratch=folder / "scratch", inputs={"task": folder / "inputs" / "task.md"},
                      connection="api_key", model=model, proxy_port=18080,
                      proxy_token="hx-" + "a" * 32, risk_socket="/run/haskap-risk.sock")


@pytest.mark.skipif(not _codex_ready(), reason="the pinned Codex is not installed here")
def test_the_runner_launches_codexs_own_plan_on_the_system_python(tmp_path):
    from harness.runtime import toolchains

    ctx = _ctx(tmp_path)
    agent = hx.find("codex", AGENT)
    own = entry_run.load_runner(ctx.entry).prepare_headless(ctx)
    plan = hx.Runner(agent).prepare(ctx)
    folder = tmp_path / "node"
    staged = folder / hx.STAGED
    # (On Windows by the name its jail runs Haskap's own interpreter for.)
    python = "/usr/bin/python3" if sys.platform == "win32" else broker._system_python()
    assert plan.argv == (python, "-I", str(staged / hx.MAIN_NAME), str(staged))
    # Codex's own environment (the grant token in its key variable only), working directory
    # and binds, plus the staged folder and the in-jail helpers read-only and the record
    # folder writable.
    # (On Windows also the proxy's address, which the staged request names by its variable.)
    own_env = {**own.env, **({hx.BASE_ENV: model_env.base_url(ctx)}
                             if sys.platform == "win32" else {})}
    assert plan.env == own_env and plan.chdir == own.chdir
    assert [k for k, v in plan.env.items() if v == ctx.proxy_token] == ["HASKAP_CODEX_GRANT"]
    assert set(own.ro) <= set(plan.ro) and staged in plan.ro
    assert set(plan.rw) == {*own.rw, folder / hx.RECORD}
    root = harness_root()
    for rel in (*hx.RUNTIME_FILES, *hx.RESPONSES_FILES):
        assert (staged / rel).read_bytes() == (root / rel).read_bytes()
    assert (staged / hx.MAIN_NAME).read_bytes() == hx.MAIN.read_bytes()
    assert (staged / "spec.json").read_bytes() == agent.path.read_bytes()
    import jinja2

    assert (staged / "lib" / "jinja2" / "__init__.py").read_bytes() == \
        Path(jinja2.__file__).read_bytes()
    assert not list(staged.rglob("*.so")) and not list(staged.rglob("__pycache__"))
    assert hx.staged_hashes(agent) == {p.relative_to(staged).as_posix(): hx._sha256(
        p.read_bytes()) for p in staged.rglob("*") if p.is_file() and p.name != "request.json"}
    req = json.loads((staged / "request.json").read_text(encoding="utf-8"))
    binary = toolchains.codex()["binary"]
    assert req["inputs"] == {"task": TASK}
    assert req["settings"] == {"model": "openai/gpt-5.5", "cwd": str(ctx.workspace),
                               "codex_home": own.env["CODEX_HOME"],
                               "apply_patch_program": str(binary),
                               "code_mode_host_program": str(binary.with_name(
                                   "codex-code-mode-host" + binary.suffix)),
                               # (Images: Haskap's interpreter with its Pillow, to be read.)
                               "image_program": images.program(
                                   staged / "harness/extract/images.py")[0]}
    assert set(images.program(staged)[1]) <= set(plan.ro)
    assert req["client"] == {"kind": "responses", "url": hx._base(ctx) + "/responses",
                             "key_env": "HASKAP_CODEX_GRANT"}
    assert req["last_message"] == str(ctx.outputs_dir / "last_message.md")
    assert req["trajectory"] == str(folder / hx.RECORD / hx.RECORD_FILE)
    with pytest.raises(ValueError, match="Haskap's"):
        hx.Runner(agent, {"model": "openai/gpt-x"}).prepare(ctx)


def test_commands_inherit_the_jails_environment_as_codex_passes_it_never_the_grant():
    from adapters.codex_adapter import runner as codex

    agent = hx.find("codex", AGENT)
    policy = agent.doc["metadata"]["haskap"]["tools_runtime"]["unified_exec"]["env_policy"]
    # Codex under the adapter's settings: everything (its default *KEY*/*SECRET*/*TOKEN*
    # exclusion is not applied: ignore_default_excludes defaults to true), but the grant's
    # variable, which the adapter excludes by name.
    assert policy["ignore_default_excludes"] is True
    # (On Windows its MCP servers' values too, which the extracted agent's own program leaves out.)
    assert policy["exclude"] == [codex.KEY_ENV] == [
        n for n in codex.COMMAND_ENV_EXCLUDE if n != "HASKAP_MCP_*"]
    env = {"PATH": "/usr/bin:/bin", "HOME": "/s", codex.KEY_ENV: "hx-secret",
           "HASKAP_RISK_SOCKET": "/run/r.sock", "my_token": "t", "A_SECRET_B": "s",
           "LANG": "C.UTF-8"}
    want = {k: v for k, v in env.items() if k != codex.KEY_ENV}
    assert inj.command_env(env, policy, (codex.KEY_ENV,)) == want
    # The variable the model client reads the token from is left out whatever the spec says,
    # and the executor applies the spec's policy whatever the host passes it.
    assert inj.command_env(env, {"ignore_default_excludes": True}, (codex.KEY_ENV,)) == want
    assert responses_agent.env_policy(env, policy) == want
    # Its launch tells the real Codex the same (its shell environment policy's exclude).
    assert codex.command_env_exclude() == \
        f"shell_environment_policy.exclude={json.dumps(list(codex.COMMAND_ENV_EXCLUDE))}"


def test_the_in_jail_client_reads_every_answer_as_the_stand_in_gives_it():
    script = [
        {"say": "hi", "think": True, "usage": {"input_tokens": 7, "output_tokens": 3}},
        {"exec": ["ls"], "custom": [{"name": "apply_patch", "input": "x"}]},
        {"say": "partial", "fault": "cut"},
        {"fail": {"code": "rate_limit_exceeded", "message": "slow"}},
        {"incomplete": "max_output_tokens"},
        {"status": 500, "error": {"message": "boom", "type": "server_error"}},
        {"status": 429, "error": {"code": "rate_limit_exceeded"}},
        # The server's advice: a Retry-After header, and a failed stream's error.headers.
        {"status": 429, "headers": {"retry-after": "5"}, "error": {"message": "wait"}},
        {"fail": {"code": "server_is_overloaded", "headers": {"retry-after": "2"}}},
    ]
    body = {"model": "gpt-5.5", "input": [], "stream": True}
    headers = {"accept": "text/event-stream", "content-type": "application/json",
               "originator": "codex_exec"}
    want = responses_standin.ScriptedResponses(script)
    with responses_standin.ResponsesStandIn(script) as stand:
        client = inj.ResponsesClient(responses_standin.Reply,
                                     url=f"http://127.0.0.1:{stand.port}/v1/responses",
                                     token="hx-token")
        for _ in script:
            got, ref = client.request(body, headers), want.request(body, headers)
            assert (got.status, got.items, got.completed, got.failed, got.incomplete) == \
                (ref.status, ref.items, ref.completed, ref.failed, ref.incomplete)
            if ref.status == 200 and ref.completed:
                assert {k: got.usage[k] for k in ("input_tokens", "output_tokens")} == \
                    ref.usage
            if ref.status != 200:
                assert got.error == ref.error
            assert responses_standin.retry_after(got) == responses_standin.retry_after(ref)
        sent = stand.requests
    assert [r["body"] for r in sent] == [body] * len(script)
    assert all(r["headers"][k] == v for r in sent for k, v in headers.items())
    assert client.sent == len(script)
    # Nobody listening: no answer, which the spec's transport policy re-sends.
    closed = inj.ResponsesClient(responses_standin.Reply, url="http://127.0.0.1:9/responses",
                                 token="t")
    assert closed.request(body, headers).status == inj.NO_ANSWER


def test_without_the_command_check_the_agent_does_not_start(tmp_path, monkeypatch):
    agent = hx.find("codex", AGENT)
    staged = tmp_path / "agent"
    hx.stage(staged, agent)
    shared = harness_root() / "adapters" / "_shared" / "injail"
    req = {"inputs": {"task": TASK}, "settings": {"model": "openai/gpt-5.5",
                                                  "cwd": str(tmp_path)},
           "client": {"kind": "responses", "url": "http://127.0.0.1:9/responses",
                      "key_env": "HASKAP_CODEX_GRANT"},
           "trajectory": str(tmp_path / "t.json"), "last_message": "", "shared": str(shared),
           "credit": {}}
    monkeypatch.delenv("HASKAP_RISK_SOCKET", raising=False)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    assert inj.main_responses(staged, req) == 2
    assert not (tmp_path / "t.json").exists()


# ------------------------------------------------------------------ for real

@jailed
def test_no_command_codex_runs_sees_its_grant_original_or_extracted(tmp_path):
    from adapters.codex_adapter import runner as codex
    from tests.support import grant_probe

    # Its own variable, then every place a program in the jail could find the token: every
    # process's /proc environ, cmdline and memory, and its own environment. And it still
    # works: a command runs and reads its files, and its requests reach the proxy.
    # (On Windows in PowerShell, the shell Codex has there.)
    commands = (["'[' + $(if ($env:%s) {$env:%s} else {'none'}) + ']'" % ((codex.KEY_ENV,) * 2),
                 grant_probe.command(powershell=True), "'kept' > k.txt; cat k.txt"]
                if sys.platform == "win32" else
                ['echo "[${' + codex.KEY_ENV + ':-none}]"', grant_probe.command(),
                 "printf 'kept\\n' > k.txt && cat k.txt"])
    script = [*({"exec": [c]} for c in commands), {"say": "Done."}]
    o = wire.run_original("codex", "change", "openai/gpt-5.5", script, "Show it.",
                          tmp_path / "original")
    e = wire.run_extracted_jailed(hx.find("codex", AGENT), "openai/gpt-5.5", script,
                                  "Show it.", tmp_path / "extracted")
    for name, run in (("original", o), ("extracted", e)):
        assert run.status == "completed", (name, run.detail)
        outs = [i["output"] for i in run.requests[-1]["body"]["input"]
                if i.get("type") == "function_call_output"]
        assert "[none]" in outs[0] and "hx-" not in outs[0], (name, outs[0])
        assert grant_probe.found(outs[1]) == "none", (name, outs[1])
        assert "kept" in outs[2] and len(run.requests) == 4, (name, outs[2])


@jailed
def test_codexs_extracted_agent_runs_in_its_entrys_jail_under_the_runs_controls(tmp_path,
                                                                                monkeypatch):
    from harness.runtime import proxy as proxy_mod

    root = Path(tempfile.mkdtemp(prefix="hxc-", dir=tmp_path))
    run_dir = root / "host-codex"
    ws = run_dir / graph.HOST_DIR / "workspace"
    ws.mkdir(parents=True)
    (ws / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    audit = AuditLog(root, "host-codex")
    b = broker.Broker(Path(tempfile.mkdtemp(prefix="hxb-", dir="/tmp")) / broker.SOCKET_NAME,
                      private_tmp=Path(socket_path.SHORT_DIR), writable=[run_dir]).start()
    monkeypatch.setenv(broker.SOCKET_ENV, str(b.path))
    wf = hw.parse({"format": hw.FORMAT, "name": "codex-extracted", "start": "fix",
                   "nodes": [{"id": "fix", "type": "extracted", "entry": "codex",
                              "agent": AGENT, "task": TASK},
                             {"id": "bad", "type": "end", "outcome": "external_blocker"}],
                   "edges": [{"from": "fix", "to": "end", "when": ["completed"]},
                             {"from": "fix", "to": "bad"}]})
    minted: list[dict] = []
    revoked: list[str] = []
    try:
        with responses_standin.ResponsesStandIn(SCRIPT) as model:
            state = proxy_mod.ProxyState({}, generations={})
            mint, revoke = state.mint, state.revoke

            def spy_mint(**kw):
                token, gid = mint(**kw)
                minted.append({**kw, "grant_id": gid})
                return token, gid

            def spy_revoke(**kw):
                revoked.append(kw.get("grant_id", ""))
                return revoke(**kw)

            state.mint, state.revoke = spy_mint, spy_revoke
            proxy = SimpleNamespace(state=state, base_url=f"http://127.0.0.1:{model.port}")
            run = graph.HostRun(run_dir=run_dir, run_id="host-codex", workflow=wf,
                                route="openai", model="openai/gpt-5.5", record=audit.record,
                                proxy=proxy, workspace=ws)
            status = graph.Host(run).start()
            requests = list(model.requests)
    finally:
        b.stop()
    result = graph.Host(run).results()["fix"]
    assert status["outcome"] == "completed", (status, result)
    assert result["status"] == "completed" and result["shared"] is True
    # The change, made in the run's copy by the pinned binary's apply_patch in the jail.
    assert (ws / "app.py").read_text(encoding="utf-8") == "def greet():\n    return 'hello, world'\n"
    # Its requests went out on a grant of the run's proxy minted for Codex (not re-hosted),
    # revoked when it ended.
    assert len(requests) == len(SCRIPT)
    # The refused command's safety check: one short grant of its own, on the run's connection
    # (harness.runtime.risk_model.RunConnectionCaller), ended once it was asked.
    # (Its web tools' grant, for Haskap's search and pages, is minted beside them and revoked
    # too.)
    web = [m for m in minted if m.get("adapter") == "haskap-search"]
    assert [m["entry_id"] for m in web] == ["codex"] and web[0]["grant_id"] in revoked
    minted = [m for m in minted if m not in web]
    assert [(m["entry_id"], m["rehost"]) for m in minted] == [("codex", ""),
                                                             ("risk-checker:codex", "")]
    assert minted[0]["grant_id"] in revoked
    assert minted[1]["role"] == "risk-checker"
    ended = [e for e in audit.entries() if e.get("event") == "adapter_grant_revoked"
             and e.get("use") == "safety_check"]
    assert [e["grant_id"] for e in ended] == [minted[1]["grant_id"]]
    # The refused command: decided by Haskap's real risk check (through the PreToolUse
    # hook), recorded, never run, the model told why.
    checks = [json.loads(line) for line in (run_dir / "risk-checks.jsonl").read_text(encoding="utf-8")
              .splitlines()]
    assert [c["action"]["command"] for c in checks] == ["cat app.py", REFUSED_COMMAND]
    assert [c["decision"] == "allow" for c in checks] == [True, False], checks
    assert {c["agent"] for c in checks} == {"codex"}
    told = requests[2]["body"]["input"][-1]
    assert told["type"] == "function_call_output" and \
        "Haskap's safety check did not allow this command" in told["output"]
    # The summary output (as Codex's -o writes it), typed outputs, credit, provenance.
    summary = next(o for o in result["outputs"] if o["name"] == "summary")
    assert (run_dir / summary["path"]).read_text(encoding="utf-8") == SCRIPT[-1]["say"]
    assert result["agent_outputs"] == {"exit_status": "completed", "summary": SCRIPT[-1]["say"]}
    assert result["credit"]["commit"] == "ccf9be8cc458bd6b8336fe84d68d8893f2691a5e"
    assert result["credit"]["tag"] == "rust-v0.171.0"
    assert result["credit"]["prompts"] == "extracted, unmodified"
    evs = events.parse_all(
        [events.RunStart(objective="o", ticket_path="", config="",
                         resumed_from="").to_record("host-codex"), *audit.entries()])
    kinds = [type(e).__name__ for e in evs]
    assert kinds.index("HostExtracted") < kinds.index("AdapterStarted") \
        < kinds.index("AdapterFinished") < kinds.index("HostStep")
    prov = next(e for e in evs if isinstance(e, events.HostExtracted))
    assert prov.agent == AGENT and prov.licence == "Apache-2.0" and not prov.modified
    assert prov.staged["harness/extract/responses_agent.py"] == hx._sha256(
        Path(responses_agent.__file__).read_bytes())
    started = next(e for e in evs if isinstance(e, events.AdapterStarted))
    assert started.entry_id == "codex" and started.commit == prov.commit
    # Every request the same as the reference executor's for the same script and refusal.
    reason = next(c for c in checks if c["decision"] != "allow")["reason"]
    folder = next((run_dir / graph.HOST_DIR / "nodes").iterdir())
    traj = json.loads((folder / hx.RECORD / hx.RECORD_FILE).read_text(encoding="utf-8"))
    assert traj["info"]["exit_status"] == "completed" and traj["info"]["requests"] == 4
    ref_ws = tmp_path / "ref"
    ref_ws.mkdir()
    (ref_ws / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    ref = responses_standin.ScriptedResponses(SCRIPT)
    server = wire.RiskServer(wire.Refusal(contains=REFUSED_COMMAND, reason=reason),
                             Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp")))
    from harness.runtime import toolchains

    binary = toolchains.codex()["binary"]
    home = folder / "scratch" / "codex-home"
    try:
        r = responses_agent.run(
            agentspec.load(hx.find("codex", AGENT).path), ref, {"task": TASK},
            hook_env={"HASKAP_RISK_SOCKET": server.path},
            settings={"model": "openai/gpt-5.5", "cwd": str(ref_ws), "codex_home": str(home),
                      "apply_patch_program": str(binary)})
    finally:
        server.close()
    assert r.exit_status == "completed"
    mine = wire.normalize(requests, {str(home): "<home>", str(ws): "<cwd>"})
    theirs = wire.normalize(ref.requests, {str(home): "<home>", str(ref_ws): "<cwd>"})
    assert mine == theirs
    assert [[bp, arm, n] for (bp, arm), n in sorted(r.decisions.items())] == \
        traj["info"]["decisions"]
    assert (ref_ws / "app.py").read_text(encoding="utf-8") == (ws / "app.py").read_text(encoding="utf-8")


# On a machine (this computer standing in for one, tests/entries/test_remote_entry.py): its jail
# there reads nothing but what was sent, so an image scaled there was scaled by the interpreter
# and Pillow the machine was sent.
@jailed
def test_an_image_is_scaled_on_a_machine_as_codex_scales_it(tmp_path, monkeypatch):
    transport = remote.LocalTransport()
    why = remote.Machine(transport).sandbox_problem()
    if why:
        pytest.skip(f"Haskap refuses this computer as a machine: {why}")
    monkeypatch.setattr("harness.machines.placement.any_ready", lambda: "")
    files = {"large.jpg": {"image": "JPEG", "size": [4000, 3000]},
             "wide.png": {"image": "PNG", "size": [7000, 100]}}
    script = [{"calls": [{"name": "view_image", "arguments": {"path": name}} for name in files]},
              {"say": "Seen."}]
    root = Path(tempfile.mkdtemp(prefix="hxr-", dir=socket_path.SHORT_DIR))
    try:
        run = wire.run_extracted_jailed(hx.find("codex", AGENT), "openai/gpt-5.5", script, TASK,
                                        tmp_path / "run", files=files, machine=(transport, root))
        kept = {p.name for p in (root / "trees").iterdir()}
    finally:
        shutil.rmtree(root, ignore_errors=True)
    assert run.status == "completed", run.detail
    shown = [i["output"][0] for i in run.requests[-1]["body"]["input"]
             if i.get("type") == "function_call_output"]
    assert [images.size_of(images.from_data_url(i["image_url"])) for i in shown] == [
        (3669, 2752), (6000, 86)]
    # Kept there under their digests, for the next run.
    assert {remote_agent.tree_digest(p) for p in images.program(Path())[1]} <= kept


@pytest.mark.slow
@jailed
def test_the_fidelity_suite_agrees_with_the_extracted_agent_run_in_its_jail(tmp_path):
    cfg = clone.load_config("codex")
    report = fidelity.run_wire_suite(cfg, tmp_path, in_jail=True)
    failing = {c.case: c.problems for c in report.cases if not c.ok}
    assert failing == {}
    assert report.coverage.missing == [] and report.taken == report.reachable
    assert clone.upstream_untouched(cfg) == ""
