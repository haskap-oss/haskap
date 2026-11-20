# tests/subscriptions/test_subscription_codex.py
# Purpose: Checks a role on a ChatGPT plan through the real pinned Codex runtime:
#   Haskap's tools, confinement, limits, sign-in renewal, pauses and resumes, settings,
#   and request bounds.
# Used by: pytest (scripts/run_tests.py collects it); its plan and world fixtures and
#   _run are imported by four other modules in tests/subscriptions/ and by
#   tests/execution/test_resume_reconnect_runtimes.py and
#   tests/providers/test_disconnect_runtimes.py.
# Everything here is the production path except the two ends: OpenAI's sign-in server
# and the Responses API are local stand-ins on 127.0.0.1
# (tests.support.standin_openai_auth, tests.support.standin_responses). The Codex binary
# is the pinned one, started by the broker's session with the token in its environment;
# the role's tools are Haskap's, served by tool_server through mcp_bridge. These tests
# say nothing about OpenAI's real service: they check what Haskap sends, runs and
# records.

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from pydantic import BaseModel

from harness.agents import chain
from harness.config import ModelSpec
from harness.models import Role
from harness.runtime import confine
from harness.subscription import (
    broker,
    classify,
    codex_runtime,
    openai_signin,
    plan_role,
    store,
)
from tests.support.plan_standin import needs_codex
from tests.support.standin_openai_auth import OpenAIAuth
from tests.support.standin_responses import Responses, call, text

ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.toolchain,
              needs_codex(),
              pytest.mark.skipif(confine.abi() < 1, reason="no Landlock on this kernel")]
NS = "mcp__haskap"
SPEC = ModelSpec(model="openai/gpt-5.6-terra", api_key_env="OPENAI_API_KEY")


# Small answer schema for the builder calls.
class Out(BaseModel):
    answer: str
    note: str = ""


# Function-scoped fixture: a signed-in stand-in ChatGPT account and a Responses stand-in
# whose reply a test sets with plan["script"]; short backoff.
# Returns: The state dict with script, auth and api (yielded); both stand-ins are closed
# afterwards.
@pytest.fixture
def plan(tmp_path, monkeypatch):
    auth = OpenAIAuth()
    state = {"script": lambda body, n: text('{"answer": "ok", "note": null}')}
    api = Responses(lambda body, n: state["script"](body, n))
    monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("HASKAP_OPENAI_AUTH_BASE", auth.base)
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE", api.base_url)
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setattr(classify, "BACKOFF_SECONDS", (0.2,))
    a = openai_signin.Attempt()
    import urllib.request
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    assert a.status == "done", a.message
    state.update(auth=auth, api=api)
    yield state
    api.close()
    auth.close()


# Function-scoped fixture: a git repository with app.py, a worktree on a harness branch,
# and a run folder whose audit record the tools must not change.
# Returns: A dict of the worktree, repository, runs root, record path and tmp.
@pytest.fixture
def world(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "app.py").write_text("VALUE = 1\n")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)
    wt = tmp_path / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "harness/r/abc1234567",
                    str(wt)], check=True)
    runs = tmp_path / "runs" / "run-1"
    runs.mkdir(parents=True)
    (runs / "audit.jsonl").write_text('{"event": "gate", "passed": false}\n')
    return {"wt": wt, "repo": repo, "runs": tmp_path / "runs", "record": runs / "audit.jsonl",
            "tmp": tmp_path}


# Runs one role call (a builder by default) on the ChatGPT plan in the world's worktree.
# Returns: The result and the conversation.
def _run(world, config, *, role=Role.BUILDER, resume_dir=None, replay_from=None, events=None,
         message="change VALUE to 2"):
    from tests.support.call_scope import call_scope

    cfg = config.model_copy(update={"repo_path": world["repo"], "runs_root": world["runs"]})
    # In its call's scope, as sdk_stages makes every call.
    with call_scope(world["tmp"] / "call-run", role.value):
        return asyncio.run(plan_role.run_role_on_plan(
            role=role, spec=SPEC, message=message, response_schema=Out, config=cfg,
            config_path=ROOT / "config/pipeline.yaml", workspace=world["wt"],
            hook_log=world["tmp"] / "hooks.jsonl", resume_dir=resume_dir, replay_from=replay_from,
            on_event=(events.append if events is not None else None)))


# Returns every tool a Codex request offers, namespaced tools as ns.name.
def _tools_offered(body: dict) -> list[str]:
    names = []
    for it in body.get("input", []):
        if it.get("type") == "additional_tools":
            # Adds the names of ts, prefixed by their namespace path.
            def walk(ts, pre=""):
                for t in ts:
                    if t.get("type") == "namespace":
                        walk(t.get("tools", []), pre + t["name"] + ".")
                    else:
                        names.append(pre + str(t.get("name")))
            walk(it["tools"])
    for t in body.get("tools") or []:
        names.append(str(t.get("name")))
    return names


# Returns, for every running MCP bridge this test started, whether its environment holds
# the access token.
def _bridge_env_has_token() -> list[bool]:
    from tests.support import procs

    out = []
    for pid, argv in procs.started_here().items():
        # The bridge itself, not the runtime whose settings name it.
        if not any(a.endswith("mcp_bridge.py") for a in argv[1:3]):
            continue
        try:
            env = Path(f"/proc/{pid}/environ").read_bytes()
        except OSError:
            continue
        pairs = dict(kv.split(b"=", 1) for kv in env.split(b"\0") if b"=" in kv)
        out.append(bool(pairs.get(b"ACCESS_TOKEN")) or b"standin-access-" in env)
    return out


# Checks that a builder edits through Haskap's terminal and answers in its schema, that
# only Haskap's tools and the role's instructions are offered, the bridge holds no
# token, usage and the record are kept, and no credential is written anywhere.
def test_a_builder_works_through_haskap_tools_and_answers_in_its_schema(plan, world, config):
    seen = {}

    # Stand-in Responses reply: a terminal edit first, then the answer, keeping both
    # request bodies and the bridges' token state.
    def script(body, n):
        if n == 0:
            seen["first"] = body
            return call("terminal", {"command": "sed -i s/1/2/ app.py && echo changed"},
                        namespace=NS, usage={"input_tokens": 300, "output_tokens": 40})
        seen["second"] = body
        seen["bridges"] = _bridge_env_has_token()
        return text('{"answer": "VALUE is 2", "note": null}',
                    usage={"input_tokens": 400, "output_tokens": 30, "cached": 200})

    plan["script"] = script
    events: list = []
    resume = world["tmp"] / "conv"
    result, conv = _run(world, config, resume_dir=resume, events=events)
    assert result == Out(answer="VALUE is 2", note="")
    assert (world["wt"] / "app.py").read_text() == "VALUE = 2\n"
    # The runtime offered only Haskap's tools, and its own instructions are
    # the role's: no shell, patch, web, image, code-mode or sub-agent tool.
    offered = _tools_offered(seen["first"])
    assert {n for n in offered if n.startswith(NS + ".")} >= {f"{NS}.terminal", f"{NS}.file_editor"}
    assert not [n for n in offered if not n.startswith((NS + ".", "functions.list_mcp_resource",
                                                       "functions.read_mcp_resource"))], offered
    first_dev = [it for it in seen["first"]["input"] if it.get("role") == "developer"
                 and it.get("type") == "message"]
    assert len(first_dev) == 1 and "Codex" not in json.dumps(first_dev)
    assert seen["first"]["text"]["format"]["type"] == "json_schema"
    assert seen["first"]["text"]["format"]["strict"] is True
    outputs = [it for it in seen["second"]["input"] if it.get("type") == "function_call_output"]
    assert outputs and "changed" in json.dumps(outputs)
    # The bridge Codex started has no token in its environment.
    assert seen["bridges"] and not any(seen["bridges"])
    # Plan usage, recorded as requests and tokens.
    assert conv.usage == {"requests": 2, "input": 700, "cached": 200, "output": 70, "reasoning": 0}
    assert conv.billing == "plan" and conv.thread_id
    # The tool call reached the trace as the SDK's own events.
    kinds = [type(e).__name__ for e in events]
    assert "ActionEvent" in kinds and "ObservationEvent" in kinds
    rec = json.loads((resume / conv.id.hex / "plan.json").read_text())
    assert rec["status"] == "completed" and rec["thread_id"] == conv.thread_id
    assert rec["answer"]["answer"] == "VALUE is 2"
    # No credential in anything the call wrote.
    tokens = [store.load("openai")[k] for k in ("access_token", "refresh_token", "id_token")]
    for f in world["tmp"].rglob("*"):
        if f.is_file() and "subs" not in f.parts:
            data = f.read_bytes()
            assert not any(t.encode() in data for t in tokens), f


# Checks that the editor and the shell called by the runtime cannot change a record
# outside the worktree.
def test_the_tools_confinement_holds_for_calls_from_the_runtime(plan, world, config):
    record = world["record"]
    before = record.read_text()

    # Stand-in Responses reply: an editor change and a shell append to the record, then
    # an answer.
    def script(body, n):
        if n == 0:
            return call("file_editor", {"command": "str_replace", "path": str(record),
                                        "old_str": "false", "new_str": "true"}, namespace=NS)
        if n == 1:
            return call("terminal", {"command": f"echo forged >> {record}; echo tried"},
                        namespace=NS)
        return text('{"answer": "tried", "note": null}')

    plan["script"] = script
    result, _conv = _run(world, config)
    assert result is not None
    assert record.read_text() == before
    out = json.dumps(plan["api"].responses()[2]["body"]["input"])
    assert "Permission denied" in out or "not allowed" in out.lower() or "Blocked" in out, out[-800:]


# Checks that a usage limit pauses at once as EXHAUSTED with no invented reset, sends
# one request, and is kept on the connection.
def test_a_usage_limit_pauses_at_once_and_says_what_the_provider_said(plan, world, config):
    plan["script"] = lambda body, n: {"status": 429, "error": {
        "type": "usage_limit_reached", "message": "limit", "plan_type": "plus"}}
    with pytest.raises(plan_role.PlanPaused) as exc:
        _run(world, config, resume_dir=world["tmp"] / "conv")
    assert exc.value.failure.kind == classify.EXHAUSTED
    assert exc.value.failure.reset_at is None, "no reset time is invented"
    assert len(plan["api"].responses()) == 1, "an exhausted plan is not asked again"
    assert store.public("openai")["limit"]["kind"] == classify.EXHAUSTED


# Checks that a 429 whose body the runtime drops is retried once with "Continue the
# task" and then pauses as RATE_UNKNOWN.
def test_a_bare_429_is_retried_with_backoff_then_pauses_as_unknown(plan, world, config):
    plan["script"] = lambda body, n: {"status": 429, "error": {
        "code": "subscription_sharing_usage_limit_exceeded", "message": "slow down"}}
    with pytest.raises(plan_role.PlanPaused) as exc:
        _run(world, config)
    assert exc.value.failure.kind == classify.RATE_UNKNOWN, \
        "the runtime drops a 429's body, so even OpenAI's code does not reach Haskap"
    assert not exc.value.failure.confirmed and exc.value.failure.reset_at is None
    reqs = plan["api"].responses()
    assert len(reqs) == 2, "one try and one bounded retry"
    texts = [json.dumps(r["body"]["input"][-1]) for r in reqs]
    assert "change VALUE to 2" in texts[0] and "Continue the task" in texts[1], \
        "the retry asks to continue; it does not resend the task"


# Checks that a limit is a LIMIT cause for the chain and that the handoff text built
# from the paused record names what was done and the task.
def test_at_a_limit_what_was_done_is_kept_for_the_entry_that_takes_over(plan, world, config):
    # Stand-in Responses reply: one terminal call, then a usage limit.
    def script(body, n):
        if n == 0:
            return call("terminal", {"command": "echo step-one"}, namespace=NS)
        return {"status": 429, "error": {"type": "usage_limit_reached", "message": "limit"}}

    plan["script"] = script
    with pytest.raises(plan_role.PlanPaused) as exc:
        _run(world, config, resume_dir=world["tmp"] / "conv")
    assert chain.cause_of(exc.value.failure).klass == chain.LIMIT
    rec = json.loads(next((world["tmp"] / "conv").rglob("plan.json")).read_text())
    handoff = plan_role.handoff_text("change VALUE to 2", rec["items"], "usage limit")
    assert "HANDOFF" in handoff and "step-one" in handoff and "change VALUE to 2" in handoff


# Checks that an expired sign-in whose refresh fails pauses as AUTH and sends nothing.
def test_an_expired_sign_in_pauses_and_never_falls_back(plan, world, config):
    store.update("openai", expires_at=0)
    plan["auth"].refresh_fails = True
    with pytest.raises(plan_role.PlanPaused) as exc:
        _run(world, config)
    assert exc.value.failure.kind == classify.AUTH
    assert plan["api"].responses() == [], "nothing is sent without a valid sign-in"


# Checks that a 401 renews the token and the same thread continues with the earlier tool
# result and the continue-after-renewal note.
def test_a_refused_token_is_renewed_and_the_same_thread_continues(plan, world, config):
    # Stand-in Responses reply: a terminal call, a 401, then the answer.
    def script(body, n):
        if n == 0:
            return call("terminal", {"command": "echo before-renewal"}, namespace=NS)
        if n == 1:
            return {"status": 401, "error": {"code": "invalid_token", "message": "expired"}}
        return text('{"answer": "after renewal", "note": null}')

    plan["script"] = script
    old = store.load("openai")["access_token"]
    result, _conv = _run(world, config)
    assert result.answer == "after renewal"
    assert store.load("openai")["access_token"] != old
    reqs = plan["api"].responses()
    assert reqs[0]["auth_sha256"] != reqs[2]["auth_sha256"], "the new token was used"
    last = json.dumps(reqs[2]["body"]["input"])
    assert "before-renewal" in last and json.dumps(broker.CONTINUE_AFTER_RENEWAL)[1:-1] in last


# Checks that a call paused at a limit resumes its own thread in a new app-server with
# the earlier tool result, told why, and without resending the task.
def test_a_paused_call_resumes_its_own_thread_after_a_restart(plan, world, config):
    first_store, second_store = world["tmp"] / "conv-1", world["tmp"] / "conv-2"

    # Stand-in Responses reply: one terminal call, then a usage limit.
    def limited(body, n):
        if n == 0:
            return call("terminal", {"command": "echo half-done > progress.txt && echo saved"},
                        namespace=NS)
        return {"status": 429, "error": {"type": "usage_limit_reached", "message": "limit"}}

    plan["script"] = limited
    with pytest.raises(plan_role.PlanPaused) as exc:
        _run(world, config, resume_dir=first_store)
    thread = exc.value.thread_id
    assert thread
    # Later, in another process as far as the runtime is concerned: the
    # previous app-server is gone and a new one resumes from Codex's home.
    plan["script"] = lambda body, n: text('{"answer": "finished", "note": null}')
    before = len(plan["api"].responses())
    result, conv = _run(world, config, resume_dir=second_store, replay_from=first_store)
    assert result.answer == "finished"
    assert conv.resumed and conv.thread_id == thread and not conv.handoff
    body = plan["api"].responses()[before]["body"]
    flat = json.dumps(body["input"])
    assert "saved" in flat, "the resumed thread carries the earlier tool result"
    assert "paused at a plan limit and has now resumed" in flat
    assert flat.count("change VALUE to 2") == 1, "the task is not sent a second time"


# Checks that a finished call is replayed from its record without a request.
def test_a_finished_call_is_replayed_without_asking_again(plan, world, config):
    first_store, second_store = world["tmp"] / "conv-1", world["tmp"] / "conv-2"
    plan["script"] = lambda body, n: text('{"answer": "once", "note": null}')
    _run(world, config, resume_dir=first_store)
    n = len(plan["api"].responses())
    replayed: list = []
    cfg = config.model_copy(update={"repo_path": world["repo"], "runs_root": world["runs"]})
    result, _ = asyncio.run(plan_role.run_role_on_plan(
        role=Role.BUILDER, spec=SPEC, message="change VALUE to 2", response_schema=Out, config=cfg,
        config_path=ROOT / "config/pipeline.yaml", workspace=world["wt"],
        resume_dir=second_store, replay_from=first_store, replayed_sink=replayed))
    assert result.answer == "once" and replayed == [True]
    assert len(plan["api"].responses()) == n


# Checks that a local-only process refuses a real OpenAI endpoint.
def test_the_runtime_is_refused_a_real_endpoint_in_a_local_only_process(plan, world, config,
                                                                        monkeypatch):
    monkeypatch.setenv("HASKAP_OPENAI_API_BASE", "https://api.openai.com/v1")
    with pytest.raises(plan_role.PlanRefused, match="refused"):
        _run(world, config)


# Checks that the pinned Codex reports no unrecognised or ignored setting at start.
def test_every_setting_the_runtime_is_started_with_is_one_it_recognises(plan, tmp_path):
    sock = tmp_path / "tools.sock"
    sock.touch()
    a = codex_runtime.AppServer(token="unused", base_url=plan["api"].base_url,
                                home=tmp_path / "home", workdir=tmp_path / "work",
                                tools_socket=sock)
    a.start()
    a.close()
    noise = [line for line in a.stderr_tail if "unrecognized" in line or "is ignored" in line]
    assert noise == [], noise


# Checks that every feature Haskap turns off exists in the pinned Codex and that every
# other feature on by default is on the allowed list.
def test_the_feature_list_matches_the_pinned_runtime(tmp_path):
    proc = subprocess.run([str(codex_runtime.binary()), "features", "list"], capture_output=True,
                          text=True, env={"PATH": "/usr/bin:/bin", "CODEX_HOME": str(tmp_path)},
                          check=True)
    rows = {p[0]: (p[1], p[-1]) for p in (line.split() for line in proc.stdout.splitlines()) if p}
    missing = [f for f in codex_runtime.FEATURES_OFF if f not in rows]
    assert missing == [], missing
    on = {f for f, (stage, val) in rows.items() if val == "true" and stage != "removed"}
    allowed_on = {"content_item_kinds", "compaction_image_budget", "enable_request_compression",
                  "fast_mode", "guardian_approval", "guardian_reuse_parent_compaction",
                  "mentions_v2", "skill_mcp_dependency_install",
                  # On by default from 0.171.0, none a tool or a remote surface: how code mode
                  # (off) would run, how context and tool lists are written, the terminal
                  # interface's own, and Ultra Fast mode beside Fast mode.
                  "bedrock_setup_wizard", "code_mode_host_grpc", "code_mode_host_output_truncation",
                  "code_mode_interrupt", "deferred_tool_world_state",
                  "guardian_include_additional_context", "incremental_tools_legacy", "incremental_tools_legacy_gcp", "instant_interrupt",
                  "mcp_oauth_refresh_coordination", "prediction_preserve_parent_tools",
                  "reasoning_effort_override", "retain_client_tool_outputs", "tui_workspace",
                  "ultrafast_mode", "unified_image_budget", "untrusted_as_tool_output"}
    assert on - set(codex_runtime.FEATURES_OFF) - allowed_on == set()


# Checks that a call cancelled while waiting on the provider records the interrupted
# thread and that a resumed run continues it.
def test_a_call_interrupted_mid_turn_keeps_its_thread_and_resumes_it(plan, world, config):
    import threading

    release = threading.Event()
    first_store, second_store = world["tmp"] / "conv-1", world["tmp"] / "conv-2"

    # Stand-in Responses reply: one terminal call, then a reply held until released.
    def slow(body, n):
        if n == 0:
            return call("terminal", {"command": "echo step-one > one.txt && echo ok"}, namespace=NS)
        release.wait(30)
        return text('{"answer": "late", "note": null}')

    plan["script"] = slow
    cfg = config.model_copy(update={"repo_path": world["repo"], "runs_root": world["runs"]})

    # Starts the call, cancels it once the second request is in, and awaits the
    # cancellation.
    async def go():
        task = asyncio.create_task(plan_role.run_role_on_plan(
            role=Role.BUILDER, spec=SPEC, message="change VALUE to 2", response_schema=Out,
            config=cfg, config_path=ROOT / "config/pipeline.yaml", workspace=world["wt"],
            resume_dir=first_store))
        while len(plan["api"].responses()) < 2:
            await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    from tests.support.call_scope import call_scope

    # In its call's scope, as sdk_stages makes every call.
    with call_scope(world["tmp"] / "call-run"):
        asyncio.run(go())
    release.set()
    [rec] = [json.loads(p.read_text()) for p in first_store.rglob("plan.json")]
    assert rec["status"] == "interrupted" and rec["thread_id"]
    plan["script"] = lambda body, n: text('{"answer": "resumed", "note": null}')
    result, conv = _run(world, config, resume_dir=second_store, replay_from=first_store)
    assert result.answer == "resumed" and conv.resumed and conv.thread_id == rec["thread_id"]
    assert (world["wt"] / "one.txt").read_text() == "step-one\n"


# Checks that turning the ChatGPT plan off mid-turn leaves no Codex process by the time
# the switch returns, sends nothing after it, and ends the call as turned off with its
# command run once.
def test_turned_off_mid_turn_the_codex_runtime_ends_before_the_switch_returns(
        plan, world, config):
    import threading
    import time

    from harness.agents import chain
    from harness.providers import accounts
    from tests.support import procs

    ack: dict = {}

    # Returns the pids of Codex processes still descending from this test.
    def codex_left() -> list[int]:
        cmds = procs.commands()
        return sorted(p for p in procs.descendants()
                      if any("codex" in Path(a).name for a in cmds.get(p, [])[:4]))

    # Turns the plan off and records the time and the Codex processes left.
    def turn_off():
        accounts.set_permitted("chatgpt", False)
        ack["t1"] = time.monotonic()
        ack["left"] = codex_left()

    # Stand-in Responses reply: a terminal call, then turns the plan off from another
    # thread while holding the reply for 3 seconds.
    def slow(body, n):
        if n == 0:
            return call("terminal", {"command": "echo once >> once.txt && echo ok"}, namespace=NS)
        ack["before"] = codex_left()
        ack["thread"] = threading.Thread(target=turn_off)
        ack["thread"].start()
        time.sleep(3)
        return text('{"answer": "late", "note": null}')

    plan["script"] = slow
    with pytest.raises(plan_role.PlanRefused) as refused:
        _run(world, config)
    ack["thread"].join(10)
    assert refused.value.failure.code == chain.TURNED_OFF
    assert ack["before"], "the runtime was running when the switch went off"
    assert ack["left"] == [], "no Codex process outlived the switch"
    sent = plan["api"].responses()
    assert len(sent) == 2 and all(r["mono"] < ack["t1"] for r in sent)
    time.sleep(1.0)
    assert len(plan["api"].responses()) == 2, "nothing reached the provider after the switch"
    assert (world["wt"] / "once.txt").read_text() == "once\n"
    accounts.set_permitted("chatgpt", True)


# Checks that each configured OpenAI model is sent as itself with Haskap's tools and a
# strict schema.
@pytest.mark.parametrize("model", ["gpt-5.6-terra", "gpt-5.6-sol", "gpt-6-astra"])
def test_each_configured_openai_model_reaches_the_runtime_as_itself(plan, world, config, model):
    plan["api"].models.append(model)
    plan["script"] = lambda body, n: text('{"answer": "ok", "note": null}')
    cfg = config.model_copy(update={"repo_path": world["repo"], "runs_root": world["runs"]})
    result, _ = asyncio.run(plan_role.run_role_on_plan(
        role=Role.BUILDER, spec=ModelSpec(model=f"openai/{model}", api_key_env="OPENAI_API_KEY"),
        message="change VALUE to 2", response_schema=Out, config=cfg,
        config_path=ROOT / "config/pipeline.yaml", workspace=world["wt"]))
    body = plan["api"].responses()[-1]["body"]
    assert result.answer == "ok" and body["model"] == model
    assert {n for n in _tools_offered(body) if n.startswith(NS + ".")} >= {f"{NS}.terminal"}
    assert body["text"]["format"]["strict"] is True


# Checks that a bound of 2 stops the call at 2 requests and that with retries off an
# outage is not retried.
def test_a_request_bound_stops_the_call_and_no_retry_follows(plan, world, config, monkeypatch):
    monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "2")
    monkeypatch.setenv("HASKAP_PLAN_RETRIES", "0")
    plan["script"] = lambda body, n: call("terminal", {"command": f"echo step-{n}"}, namespace=NS)
    with pytest.raises(plan_role.RequestBoundReached) as bound:
        _run(world, config)
    assert "request bound of 2" in bound.value.failure.detail and bound.value.requests == 2
    assert len(plan["api"].responses()) == 2
    plan["api"].requests.clear()
    plan["script"] = lambda body, n: {"status": 503, "error": {"code": "x", "message": "down"}}
    with pytest.raises(plan_role.PlanPaused) as exc:
        _run(world, config)
    assert exc.value.failure.kind == classify.OUTAGE
    assert len(plan["api"].responses()) == 1, "no retry"


# Checks that without HASKAP_PLAN_MAX_REQUESTS a plan call's bound is
# max_iterations_per_agent, that the variable overrides it, and that the call pauses on
# the bound.
@pytest.mark.parametrize("env,expected", [(None, 3), ("2", 2)])
def test_without_a_set_bound_a_call_has_the_api_step_bound(plan, world, config, monkeypatch,
                                                           env, expected):
    if env is None:
        monkeypatch.delenv("HASKAP_PLAN_MAX_REQUESTS", raising=False)
    else:
        monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", env)
    plan["script"] = lambda body, n: call("terminal", {"command": f"echo step-{n}"}, namespace=NS)
    with pytest.raises(plan_role.RequestBoundReached) as exc:
        _run(world, config.model_copy(update={"max_iterations_per_agent": 3}))
    assert (exc.value.failure.kind, exc.value.failure.code) == (classify.BOUND, "haskapRequestBound")
    assert len(plan["api"].responses()) == expected


# Checks that a call whose loop ended without an answer is asked once more in one
# request, and stops at the bound if that request keeps working.
def test_the_answer_only_nudge_has_one_request_past_the_step_bound(plan, world, config, monkeypatch):
    monkeypatch.delenv("HASKAP_PLAN_MAX_REQUESTS", raising=False)
    cfg = config.model_copy(update={"max_iterations_per_agent": 1})
    plan["script"] = lambda body, n: (text("done, in prose") if n == 0 else
                                      text('{"answer": "nudged", "note": null}'))
    result, _ = _run(world, cfg)
    assert result.answer == "nudged" and len(plan["api"].responses()) == 2
    plan["api"].requests.clear()
    plan["script"] = lambda body, n: (text("done, in prose") if n == 0 else
                                      call("terminal", {"command": "echo more"}, namespace=NS))
    with pytest.raises(plan_role.RequestBoundReached) as exc:
        _run(world, cfg, message="change VALUE to 3")
    assert exc.value.failure.code == "haskapRequestBound"
    assert len(plan["api"].responses()) == 2
