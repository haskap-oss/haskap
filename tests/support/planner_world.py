# tests/support/planner_world.py
# Purpose: What Haskap's tests share: connections for in-process turns and subscription-only worlds.
# Used by: tests/planning/test_task_planner_plans.py, tests/planning/test_planner_search.py,
#   tests/journeys/test_prelive_routes.py, tests/support/correction_world.py,
#   tests/support/limit_world.py and 27 other test modules.
# Two things. `connected` says which connections exist for a turn that runs in the test's own
# process (a turn in the product runs in a sandboxed child whose supervisor reads them,
# harness.providers.chain.routes_now). And the worlds a subscription-only installation is met in: a
# stand-in for each plan's provider (OpenAI's Responses API for the ChatGPT plan, Anthropic for the
# Claude subscription, Z.ai's coding endpoint for the GLM Coding Plan, the Kimi account for Kimi
# Code), each answering Haskap's turn the way a model that has read src/paginate.py would:
# one question, then the task. The pinned runtimes (Codex, Claude Code) are the real ones; only the
# providers are stand-ins.
# `plan_ui(connection)` is the real UI server on those, with every key withheld and every child it
# starts really sandboxed: nothing here has an API key, so a request that reaches an API stand-in is
# a defect.

from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path

from tests.support.claude_fixture import toolchains_root
from tests.support.plan_standin import fill
from tests.support.vision_world import routes

# What Haskap says: it asks what the request leaves open, and once
# answered writes the task. The answer is recognised by its words, as the
# scripted model of the other journeys does.
QUESTION = ("I read `src/paginate.py`. The request settles partial pages. **Two cases it leaves "
            "open:**\n\n- For an empty list, should `total_pages` return 0 or 1?\n"
            "- For `per_page` below 1: raise `ValueError`, or keep today's `ZeroDivisionError`?")
TICKET = {"id": "T-1",
          "problem": "src/paginate.py:total_pages floors: total_pages([1,2,3], 2) returns 1 where "
                     "it must return 2. Use ceiling division and add a regression test.",
          "expected_files": ["src/paginate.py", "test_paginate.py"],
          "definition_of_done": "1. total_pages([1,2,3], 2) == 2. 2. The suite passes.",
          "acceptance_criteria": ["total_pages([1,2,3], 2) == 2", "The suite passes."],
          "new_files": [], "new_symbols": [], "external_names": []}
SETUP = {"builders": 1, "rounds": 1, "delegation": False,
         "verification": ["total_pages([1, 2, 3], 2) == 2 in a regression test"],
         "explanation": "A one-line fix with a regression test."}
OPENING = "Pagination drops the last partial page in total_pages."
ANSWER = "No pages; raise ValueError."


# Makes `ready` the connected, permitted and ready connections of the turns this test runs
# (`unusable`: {route: (state, reason)}).
# Returns: the route table.
# Side effects: monkeypatches harness.providers.chain.routes_now for the test.
def connected(monkeypatch, *ready: str, **unusable: tuple[str, str]) -> dict:
    rts = routes(*ready, **unusable)
    monkeypatch.setattr("harness.providers.chain.routes_now", lambda: rts)
    return rts


# A question Haskap answers in its reply alone, writing its empty
# refusal as the string "null" (a GLM-5.3 answer was seen to do so).
LOOKUP = "What is MAX_WORDS in src/paginate.py?"
LOOKUP_REPLY = "`MAX_WORDS` is 50,000: inputs longer than that are refused."


# Haskap's PROJECT CONTEXT block (harness.context.project_context.render_block), its
# lines ending at a blank line (escaped in a JSON text) or at the end.
PROJECT_CONTEXT = re.compile(r"PROJECT CONTEXT from other conversations.*?(?:\n\n|\\n\\n|\Z)",
                             re.DOTALL)


# Returns: text without its PROJECT CONTEXT blocks: what other conversations of the project said
#   is reference data, so a scripted Haskap never chooses its answer by it (a planner does
#   not take another conversation's goal for this one's). What the stand-ins record is unchanged.
def own_words(text: str) -> str:
    return PROJECT_CONTEXT.sub("", text)


# Haskap's turn for this conversation so far, as the fields of its answer schema
# (harness.agents.schemas.SpecOut): the lookup's answer, the question, or the ready task. It
# chooses by the conversation's own words (own_words).
def spec_fields(transcript: str) -> dict:
    transcript = own_words(transcript)
    if "max_words" in transcript.lower():
        return {"ready": True, "reply": LOOKUP_REPLY, "ticket": None, "setup": None,
                "notes": "null", "refusal": "null"}
    if "no pages" not in transcript.lower():
        return {"ready": False, "reply": QUESTION}
    return {"ready": True, "reply": "Ticket ready.", "ticket": TICKET, "setup": SETUP,
            "notes": "", "refusal": ""}


# Every string in a request body, joined: what a stand-in reads the conversation from.
def text_of(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(text_of(v) for v in value.values())
    if isinstance(value, list):
        return "\n".join(text_of(v) for v in value)
    return ""


# The pictures in a request body: image blocks of any provider's shape.
def count_images(value) -> int:
    if isinstance(value, dict):
        own = 1 if value.get("type") in ("image", "input_image", "image_url") else 0
        return own + sum(count_images(v) for v in value.values())
    if isinstance(value, list):
        return sum(count_images(v) for v in value)
    return 0


# What Haskap (harness.haskap_agents.planner, on the plan's own client) does on the
# same request: it asks its question (one survey, ask_questions) with its options, the
# recommended one first; answered with the first option, it proposes the task with a plan of
# catalog entries. Its turns call Haskap's MCP tools (ask_questions, propose_task), never a file
# tool.
PLANNER_QUESTION = {
    "question": "For an empty list, should `total_pages` return 0 or 1?",
    "options": [{"label": ANSWER.rstrip("."),
                 "detail": "total_pages([]) is 0, and per_page below 1 raises ValueError"},
                {"label": "One page; keep ZeroDivisionError"}],
    "why_recommended": "An empty list has no page to show."}
PLANNER_TASK = {
    "title": "Fix total_pages for partial pages",
    "goal": "total_pages counts the last partial page: total_pages([1,2,3], 2) is 2.",
    "done_when": ["total_pages([1, 2, 3], 2) == 2 in a regression test", "The suite passes."],
    "kill_criteria": ["the fix needs a change outside src/paginate.py"],
    "assumptions": ["an empty list has no pages", "per_page below 1 raises ValueError"],
    "plan": [{"entry": "mini-swe-agent", "entry_point": "solve",
              "does": "fix total_pages with ceiling division and add a regression test"}]}


# Returns: The names of Haskap's MCP tools a Responses request offers (Codex's mcp__haskap).
def haskap_tools(body: dict) -> set[str]:
    out = set()
    for it in (body.get("input") or []) + (body.get("tools") or []):
        if not isinstance(it, dict):
            continue
        spaces = it.get("tools") if it.get("type") == "additional_tools" else [it]
        for ns in spaces or []:
            if isinstance(ns, dict) and ns.get("name") == "mcp__haskap":
                out |= {t.get("name") for t in ns.get("tools") or [] if isinstance(t, dict)}
    return out


# Returns: What the person said in a Responses request: its user messages' text only (not the
#   instructions or the tools' descriptions, which mention the words a stand-in listens for).
def user_text(body: dict) -> str:
    return "\n".join(text_of(it.get("content")) for it in body.get("input") or []
                     if isinstance(it, dict) and it.get("role") == "user")


# Haskap's next Responses reply, from `call` and `text` (standin_responses): after
# a tool's answer, a short reply ending the turn; else, once the person answered "no pages", the
# task; else the question.
def planner_reply(body: dict, call, text, **kw) -> dict:
    items = [it for it in body.get("input") or [] if isinstance(it, dict)]
    last = items[-1] if items else {}
    if last.get("type") == "function_call_output":
        called = next((it.get("name") for it in reversed(items)
                       if it.get("type") == "function_call"), "")
        return text("I proposed the task." if called == "propose_task"
                    else "I asked my question.", **kw)
    if "no pages" in user_text(body).lower():
        return call("propose_task", PLANNER_TASK, namespace="mcp__haskap", **kw)
    return call("ask_questions", {"questions": [{k: PLANNER_QUESTION[k] for k in ("question", "options")}]},
                namespace="mcp__haskap", **kw)


# Only the conversation of a request (the opening message and what the person added), not the
# role's instructions: those mention the words a stand-in listens for.
def human_part(body: dict) -> str:
    t = text_of(body)
    return t.rsplit("This is the conversation so far", 1)[-1]


# ------------------------------------------------------------------ the worlds

# One subscription's stand-in provider and how to connect it. `requests()` are the model requests
# the provider saw, as {"transcript", "schema", "tools", "images"}; `limit(reset_at)` makes the
# provider refuse every request as the plan's usage limit; `clear()` ends that. Subclasses implement
# each method; `route`, `model` and `name` name the connection.
class Plan:
    route = ""
    model = ""
    name = ""

    # The environment that points Haskap at the stand-in ({} here).
    def env(self) -> dict[str, str]:
        return {}

    # Connects the plan as a person would.
    # Errors: NotImplementedError here.
    def connect(self) -> None:
        raise NotImplementedError

    # The model requests the provider saw.
    # Errors: NotImplementedError here.
    def requests(self) -> list[dict]:
        raise NotImplementedError

    # Makes the provider refuse at the plan's usage limit (resetting at `reset_at` when given).
    # Errors: NotImplementedError here.
    def limit(self, reset_at: float | None) -> None:
        raise NotImplementedError

    # Ends the limit.
    # Errors: NotImplementedError here.
    def clear(self) -> None:
        raise NotImplementedError

    # The usage limit Haskap recorded for this plan's account, if any.
    # Errors: NotImplementedError here.
    def recorded_limit(self) -> dict | None:
        raise NotImplementedError

    # Makes time pass: the recorded limit's reset time is then behind us.
    # Errors: NotImplementedError here.
    def expire_limit(self) -> None:
        raise NotImplementedError

    # Nothing to stop here.
    def close(self) -> None:
        pass


# The ChatGPT plan: the sign-in stand-in and a Responses API stand-in that answers Haskap;
# switch files in `switches` make it limited.
class ChatGPT(Plan):
    route, model, name = "chatgpt", "openai/gpt-5.6-terra", "ChatGPT plan"

    # Starts both stand-ins.
    def __init__(self, switches: Path):
        from tests.support.standin_openai_auth import OpenAIAuth
        from tests.support.standin_responses import Responses, call, text

        self.repo = ""
        self.switches = Path(switches)
        self.switches.mkdir(parents=True, exist_ok=True)
        self.auth = OpenAIAuth()
        self._text = text

        # The Responses answer: the plan-limit refusal (after one file read, or for the new Task
        # Planner one catalog read, with Codex's rate-limit headers when plan-reset holds a
        # time), or the planner's turn (today's planner's fields, or the new planner's tool
        # calls); a 400 for an unscripted schema.
        def answer(body, n):
            schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
            props = set(schema.get("properties") or {})
            new_planner = not props and "ask_questions" in haskap_tools(body)
            # planner-hold keeps the new planner's request waiting (a turn a person sees
            # working, and can stop) until it is removed, for at most two minutes.
            deadline = time.monotonic() + 120
            while new_planner and (self.switches / "planner-hold").exists() \
                    and time.monotonic() < deadline:
                time.sleep(0.1)
            if new_planner and (self.switches / "plan-limit").exists():
                f = self.switches / "plan-reset"
                headers = ({"x-codex-primary-used-percent": "100",
                            "x-codex-primary-window-minutes": "300",
                            "x-codex-primary-reset-at": f.read_text().strip()}
                           if f.exists() else {})
                last = (body.get("input") or [{}])[-1]
                if not (isinstance(last, dict) and last.get("type") == "function_call_output"):
                    return call("list_entries", {}, namespace="mcp__haskap", headers=headers)
                return {"status": 429, "error": {"type": "usage_limit_reached",
                                                 "message": "stand-in: usage limit reached"},
                        "headers": headers}
            if new_planner:
                return planner_reply(body, call, text)
            if "ready" not in props or "reply" not in props:
                return {"status": 400, "error": {"code": "unscripted", "message": str(sorted(props))}}
            if (self.switches / "plan-limit").exists():
                # The plan stops after the first thing the turn does (it reads
                # a file); the response before the refusal carries the rate
                # limit headers Codex reads the reset time from.
                f = self.switches / "plan-reset"
                headers = ({"x-codex-primary-used-percent": "100",
                            "x-codex-primary-window-minutes": "300",
                            "x-codex-primary-reset-at": f.read_text().strip()}
                           if f.exists() else {})
                acted = any(it.get("type") == "function_call_output"
                            for it in body.get("input") or [])
                if not acted and self.repo:
                    return call("file_editor", {"command": "view",
                                                "path": f"{self.repo}/src/paginate.py"},
                                namespace="mcp__haskap", headers=headers)
                return {"status": 429, "error": {"type": "usage_limit_reached",
                                                 "message": "stand-in: usage limit reached"},
                        "headers": headers}
            return text(json.dumps(fill(spec_fields(human_part(body)), schema)))

        self.api = Responses(answer)

    # Points Haskap's OpenAI sign-in and API base at the stand-ins.
    def env(self) -> dict[str, str]:
        return {"HASKAP_OPENAI_AUTH_BASE": self.auth.base,
                "HASKAP_OPENAI_API_BASE": self.api.base_url}

    # Signs in as a person would, without a browser.
    # Errors: AssertionError when the sign-in does not finish.
    def connect(self) -> None:
        import urllib.request

        from harness.subscription import openai_signin

        a = openai_signin.Attempt()
        urllib.request.urlopen(a.authorize_url, timeout=10).read()
        assert a.status == "done", a.message

    # The Responses requests seen, with the Haskap tools each offered.
    def requests(self) -> list[dict]:
        out = []
        for r in self.api.requests:
            b = r.get("body")
            if r["path"].endswith("/responses") and isinstance(b, dict):
                fmt = (b.get("text") or {}).get("format") or {}
                tools = sorted({t["name"] for it in b.get("input") or []
                                if it.get("type") == "additional_tools"
                                for ns in it.get("tools") or [] if ns.get("name") == "mcp__haskap"
                                for t in ns.get("tools") or []})
                out.append({"transcript": human_part(b), "schema": fmt.get("schema") or {},
                            "tools": tools, "images": count_images(b)})
        return out

    # Writes the plan-limit switch (and plan-reset with `reset_at`).
    def limit(self, reset_at: float | None) -> None:
        (self.switches / "plan-limit").write_text("1")
        if reset_at:
            (self.switches / "plan-reset").write_text(str(int(reset_at)))

    # Holds Haskap's requests (``on``), or lets them go.
    def hold(self, on: bool = True) -> None:
        f = self.switches / "planner-hold"
        f.write_text("1") if on else f.unlink(missing_ok=True)

    # Removes both switches.
    def clear(self) -> None:
        for n in ("plan-limit", "plan-reset"):
            (self.switches / n).unlink(missing_ok=True)

    # The limit recorded on the OpenAI account, or None.
    def recorded_limit(self) -> dict | None:
        from harness.subscription import store

        return store.public("openai").get("limit")

    # Moves the recorded limit's reset time a minute into the past.
    def expire_limit(self) -> None:
        from harness.subscription import store

        limit = dict(self.recorded_limit() or {})
        store.update("openai", limit={**limit, "reset_at": time.time() - 60})

    # Stops both stand-ins.
    def close(self) -> None:
        self.api.close()
        self.auth.close()


# The Claude subscription: the stand-in Anthropic answering Haskap, or a five-hour usage
# limit while `limited` is not False (a float or None, the reset time).
class Claude(Plan):
    route, model, name = "claude-code", "anthropic/claude-sonnet-5", "Claude subscription"

    # Starts the stand-in Anthropic under `root`.
    def __init__(self, root: Path):
        from tests.support.claude_standin import ClaudeWorld, answer_schema

        self.limited: float | None | bool = False

        # The rate-limit refusal while limited, else the planner's fields as the structured answer.
        def answer(body, n):
            if self.limited is not False:
                reset = self.limited
                return {"status": 429, "headers": {
                    "anthropic-ratelimit-unified-status": "rejected",
                    "anthropic-ratelimit-unified-representative-claim": "five_hour",
                    **({"anthropic-ratelimit-unified-reset": str(int(reset))} if reset else {})},
                    "body": {"type": "error", "error": {"type": "rate_limit_error",
                                                        "message": "limit"}}}
            schema = answer_schema(body)
            return {"structured": fill(spec_fields(human_part(body)), schema)}

        self.world = ClaudeWorld(Path(root) / "claude-world", answer=answer)

    # The stand-in's environment.
    def env(self) -> dict[str, str]:
        return self.world.env()

    # Signs in with Claude through the pinned Claude Code (claude_fixture.sign_in).
    def connect(self) -> None:
        from tests.support.claude_fixture import sign_in

        sign_in(self.world)

    # The Messages requests seen.
    def requests(self) -> list[dict]:
        from tests.support.claude_standin import answer_schema

        out = []
        for m in self.world.messages:
            b = m.get("body") if isinstance(m, dict) and "body" in m else m
            out.append({"transcript": human_part(b), "schema": answer_schema(b),
                        "tools": sorted(t.get("name") for t in b.get("tools") or []),
                        "images": count_images(b)})
        return out

    # Starts refusing at the usage limit, resetting at `reset_at` (None: no reset time).
    def limit(self, reset_at: float | None) -> None:
        self.limited = reset_at

    # Stops refusing.
    def clear(self) -> None:
        self.limited = False

    # The limit recorded on the Claude account, or None.
    def recorded_limit(self) -> dict | None:
        from harness.subscription import claude_signin

        return (claude_signin.account() or {}).get("limit")

    # Moves the recorded limit's reset time a minute into the past.
    def expire_limit(self) -> None:
        from harness.subscription import claude_signin

        claude_signin.update_account(limit={**(self.recorded_limit() or {}),
                                            "reset_at": time.time() - 60})

    # Stops the stand-in.
    def close(self) -> None:
        self.world.close()


# The GLM Coding Plan: the stand-in Z.ai coding endpoint answering Haskap, or Z.ai's 1308
# usage limit while limited.
class Glm(Plan):
    route, model, name = "glm-coding", "glm-coding/glm-5.3", "GLM Coding Plan"

    # Starts the stand-in under `root`.
    def __init__(self, root: Path):
        from tests.support.claude_standin import answer_schema
        from tests.support.zai_coding_world import ZaiCodingWorld, limit

        self.limited: float | None | bool = False

        # The usage-limit refusal while limited, else the planner's fields as the structured answer.
        def answer(body, n):
            if self.limited is not False:
                return limit("1308", reset_at=self.limited or None)
            return {"structured": fill(spec_fields(human_part(body)), answer_schema(body))}

        self.world = ZaiCodingWorld(Path(root) / "zai-world", answer=answer)

    # The stand-in's environment.
    def env(self) -> dict[str, str]:
        return self.world.env()

    # Saves the plan's key as a person would.
    def connect(self) -> None:
        from harness.runtime import provider_keys

        provider_keys.save("glm-coding", self.world.key)

    # The Messages requests seen.
    def requests(self) -> list[dict]:
        from tests.support.claude_standin import answer_schema

        out = []
        for m in self.world.messages:
            b = m["body"]
            out.append({"transcript": human_part(b), "schema": answer_schema(b),
                        "tools": sorted(t.get("name") for t in b.get("tools") or []),
                        "images": count_images(b)})
        return out

    # Starts refusing at the usage limit, resetting at `reset_at`.
    def limit(self, reset_at: float | None) -> None:
        self.limited = reset_at

    # Stops refusing.
    def clear(self) -> None:
        self.limited = False

    # The limit recorded on the GLM Coding Plan account, or None.
    def recorded_limit(self) -> dict | None:
        from harness.subscription import glm_coding

        return (glm_coding.account() or {}).get("limit")

    # Moves the recorded limit's reset time a minute into the past.
    def expire_limit(self) -> None:
        from harness.subscription import glm_coding

        glm_coding.update_account(limit={**(self.recorded_limit() or {}),
                                         "reset_at": time.time() - 60})

    # Stops the stand-in.
    def close(self) -> None:
        self.world.close()


# Returns what a model on Kimi Code answers Haskap (the Kimi Code CLI puts the answer
# schema in the message, which is where it is read from), recording each request in `seen`.
def kimi_script(seen: list):
    import re

    from tests.support.kimi_world import reply_text

    pattern = re.compile(r"matches this JSON schema:\n(\{.*\})", re.DOTALL)

    # Reads the schema and conversation from the messages, records them and answers the planner's
    # fields as JSON text.
    def answer(body, n):
        texts = "\n".join(
            m["content"] if isinstance(m.get("content"), str) else
            "\n".join(p.get("text", "") for p in m.get("content") or [] if isinstance(p, dict))
            for m in body.get("messages") or [])
        found = pattern.search(texts)
        schema = json.loads(found.group(1)) if found else {}
        seen.append({"transcript": texts.rsplit("This is the conversation so far", 1)[-1],
                     "schema": schema,
                     "tools": sorted(t["function"]["name"] for t in body.get("tools") or []),
                     "images": count_images(body)})
        return reply_text(json.dumps(fill(spec_fields(seen[-1]["transcript"]), schema)))

    return answer


# Kimi Code through the Kimi sign-in: the Kimi Code CLI (its stand-in,
# tests/support/kimi_cli_standin.py) signed in to the stand-in Kimi account.
class Kimi(Plan):
    route, model, name = "kimi-code", "kimi-code/kimi-for-coding", "Kimi Code"

    # Starts the stand-in Kimi account answering with kimi_script.
    def __init__(self, root: Path):
        from tests.support.kimi_world import KimiWorld

        self.root = Path(root)
        self.seen: list[dict] = []
        self.world = KimiWorld(script=kimi_script(self.seen))

    # The account's environment, the stand-in CLI and its switches folder.
    def env(self) -> dict[str, str]:
        from harness.subscription import kimi_server
        from tests.support.kimi_fixture import STANDIN

        switches = self.root / "kimi-switches"
        switches.mkdir(exist_ok=True)
        return {**self.world.env(), kimi_server.STANDIN_ENV: str(STANDIN),
                "HASKAP_KIMI_STANDIN_SWITCHES": str(switches)}

    # Signs in to the stand-in account through the CLI (kimi_fixture.sign_in).
    def connect(self) -> None:
        from tests.support.kimi_fixture import sign_in

        sign_in(self.world)

    # The requests the script recorded.
    def requests(self) -> list[dict]:
        return list(self.seen)

    # Makes the account answer with Kimi Code's five-hour limit; `reset_at` is unused.
    def limit(self, reset_at: float | None) -> None:
        self.world.mode = "5h"

    # Makes the account answer normally again.
    def clear(self) -> None:
        self.world.mode = ""

    # The limit recorded on the Kimi account, or None.
    def recorded_limit(self) -> dict | None:
        from harness.subscription import kimi_signin

        return (kimi_signin.account() or {}).get("limit")

    # Nothing to do (Kimi names no reset time).
    def expire_limit(self) -> None:
        pass            # Kimi names no reset time: nothing is waiting for one

    # Stops the Kimi server Haskap started and the stand-in account.
    def close(self) -> None:
        from harness.subscription import kimi_server

        kimi_server.stop()
        self.world.close()


PLANS = {"chatgpt": ChatGPT, "claude-code": Claude, "glm-coding": Glm, "kimi-code": Kimi}


# ------------------------------------------------------------------ the real UI on one plan

ISOLATED = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
            "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER", "HASKAP_JOURNEY_BARE",
            "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_BLOCK", "HASKAP_JOURNEY_SPEC_HOLD",
            "HASKAP_JOURNEY_SPEC_FAIL", "HASKAP_JOURNEY_AUTH_FAIL", "HASKAP_JOURNEY_PUBLISH_FAIL",
            "HASKAP_DEMO_CAREFUL", "HASKAP_DEMO_LARGE", "HASKAP_JOURNEY_GOOD_KEY",
            "HASKAP_PROVIDER_ENDPOINTS", "HASKAP_SCRIPTED_TOKENS",
            "HASKAP_LOCAL_ONLY", "LITELLM_MODE", "LITELLM_LOCAL_MODEL_COST_MAP",
            "HASKAP_OPENAI_AUTH_BASE", "HASKAP_OPENAI_API_BASE", "HASKAP_TOOLCHAINS",
            "HASKAP_JOURNEY_CHANGE", "HASKAP_JOURNEY_SELECT_ANYWAY", "HASKAP_JOURNEY_DELEGATE",
            "HASKAP_CLAUDE_CODE_HOME", "HASKAP_GLM_CODING_HOME",
            "HASKAP_CLAUDE_STANDIN", "HASKAP_CLAUDE_STANDIN_CA", "HASKAP_CLAUDE_STANDIN_PAGE")


# Starts the real UI server on the stand-ins with a subscription-only installation: no API key
# anywhere (withheld from the environment and the saved keys), `route`'s plan connected and the
# Haskap’s profile saved on it, and a working copy of the stand-in repository chosen as the
# target.
# Inputs: connect and save_planner can leave those steps out; keys keeps the API connections the
#   stand-in installation otherwise has (Anthropic and OpenAI), for a test of what a plan must never
#   do while they exist.
# Returns: (ui, plan); ui is standin.start_ui's result with plan, tmp, switches and repo. Stop it
#   with stop_plan_ui.
def plan_ui(route: str, tmp_path: Path, monkeypatch, *, connect: bool = True,
            save_planner: bool = True, keys: bool = False):
    from harness.github import client as gh_client
    from tests.support import standin

    for name in ISOLATED:
        monkeypatch.setenv(name, os.environ.get(name, ""))
    # Keys this installation has nowhere: not exported, not saved.
    monkeypatch.setenv("HASKAP_JOURNEY_WITHHOLD_KEYS",
                       "" if keys else "ANTHROPIC_API_KEY OPENAI_API_KEY")
    # The installed runtimes, found before the stand-ins move the data home.
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
    monkeypatch.setenv("HASKAP_GLM_CODING_HOME", str(tmp_path / "glm-coding"))
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    switches = standin.switches_dir("planner", tmp_path.name)
    plan = ChatGPT(switches) if route == "chatgpt" else PLANS[route](tmp_path)
    for k, v in plan.env().items():
        monkeypatch.setenv(k, v)
    ui = standin.start_ui(tmp_path, switches)
    ui.update(plan=plan, tmp=tmp_path, switches=switches)
    # Chosen as a person would before describing a task: a working copy of the
    # repository the stand-in GitHub holds (src/paginate.py has the bug).
    import subprocess

    repo = tmp_path / "repo"
    subprocess.run(["git", "clone", "-q", str(ui["bare"]), str(repo)], check=True,
                   capture_output=True)
    ui["state"].target_override = repo
    ui["repo"] = repo
    plan.repo = str(repo)
    # GitHub connected (the stand-in's token), as a person has before describing a task: the start
    # page stays locked until GitHub is connected and a repository chosen (the owner's rule).
    from harness.github import auth

    auth.save_token(standin.TOKEN)
    if connect:
        plan.connect()
    from harness.runtime import agent_profiles as ap

    if save_planner:
        ap.save("spec", {"route": plan.route, "model": plan.model}, [])
    else:
        ap.clear("spec")       # the stand-in installation's own profile is not this person's
    return ui, plan


# Stops the UI server, its runs, its sign-in mailbox, its turn threads and children (killing what
# does not end), the plan's stand-ins and the switches folder.
def stop_plan_ui(ui: dict) -> None:
    from tests.support import standin

    ui["httpd"].shutdown()
    ui["httpd"].server_close()
    standin.stop_runs(ui)
    standin.stop_signin(ui)
    state = ui["state"]
    deadline = time.monotonic() + 60
    for t in list(getattr(state, "_turns", {}).values()):
        t.join(timeout=max(0.1, deadline - time.monotonic()))
    for child in list(state.started.values()):
        try:
            child.process.wait(timeout=60)
        except Exception:  # noqa: BLE001 - kill what will not end
            child.process.kill()
            child.process.wait(timeout=10)
    ui["plan"].close()
    shutil.rmtree(ui["switches"], ignore_errors=True)


# The body of a `plan_ui_for` fixture (a test module defines the fixture, so the name is its own).
# Returns: yields a function, `plan_ui_for("chatgpt")`, that starts the real UI on that plan; every
#   UI it made is stopped after.
def plan_ui_factory(tmp_path, monkeypatch):
    made: list[dict] = []

    # Starts one plan UI and remembers it for teardown.
    def make(route: str, **kw):
        ui, plan = plan_ui(route, tmp_path, monkeypatch, **kw)
        made.append(ui)
        return ui, plan

    yield make
    for ui in made:
        stop_plan_ui(ui)


# ------------------------------------------------------------------ talking to it

# Sends a request as the signed-in page makes it.
# Returns: (status, decoded JSON body), for error statuses too.
def api(ui: dict, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    import urllib.error
    import urllib.request

    req = urllib.request.Request(ui["base"] + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("X-Haskap-Session", ui["session"])
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


# Waits until the conversation's agent turn is over.
# Returns: the conversation view.
# Errors: AssertionError after `timeout` seconds.
def settle(ui: dict, sid: str, timeout: float = 240.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        _, view = api(ui, "GET", f"/api/session/{sid}")
        if not view.get("in_flight"):
            return view
        time.sleep(0.3)
    raise AssertionError("the agent's turn did not end")


# Sends a person's message in the conversation and waits for the turn.
# Returns: the conversation view.
# Errors: AssertionError unless the message is accepted (202).
def send(ui: dict, sid: str, text: str) -> dict:
    status, out = api(ui, "POST", f"/api/session/{sid}/turn",
                      {"text": text, "request_id": "req-" + text[:6].replace(" ", "-")})
    assert status == 202, out
    return settle(ui, sid)


# Opens a conversation with `text`.
# Returns: its session id.
# Errors: AssertionError unless it is accepted (202).
def open_conversation(ui: dict, text: str = OPENING) -> str:
    import uuid

    status, out = api(ui, "POST", "/api/session",
                      {"objective": text, "request_id": "req-" + uuid.uuid4().hex})
    assert status == 202, out
    return out["session_id"]


# Retries the conversation's last turn and waits for it.
# Returns: the conversation view.
def retry(ui: dict, sid: str, request_id: str) -> dict:
    status, out = api(ui, "POST", f"/api/session/{sid}/retry", {"request_id": request_id})
    assert status == 202, out
    return settle(ui, sid)


# A run's audit events; [] without an audit log.
def audit_of(ui: dict, run_id: str) -> list[dict]:
    path = ui["state"].runs_root / run_id / "audit.jsonl"
    return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
