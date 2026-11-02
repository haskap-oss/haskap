# dev/tools/plan_check.py
# Purpose: Runs one visual inspection on the ChatGPT plan through Codex (or local stand-ins) and reports what happened.
# Used by: scripts.plan_probe (choose_model); run directly (`.venv/bin/python scripts/plan_check.py --plan`);
#   tests/subscriptions/test_plan_check.py runs it as a subprocess.
#
# The module docstring below is kept: main() uses its first paragraph as the
# argparse description (--help).
"""The first real check of ChatGPT plan usage: one visual inspection of a local
page (tests/fixtures/static-counter), Subscription only, once.

    .venv/bin/python scripts/plan_check.py --plan
        what it would do, with which account and model; sends nothing to a model
    .venv/bin/python scripts/plan_check.py --stand-in
        the whole path against local stand-ins of OpenAI; no plan usage
    .venv/bin/python scripts/plan_check.py --start
        the real check: uses your ChatGPT plan, once (a second needs --again)

What it is: Haskap takes screenshots of the page in its browser sandbox and
asks the visual inspector, through the pinned Codex runtime on your plan, to
review them; the inspector may ask for closer views with Haskap's one tool.
Nothing is changed, committed or published.

Its bounds: Subscription only, so no API key is used: none is loaded in this
process and no proxy is started, so there is no API path at all. One
attempt, no retries. At most --max-requests model requests (the runtime is
stopped at the bound) and --seconds of time. One viewport.

What it records, in ``plan-checks/<time>/report.json`` under Haskap's state
folder (``harness.paths.state_dir``; a temporary directory with --stand-in): whether authentication worked, whether the model was accepted,
whether the images and the tool reached the service, whether the task
completed, and any limit or unexpected billing route. It does not show that
quota exhaustion, automatic continuation, API fallback or other models work.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

FIXTURE = ROOT / "tests" / "fixtures" / "static-counter"
# The fixture's start command; launch.from_command makes the launch the browser session takes.
APP = {"command": "python3 -m http.server 8000", "port": 8000, "path": "/"}
VIEWPORTS = [[1280, 800]]
PREFERRED = ("gpt-5.6-terra", "gpt-5.6-sol")
NOT_SHOWN = ["that quota exhaustion is handled (no limit was reached on purpose)",
             "that automatic continuation works", "that API fallback works (it is off)",
             "that any other model or role works"]


# Returns: Where real checks keep their reports: plan-checks/ under Haskap's
#   state folder.
def state_dir() -> Path:
    from harness.paths import state_dir as haskap_state

    return haskap_state() / "plan-checks"


# Picks the model for the check from the saved ChatGPT account. Sends nothing.
# Returns: (model, problems): wanted when OpenAI lists it for the account and
#   the pinned runtime records it as taking images, else the first such model
#   in PREFERRED, else the first such model by name; or ("", the reasons none
#   can be used).
def choose_model(wanted: str = "") -> tuple[str, list[str]]:
    from harness.subscription import policy

    acc = policy.Account.load("openai")
    if not acc.connected:
        return "", ["no ChatGPT account is connected: Settings, Model providers, Continue with ChatGPT"]
    if acc.auth_state == "expired":
        return "", ["the ChatGPT sign-in has expired: sign in again in Settings, Model providers"]
    if acc.models is None:
        return "", [("OpenAI's model list has not been read: press Refresh model list in "
                     "Settings, Model providers (it sends no inference request)")]
    usable = [m for m in acc.models if "image" in (acc.known.get(m) or {}).get("input_modalities", [])]
    if wanted:
        if wanted not in acc.models:
            return "", [f"OpenAI does not list {wanted} for this account"]
        if wanted not in usable:
            return "", [f"the pinned runtime does not record image input for {wanted}"]
        return wanted, []
    for m in PREFERRED:
        if m in usable:
            return m, []
    if usable:
        return min(usable), []
    return "", ["no model OpenAI lists for this account is recorded by the runtime as taking images"]


# Returns: What the check would do: the account, model (or why none), Codex
#   runtime, fixture and bounds. Sends nothing.
def plan(args, model: str, why: list[str]) -> dict:
    from harness.runtime import toolchains
    from harness.subscription import store

    pub = store.public("openai")
    rt = toolchains.codex()
    return {"check": "one visual inspection of a local page, Subscription only",
            "account": {k: pub.get(k) for k in ("auth_state", "email", "plan", "models",
                                                "limit")},
            "model": model or None, "model_problem": why or None,
            "runtime": f"Codex {rt['version']}" if rt else "not installed (./setup.sh install codex)",
            "fixture": str(FIXTURE.relative_to(ROOT)), "viewports": VIEWPORTS,
            "bounds": {"model_requests_at_most": args.max_requests, "seconds_at_most": args.seconds,
                       "attempts": 1, "retries": 0},
            "api_keys": "not used: none loaded, no proxy; Subscription only",
            "publication": "none: nothing is changed, committed or published",
            "expected": "about 2 to 6 plan requests: the screenshots, perhaps a closer view, "
                        "then the review"}


# Removes every variable whose name ends in _API_KEY from this process's
# environment.
# Returns: The names removed (never values).
def _drop_api_keys() -> list[str]:
    gone = [n for n in os.environ if n.upper().endswith("_API_KEY")]
    for n in gone:
        del os.environ[n]
    return gone


# Runs the visual inspector once on model with the ChatGPT plan as its only
# route, on a temporary copy of the fixture, with records under out/check. An
# exception from the role is kept in the report, not raised.
# Returns: report()'s dict.
# Side effects: Sets HASKAP_PLAN_MAX_REQUESTS and HASKAP_PLAN_RETRIES in this
#   process; uses the plan (unless stood in).
async def run_check(model: str, out: Path, *, max_requests: int, seconds: int) -> dict:
    from types import SimpleNamespace

    from harness.agents import sdk_stages
    from harness.config import ModelSpec, load_config
    from harness.specialists import launch, runners
    from harness.subscription import policy, store

    os.environ["HASKAP_PLAN_MAX_REQUESTS"] = str(max_requests)
    os.environ["HASKAP_PLAN_RETRIES"] = "0"
    config_path = ROOT / "config" / "pipeline.yaml"
    config = load_config(config_path).model_copy(update={
        "runs_root": out, "role_timeout_seconds": seconds, "max_iterations_per_agent": max_requests})
    spec = ModelSpec(model=f"openai/{model}", api_key_env="OPENAI_API_KEY")
    run_dir = out / "check"
    # The visual inspector's chain: the model on the ChatGPT plan, nothing behind it.
    billing = policy.RunBilling.from_definition({"parameters": {"agents": {"visual-inspector": {
        "profile": "visual-inspector", "parent": None, "edited": False,
        "chain": [{"route": "chatgpt", "model": spec.model}]}}}}, run_dir)
    policy.BILLING.set(billing)
    work = Path(tempfile.mkdtemp(prefix="haskap-plan-check-"))
    app = work / "app"
    shutil.copytree(FIXTURE, app)
    specialist = SimpleNamespace(profile=SimpleNamespace(ref="visual-inspector@1",
                                                         authority=SimpleNamespace(kind="advisory")),
                                 model=spec, timeout_seconds=seconds)
    ticket = SimpleNamespace(id="PLAN-CHECK-1", problem="Review the counter page's layout and "
                             "readability at this screen size.",
                             definition_of_done="1. Report what you see; report problems only "
                                                "where a screenshot shows them.")
    seen: dict = {}

    # Runs the traced role call, noting the images sent, the conversation and any
    # error for the report.
    # Returns: run_traced_role()'s (result, conversation).
    async def traced(**kw):
        seen["images"] = [str(p) for p in kw.get("images") or []]
        try:
            res, conv = await sdk_stages.run_traced_role(tracer=None, ledger=None, **kw)
        except BaseException as exc:
            seen["error"] = exc
            raise
        seen["conv"] = conv
        return res, conv

    before = store.public("openai")
    t0 = time.time()
    result, error = None, None
    try:
        result = await runners.visual_inspection(
            traced=traced, ticket=ticket, candidate_id=None, revision="0" * 40, app_dir=app,
            run_dir=run_dir, specialist=specialist, app=launch.from_command(APP), viewports=VIEWPORTS, config=config,
            config_path=config_path, round_no=1)
    except Exception as exc:  # noqa: BLE001 - one attempt: the error is the result
        error = exc
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return report(model, before, store.public("openai"), seen, result, error, run_dir,
                  time.time() - t0, max_requests)


# Returns: The check's report: authentication and model acceptance (from the
#   failure kind and whether any request was answered), the images and tool
#   calls, the task result, billing transitions from billing.jsonl, plan usage,
#   and what the check does not show.
def report(model, before, after, seen, result, error, run_dir, seconds, max_requests) -> dict:
    from harness.subscription import classify

    exc = error or seen.get("error")
    failure = getattr(exc, "failure", None)
    conv = seen.get("conv") or getattr(exc, "conversation", None)
    usage = getattr(conv, "usage", {}) or {}
    items = list(getattr(conv, "items", []) or [])
    calls = [i for i in items if i.get("type") == "mcpToolCall"]
    answered = int(usage.get("requests", 0))
    kind = getattr(failure, "kind", "")
    auth = ("failed" if kind == classify.AUTH else "worked" if answered or getattr(conv, "thread_id", "")
            else "not reached")
    model_res = ("refused" if kind in (classify.UNSUPPORTED, classify.REFUSED)
                 else "accepted" if answered else "not reached")
    images = seen.get("images") or []
    billing_path = Path(run_dir) / "billing.jsonl"
    moves = [json.loads(x) for x in billing_path.read_text().splitlines()] if billing_path.exists() else []
    task = ("completed" if result is not None and getattr(result, "outcome", "") == "reported"
            else "stopped" if exc is not None else "no answer")
    return {
        "model": model, "seconds": round(seconds, 1),
        "authentication": {"result": auth, "before": before.get("auth_state"),
                           "after": after.get("auth_state")},
        "model_accepted": {"result": model_res, "model": model,
                           "evidence": f"{answered} model request(s) answered by the service"},
        "tools_and_images": {
            "images_in_opening_message": len(images),
            "service_answered_that_request": answered >= 1,
            "tool_offered": "haskap_closer_view",
            "tool_calls": len(calls),
            "tool_results_returned": sum(1 for c in calls if c.get("status") == "completed"),
            "note": "Haskap gave the runtime the images and the tool; that the service answered "
                    "is shown, not what the model made of the images"},
        "task": {"result": task, "summary": getattr(result, "summary", "") if result else "",
                 "findings": len(getattr(result, "findings", []) or []) if result else 0,
                 "error": f"{type(exc).__name__}: {exc}"[:600] if exc is not None else ""},
        "limits_and_billing": {
            "limit_or_failure": failure.view() if failure is not None else None,
            "billing_transitions": moves,
            "api_requests": 0, "api_keys_loaded": False,
            "note": "Subscription only, with no API key loaded and no proxy: any API route would "
                    "have failed rather than spent"},
        "plan_usage": {"requests": answered, "input_tokens": usage.get("input", 0),
                       "cached_tokens": usage.get("cached", 0),
                       "output_tokens": usage.get("output", 0),
                       "request_bound": max_requests},
        "thread_id": getattr(conv, "thread_id", "") or "",
        "not_shown": NOT_SHOWN,
        "records": str(run_dir),
    }


# Replaces OpenAI with local stand-ins: a signed-in account (signed in through
# the stand-in authorization) and a model that asks for one closer view, then
# answers.
# Returns: The stand-ins and their temporary directory.
# Side effects: Isolates this process under that directory
#   (harness.runtime.isolation.isolate_process), then sets the environment to the
#   stand-ins and local-only mode; the stand-in authorization signs the account in.
def stand_in() -> object:
    from tests.support.plan_standin import fill
    from tests.support.standin_openai_auth import OpenAIAuth
    from tests.support.standin_responses import Responses, call, text

    tmp = Path(tempfile.mkdtemp(prefix="haskap-plan-check-standin-"))
    # Every Haskap place in tmp, a scratch root (not only the state folder).
    from harness.runtime.isolation import isolate_process

    isolate_process(tmp)
    auth = OpenAIAuth()

    # Returns: The stand-in model's next answer: a closer-view call first, then the
    #   findings.
    def script(body, n):
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        done = any(it.get("type") == "function_call_output" for it in body.get("input", []))
        if not done:
            return call("haskap_closer_view", {"screenshot": "S1", "x": 0, "y": 0, "width": 400,
                                               "height": 200}, namespace="mcp__haskap")
        return text(json.dumps(fill({"findings": [], "looked_at": ["S1"],
                                     "overall": "Readable; nothing overlaps."}, schema)))

    api = Responses(script, models=("gpt-5.6-terra",))
    os.environ.update({"HASKAP_SUBSCRIPTIONS": str(tmp / "subs"), "XDG_STATE_HOME": str(tmp / "state"), "HASKAP_LAYOUT": "xdg",
                       "HASKAP_OPENAI_AUTH_BASE": auth.base, "HASKAP_OPENAI_API_BASE": api.base_url,
                       "HASKAP_LOCAL_ONLY": "1"})
    import urllib.request

    from harness.subscription import openai_signin

    a = openai_signin.Attempt()
    urllib.request.urlopen(a.authorize_url, timeout=10).read()
    return {"auth": auth, "api": api, "tmp": tmp}


# Runs one of --plan, --stand-in or --start, after removing API key variables
# from this process. A real check is refused (exit 2) when this process is
# local-only or an earlier one left its started.json marker (unless --again);
# the marker is written before the check starts.
# Returns: 0 when the review completed (or the plan found a model), 1 when no
#   model can be used or the review did not complete, 2 when refused.
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--stand-in", action="store_true")
    ap.add_argument("--start", action="store_true", help="the real check, on your ChatGPT plan")
    ap.add_argument("--again", action="store_true", help="allow a second real check")
    ap.add_argument("--model", default="", help="a vision model OpenAI lists for the account")
    ap.add_argument("--max-requests", type=int, default=6)
    ap.add_argument("--seconds", type=int, default=300)
    args = ap.parse_args()
    if sum([args.plan, args.stand_in, args.start]) != 1:
        ap.error("choose one of --plan, --stand-in, --start")
    if not 1 <= args.max_requests <= 12 or not 30 <= args.seconds <= 900:
        ap.error("--max-requests 1-12, --seconds 30-900")
    gone = _drop_api_keys()
    standins = stand_in() if args.stand_in else None
    if args.start and os.environ.get("HASKAP_LOCAL_ONLY") == "1":
        print("refusing: this process only reaches local stand-ins (HASKAP_LOCAL_ONLY=1)",
              file=sys.stderr)
        return 2
    model, why = choose_model(args.model)
    p = plan(args, model, why)
    if gone:
        p["api_keys"] += f"; removed from this process: {', '.join(sorted(gone))}"
    print(json.dumps(p, indent=1))
    if args.plan:
        return 0 if model else 1
    if not model:
        print("not starting: " + "; ".join(why), file=sys.stderr)
        return 1
    marker = state_dir() / "started.json"
    if args.start and marker.exists() and not args.again:
        print(f"not starting: a real check already ran ({marker}); pass --again for another",
              file=sys.stderr)
        return 2
    out = (Path(tempfile.mkdtemp(prefix="haskap-plan-check-out-")) if args.stand_in
           else state_dir() / time.strftime("%Y%m%d-%H%M%S"))
    out.mkdir(parents=True, exist_ok=True)
    if args.start:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"at": time.time(), "records": str(out), "model": model}))
    rep = asyncio.run(run_check(model, out, max_requests=args.max_requests, seconds=args.seconds))
    rep["mode"] = "stand-in (no OpenAI)" if args.stand_in else "real (your ChatGPT plan)"
    (out / "report.json").write_text(json.dumps(rep, indent=1, default=str))
    print(json.dumps(rep, indent=1, default=str))
    if standins is not None:
        standins["api"].close()
        standins["auth"].close()
    return 0 if rep["task"]["result"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
