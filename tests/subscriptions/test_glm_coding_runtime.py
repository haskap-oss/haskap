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
import sys
import time
from pathlib import Path

import pytest

from harness.subscription import classify
from harness.subscription import claude_code as cc
from harness.subscription import claude_runtime as cr
from tests.support import glm_coding_fixture as fixture
from tests.support.claude_standin import (
    ClaudeWorld,
    acted,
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
# against stand-ins only (docs/models/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay  # noqa: F401
from tests.support.zai_coding_world import (
    KEY,
    limit,
    refusal,
)

pytestmark = [pytest.mark.toolchain, needs_claude()]
glm = fixture.glm  # the stand-in Z.ai coding endpoint and its saved key (tests/support/glm_coding_fixture.py)
NS = "mcp__haskap__"
RETRIES = int(cr.GLM_MAX_RETRIES)


# ------------------------------------------------------------------ a role's turn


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
    (fake_home / ".claude" / ".credentials.json").write_text('{"claudeAiOauth":"sk-ant-oat01-HOME"}', encoding="utf-8")
    (fake_home / ".claude.json").write_text('{"oauthAccount":"HOME"}', encoding="utf-8")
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
        creds = (cc.signin_dir() / ".credentials.json").read_bytes()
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
        # (Claude Code's environment as read from outside: Windows lets no other process read
        # it, so there the requests below, all on the plan's own key, are what is checked.)
        if sys.platform != "win32":
            proc = watch.seen["claude"]
            assert proc["env"]["CLAUDE_CONFIG_DIR"] == str(glm.home / "config")
            assert proc["env"]["HOME"] == str(glm.home / "home"), "never the person's own ~/.claude"
            assert proc["env"]["ANTHROPIC_AUTH_TOKEN"] == KEY, "the plan's key, not the process's"
            assert proc["env"]["ANTHROPIC_BASE_URL"] == "https://api.z.ai/api/anthropic"
            assert "CLAUDE_CODE_OAUTH_TOKEN" not in proc["names"]
            assert "ANTHROPIC_API_KEY" not in proc["names"]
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
        assert (cc.signin_dir() / ".credentials.json").read_bytes() == creds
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
@pytest.mark.skipif(sys.platform == "win32", reason="reads each process's environment, which "
                    "Windows lets no other process read; the bridge's own is checked by "
                    "tests/platform/windows/test_mcp_bridge_windows.py")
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


# ------------------------------------------------------------------ errors, through the real binary

SHAPE = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}


# Queues steps, runs one turn and asserts it failed.
# Returns: The runtime, the turn result and its GLM failure classification.
def _failed(glm, *steps, **kw):
    glm.world.queue(*steps)
    rt, _, out = glm.turn(schema=SCHEMA, **kw)
    assert out.status == "failed", out
    return rt, out, cr.failure_of(out, "glm-coding")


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
    # without its newer betas one by one (seen on 2.1.328, not re-run on 2.1.332: six
    # requests, past its own
    # retry bound); Haskap turns those betas off on the plan
    # (claude_runtime.NO_BETAS_ENV), so it is asked at most twice, never retried
    # as a limit or an outage is.
    _, _, h = _failed(glm, *[refusal("1211", "Unknown model")] * 8)
    assert (h.kind, h.code) == (classify.UNSUPPORTED, "zai_unknown_model")
    assert glm.world.count("refused:1311") == 1, "not retried"
    assert glm.world.count("refused:1211") <= 2, "not retried as a limit or an outage"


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
                testroot.signal_child(rt.proc, getattr(signal, "SIGKILL", signal.SIGTERM))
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
