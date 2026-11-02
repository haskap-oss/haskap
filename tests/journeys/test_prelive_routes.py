# tests/journeys/test_prelive_routes.py
# Purpose: Pre-live checks of the routes a run can take, each through the production
#   path against local stand-ins only (no provider is reached, nothing is signed in for
#   real).
# Used by: pytest (scripts/run_tests.py collects it); its fixtures and constants are
#   imported by tests/journeys/test_documentation_routes.py, test_evaluator_routes.py
#   and test_terminal_network_record.py; tests/support/prelive.py names its tests.
#
# Pictures: only a model the catalogue records as reading images is ever sent
# one, and the Task Planner is always one: a Kimi Task Planner (Kimi Platform, or
# the real Kimi Code CLI) is sent the picture itself. Review independently on a plan: a whole run whose
# reviewer is on the GLM Coding Plan and builder on the OpenAI API; the verdict
# counts, the reviewer is of another family and connection, and its runtime saw
# only the review. No route outside the saved chain: for each plan and API as
# the primary of a two-entry chain, a failing primary moves the call to the
# saved backup only, every other stand-in receives nothing, and a paid backup
# without the run's approval receives nothing and costs nothing; Kimi Code's
# membership key through Haskap's own client (restricted by
# harness.providers.route_policy) is never used. The Task Planner's turn to a
# ticket on the OpenAI API and the Kimi Platform API, through the SDK and the
# egress proxy. The runtime tests need the pinned Claude Code, Codex and Kimi
# Code CLI and are marked toolchain.

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from harness.agents import spec as spec_mod
from harness.decide import spec_session
from harness.runtime import credentials
from harness.runtime import proxy as proxy_mod
from tests.support import chain_world as cw
from tests.support import kimi_standin
from tests.support.planner_world import connected

# The dormant path the provider rules keep Haskap from using, exercised
# against stand-ins only (docs/providers-policy.md).
from tests.support.policy_lift import lift_claude_relay  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"

TICKET = {"id": "T-1", "problem": "total() in app.py adds one to the sum of its arguments.",
          "expected_files": ["app.py"], "definition_of_done": "1. total([1, 2]) returns 3.",
          "acceptance_criteria": ["total([1, 2]) returns 3"],
          "new_files": [], "new_symbols": [], "external_names": []}
SETUP = {"stack": ["prepare", "implement", "independent-review"], "builders": 1, "rounds": 1, "delegation": False,
         "verification": ["total([1, 2]) == 3 in a regression test"],
         "explanation": "A one-line fix with a regression test."}
READY = {"message": "done", "ready": True, "reply": "The task is written.", "ticket": TICKET,
         "setup": SETUP}


# ================================================================== the Task Planner on an API

# Function-scoped fixture: the OpenAI and Anthropic API stand-ins (chain_world.Apis);
# closed afterwards.
@pytest.fixture
def apis(monkeypatch):
    srv = cw.Apis(monkeypatch)
    yield srv
    srv.close()


# Function-scoped fixture: the Kimi Platform and Kimi Code (membership key) stand-in as
# the egress proxy's upstream for both, with the keys it accepts in the credential
# store; shut down afterwards.
@pytest.fixture
def kimi_api(monkeypatch):
    srv = kimi_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", srv.base + "/v1")
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi-code", srv.base + "/coding/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
    monkeypatch.setitem(credentials._SECRETS, "KIMI_CODE_API_KEY", kimi_standin.CODE_KEY)
    yield srv
    srv.shutdown()
    srv.server_close()


# Returns: The POST requests the Kimi stand-in saw whose path starts with prefix.
def _kimi_posts(srv, prefix: str = "") -> list[dict]:
    return [s for s in srv.seen if s["method"] == "POST" and s["path"].startswith(prefix)]


# Runs one Task Planner turn of a new conversation whose saved chain is model on route
# alone, through spec.metered_run and advance as the sandboxed turn runs it.
# Returns: (the turn's result, the tickets root, the proxy.jsonl rows of the turn's
#   run).
# Side effects: Writes app.py and the conversation under tmp_path.
def _planner_turn(tmp_path, config, route: str, model: str, *, run_id: str = "spec-turn-1"):
    (tmp_path / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    tickets = tmp_path / "tickets"
    s = spec_session.Session(
        session_id=spec_session.new_session_id(), objective="total() is off by one",
        repo_path=str(tmp_path),
        planner={"model": model, "route": route, "chain": [{"route": route, "model": model}],
                 "allowance_usd": 0.5})
    spec_session.append(s, "human", "total() is off by one")
    spec_session.save(s, tickets)
    cfg = config.model_copy(update={"repo_path": tmp_path, "runs_root": tmp_path / "runs"})

    # Advances the conversation once with the given tracer and ledger.
    # Returns: The result of spec.advance.
    async def drive(tracer, ledger):
        return await spec_mod.advance(session=s, config=cfg, config_path=CONFIG,
                                      tickets_root=tickets, tracer=tracer, ledger=ledger)

    done = asyncio.run(spec_mod.metered_run(session=s, run_id=run_id, config=cfg,
                                            config_path=CONFIG, tickets_root=tickets, drive=drive))
    rows = [json.loads(x) for x in (tmp_path / "runs" / run_id / "proxy.jsonl")
            .read_text().splitlines()]
    return done, tickets, rows


# Asserts that the turn wrote the scripted ticket on disk, saved the session as ready
# with the scripted stack, and ended with the scripted reply.
def _the_ticket_was_written(done, tickets) -> None:
    assert done.status == "ready", (done.status, done.problems)
    path = Path(done.ticket_path)
    assert path.is_file() and path.parent == tickets
    text = path.read_text()
    assert TICKET["problem"] in text and TICKET["definition_of_done"] in text
    again = spec_session.load(tickets, done.session_id)
    assert again.status == "ready" and again.ticket_path == done.ticket_path
    # The planner's proposal, as the workflows that do its work.
    assert "template" not in again.recommendation
    assert again.recommendation["stack"] == ["prepare", "implement", "independent-review"]
    assert again.turns[-1].who == "spec" and again.turns[-1].text == READY["reply"]


# A Task Planner on the OpenAI API sends one Responses request through the proxy with
# its own instructions, writes the ticket, counts one paid call inside the allowance,
# and asks no other provider.
def test_the_task_planner_on_the_openai_api_writes_the_ticket_through_the_proxy(
        tmp_path, config, monkeypatch, apis, kimi_api):
    connected(monkeypatch, "openai")
    apis.replies["openai"] = [{"tool": "finish", "args": READY}]
    done, tickets, rows = _planner_turn(tmp_path, config, "openai", "openai/gpt-5.6-terra")
    _the_ticket_was_written(done, tickets)
    [post] = apis.posts("openai")
    assert post["path"] == "/v1/responses" and post["body"]["model"] == "gpt-5.6-terra"
    assert "Task Planner" in json.dumps(post["body"]), "the Task Planner's own instructions"
    assert "total() is off by one" in json.dumps(post["body"]["input"])
    assert apis.posts("anthropic") == [] and _kimi_posts(kimi_api) == []
    assert [(r["provider"], r["billing"], r["role"]) for r in rows] == [("openai", "api", "spec")]
    assert 0 < done.spend_usd <= 0.5, "the paid call is counted, inside the allowance"


# A Task Planner on the Kimi Platform API sends one Chat Completions request with the
# Platform key, never to Kimi Code's endpoint, writes the ticket, counts one paid call,
# and asks no other provider.
def test_the_task_planner_on_the_kimi_platform_api_writes_the_ticket_through_the_proxy(
        tmp_path, config, monkeypatch, apis, kimi_api):
    connected(monkeypatch, "kimi")
    kimi_api.replies = [{"tool_call": ("finish", READY)}]
    done, tickets, rows = _planner_turn(tmp_path, config, "kimi", "kimi/kimi-k3")
    _the_ticket_was_written(done, tickets)
    [post] = _kimi_posts(kimi_api)
    assert post["path"] == "/v1/chat/completions" and post["body"]["model"] == "kimi-k3"
    assert post["headers"].get("Authorization") == "Bearer " + kimi_standin.PLATFORM_KEY
    assert "Task Planner" in json.dumps(post["body"]["messages"])
    assert _kimi_posts(kimi_api, "/coding/") == [], "Kimi Code's endpoint was not used"
    assert apis.posts() == []
    assert [(r["provider"], r["billing"], r["role"]) for r in rows] == [("kimi", "api", "spec")]
    assert 0 < done.spend_usd <= 0.5


# ================================================================== pictures

# The Task Planner's ticket for a task that came with a picture: it names the picture.
PIC_TICKET = {**TICKET, "problem": "The Dark mode toggle shown in settings.png does nothing: "
                                   "total() in app.py adds one to the sum of its arguments."}
PIC_READY = {**READY, "ticket": PIC_TICKET}


# Both Claude Code routes on one simulated service, built as JourneyCoding in
# tests/support/journey_world.py builds it: Z.ai's coding endpoint (api.z.ai, the GLM
# Coding Plan) and Anthropic's hosts (the Claude subscription's sign-in and Messages
# API).
# State: zai and claude are the answer functions for each route's model requests (None
#   answers "unscripted"); world is the simulated service.
class Coding:
    # Builds the combined world under root, routing each model request to zai or claude
    # by the host and endpoint that received it.
    def __init__(self, root: Path):
        import threading

        from tests.support.claude_standin import ClaudeWorld
        from tests.support.zai_coding_world import HOST, ZaiCodingWorld

        self.zai = self.claude = None
        where = threading.local()
        outer = self

        # Returns: The answer of the function for the route that received the request,
        #   or an "unscripted" text.
        def reply(body, n):
            fn = outer.zai if getattr(where, "name", "") == "glm-coding" else outer.claude
            return fn(body, n) if fn is not None else {"text": "unscripted"}

        # ZaiCodingWorld that also answers as ClaudeWorld for every host other than
        # Z.ai's, and marks which route each model request came on.
        class World(ZaiCodingWorld):
            # Returns: Z.ai's answer for its own host, ClaudeWorld's for the others.
            def _answer(self, host, method, path, headers, body):
                if host == HOST:
                    return super()._answer(host, method, path, headers, body)
                return ClaudeWorld._answer(self, host, method, path, headers, body)

            # Marks the request as the GLM Coding Plan's, then answers it as Z.ai.
            def _z_messages(self, rec, headers, body):
                where.name = "glm-coding"
                return super()._z_messages(rec, headers, body)

            # Marks the request as the Claude subscription's, then answers it as
            # Anthropic.
            def _messages(self, headers, body):
                where.name = "claude-code"
                return ClaudeWorld._messages(self, headers, body)

        self.world = World(root, answer=reply)

    # Returns: Every request to Z.ai's coding host (the GLM Coding Plan's model calls).
    def zai_requests(self) -> list[dict]:
        return self.world.messages_requests()

    # Returns: Every model request to Anthropic's Messages API (the Claude
    #   subscription's).
    def claude_requests(self) -> list[dict]:
        return [r for r in self.world.requests if r["host"] == "api.anthropic.com"
                and r["method"] == "POST" and r["path"].split("?", 1)[0] == "/v1/messages"]

    # Returns: The bodies of the model requests sent to Z.ai.
    def zai_bodies(self) -> list[dict]:
        return [m["body"] for m in self.world.messages if "token" not in m]

    # Returns: The bodies of the model requests sent to Anthropic.
    def claude_bodies(self) -> list[dict]:
        return [m["body"] for m in self.world.messages if "token" in m]

    # Signs in to Claude Code itself by approving on the stand-in Anthropic page
    # (tests/support/claude_fixture.py sign_in).
    # Errors: AssertionError when the sign-in does not end connected.
    def sign_in_claude(self) -> None:
        from harness.subscription import claude_signin
        from tests.support.claude_fixture import sign_in

        sign_in(self.world)
        assert claude_signin.status()["auth_state"] == "connected", claude_signin.view()


# Function-scoped fixture: the GLM Coding Plan (key saved) and the Claude subscription
# (not yet signed in), each the pinned Claude Code against Coding, with all state under
# tmp_path.
# Errors: AssertionError at teardown when a Claude Code process the test started is
#   still running after ten seconds.
@pytest.fixture
def coding(monkeypatch, tmp_path):
    import time

    from harness.runtime import provider_keys
    from tests.support.claude_fixture import _ROOT, reset_state, running
    from tests.support.zai_coding_world import KEY

    before = running()
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("HASKAP_GLM_CODING_HOME", str(tmp_path / "glm-coding"))
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(_ROOT))
    for name in ("ANTHROPIC_AUTH_TOKEN", "ZAI_API_KEY", "ZAI_CODING_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    reset_state()
    c = Coding(tmp_path / "coding-world")
    for k, v in c.world.env().items():
        monkeypatch.setenv(k, v)
    provider_keys.save("glm-coding", KEY)
    try:
        yield c
    finally:
        reset_state()
        c.world.close()
        deadline = time.monotonic() + 10
        while running() - before and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not running() - before, "Claude Code processes left running"


# Returns: Every picture's bytes anywhere in a request body, in any provider's shape (an
#   Anthropic image block, an OpenAI image_url or input_image data URL).
def _images_in(body) -> list[bytes]:
    import base64

    found: list[bytes] = []

    # Collects image bytes from v and everything nested in it.
    def walk(v):
        if isinstance(v, dict):
            src = v.get("source")
            if v.get("type") == "image" and isinstance(src, dict) and src.get("data"):
                found.append(base64.b64decode(src["data"]))
            url = v.get("image_url")
            url = url.get("url") if isinstance(url, dict) else url
            if isinstance(url, str) and url.startswith("data:image"):
                found.append(base64.b64decode(url.split(",", 1)[1]))
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(body)
    return found


# Creates a conversation whose Task Planner is planner, with a screenshot attached to its
# first message (uploaded, read by the attachment worker, bound to the turn as the server
# does it).
# Returns: (session, tickets root, attachment record, repository path).
def _picture_conversation(tmp_path, planner: str):
    from tests.support.vision_world import picture, send, upload

    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "app.py").write_text("def total(xs):\n    return sum(xs) + 1\n")
    # Inside the run's directories: the sandboxed turn's plan broker is given the
    # tickets root among its writable places, and a plan runtime is sent only a
    # picture from those (harness.subscription.broker).
    tickets = tmp_path / "runs" / "tickets"
    route = planner.split("/", 1)[0]
    s = spec_session.Session(
        session_id=spec_session.new_session_id(), objective="The toggle does nothing",
        repo_path=str(repo), planner={"model": planner, "route": route,
                                      "chain": [{"route": route, "model": planner}],
                                      "allowance_usd": 2.0})
    spec_session.save(s, tickets)
    rec = upload(tickets, "settings.png", picture(size=(1200, 700), text="settings"))
    send(tickets, s, "The toggle in this screenshot does nothing.", rec)
    return spec_session.load(tickets, s.session_id), tickets, rec, repo


# Runs one metered Task Planner turn of the conversation.
# Returns: (the turn's result, the audit rows of its run, or [] when none were written).
def _turn(tmp_path, config, s, tickets, repo, run_id="spec-pic-1"):
    cfg = config.model_copy(update={"repo_path": repo, "runs_root": tmp_path / "runs"})

    # Advances the reloaded conversation once with the given tracer and ledger.
    # Returns: The result of spec.advance.
    async def drive(tracer, ledger):
        return await spec_mod.advance(session=spec_session.load(tickets, s.session_id),
                                      config=cfg, config_path=CONFIG, tickets_root=tickets,
                                      tracer=tracer, ledger=ledger)

    done = asyncio.run(spec_mod.metered_run(
        session=spec_session.load(tickets, s.session_id), run_id=run_id, config=cfg,
        config_path=CONFIG, tickets_root=tickets, drive=drive))
    path = tmp_path / "runs" / run_id / "audit.jsonl"
    return done, [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []


# Returns: The property names of a JSON schema (an empty set for none).
def _schema_props(schema: dict) -> set:
    return set((schema or {}).get("properties") or {})


TOOLCHAIN = [pytest.mark.toolchain]


# Returns: The marks for tests that need the pinned Claude Code.
def _claude_marks():
    from tests.support.glm_coding_fixture import needs_claude

    return [*TOOLCHAIN, needs_claude()]


# Returns: A scripted Kimi account model for the Kimi Code CLI that records each body in
#   seen and answers the Task Planner from the JSON schema the CLI puts in the message.
def _kimi_cli_answers(seen: list):
    import re

    from tests.support.kimi_world import reply_text
    from tests.support.plan_standin import fill

    pattern = re.compile(r"matches this JSON schema:\n(\{.*\})", re.DOTALL)

    # Returns: The ticket filled to the schema found in the messages, or an "unscripted"
    #   reply.
    def answer(body, n):
        seen.append(body)
        text = "\n".join(m["content"] if isinstance(m.get("content"), str) else "\n".join(
            p.get("text", "") for p in m.get("content") or [] if isinstance(p, dict))
            for m in body.get("messages") or [])
        found = pattern.search(text)
        schema = json.loads(found.group(1)) if found else {}
        props = _schema_props(schema)
        value = PIC_READY if "ready" in props else None
        if value is None:
            return reply_text("unscripted")
        return reply_text(json.dumps(fill({k: v for k, v in value.items() if k != "message"},
                                          schema)))

    return answer


# Scripted Kimi Platform model for the Task Planner.
# Returns: A finish tool call with the ticket.
def _platform_answers(body):
    return {"tool_call": ("finish", PIC_READY)}


# Returns: The marks for tests that need the real Kimi Code CLI.
def _kimi_marks():
    from tests.support.kimi_fixture import needs_real_cli

    return [*TOOLCHAIN, needs_real_cli()]


# With a Kimi model as the Task Planner on either Kimi route (both record image input), the
# planner's own request carries the normalised picture, and no other route or API is asked.
@pytest.mark.parametrize("planner", [
    pytest.param("kimi-code/kimi-for-coding", marks=_kimi_marks(), id="planner-kimi-code-cli"),
    pytest.param("kimi/kimi-k3", marks=_kimi_marks(), id="planner-kimi-api")])
def test_a_kimi_task_planner_is_sent_the_picture_itself(
        tmp_path, config, monkeypatch, kimi, kimi_api, apis, planner):
    from harness.decide import attachments as att
    from tests.support.claude_fixture import toolchains_root

    kimi.real()
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    cli_seen: list[dict] = []
    kimi.world.script = _kimi_cli_answers(cli_seen)
    kimi_api.script = _platform_answers
    kimi.sign_in()
    connected(monkeypatch, "kimi", "kimi-code")
    s, tickets, rec, repo = _picture_conversation(tmp_path, planner)
    done, _events = _turn(tmp_path, config, s, tickets, repo)

    assert done.status == "ready", (done.status, done.problems, [t.text for t in done.turns])
    normalised = (att.root_of(tickets) / rec["id"] / att.NORMALISED).read_bytes()
    platform = [p["body"] for p in _kimi_posts(kimi_api, "/v1/")]
    asked, other = (cli_seen, platform) if planner.startswith("kimi-code/") else (platform, cli_seen)
    assert asked and other == [], "the planner's route alone was asked"
    assert normalised in _images_in(asked[0]), "the planner is sent the picture itself"
    assert _kimi_posts(kimi_api, "/coding/") == [], "Kimi Code's key route was not used"
    assert apis.posts() == []


# ================================================================== no route outside the saved chain

RESET = 4_102_444_800        # a reset time well in the future
MODEL_OF = {"chatgpt": "openai/gpt-5.6-terra", "claude-code": "anthropic/claude-sonnet-5",
            "glm-coding": "glm-coding/glm-5.3", "kimi-code": "kimi-code/kimi-for-coding",
            "kimi-code:key": "kimi-code/kimi-for-coding",
            "openai": "openai/gpt-5.6-terra", "anthropic": "anthropic/claude-opus-5",
            "kimi": "kimi/kimi-k3"}
PLANS = ("chatgpt", "claude-code", "glm-coding", "kimi-code")
# The API keys a run may use (the GLM API is no longer supported: tests/providers/
# test_glm_api_removed.py).
PAID = ("openai", "anthropic", "kimi")
STAND_INS = (*PLANS, "kimi-code:key", *PAID)


# Every connection a person can have, each connected, ready and backed by its own
# stand-in: the four plans (pinned Codex, Claude Code twice, the pinned Kimi Code CLI,
# each signed in or keyed) and the three APIs through the egress proxy.
# State: failing holds the routes that refuse every call at their usage limit (or, for
#   an API, its balance or quota) as their provider words it; every other route answers
#   the research call. received() counts the requests each stand-in had.
class Everything:
    # Saves the API keys and the Kimi Code membership key, signs in to Claude, ChatGPT
    # and (unless kimi_signed_in is false) Kimi, and installs each stand-in's answer
    # function.
    # Errors: AssertionError when the ChatGPT stand-in sign-in does not complete.
    def __init__(self, tmp_path, monkeypatch, coding, apis, kimi_api, kimi, *,
                 kimi_signed_in: bool = True):
        import urllib.request

        from harness.runtime import provider_keys
        from harness.subscription import classify, openai_signin
        from tests.support import provider_standin
        from tests.support.claude_fixture import toolchains_root
        from tests.support.standin_openai_auth import OpenAIAuth
        from tests.support.standin_responses import Responses

        self.coding, self.apis, self.kimi_api, self.kimi = coding, apis, kimi_api, kimi
        self.failing: set[str] = set()
        monkeypatch.setattr(classify, "BACKOFF_SECONDS", (0.2,))
        monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
        # The APIs: their keys saved as a person saves them.
        provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
        provider_keys.save("openai", provider_standin.GOOD["openai"])
        provider_keys.save("kimi", kimi_standin.PLATFORM_KEY)
        apis.srv.script = self._apis
        kimi_api.script = self._kimi_platform
        # Kimi Code's membership key is saved too: Haskap's own client may not use it.
        provider_keys.save("kimi-code", kimi_standin.CODE_KEY)
        # The plans: the GLM Coding Plan's key (``coding``), the Claude sign-in, the
        # ChatGPT sign-in, the Kimi sign-in.
        coding.zai = self._glm_coding
        coding.claude = self._claude_code
        coding.sign_in_claude()
        self.auth = OpenAIAuth()
        self.responses = Responses(self._chatgpt)
        monkeypatch.setenv("HASKAP_SUBSCRIPTIONS", str(tmp_path / "subs"))
        monkeypatch.setenv("HASKAP_OPENAI_AUTH_BASE", self.auth.base)
        monkeypatch.setenv("HASKAP_OPENAI_API_BASE", self.responses.base_url)
        a = openai_signin.Attempt()
        urllib.request.urlopen(a.authorize_url, timeout=10).read()
        assert a.status == "done", a.message
        kimi.real()
        kimi.world.script = self._kimi_cli
        if kimi_signed_in:
            kimi.sign_in()

    # Stops the ChatGPT Responses and sign-in stand-ins.
    def close(self) -> None:
        self.responses.close()
        self.auth.close()

    # ---- each provider's answer: the research call's result, or its own refusal

    # Returns: The OpenAI or Anthropic stand-in's refusal for a failing provider,
    #   otherwise the research finish call.
    def _apis(self, provider, body, n):
        if provider in self.failing:
            return (cw.insufficient_quota() if provider == "openai" else cw.credit_balance_low())
        return {"tool": "finish", "args": cw.FINISH_RESEARCH}

    # Returns: The research finish call for the Kimi Platform stand-in.
    def _kimi_platform(self, body):
        return {"tool_call": ("finish", cw.FINISH_RESEARCH)}

    # Returns: Z.ai's usage-limit error (code 1308) when glm-coding is failing,
    #   otherwise the research answer filled to the schema.
    def _glm_coding(self, body, n):
        from tests.support.claude_standin import answer_schema, minimal
        from tests.support.zai_coding_world import limit

        if "glm-coding" in self.failing:
            return limit("1308", reset_at=RESET)
        return {"structured": minimal(answer_schema(body), value=cw.FINISH_RESEARCH)}

    # Returns: Anthropic's usage-limit answer when claude-code is failing, otherwise the
    #   research answer filled to the schema.
    def _claude_code(self, body, n):
        from tests.support.claude_standin import answer_schema, minimal
        from tests.support.journeys import usage_limit

        if "claude-code" in self.failing:
            return usage_limit(RESET)
        return {"structured": minimal(answer_schema(body), value=cw.FINISH_RESEARCH)}

    # Returns: A 429 usage_limit_reached error when chatgpt is failing, otherwise the
    #   research answer as text filled to the requested schema.
    def _chatgpt(self, body, n):
        from tests.support.plan_standin import fill
        from tests.support.standin_responses import text

        if "chatgpt" in self.failing:
            return {"status": 429, "error": {"type": "usage_limit_reached",
                                             "message": "stand-in: usage limit reached"}}
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        return text(json.dumps(fill(cw.FINISH_RESEARCH, schema)))

    # Returns: The research answer filled to the JSON schema the Kimi Code CLI put in
    #   the message.
    def _kimi_cli(self, body, n):
        import re

        from tests.support.kimi_world import reply_text
        from tests.support.plan_standin import fill

        said = "\n".join(m["content"] if isinstance(m.get("content"), str) else "\n".join(
            p.get("text", "") for p in m.get("content") or [] if isinstance(p, dict))
            for m in body.get("messages") or [])
        found = re.search(r"matches this JSON schema:\n(\{.*\})", said, re.DOTALL)
        return reply_text(json.dumps(fill(cw.FINISH_RESEARCH,
                                          json.loads(found.group(1)) if found else {})))

    # Makes route refuse every call: also sets the Kimi account stand-in to its
    # five-hour limit for kimi-code, or the Kimi Platform stand-in to a balance refusal
    # for kimi.
    def fail(self, route: str) -> None:
        self.failing.add(route)
        if route == "kimi-code":
            self.kimi.world.mode = "5h"
        if route == "kimi":
            self.kimi_api.platform_mode = "balance"

    # ---- what each stand-in received

    # Returns: How many requests each stand-in has received, by route name.
    def received(self) -> dict[str, int]:
        from tests.support.zai_coding_world import HOST

        world = self.coding.world
        return {
            "chatgpt": len(self.responses.requests),
            "claude-code": len([r for r in world.requests if r["host"] != HOST]),
            "glm-coding": len([r for r in world.requests if r["host"] == HOST]),
            "kimi-code": len(self.kimi.world.seen),
            "kimi-code:key": len(_kimi_posts(self.kimi_api, "/coding/")),
            "openai": len([p for p in self.apis.srv.posts if p["provider"] == "openai"]),
            "anthropic": len([p for p in self.apis.srv.posts if p["provider"] == "anthropic"]),
            "kimi": len([s for s in self.kimi_api.seen if s["path"].startswith("/v1/")]),
        }


# Function-scoped fixture: an Everything world; indirect parametrization sets
# kimi_signed_in (default True). Closed afterwards.
@pytest.fixture
def everything(tmp_path, monkeypatch, coding, apis, kimi_api, kimi, request):
    e = Everything(tmp_path, monkeypatch, coding, apis, kimi_api, kimi,
                   kimi_signed_in=getattr(request, "param", True))
    yield e
    e.close()


# Returns: The marks for tests that connect every plan, which need every pinned runtime.
def _runtime_marks():
    from tests.support.glm_coding_fixture import needs_claude
    from tests.support.kimi_fixture import needs_real_cli
    from tests.support.plan_standin import needs_codex

    # Every plan is connected in every case (so that one outside the chain could be
    # asked): each needs its pinned runtime.
    return [pytest.mark.toolchain, needs_claude(), needs_codex(), needs_real_cli()]


# (primary, its one backup): each plan once as a primary with a paid backup, each API
# at least once as a primary with a plan behind it, and every route at least once as
# a backup.
CHAINS = [("chatgpt", "kimi"), ("claude-code", "openai"), ("glm-coding", "kimi"),
          ("kimi-code", "anthropic"), ("openai", "claude-code"), ("anthropic", "chatgpt"),
          ("openai", "kimi-code"), ("kimi", "glm-coding")]


# Returns: The route id of a stand-in name (the part before ":").
def _route_id(name: str) -> str:
    return name.split(":", 1)[0]


# Builds a ChainWorld whose research agent's chain is [primary, backup] with
# save-and-resume on exhaustion, with the allowance approved or not, and Kimi billing
# read from the sign-in state as a run's start does.
# Returns: The ChainWorld.
def _chain_world(tmp_path, config, monkeypatch, primary, backup, *, allowance):
    from harness.subscription import kimi_signin
    from tests.support.chain_world import agent, definition, entry

    w = cw.ChainWorld(tmp_path / "run", config, definition(
        {"research": agent("research", entry(_route_id(primary), MODEL_OF[primary]),
                           entry(_route_id(backup), MODEL_OF[backup]))},
        allowance=allowance, on_exhausted="save_and_resume"), monkeypatch)
    # How Kimi Code roles reach the model, decided at a run's start (harness.cli).
    w.billing.kimi_via = kimi_signin.via()
    return w


# Asserts that exactly the stand-ins in asked received requests between the two counts.
def _only_these_were_asked(before: dict, after: dict, asked: set[str]) -> None:
    got = {r: after[r] - before[r] for r in STAND_INS}
    assert {r for r, n in got.items() if n} == asked, got


# A paid entry behind the primary needs the run's approved allowance; a paid primary is
# the run's own budget (harness.agents.chain.evaluate), so "not approved" is a case of a
# plan with a paid backup.
CASES = [pytest.param(p, b, ok, marks=_runtime_marks(), id=f"{p}-then-{b}-{'approved' if ok else 'not-approved'}")
         for p, b in CHAINS for ok in (True, False) if ok or p in PLANS]


# For each [primary, backup] chain with the primary at its limit: with the allowance
# approved the call moves to the backup and only those two stand-ins are asked; without
# it no API stand-in is asked and nothing is spent, a paid backup being skipped and the
# run paused.
@pytest.mark.parametrize("primary,backup,approved", CASES)
def test_a_failed_primary_moves_only_to_its_saved_backup_and_no_other_route_is_asked(
        tmp_path, config, monkeypatch, everything, primary, backup, approved):
    from harness.subscription import plan_role

    w = _chain_world(tmp_path, config, monkeypatch, primary, backup, allowance=approved)
    everything.fail(primary)
    before = everything.received()
    paid_backup = backup in PAID
    if approved or not paid_backup:
        out, _ = w.call("research")
        assert out is not None and len(out.approaches) == 3
    else:
        with pytest.raises(plan_role.PlanPaused) as paused:
            w.call("research")
        assert [e["outcome"] for e in paused.value.chain["entries"]] == ["failed", "skipped"]
        assert paused.value.chain["entries"][1]["failed_checks"] == ["spending"]
    after = everything.received()
    calls = {r for r, _ in w.route_calls()}
    if approved:
        _only_these_were_asked(before, after, {primary, backup})
        assert calls == {primary, backup}
        [hop] = w.transitions()
        assert (hop["from_route"], hop["to_route"], hop["outcome"]) == (primary, backup, "switched")
        assert hop["cause"]["class"] == "limit", hop["cause"]
        if paid_backup:
            assert hop["allowance_admitted"] is True
            assert w.ledger.usd > 0, "the paid backup's call is counted"
        else:
            assert w.ledger.usd == 0, "a refused API call and a plan call cost nothing"
    else:
        _only_these_were_asked(before, after, {primary})
        assert calls == {primary}
        assert all(after[r] == before[r] for r in PAID), "no API stand-in received anything"
        assert w.ledger.usd == 0 and w.events("call_dispatched") == []
        assert [r for r in w.billing_rows() if r.get("kind") == "call_charged"] == []


# With only the Kimi Code membership key saved, a [kimi-code, anthropic] chain never
# sends anything to Kimi Code, passes it over as restricted with route_policy's reason
# and code, and the Anthropic backup answers; also when the run was handed a stale view
# in which Kimi Code looks ready.
@pytest.mark.parametrize("everything", [pytest.param(False, marks=_runtime_marks(),
                                                     id="kimi-key-only")], indirect=True)
def test_a_chain_entry_on_kimi_codes_membership_key_is_never_used(
        tmp_path, config, monkeypatch, everything):
    from harness.providers import accounts, route_policy
    from tests.support.planner_world import connected as handed

    why = route_policy.reason("kimi-code", route_policy.CLIENT)
    assert why and accounts.routes()["kimi-code"].state == "restricted"
    w = _chain_world(tmp_path / "now", config, monkeypatch, "kimi-code:key", "anthropic",
                     allowance=True)
    assert w.billing.kimi_via == "", "the key is kept, never a way in"
    before = everything.received()
    out, _ = w.call("research")
    after = everything.received()
    assert out is not None and len(out.approaches) == 3
    _only_these_were_asked(before, after, {"anthropic"})
    assert w.route_calls() == [("anthropic", MODEL_OF["anthropic"])]
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"], hop["outcome"]) == (
        "kimi-code", "anthropic", "switched")
    assert hop["cause"]["class"] == "unavailable" and hop["cause"]["label"] == why
    # Recorded as the policy refusal it is, with the code the proxy refuses with.
    assert hop["cause"]["code"] == route_policy.CODE, hop["cause"]
    # The run was handed Kimi Code as ready: the request is refused unsent.
    handed(monkeypatch, *PAID, "kimi-code", "claude-code", "chatgpt", "glm-coding")
    w = _chain_world(tmp_path / "stale", config, monkeypatch, "kimi-code:key", "anthropic",
                     allowance=True)
    before = everything.received()
    out, _ = w.call("research")
    after = everything.received()
    assert out is not None and len(out.approaches) == 3
    _only_these_were_asked(before, after, {"anthropic"})
    [hop] = w.transitions()
    assert (hop["from_route"], hop["to_route"]) == ("kimi-code", "anthropic"), hop
    assert hop["cause"]["code"] == route_policy.CODE, hop["cause"]


# ================================================================== an independent review on a plan

# Returns: The marks for a whole sandboxed run with the pinned Claude Code.
def _review_marks():
    from harness.runtime import confine, sandbox
    from tests.support.glm_coding_fixture import needs_claude

    can, why = sandbox.available()
    return [pytest.mark.slow, pytest.mark.toolchain, needs_claude(),
            pytest.mark.skipif(not can, reason=f"no sandbox here: {why}"),
            pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]


# A security reviewer on the GLM Coding Plan blocks round one of an OpenAI build and
# passes round two; its verdicts are counted, its family and connection are not the
# builder's, and its runtime was sent only the reviews.
@pytest.mark.parametrize("_m", [pytest.param(None, marks=_review_marks(), id="glm-coding")])
def test_a_reviewer_on_the_glm_coding_plan_reviews_an_openai_build_and_its_verdict_counts(
        tmp_path, _m):
    from harness.ui import reader
    from tests.support.journey_world import JourneyWorld, Scripted
    from tests.support.journeys import CLAUDE_API, GLM_PLAN, OPENAI, chain

    w = JourneyWorld(tmp_path / "world", plans=True,
                     script=Scripted(block_first=("security_reviewer",)))
    try:
        w.connect("glm-coding", "openai", "anthropic")
        sid = w.task()

        # Puts the builder, Documentation and research on OpenAI, the security reviewer
        # on the GLM Coding Plan, and the architecture reviewer and coordinator on the
        # Anthropic API.
        def edit(p):
            chain(p, "builder-a", OPENAI)
            # Documentation is of the build: with the builder, on OpenAI,
            # so that both reviewers are outside the builders' family.
            chain(p, "documentation", OPENAI)
            chain(p, "research", OPENAI)
            chain(p, "security-reviewer", GLM_PLAN)
            chain(p, "design-reviewer", CLAUDE_API)
            chain(p, "coordinator", CLAUDE_API)

        run_id = w.start(w.setup(sid, edit=edit))
        run_dir = w.wait_end(run_id)

        [outcome] = w.events(run_dir, "ticket_outcome")
        assert outcome["status"] == "awaiting_approval" and outcome["rounds_used"] == 2, outcome
        [post] = w.events(run_dir, "postrun_result")
        assert post["state"] == "passed" and post["failed"] == [], post
        assert reader.integrity_of(run_dir)["state"] == "passed"
        # The plan reviewer's block is what sent the change back; its pass is counted.
        votes = sorted((e["round"], e["role"], e["verdict"], e["family"], e["model"])
                       for e in w.events(run_dir, "verdict"))
        sec = [v for v in votes if v[1] == "security_reviewer"]
        assert [(r, v, m) for r, _, v, _, m in sec] == [
            (1, "block", "glm-coding/glm-5.3"), (2, "pass", "glm-coding/glm-5.3")], votes
        assert [s["action"] for s in w.events(run_dir, "synthesis")] == ["revise"]
        builds = w.events(run_dir, "build")
        assert {(b["model"], b["family"]) for b in builds} == {("openai/gpt-5.6-terra", "openai")}
        assert all(v[3] != "openai" for v in votes), "no reviewer is the builder's family"
        gates = w.events(run_dir, "gate")
        assert gates[-1]["failures"] == ["human_approval"], gates[-1]["failures"]
        # The reviewer ran on the plan (a plan call per review), the builder on the API.
        plan = w.events(run_dir, "plan_call")
        assert {(e["role"], e["route"]) for e in plan} == {("security_reviewer", "glm-coding")}
        assert all(e["outcome"] == "ok" for e in plan) and len(plan) == 2
        built = {(e["role"], e["route"]) for e in w.events(run_dir, "call_dispatched")}
        assert ("builder", "openai") in built
        assert not {r for r, route in built if route == "glm-coding"}
        # What the plan's runtime was sent: the security review, and nothing else.
        assert {r["role"] for r in w.seen("glm-coding")} == {"security_reviewer"}
        assert len(w.coding.world.messages_requests()) == len(w.seen("glm-coding")) > 0
        assert w.coding.world.foreign == [] and w.coding.anthropic_log == []
        assert w.api.posts == [], "the GLM API was not asked"
        assert {r["role"] for r in w.seen("openai")} <= {"builder", "rnd_compare"}
        assert "builder" in {r["role"] for r in w.seen("openai")}
        assert "security_reviewer" not in {r["role"] for r in w.seen("openai") + w.seen("anthropic")}
        assert w.script.unscripted == [], w.script.unscripted
    finally:
        w.close()
