# tests/subscriptions/test_glm_coding_runtime.py
# Purpose: Checks the GLM Coding Plan's runtime boundary: the pinned Claude Code,
#   unmodified, in its own sandbox, configured as Z.ai documents it, against a local
#   stand-in for Z.ai's Anthropic-compatible coding endpoint
#   (tests/support/zai_coding_world.py) that records every request.
# Used by: pytest (scripts/run_tests.py collects it).
# What is checked is what crosses the boundary and what Claude Code reports, not what a
# model would do: a role's turn on the plan with a Haskap tool call and a structured
# answer; that the Z.ai key reaches Claude Code's process and nothing else; that the
# Anthropic connection is neither handed to the plan's Claude Code nor changed, and no
# Anthropic host is asked; and
# that each way Z.ai refuses a request ends a turn as what it is (by Z.ai's business
# code, which Claude Code prints only in its debug log), is retried within its bounds or
# pauses the run, never starts API spending, and never counts a cut stream as an answer.

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path

import pytest

from harness.agents import chain
from harness.models import Role
from harness.subscription import classify, glm_coding, plan_role
from harness.subscription import claude_code as cc
from harness.subscription import claude_runtime as cr
from tests.support import delegation_world as dw
from tests.support import glm_coding_fixture as fixture
from tests.support.claude_standin import (
    ClaudeWorld,
    acted,
    answer_schema,
    minimal,
    text_of,
)
from tests.support.glm_coding_fixture import (
    SCHEMA,
    Tools,
    Watch,
    needs_claude,
    tools_socket,
)

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay  # noqa: F401
from tests.support.zai_coding_world import (
    KEY,
    MESSAGES,
    limit,
    refusal,
)

pytestmark = [pytest.mark.toolchain, needs_claude()]
glm = fixture.glm  # the stand-in Z.ai coding endpoint and its saved key (tests/support/glm_coding_fixture.py)
NS = "mcp__haskap__"
# A builder's tools (its profile's developer, document, data and chart tools included) and the
# structured answer.
BUILDER_TOOLS = {NS + t for t in ("terminal", "file_editor", "inspect_archive", "task_tracker",
                                  "run_tests", "code_search", "git_history",
                                  *dw.builder_document_tools())} | {"StructuredOutput"}
SECRET =KEY.split(".")[-1]
RETRIES = int(cr.GLM_MAX_RETRIES)


# Stand-in Z.ai reply for a builder: one shell command through Haskap's terminal, then
# its report; other schemas get a minimal answer.
def builder_answers(body: dict, n: int):
    schema = answer_schema(body)
    if "implemented" not in set(schema.get("properties") or {}):
        return {"structured": minimal(schema)}
    if not acted(body):
        return {"tool": NS + "terminal", "input": {"command": "echo built > out.txt"}}
    return {"structured": minimal(schema, value={
        "implemented": True, "what_changed": "wrote out.txt", "test_added": "none"})}


# ------------------------------------------------------------------ a role's turn

# Checks that a builder turn runs Haskap's terminal and answers, that every request goes
# to api.z.ai with the plan's key, model and Haskap's tools only, and that the evidence,
# local usage count, session and record pass the post-run check.
def test_a_role_turn_completes_with_a_haskap_tool_call_and_a_structured_answer(glm):
    glm.world.reply = builder_answers
    result, conv = glm.role()
    assert result is not None and result.implemented
    assert (glm.tmp / "ws" / "out.txt").read_text().strip() == "built", "the tool ran, in Haskap's"
    w = glm.world
    reqs = w.messages_requests()
    assert len(reqs) == 2 and conv.usage["requests"] == 2, "the call, and the one after its result"
    for r in reqs:
        assert (r["host"], r["path"].split("?")[0], r["method"]) == ("api.z.ai", MESSAGES, "POST")
        assert r["auth"] == "bearer" and r["key_ok"] and r["key"] == KEY[:6]
        assert r["model"] == "glm-5.3", "the plan's model id: the [1m] suffix is Claude Code's own"
        assert (r["thinking"] or {}).get("type") != "disabled", "Z.ai: reasoning is always on"
        assert r["user_agent"].startswith("claude-cli/" + cc.pinned_version()), r["user_agent"]
        assert set(r["tools"]) == BUILDER_TOOLS, "Haskap's tools for a builder, and none of Claude Code's own"
    assert w.hosts() == {"api.z.ai"} and w.paths() == {MESSAGES}
    assert w.foreign == [] and w.count("unauthorized") == 0 and w.count("ok") == 2
    ev = conv.runtime
    assert ev["runtime"] == "glm-coding" and ev["endpoint"] == "https://api.z.ai/api/anthropic"
    assert ev["network"] == "allow-list" and ev["allowed_hosts"] == ["api.z.ai"]
    assert ev["api_key_source"] == "none" and ev["anthropic_credential_in_use"] is False
    assert ev["cli_version"] == cc.pinned_version() == ev["cli_version_reported"]
    assert set(ev["tools_offered"]) == BUILDER_TOOLS
    assert ev["mcp_servers"] == {"haskap": "connected"} and ev["subagents_spawned"] == 0
    assert ev["config_dir"] == str(glm.home / "config") and ev["standin"] is True
    assert ev["estimated_cost_usd"] is None, "Claude Code's Anthropic-rate estimate is not Z.ai's"
    assert ev["model"] == "glm-5.3[1m]"
    # Local usage: Haskap's own count of what its runs sent through the plan.
    from harness.providers import usage_windows

    counts = {w["id"]: w for w in usage_windows.local_count("glm-coding")["windows"]}
    assert counts["5h"]["requests"] == 2 == counts["7d"]["requests"]
    assert counts["5h"]["input_tokens"] > 0 and counts["5h"]["without_usage"] == 0
    acc = glm_coding.account()
    assert acc["state"] == "connected" and acc["connected_at"], "a completed turn dates the connection"
    # The call's record, and its evidence held to the post-run check.
    from harness.decide.postrun import glm_evidence_problems

    rec = json.loads(next((glm.tmp / "store").rglob("plan.json")).read_text())
    assert rec["provider"] == "glm-coding" and rec["status"] == "completed"
    assert rec["thread_id"] == conv.thread_id and ev["session"] == conv.thread_id
    assert list((glm.home / "config").glob(f"projects/*/{conv.thread_id}.jsonl")), (
        "the session is Claude Code's own, in the plan's own configuration directory")
    from harness.agents.sdk_stages import _runtime_evidence

    kept = _runtime_evidence("glm-coding", conv)
    assert glm_evidence_problems({"provider": "glm-coding", "thread_id": conv.thread_id,
                                  "requests": 2, "runtime": kept},
                                 {"accounts": {"glm-coding": glm_coding.fingerprint()}}) == []


# Checks that a traced plan call writes a plan_call with the runtime evidence and no
# key, passing the post-run GLM check.
def test_a_traced_plan_call_records_the_evidence_in_the_audit_log(glm):
    import asyncio

    from harness.agents import schemas
    from harness.agents.sdk_stages import _run_plan_traced
    from harness.config import ModelSpec, load_config
    from harness.decide.postrun import glm_evidence_problems
    from harness.record.audit import AuditLog
    from harness.subscription import policy
    from tests.support.glm_coding_fixture import CONFIG, SPEC_MODEL

    glm.world.reply = builder_answers
    config = load_config(CONFIG).model_copy(update={"runs_root": glm.tmp / "runs",
                                                    "repo_path": glm.tmp})
    audit = AuditLog(glm.tmp / "runs", "run-glm")
    (glm.tmp / "ws").mkdir()
    out, conv = asyncio.run(_run_plan_traced(
        stage="build", tracer=None, ticket_id="T-1", candidate_id=None, builder_id="builder-a",
        round=1, span_ids=[], run_id="run-glm", replayed_sink=None, audit=audit, tool_sink=None,
        billing=policy.RunBilling(), plan_provider="glm-coding", role=Role.BUILDER,
        spec=ModelSpec(model=SPEC_MODEL, api_key_env="ZAI_CODING_API_KEY"),
        message="Do the task.", response_schema=schemas.BuilderOut, config=config,
        config_path=CONFIG, workspace=glm.tmp / "ws", hook_log=glm.tmp / "hooks.jsonl"))
    assert out is not None
    text = (glm.tmp / "runs" / "run-glm" / "audit.jsonl").read_text()
    assert KEY not in text and SECRET not in text
    calls = [json.loads(x) for x in text.splitlines() if '"plan_call"' in x]
    assert len(calls) == 1 and calls[0]["provider"] == "glm-coding"
    assert calls[0]["model"] == SPEC_MODEL and calls[0]["requests"] == conv.usage["requests"]
    assert glm_evidence_problems(calls[0], {"accounts": {
        "glm-coding": glm_coding.fingerprint()}}) == []
    assert calls[0]["runtime"]["endpoint"] == "https://api.z.ai/api/anthropic"


# ------------------------------------------------------------------ isolation from the Anthropic connection

# Returns, per file under root, its sha256 and modification time.
def _tree(root: Path) -> dict[str, tuple]:
    out = {}
    for f in sorted(root.rglob("*")):
        if f.is_file():
            st = f.stat()
            out[str(f.relative_to(root))] = (hashlib.sha256(f.read_bytes()).hexdigest(),
                                             st.st_mtime_ns)
    return out


# Checks that with a Claude subscription signed in and Anthropic credentials planted in
# this process and home, the GLM turn's Claude Code is given none of them (its own config
# directory, home and the plan's key), no file of theirs changes (content and mtime), only
# its own key goes to api.z.ai, and the Claude connection still works afterwards.
def test_the_glm_turn_never_touches_the_anthropic_connection(glm, tmp_path, monkeypatch):
    from harness.subscription import claude_signin

    claude_world = ClaudeWorld(tmp_path / "claude-world")
    fake_home = tmp_path / "home"
    (fake_home / ".claude").mkdir(parents=True)
    (fake_home / ".claude" / ".credentials.json").write_text('{"claudeAiOauth":"sk-ant-oat01-HOME"}')
    (fake_home / ".claude.json").write_text('{"oauthAccount":"HOME"}')
    try:
        monkeypatch.setenv("HOME", str(fake_home))
        for k, v in claude_world.env().items():
            monkeypatch.setenv(k, v)
        view = claude_signin.start()
        claude_signin.submit(claude_world.approve(view["url"]))
        assert claude_signin.account()["state"] == "connected"
        claude_world.queue({"text": "claude first"})
        rt = cr.ClaudeRuntime(instructions="R")
        rt.start()
        sid = rt.start_thread(model="claude-sonnet-5", instructions="R")["id"]
        assert rt.run_turn(sid, [{"type": "text", "text": "hi"}], output_schema=None).status == "completed"
        assert rt.boundary["auth_method"] == "claude.ai"
        before = {"claude": _tree(glm.claude_home), "home": _tree(fake_home),
                  "requests": len(claude_world.requests)}
        creds = (cc.config_dir() / ".credentials.json").read_bytes()
        assert glm.home != glm.claude_home and cc.config_dir(cc.GLM_CODING) != cc.config_dir()
        assert not glm.home.is_relative_to(glm.claude_home)
        assert not glm.claude_home.is_relative_to(glm.home)

        # The credentials of the other connection, and of this machine, in the
        # process that starts the GLM turn.
        planted = {"ANTHROPIC_API_KEY": "sk-ant-api03-PROCESS-KEY",
                   "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-PROCESS-TOKEN",
                   "ANTHROPIC_AUTH_TOKEN": "sk-ant-api03-PROCESS-AUTH"}
        for k, v in planted.items():
            monkeypatch.setenv(k, v)
        for k, v in glm.world.env().items():
            monkeypatch.setenv(k, v)
        glm.world.queue({"tool": NS + "terminal", "input": {"command": "x"}}, {"text": "done"})
        sock = tools_socket("iso")
        tools = Tools(sock, delay=1.5)
        try:
            with Watch(KEY) as watch:
                grt, _, out = glm.turn(socket=sock)
        finally:
            tools.close()
        assert out.status == "completed", out.error

        assert grt.boundary["runtime"] == "glm-coding" and grt.boundary["api_key_source"] == "none"
        assert grt.boundary["config_dir"] == str(glm.home / "config")
        proc = watch.seen["claude"]
        assert proc["env"]["CLAUDE_CONFIG_DIR"] == str(glm.home / "config")
        assert proc["env"]["HOME"] == str(glm.home / "home"), "never the person's own ~/.claude"
        assert proc["env"]["ANTHROPIC_AUTH_TOKEN"] == KEY, "the plan's key, not the process's"
        assert proc["env"]["ANTHROPIC_BASE_URL"] == "https://api.z.ai/api/anthropic"
        assert "CLAUDE_CODE_OAUTH_TOKEN" not in proc["names"] and "ANTHROPIC_API_KEY" not in proc["names"]
        assert not any("PROCESS" in v or str(fake_home) in v for v in proc["env"].values())
        # Everything the plan's Claude Code said to the endpoint is its own key.
        for r in glm.world.requests:
            assert r["key"] == KEY[:6] and r["key_ok"] and r["auth"] == "bearer"
        sent = json.dumps([m["body"] for m in glm.world.messages])
        for token in ("sk-ant-", "oat01", "PROCESS", "HOME"):
            assert token not in sent
        assert glm.world.foreign == [] and glm.world.hosts() == {"api.z.ai"}
        # Nothing of the Claude connection was read or written.
        assert _tree(glm.claude_home) == before["claude"]
        assert _tree(fake_home) == before["home"]
        assert (cc.config_dir() / ".credentials.json").read_bytes() == creds
        assert len(claude_world.requests) == before["requests"]
        assert not (glm.home / "config" / ".credentials.json").exists(), "no sign-in here"
        assert claude_signin.account()["state"] == "connected"

        # The Claude connection still works, on its own stand-in.
        for k, v in claude_world.env().items():
            monkeypatch.setenv(k, v)
        for k in planted:
            monkeypatch.delenv(k)
        claude_world.queue({"text": "claude again"})
        rt2 = cr.ClaudeRuntime(instructions="R")
        rt2.start()
        sid2 = rt2.start_thread(model="claude-sonnet-5", instructions="R")["id"]
        again = rt2.run_turn(sid2, [{"type": "text", "text": "hi"}], output_schema=None)
        assert again.status == "completed" and rt2.boundary["auth_method"] == "claude.ai"
        assert glm.world.foreign == [] and len(glm.world.messages) == 2
    finally:
        claude_signin.cancel()
        claude_world.close()


# ------------------------------------------------------------------ the key

# Checks that only Claude Code's process (and its sandbox wrapper and forwarder) holds
# the key, no command line shows it, the bridge gets no environment, and Claude Code
# gets Z.ai's documented settings.
def test_the_key_is_in_claude_codes_process_and_nowhere_else_of_the_turn(glm):
    sock = tools_socket("key")
    tools = Tools(sock, delay=1.5)
    glm.world.queue({"tool": NS + "terminal", "input": {"command": "x"}}, {"text": "done"})
    try:
        with Watch(KEY) as watch:
            _, _, out = glm.turn(socket=sock)
    finally:
        tools.close()
    assert out.status == "completed", out.error
    holders = sorted(k for k, v in watch.seen.items() if v["holds_secret"])
    assert "claude" in holders and set(holders) <= {"bwrap", "forward", "claude"}, holders
    assert not any(v["argv_secret"] for v in watch.seen.values()), "no command line shows the key"
    bridge = watch.seen["bridge"]
    assert not bridge["holds_secret"] and "ANTHROPIC_AUTH_TOKEN" not in bridge["names"]
    assert bridge["names"] == set(), "Haskap's bridge only copies bytes: it gets no environment"
    # The names the plan's Claude Code is given: Z.ai's documented set, nothing of a person's.
    env = watch.seen["claude"]["env"]
    assert env["ANTHROPIC_DEFAULT_OPUS_MODEL"] == env["ANTHROPIC_DEFAULT_SONNET_MODEL"] == \
        env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "glm-5.3[1m]"
    # Z.ai documents a 1M compaction window for a [1m] model, and that is what
    # it gets (no global context limit, no undocumented setting).
    assert env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "1000000" and env["API_TIMEOUT_MS"] == "3000000"
    assert "CLAUDE_CODE_BLOCKING_LIMIT_OVERRIDE" not in env
    assert env["CLAUDE_CODE_MAX_RETRIES"] == "2" and env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
    assert not {n for n in env if n.endswith("_API_KEY")} and "CLAUDE_CODE_OAUTH_TOKEN" not in env


# Checks that after a turn and refusals no output, log, record or file other than the
# 0600 key store holds the key, and the account record keeps only its fingerprint.
def test_no_record_log_or_audit_event_holds_the_key(glm, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    glm.world.reply = builder_answers
    result, conv = glm.role()
    assert result is not None
    glm.world.queue(limit("1308"))
    glm.world.queue(*[refusal("1000", "Authentication Failed")] * 3)
    from harness.subscription import broker

    s = broker.Session(provider="glm-coding", model="glm-5.3", instructions="R", tools_socket=None)
    s.open()
    s.turn(text="x", images=[], output_schema=None, timeout=60)
    s.close()
    say = capfd.readouterr()
    assert KEY not in say.out + say.err + caplog.text and SECRET not in say.out + say.err
    keystore = glm.tmp / "xdg_config_home" / "haskap" / "provider-keys.json"
    assert KEY in keystore.read_text(), "the one place it is kept, with the other provider keys"
    assert oct(keystore.stat().st_mode & 0o777) == "0o600"
    leaks = []
    for f in sorted(glm.tmp.rglob("*")):
        if f.is_file() and f != keystore and f.stat().st_size < 20_000_000 \
                and "zai-world" not in f.parts and f.suffix != ".sock":
            data = f.read_bytes()
            if KEY.encode() in data or SECRET.encode() in data:
                leaks.append(str(f.relative_to(glm.tmp)))
    assert leaks == [], leaks
    record = glm.tmp / "xdg_state_home" / "haskap" / "glm-coding-account.json"
    assert record.is_file() and oct(record.stat().st_mode & 0o777) == "0o600"
    rec = json.loads(record.read_text())
    from harness.runtime import provider_keys

    assert rec["key_fingerprint"] == provider_keys.fingerprint(KEY)
    assert set(rec) >= {"key_fingerprint", "state"} and "usage" not in rec
    assert KEY not in json.dumps(conv.runtime) and KEY not in json.dumps(conv.items)


# Checks that the GLM key is held by the broker: never required of a run, stripped from
# subprocess environments, and not in the run's Claude Code environment.
def test_the_run_is_never_given_the_key(glm):
    from harness import providers
    from harness.agents import roles
    from harness.config import ModelSpec, load_config
    from tests.support.glm_coding_fixture import CONFIG

    assert providers.by_env("ZAI_CODING_API_KEY").id == "glm-coding"
    assert roles.broker_held("ZAI_CODING_API_KEY") and not roles.broker_held("ZAI_API_KEY")
    config = load_config(CONFIG).model_copy(update={"roles": {
        Role.BUILDER: ModelSpec(model="glm-coding/glm-5.3", api_key_env="ZAI_CODING_API_KEY")}})
    assert "ZAI_CODING_API_KEY" not in roles.required_key_names(config)
    from harness.runtime.run_env import subprocess_env

    assert "ANTHROPIC_AUTH_TOKEN" not in subprocess_env({"ANTHROPIC_AUTH_TOKEN": KEY,
                                                         "ZAI_CODING_API_KEY": KEY})
    assert "ZAI_CODING_API_KEY" not in cc.env(cc.GLM_CODING, net={"socket": Path("/x")})
    assert "ANTHROPIC_AUTH_TOKEN" not in cc.env(cc.GLM_CODING, net={"socket": Path("/x")})


# Checks that without a key a session is refused as disconnected or with what is
# missing, leaves nothing to turn off, and the runtime refuses to start, sending
# nothing.
def test_without_a_saved_key_nothing_starts_and_nothing_is_sent(glm):
    from harness.runtime import provider_keys

    provider_keys.delete("glm-coding")
    from harness.agents import chain
    from harness.providers import accounts
    from harness.subscription import broker

    # Removed with Disconnect: refused at the connection's boundary, as disconnected.
    with pytest.raises(broker.PlanSessionError) as exc:
        broker.Session(provider="glm-coding", model="glm-5.3", instructions="R",
                       tools_socket=None).open()
    assert exc.value.failure.code == chain.DISCONNECTED
    # A key never saved (no disconnection marker): the runtime says what is missing.
    accounts.clear_disconnected("glm-coding")
    with pytest.raises(broker.PlanSessionError) as exc:
        broker.Session(provider="glm-coding", model="glm-5.3", instructions="R",
                       tools_socket=None).open()
    assert exc.value.failure.kind == classify.ROLE and "no GLM Coding Plan key" in str(exc.value)
    assert "Settings" in str(exc.value)
    # A session that did not start leaves nothing for a later Turn off or
    # Disconnect to end.
    from harness.runtime import switchgate

    assert [r for r, _ in switchgate.local()._cutters.values() if r == "glm-coding"] == []
    rt = cr.ClaudeRuntime(instructions="R", profile=cc.GLM_CODING, credential="")
    with pytest.raises(cr.RuntimeUnavailable, match="no GLM Coding Plan key"):
        rt.start()
    assert glm.world.requests == []


# ------------------------------------------------------------------ errors, through the real binary

SHAPE = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}


# Queues steps, runs one turn and asserts it failed.
# Returns: The runtime, the turn result and its GLM failure classification.
def _failed(glm, *steps, **kw):
    glm.world.queue(*steps)
    rt, _, out = glm.turn(schema=SCHEMA, **kw)
    assert out.status == "failed", out
    return rt, out, cr.failure_of(out, "glm-coding")


# Checks that Z.ai's 1000 is AUTH (zai_auth_failed), makes the connection unavailable,
# and is retried only within Claude Code's bound.
def test_a_refused_key_is_auth_with_z_ai_s_own_code(glm):
    _, _, f = _failed(glm, *[refusal("1000", "Authentication Failed")] * 5)
    assert (f.kind, f.code) == (classify.AUTH, "zai_auth_failed")
    # The key is refused: the chain leaves the connection, never waits it out as a limit.
    assert chain.cause_of(f).klass == chain.UNAVAILABLE and not f.transient
    assert glm.world.count("refused:1000") <= 1 + RETRIES, "Claude Code's own bounded retries"


# Checks that a key the stand-in does not accept is refused with 401 and the turn fails
# as AUTH.
def test_a_key_the_endpoint_does_not_accept_is_a_401_not_a_model_answer(glm, monkeypatch):
    from harness.runtime import provider_keys

    provider_keys.save("glm-coding", "zai-another-key-0123456789abcdef.Other")
    _, _, out = glm.turn(schema=SCHEMA)
    f = cr.failure_of(out, "glm-coding")
    assert out.status == "failed" and f.kind == classify.AUTH and f.http_status == 401
    assert glm.world.count("unauthorized") >= 1 and glm.world.count("ok") == 0
    assert all(not r["key_ok"] for r in glm.world.messages_requests())


# Checks that usage limit codes are confirmed EXHAUSTED with the reset time when stated
# with its offset.
@pytest.mark.parametrize("code", ["1308", "1316", "1317"])
def test_a_usage_limit_is_exhausted_with_a_reset_time_only_when_it_is_unambiguous(glm, code):
    at = int(time.time()) + 3 * 3600
    _, _, f = _failed(glm, *[limit(code, reset_at=at)] * 5)
    assert f.kind == classify.EXHAUSTED and f.confirmed and not f.transient
    assert f.reset_at == at, "RFC 3339 with its offset (+08:00 here) is exact"
    assert f.code in ("zai_usage_limit", "zai_5h_limit", "zai_7d_limit")
    assert glm.world.count("refused:" + code) <= 1 + RETRIES


# Checks that a reset time without a zone, or none at all, gives no reset time (shown,
# not guessed).
def test_a_limit_without_a_zone_or_without_a_time_has_no_reset_time(glm):
    at = int(time.time()) + 3 * 3600
    _, _, naive = _failed(glm, *[limit("1316", reset_at=at, zone=False)] * 5)
    assert naive.kind == classify.EXHAUSTED and naive.reset_at is None, "a time is never guessed at"
    assert "reset at" in naive.detail, "but it is shown"
    _, _, bare = _failed(glm, *[limit("1308")] * 5)
    assert bare.kind == classify.EXHAUSTED and bare.reset_at is None


# Checks the classifier over every documented usage-window code and each reset time
# form.
def test_every_documented_usage_window_code_is_a_limit_and_a_reset_is_only_one_stated():
    from harness.providers import limits, zai

    for code in ("1308", "1310", "1316", "1317", "1318", "1319", "1320", "1321"):
        f = limits.classify_http("glm-coding", 429, {"error": {"code": code, "message": "usage limit"}})
        assert f.kind == classify.EXHAUSTED, code
    assert limits.classify_http("glm-coding", 200, {}) is None
    now = 1_790_000_000.0
    offset = "Your limit will reset at 2026-10-08 18:00:00+08:00"
    for message, at, reset in ((offset, now, 1791453600.0),
                               ("Your limit will reset at 2026-10-08 18:00:00", now, None),
                               ("reset at 1791453600", now, 1791453600.0),
                               (offset, 1_800_000_000.0, None)):
        f = zai.classify(429, {"error": {"code": "1308", "message": message}},
                         route="glm-coding", now=at)
        assert f.kind == classify.EXHAUSTED and f.reset_at == reset, (message, at)


# Checks that 1302 is a transient LIMITED failure retried exactly Claude Code's bounded
# number of times.
def test_a_rate_limit_is_limited_and_claude_code_s_retries_are_bounded(glm):
    rt, out, f = _failed(glm, *[refusal("1302", "Requests too frequent")] * 8)
    assert (f.kind, f.code, f.transient) == (classify.LIMITED, "zai_rate_limit", True)
    assert glm.world.count("refused:1302") == 1 + RETRIES, "one request and its bounded retries"
    assert rt.boundary["retries"] == RETRIES and out.requests == 0


# Checks that 1305 is an outage, 1311 an unsupported model not retried, and 1211 an
# unknown model asked at most twice.
def test_an_overloaded_service_is_an_outage_and_a_model_the_plan_lacks_is_unsupported_not_retried(glm):
    _, _, f = _failed(glm, *[refusal("1305", "Service overloaded")] * 5)
    assert (f.kind, f.code) == (classify.OUTAGE, "zai_overloaded") and f.transient
    assert glm.world.count("refused:1305") == 1 + RETRIES
    _, _, g = _failed(glm, refusal("1311", "The current plan does not include this model"))
    assert (g.kind, g.code) == (classify.UNSUPPORTED, "zai_plan_model") and not g.transient
    # Z.ai refuses an unknown model on every request. Claude Code re-sends a 400
    # without its newer betas one by one (2.1.328: six requests, past its own
    # retry bound); Haskap turns those betas off on the plan
    # (claude_runtime.NO_BETAS_ENV), so it is asked at most twice, never retried
    # as a limit or an outage is.
    _, _, h = _failed(glm, *[refusal("1211", "Unknown model")] * 8)
    assert (h.kind, h.code) == (classify.UNSUPPORTED, "zai_unknown_model")
    assert glm.world.count("refused:1311") == 1, "not retried"
    assert glm.world.count("refused:1211") <= 2, "not retried as a limit or an outage"


# Checks that 1309 is AUTH and 1113 on the plan (no active package or balance for the region)
# is a usage limit the chain moves past, said truthfully, never a refused key.
def test_an_expired_plan_is_auth_and_no_package_on_the_plan_is_a_limit_not_a_bad_key(glm):
    _, _, f = _failed(glm, *[refusal("1309", "The package has expired")] * 5)
    assert (f.kind, f.code) == (classify.AUTH, "zai_plan_expired")
    _, _, g = _failed(glm, *[refusal("1113", "Insufficient balance")] * 5)
    assert g.kind == classify.EXHAUSTED and g.code == "zai_no_balance_plan"
    assert g.label == "GLM Coding Plan has no active package or balance"
    assert "key" not in g.label
    explained = g.view()["explained"]
    assert explained.startswith(
        "Your GLM Coding Plan has no active package or balance for this region (Z.ai said: "
        "Insufficient balance or no resource package). Check the plan on z.ai or choose the "
        "other region,")
    # [1113] also means a key that does not draw plan quota: the guidance names the
    # key type to make at the console (a Personal Coding Plan key), not a Standard or
    # legacy Compatible key.
    assert "Personal Coding Plan key" in explained and "z.ai/manage-apikey/apikey-list" in explained
    assert "not a Standard or legacy Compatible key" in explained
    assert chain.cause_of(g).klass == chain.LIMIT, "a usage limit: on to the backup"


# Checks that a stream cut mid-way or without a stop is an outage with no items or
# requests counted.
@pytest.mark.parametrize("cut", ["mid", "nostop"])
def test_an_interrupted_stream_is_not_a_completed_answer(glm, cut):
    _, out, f = _failed(glm, *[{"cut": cut}] * 8)
    assert out.status == "failed" and not out.items
    assert f.kind == classify.OUTAGE and f.transient
    assert out.requests == 0, "no model response completed, so none is counted"
    assert glm.world.count("ok") == 0
    assert glm.world.count("cut") <= 2 + RETRIES, "bounded: retries, and Claude Code's one fallback"
    assert glm.world.foreign == []


# Checks that a cut stream followed by a good one completes once.
def test_a_cut_stream_then_a_good_one_completes_once(glm):
    glm.world.queue({"cut": "mid"}, {"structured": {"ok": True}})
    _, _, out = glm.turn(schema=SHAPE)
    assert out.status == "completed" and json.loads(out.text) == {"ok": True}
    assert glm.world.count("cut") == 1 and glm.world.count("ok") == 1


# -- the same, through the plan path: what the run does with each

# Function-scoped fixture: records plan_role's sleeps instead of waiting, sets a backoff
# of 7 then 11 seconds and empty gates and throttle counts.
# Returns: The list of recorded waits.
@pytest.fixture
def paths(monkeypatch):
    import asyncio

    waits: list[float] = []
    real = asyncio.sleep

    # Stand-in asyncio.sleep: records the delay and yields briefly.
    async def sleep(d, *a, **kw):
        waits.append(d)
        await real(0.01)

    monkeypatch.setattr(plan_role.asyncio, "sleep", sleep)
    monkeypatch.setattr(classify, "BACKOFF_SECONDS", (7, 11))
    monkeypatch.setattr(plan_role, "_gates", {})
    monkeypatch.setattr(plan_role, "_throttled", {})
    return waits


# Checks that a rate limit on the plan path is retried after one backoff with "Continue
# the task" in the same session and lowers the plan's places.
def test_a_rate_limit_is_retried_after_a_bounded_backoff_with_a_request_to_continue(glm, paths):
    glm.world.reply = builder_answers
    glm.world.queue(*[refusal("1302", "Requests too frequent")] * (1 + RETRIES))
    result, conv = glm.role()
    assert result is not None and paths == [7], "one backoff, then the same session carried on"
    assert glm.world.count("refused:1302") == 1 + RETRIES
    assert plan_role._throttled == {"glm-coding": 1}, "the plan's places lowered after the refusal"
    third = [m for m in glm.world.messages if "Continue the task" in text_of(m["body"])]
    assert third, "the retry asks it to continue; it does not resend the task"
    rec = json.loads(next((glm.tmp / "store").rglob("plan.json")).read_text())
    assert rec["status"] == "completed" and rec["thread_id"] == conv.thread_id


# Checks that an outage is retried after each backoff and then pauses the run with its
# session saved.
def test_an_overloaded_service_is_retried_and_then_pauses_the_run(glm, paths):
    glm.world.reply = lambda body, n: refusal("1305", "Service overloaded")
    with pytest.raises(plan_role.PlanPaused) as stop:
        glm.role()
    assert stop.value.failure.kind == classify.OUTAGE and paths == [7, 11]
    assert glm.world.count("refused:1305") == 3 * (1 + RETRIES), "three turns, each bounded"
    rec = json.loads(next((glm.tmp / "store").rglob("plan.json")).read_text())
    assert rec["status"] == "paused" and rec["thread_id"] == stop.value.thread_id
    assert glm.world.foreign == [] and glm.world.hosts() == {"api.z.ai"}, "nothing else was asked"


# Checks that cut streams pause the run as an outage with no request counted.
def test_a_cut_stream_is_retried_and_then_pauses_having_counted_nothing(glm, paths):
    glm.world.reply = lambda body, n: {"cut": "mid"}
    with pytest.raises(plan_role.PlanPaused) as stop:
        glm.role()
    assert stop.value.failure.kind == classify.OUTAGE
    from harness.providers import usage_windows

    assert usage_windows.local_count("glm-coding")["windows"][0]["requests"] == 0, \
        "and was not counted as a request"


# Checks that a usage limit pauses at once with its reset time, is kept on the account,
# and makes the route limited.
def test_a_usage_limit_pauses_with_its_reset_time_and_never_falls_back_unasked(glm, paths):
    at = int(time.time()) + 2 * 3600
    glm.world.reply = lambda body, n: limit("1308", reset_at=at)
    with pytest.raises(plan_role.PlanPaused) as stop:
        glm.role()
    assert stop.value.failure.kind == classify.EXHAUSTED and stop.value.failure.reset_at == at
    assert paths == [], "a usage limit is not retried"
    acc = glm_coding.account()
    assert acc["limit"]["kind"] == classify.EXHAUSTED and acc["limit"]["reset_at"] == at
    assert acc["limit"]["code"] == "zai_usage_limit"
    from harness.providers import accounts

    assert accounts.limit_state(acc["limit"])["limited"]

    route = accounts.routes()["glm-coding"]
    assert route.state == "limited" and not route.usable
    assert glm.world.hosts() == {"api.z.ai"}


# Checks that a rejected key pauses the run and marks the account rejected.
def test_a_rejected_key_pauses_the_run_and_is_kept_as_rejected(glm, paths):
    glm.world.reply = lambda body, n: refusal("1000", "Authentication Failed")
    with pytest.raises(plan_role.PlanPaused) as stop:
        glm.role()
    assert stop.value.failure.kind == classify.AUTH
    assert glm_coding.account()["state"] == "rejected"
    assert "refused" in glm_coding.run_refusal()


# Checks that 1311 fails the role as unsupported after one request.
def test_a_model_the_plan_lacks_fails_the_role_and_never_falls_back(glm, paths):
    glm.world.reply = lambda body, n: refusal("1311", "The current plan does not include this model")
    with pytest.raises(plan_role.PlanRefused) as stop:
        glm.role()
    assert stop.value.failure.kind == classify.UNSUPPORTED
    assert glm.world.count("refused:1311") == 1


# Checks that 1113 (no active package or balance) stops the role as a usage limit with no
# reset time, said truthfully, without retry or API use: a chain moves on to its backup.
def test_1113_on_the_plan_is_a_usage_limit_and_never_spends(glm, paths):
    glm.world.reply = lambda body, n: refusal("1113", "Insufficient balance or no resource package")
    with pytest.raises(plan_role.PlanPaused) as stop:
        glm.role()
    f = stop.value.failure
    assert f.kind == classify.EXHAUSTED and f.code == "zai_no_balance_plan" and not f.reset_at
    assert "choose the other region" in f.view()["explained"]
    assert glm.world.count("refused:1113") <= 1 + RETRIES, "bounded: Claude Code's own retries"
    assert paths == [], "not handed to an API"
    assert glm.world.hosts() == {"api.z.ai"} and glm.world.paths() == {MESSAGES}


# ------------------------------------------------------------------ stopping and resuming

# Checks that a stopped turn ends within its grace with its completed tool step kept,
# and that a new runtime resumes the session without repeating the call.
def test_a_stopped_turn_ends_within_its_grace_keeps_completed_steps_and_leaves_no_process(glm):
    sock = tools_socket("stop")
    tools = Tools(sock)
    try:
        glm.world.queue({"tool": NS + "terminal", "input": {"command": "make build"}},
                        {"hang": True})
        rt = glm.runtime(socket=sock)
        rt.start()
        sid = rt.start_thread(model="glm-5.3", instructions="R")["id"]
        begun = time.monotonic()
        out = rt.run_turn(sid, [{"type": "text", "text": "Build it."}], output_schema=None,
                          cancelled=lambda: bool(tools.calls) and glm.world.count("hang") >= 1)
        took = time.monotonic() - begun
        assert out.status == "interrupted" and took < 2 * cr.STOP_GRACE_SECONDS + 10, took
        assert rt.proc is None and [i["tool"] for i in out.items] == ["terminal"]
        assert rt.resumable and cr.session_file(sid, cc.GLM_CODING) is not None, "its steps are kept"
        # After a restart: a new runtime resumes the same Claude Code session.
        glm.world.queue({"text": "resumed"})
        rt2 = glm.runtime(socket=sock)
        rt2.start()
        assert rt2.resume_thread(sid, model="glm-5.3", instructions="R")["id"] == sid
        again = rt2.run_turn(sid, [{"type": "text", "text": "Continue."}], output_schema=None)
        assert again.status == "completed"
        body = glm.world.messages[-1]["body"]
        assert acted(body) and "make build" in text_of(body), "the earlier call and its result"
        assert len(tools.calls) == 1, "the completed tool call was not repeated"
        assert [r["model"] for r in glm.world.messages_requests()] == ["glm-5.3"] * 3
    finally:
        tools.close()


# Checks that after Claude Code is killed mid-turn the resumed session has the completed
# tool call and its result, not repeated.
def test_a_killed_turn_resumes_its_session_with_the_tool_results_it_had(glm):
    import signal

    from tests.support import testroot

    sock = tools_socket("kill")
    tools = Tools(sock)
    try:
        glm.world.queue({"tool": NS + "terminal", "input": {"command": "make build"}},
                        {"hang": True})
        rt = glm.runtime(socket=sock)
        rt.start()
        sid = rt.start_thread(model="glm-5.3", instructions="R")["id"]
        done = {"k": False}

        # Cancel callback that kills Claude Code's process group once the tool's result
        # request is hanging; always returns False.
        def kill_after_tool() -> bool:
            # Killed once the request carrying the tool's result is in.
            if tools.calls and glm.world.count("hang") and not done["k"] and rt.proc is not None:
                testroot.signal_child(rt.proc, signal.SIGKILL)
                done["k"] = True
            return False

        first = rt.run_turn(sid, [{"type": "text", "text": "Build it."}], output_schema=None,
                            cancelled=kill_after_tool, timeout=60)
        assert first.status == "failed" and done["k"]
        assert cr.failure_of(first, "glm-coding").kind == classify.AMBIGUOUS
        glm.world.queue({"text": "resumed"})
        rt2 = glm.runtime(socket=sock)
        rt2.start()
        rt2.resume_thread(sid, model="glm-5.3", instructions="R")
        assert rt2.run_turn(sid, [{"type": "text", "text": "Continue."}],
                            output_schema=None).status == "completed"
        assert "make build" in text_of(glm.world.messages[-1]["body"]) and len(tools.calls) == 1
    finally:
        tools.close()


# Checks that a bound of 2 stops the GLM turn after exactly 2 requests.
def test_a_request_bound_is_claude_code_s_own_max_turns_on_the_plan_too(glm):
    sock = tools_socket("bound")
    tools = Tools(sock)
    try:
        glm.world.queue(*[{"tool": NS + "terminal", "input": {"command": "true"}}] * 5)
        _, _, out = glm.turn(socket=sock, max_requests=2)
    finally:
        tools.close()
    f = cr.failure_of(out, "glm-coding")
    assert f.code == "haskapRequestBound" and len(glm.world.messages) == 2 and out.requests == 2


# Checks that an answer outside the schema fails as the role's, not as a pause. (Kept as the
# glm-coding structured-output route-coverage test indexed in tests/support/prelive.py.)
def test_the_answer_must_come_in_the_role_s_schema(glm):
    glm.world.reply = lambda body, n: {"structured": {"wrong": True}}
    _, _, out = glm.turn(schema=SHAPE)
    f = cr.failure_of(out, "glm-coding")
    assert (f.kind, f.code) == (classify.ROLE, "claude_structured_output") and f.kind not in classify.PAUSES


# Checks that Z.ai's business codes are read on the GLM route only; the same error on
# the Claude route is classified from Claude Code's report.
def test_the_claude_route_still_classifies_by_claude_codes_own_report(glm):
    err = {"code": "success", "category": "rate_limit", "http_status": 429, "message":
           'API Error: Request rejected (429) · {"error":{"code":"1308"}}'}
    from harness.subscription.codex_runtime import TurnResult

    res = TurnResult(turn_id="t", status="failed", error=err)
    assert cr.failure_of(res, "claude-code").kind == classify.RATE_UNKNOWN
    assert cr.failure_of(res, "glm-coding").kind == classify.EXHAUSTED


# Checks that an unknown model is asked for by its own name and refused by Z.ai, never
# replaced.
def test_an_unknown_model_fails_at_the_endpoint_not_by_a_substitute(glm):
    glm.world.queue(*[refusal("1211", "Unknown model")] * 8)
    _, _, out = glm.turn(model="glm-5.2", schema=SHAPE)
    asked = [r["model"] for r in glm.world.messages_requests()]
    assert asked and len(asked) <= 2 and set(asked) <= {"glm-5.2", "glm-5.2[1m]"}, asked
    assert cr.failure_of(out, "glm-coding").kind == classify.UNSUPPORTED
