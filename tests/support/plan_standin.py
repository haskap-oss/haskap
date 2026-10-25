# tests/support/plan_standin.py
# Purpose: ChatGPT plan stand-ins for whole runs: the sign-in server and a scripted Responses API.
# Used by: scripts/plan_check.py, scripts/plan_probe.py, scripts/demo_walkthrough.py,
#   tests/support/planner_world.py, tests/support/correction_world.py and 52 other test modules.
# The Responses API answers each role the way tests.support.standin's scripted model does. Runs
# reach these through the real path: the run's supervisor starts the pinned Codex runtime with the
# stand-in account's token, the runtime calls this Responses API, and the role's tools are
# Haskap's, over MCP. Roles on API keys are still answered by the scripted model inside the run.
# Switch files, in `switches`:
# * `plan-limit`: the builder's plan stops at a usage limit after its tool call (a 429 with
#   usage_limit_reached). If `plan-reset` holds a Unix time, the tool call's response and the 429
#   carry the rate-limit headers Codex reads, so the limit comes with that reset time.
# * `plan-down`: every plan request is refused with a 503.

from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path

import pytest

from tests.support.standin_openai_auth import OpenAIAuth
from tests.support.standin_responses import Responses, call, text

NS = "mcp__haskap"
FIX = ("printf 'def total_pages(items, per_page):\\n    return -(-len(items) // per_page)\\n'"
       " > src/paginate.py && printf '\\nfrom src.paginate import total_pages\\n\\n\\n"
       "def test_a_partial_last_page_counts():\\n    assert total_pages([1, 2, 3], 2) == 2\\n'"
       " >> test_paginate.py && echo fixed")


# A skip mark for tests that need the pinned Codex runtime.
# Errors: RuntimeError instead of a skip when HASKAP_CODEX_TESTS=required (make test-browser);
#   through pinned.check_found when the runtime found is not the pinned installation.
def needs_codex():
    from harness.runtime import toolchains
    from tests.support import pinned

    found = toolchains.codex()
    # From the pinned installation only, links resolved (tests.support.pinned).
    pinned.check_found(found, toolchains.root(), "Codex")
    missing = found is None
    if missing and os.environ.get("HASKAP_CODEX_TESTS") == "required":
        raise RuntimeError("HASKAP_CODEX_TESTS=required, and the pinned Codex runtime is not "
                           "installed: run ./setup.sh install codex")
    return pytest.mark.skipif(missing, reason="the pinned Codex runtime is not installed "
                                              "(./setup.sh install codex)")


# A skip mark for tests that need Playwright (installed by ./setup.sh): the browser sandbox takes
# its screenshots with it.
# Errors: RuntimeError instead of a skip when HASKAP_BROWSER_TESTS=required.
def needs_playwright():
    import importlib.util

    missing = importlib.util.find_spec("playwright") is None
    if missing and os.environ.get("HASKAP_BROWSER_TESTS") == "required":
        raise RuntimeError("HASKAP_BROWSER_TESTS=required, and Playwright is not installed: "
                           "run ./setup.sh")
    return pytest.mark.skipif(missing, reason="Playwright is not installed (./setup.sh)")


# Follows $ref links in a schema to the definition they name.
def _resolve(s: dict, defs: dict) -> dict:
    while isinstance(s, dict) and "$ref" in s:
        s = defs.get(s["$ref"].rsplit("/", 1)[-1], {})
    return s


# Returns `value` with every property a strict schema requires and the script left out set to
# null (the role's optional fields), following $ref, anyOf, objects and arrays.
def fill(value, schema: dict, defs: dict | None = None):
    defs = defs if defs is not None else (schema.get("$defs") or {})
    s = _resolve(schema, defs)
    if "anyOf" in s and not s.get("properties"):
        for alt in s["anyOf"]:
            alt = _resolve(alt, defs)
            if alt.get("type") == "object" and isinstance(value, dict):
                return fill(value, alt, defs)
            if alt.get("type") == "array" and isinstance(value, list):
                return fill(value, alt, defs)
        return value
    if isinstance(value, dict) and s.get("properties"):
        out = {}
        for k, sub in s["properties"].items():
            out[k] = fill(value[k], sub, defs) if k in value else None
        return out
    if isinstance(value, list) and s.get("items"):
        return [fill(v, s["items"], defs) for v in value]
    return value


# The ChatGPT plan for one test: the OpenAI sign-in stand-in and a Responses API stand-in that
# answers research, the builder and reviewers by their answer schema; the switch files change it.
# State: `unscripted` lists the schemas no script answered.
class PlanWorld:
    # Starts the sign-in server (with ChatGPT plan `plan`) and the Responses stand-in.
    def __init__(self, switches: Path, *, plan: str = "plus"):
        self.switches = Path(switches)
        self.switches.mkdir(parents=True, exist_ok=True)
        self.auth = OpenAIAuth(plan=plan)
        self.api = Responses(self.answer)
        self.unscripted: list = []

    # The variables that point Haskap's sign-in and API base URLs at the stand-ins.
    def env(self) -> dict[str, str]:
        return {"HASKAP_OPENAI_AUTH_BASE": self.auth.base, "HASKAP_OPENAI_API_BASE": self.api.base_url}

    # Signs in as the user would on OpenAI's page, without a browser (the stand-in approves at once).
    # Errors: AssertionError when the sign-in attempt does not finish.
    def sign_in(self) -> None:
        from harness.subscription import openai_signin

        a = openai_signin.Attempt()
        urllib.request.urlopen(a.authorize_url, timeout=10).read()
        assert a.status == "done", a.message

    # The Codex rate-limit headers with plan-reset's time, or {} without that switch.
    def _limit_headers(self) -> dict:
        f = self.switches / "plan-reset"
        if not f.exists():
            return {}
        return {"x-codex-primary-used-percent": "100", "x-codex-primary-window-minutes": "300",
                "x-codex-primary-reset-at": f.read_text().strip()}

    # The Responses stand-in's answer to request `n`: 503 with plan-down; approaches; the builder's
    # terminal call then its report (or the 429 limit with plan-limit); a reviewer's look then pass.
    # Returns: a scripted step; a 400 error (noted in `unscripted`) for any other schema.
    def answer(self, body: dict, n: int):
        if (self.switches / "plan-down").exists():
            return {"status": 503, "error": {"code": "subscription_sharing_usage_unavailable",
                                             "message": "stand-in: plan usage unavailable"}}
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        props = set(schema.get("properties") or {})
        items = body.get("input") or []
        acted = any(it.get("type") == "function_call_output" for it in items)
        if "approaches" in props:
            return text(json.dumps(fill({"approaches": [
                {"id": f"A{i}", "overview": f"approach {i}", "tradeoffs": "t"} for i in (1, 2)]},
                schema)))
        if "implemented" in props:
            limited = (self.switches / "plan-limit").exists()
            if limited and acted:
                return {"status": 429, "error": {"type": "usage_limit_reached",
                                                 "message": "stand-in: usage limit reached"},
                        "headers": self._limit_headers()}
            if not acted:
                return call("terminal", {"command": FIX}, namespace=NS,
                            headers=self._limit_headers() if limited else {})
            return text(json.dumps(fill({"implemented": True, "what_changed": "ceiling division",
                                         "test_added": "test_a_partial_last_page_counts"}, schema)))
        if "verdict" in props:
            if not acted:
                return call("terminal", {"command": "cat src/paginate.py"}, namespace=NS)
            return text(json.dumps(fill({
                "verdict": "pass",
                "reasoning": "total_pages now rounds up; the new test covers 3 items at 2 per page.",
                "checked": ["src/paginate.py", "test_paginate.py"]}, schema)))
        self.unscripted.append(sorted(props))
        return {"status": 400, "error": {"code": "unscripted",
                                         "message": "plan stand-in: no script for " + str(sorted(props))}}

    # Stops both stand-ins.
    def close(self) -> None:
        self.api.close()
        self.auth.close()


# The Unix time `seconds` from now, as an integer.
def reset_in(seconds: float) -> int:
    return int(time.time() + seconds)
