# dev/tools/live_check.py
# Purpose: Runs one browser acceptance check of the counter fixture per provider API, under a fixed spending envelope.
# Used by: run directly (`.venv/bin/python scripts/live_check.py --plan`); no Makefile target;
#   tests/journeys/test_node_journeys.py loads it by path and runs main().
#
# The module docstring below is kept: main() uses its first paragraph as the
# argparse description (--help).
"""The smallest live check: one browser acceptance check of the counter page
(tests/fixtures/node-counter, with its seeded bug), on each provider API the
browser roles use, each under its own spending envelope.

    .venv/bin/python scripts/live_check.py --plan
        what it would do and what it may spend; no model call
    .venv/bin/python scripts/live_check.py --stand-in [--worst]
        the whole path against a local recorder instead of the providers; no
        paid call. --worst answers every request with all the output it allows
    .venv/bin/python scripts/live_check.py --approve-usd 1.00
        live: paid calls, up to the stated total. Runs once; a second live run
        needs --again

What holds the exposure: each test has its own ledger with envelope
--usd-per-test. The egress proxy reserves every request's worst case before
sending it (its text input at one token per byte, plus a bound for images,
and its output limit cut to what is left) and refuses one that does not fit (harness.record.budget.Ledger.reserve_request).
SDK retries are off and the check runs once: an error ends that test. The
role's own replay of a failed assertion runs without the model. Nothing is
committed, pushed or published.

What is not certain: the input bound assumes the model uses at most one token
per byte of request text; costs are calculated at the pinned price table, not
read from an invoice.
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

TESTS = {"anthropic": "anthropic/claude-sonnet-5", "openai": "openai/gpt-5.6-terra"}
ITERATIONS = 12


# Returns: Where live checks keep their records: live-checks/ under Haskap's
#   state folder.
def state_dir() -> Path:
    from harness.paths import state_dir as haskap_state

    return haskap_state() / "live-checks"


# Returns: What the check would run and may spend, for --plan: each test's
#   model, API, envelope and pinned rates, and the total for both tests. Makes
#   no model call.
def plan(per_test: float) -> dict:
    from harness.record.prices import snapshot_for

    snap = snapshot_for(list(TESTS.values()))
    rows = []
    for provider, model in TESTS.items():
        p = snap.price(model.split("/", 1)[1], provider)
        rows.append({"provider": provider, "api": "Messages" if provider == "anthropic"
                     else "Responses", "model": model, "envelope_usd": per_test,
                     "rates_per_million": {"input": p.rates.input, "output": p.rates.output},
                     "requests_at_most": ITERATIONS})
    return {"tests": rows, "aggregate_usd": round(per_test * len(TESTS), 2),
            "retries": 0, "attempts": 1, "publication": "none",
            "expected": "a few cents to about $0.30 a test: about 6 to 10 requests, each with a "
                        "screenshot; the envelope is the most either may reach, under the "
                        "input bound's assumption"}


# Returns: A ledger whose envelope is per_test and whose run and acceptance
#   stage thresholds are 90% of it, priced from the pinned table.
def _ledger(per_test: float, model: str):
    from harness.record.budget import Ledger
    from harness.record.prices import snapshot_for

    led = Ledger(run_usd_ceiling=round(per_test * 0.9, 4),
                 stage_usd_ceilings={"acceptance": round(per_test * 0.9, 4)})
    led.prices = snapshot_for([model])
    led.envelope_usd = per_test
    return led


# Runs the browser acceptance role once against model through the egress
# proxy, on a temporary copy of tests/fixtures/node-counter, with records
# under out/live-<provider>. An exception from the role is caught and returned
# as error.
# Returns: Its outcome with what the proxy recorded (requests, refusals,
#   reservations, calculated cost).
async def _one(provider: str, model: str, per_test: float, out: Path) -> dict:
    from harness.agents import sdk_stages
    from harness.config import load_config
    from harness.runtime import proxy as proxy_mod
    from harness.specialists import launch, runners
    from harness.workflow import v4

    config_path = ROOT / "config" / "pipeline.yaml"
    config = load_config(config_path).model_copy(update={"runs_root": out})
    spec = v4.spec_for(model, "browser_acceptance", config_path).model_copy(
        update={"num_retries": 0})
    led = _ledger(per_test, model)
    work = Path(tempfile.mkdtemp(prefix="haskap-live-"))
    app = work / "app"
    shutil.copytree(ROOT / "tests" / "fixtures" / "node-counter", app,
                    ignore=shutil.ignore_patterns("node_modules", "dist"))
    from types import SimpleNamespace

    specialist = SimpleNamespace(profile=SimpleNamespace(ref="browser-acceptance@1",
                                                         authority=SimpleNamespace(kind="blocking")),
                                 model=spec, timeout_seconds=600)
    ticket = SimpleNamespace(id="LIVE-1", problem="On the counter page, Add one adds two.",
                             definition_of_done="1. Pressing Add one once shows 1.")
    run_id = f"live-{provider}"

    # Runs the traced role call on this test's ledger and saves its conversation.
    # Returns: run_traced_role()'s (result, conversation).
    async def traced(**kw):
        out_, conv = await sdk_stages.run_traced_role(tracer=None, ledger=led, **kw)
        _save_conversation(conv, out / run_id / "conversation.json")
        return out_, conv

    t0 = time.time()
    error = ""
    try:
        with proxy_mod.egress(runs_root=out, run_id=run_id, ledger=led):
            r = await runners.browser_acceptance(
                traced=traced, ticket=ticket, candidate_id="candidate-live", revision="0" * 40,
                app_dir=app, run_dir=out / run_id, specialist=specialist,
                app=launch.resolve(app),
                config=config.model_copy(update={"max_iterations_per_agent": ITERATIONS}),
                config_path=config_path, round_no=1)
        result = {"outcome": r.outcome, "classification": r.classification,
                  "reproduced": r.reproduced, "summary": r.summary,
                  "assertions": r.assertions}
    except Exception as exc:  # noqa: BLE001 - one attempt: the error is the result
        error = f"{type(exc).__name__}: {exc}"[:600]
        result = {"outcome": "error"}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    # Returns: The JSON lines of path, or [] when it does not exist.
    def jsonl(path: Path) -> list[dict]:
        return [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []

    rows, sent = jsonl(out / run_id / "proxy.jsonl"), jsonl(out / run_id / "requests.jsonl")
    art = out / run_id / "specialists" / "acceptance" / "candidate-live-r1"
    steps = json.loads((art / "steps.json").read_text()) if (art / "steps.json").exists() else []
    s = led.summary()
    unknown = [r for r in rows if r.get("usage_unknown")]
    return {"provider": provider, "model": model, "envelope_usd": per_test, **result,
            "error": error, "seconds": round(time.time() - t0, 1),
            "requests": len(rows), "statuses": [r.get("status") for r in rows],
            "request_errors": [str(r.get("reason"))[:300] for r in rows
                               if (r.get("status") or 0) >= 400],
            "budget_refusals": list(led.refusals),
            "images_sent": [len(r.get("images") or []) for r in sent],
            "image_tokens_bound": [r.get("image_tokens") for r in sent],
            "forwarded_output_limits": [r.get("forwarded_output") for r in sent],
            "truncated": sum(1 for r in rows if r.get("truncated")),
            "usage_unknown": len(unknown),
            "unresolved_usd": round(sum(r.get("reserved_usd") or 0 for r in unknown), 4),
            "steps": [{"op": st.get("op"), "ok": st.get("ok"),
                       **({"selector": st["selector"]} if st.get("selector") else {}),
                       **({"text": st["text"]} if st.get("text") else {})} for st in steps],
            "screenshots": len(list((art / "screenshots").glob("*.png")))
            if (art / "screenshots").exists() else 0,
            "calculated_usd": round(sum(r.get("calculated_usd") or 0 for r in rows), 4),
            "charged_usd": round(s["usd"], 4), "spent_usd": round(led.spent(), 4),
            "largest_reservation_usd": max((r.get("reserved_usd") or 0 for r in rows), default=0),
            "exceeded": s["exceeded"], "records": str(out / run_id)}


# Writes the role's conversation as the SDK kept it, image data replaced by
# its size, for reading what the model said and did. Holds no credential: keys
# never leave the proxy.
def _save_conversation(conv, path: Path) -> None:
    import re

    try:
        events = [e.model_dump(mode="json") for e in list(conv.state.events)]
    except Exception as exc:  # noqa: BLE001 - evidence, not a step that can fail the check
        events = [{"unreadable": f"{type(exc).__name__}: {exc}"[:300]}]
    text = json.dumps(events, default=str)
    text = re.sub(r"data:image/[a-z]+;base64,[A-Za-z0-9+/=]{100,}",
                  lambda m: f"<image, {len(m.group(0))} characters>", text)
    text = re.sub(r'"[A-Za-z0-9+/=]{2000,}"', lambda m: f'"<base64, {len(m.group(0))} characters>"', text)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


# Replaces the providers with a local recorder that drives the check the way a
# model would; with worst, every answer uses all the output its request
# allows, so the envelope is what stops it.
# Returns: The recorder.
# Side effects: Points the proxy's upstreams at it and puts placeholder keys
#   in the credential store.
def stand_in(worst: bool):
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from tests.support.model_recorder import Recorder, Reply

    # The scripted model: browser steps that open the page, press the button and
    # assert the count, then finish.
    class Script:
        # Returns: The next scripted reply for a request.
        def __call__(self, req):
            tools = [t for t in req.tools if "browser" in t]
            if not tools:
                return Reply(text="no browser tool in this request")
            steps = [{"op": "goto", "path": "/"}, {"op": "screenshot", "name": "home"},
                     {"op": "click", "selector": "#inc"},
                     {"op": "assert_text", "selector": "#count", "text": "1"}]
            if req.tool_results < len(steps):
                return Reply(tools[0], steps[req.tool_results])
            return Reply("finish", {"message": "done", "checks": [
                {"criterion": "1", "assertions": ["A1"], "outcome": "checked"}]})

    # A recorder whose every answer reports the request's whole output limit as
    # used.
    class Worst(Recorder):
        # Answers like Recorder with usage set to 2000 input tokens and the request's
        # output limit as output.
        def _answer(self, handler, body):
            limit = body.get("max_tokens") or body.get("max_output_tokens") or 128000
            usage = {"input_tokens": 2000, "output_tokens": int(limit)}
            original = (self._anthropic_reply, self._openai_reply)
            self._anthropic_reply = lambda m, r, n: {**original[0](m, r, n), "usage": usage}
            self._openai_reply = lambda m, r, n: {**original[1](m, r, n),
                                                  "usage": {**usage, "total_tokens": 2000 + limit}}
            try:
                super()._answer(handler, body)
            finally:
                del self._anthropic_reply, self._openai_reply

    rec = (Worst if worst else Recorder)(Script())
    proxy_mod.UPSTREAM.update(rec.upstream())
    credentials._SECRETS["ANTHROPIC_API_KEY"] = "sk-ant-recorder-not-a-key-0000"
    credentials._SECRETS["OPENAI_API_KEY"] = "sk-recorder-not-a-key-0000"
    return rec


# Loads the provider keys as the CLI does: keys saved from the Providers page,
# then any exported key over them (moved out of os.environ into the credential
# store).
# Returns: Where each came from; never a value.
def load_keys() -> dict[str, str]:
    from harness.runtime import credentials

    credentials.apply_saved_provider_keys()
    names = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY"]
    credentials.harden_environment(names)
    return {n: credentials.source_of(n) if credentials.secret_for(n) else "none" for n in names}


# Prints the plan, or runs the check on the stand-in (in a scratch root of its
# own, harness.runtime.isolation.isolate_process) or live. A live run is
# refused (exit 2) without both keys, when --approve-usd differs from the total
# envelope, or when an earlier live attempt is logged and --again is not
# given; each live attempt is appended to live-checks/attempts.jsonl before it
# starts. Writes report.json beside the records.
# Returns: 1 when a test spent more than its envelope, else 0 (2 when
#   refused).
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--usd-per-test", type=float, default=0.50)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--stand-in", action="store_true")
    ap.add_argument("--worst", action="store_true")
    ap.add_argument("--approve-usd", type=float, default=None,
                    help="the aggregate exposure you approve; must equal the plan's")
    ap.add_argument("--again", action="store_true")
    ap.add_argument("--only", choices=sorted(TESTS))
    args = ap.parse_args()
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    p = plan(args.usd_per_test)
    tests = {k: v for k, v in TESTS.items() if not args.only or k == args.only}
    aggregate = round(args.usd_per_test * len(tests), 2)
    if args.plan or (not args.stand_in and args.approve_usd is None):
        print(json.dumps({**p, "aggregate_usd": aggregate}, indent=1))
        if not args.plan:
            print("\nNo call was made. Live: --approve-usd " + f"{aggregate:.2f}", file=sys.stderr)
        return 0
    live = not args.stand_in
    log = state_dir() / "attempts.jsonl"
    sources = {}
    if live:
        sources = load_keys()
        missing = [n for n, where in sources.items() if where == "none"]
        if missing:
            print("refused: no key for " + ", ".join(missing), file=sys.stderr)
            return 2
        if args.approve_usd is None or abs(args.approve_usd - aggregate) > 1e-9:
            print(f"refused: --approve-usd must equal the aggregate exposure, ${aggregate:.2f}",
                  file=sys.stderr)
            return 2
        if log.exists() and not args.again:
            print(f"refused: a live check already ran (see {log}); a second needs --again",
                  file=sys.stderr)
            return 2
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a") as fh:
            fh.write(json.dumps({"ts": time.time(), "approved_usd": aggregate,
                                 "tests": sorted(tests)}) + "\n")
    if args.stand_in:
        # A rehearsal: every Haskap place in a scratch root, never the
        # person's; the pinned toolchains still found where they are.
        from harness.runtime import toolchains
        from harness.runtime.isolation import isolate_process

        os.environ.setdefault("HASKAP_TOOLCHAINS", str(toolchains.root()))
        isolate_process(Path(tempfile.mkdtemp(prefix="haskap-live-check-standin-")))
    rec = stand_in(args.worst) if args.stand_in else None
    out = state_dir() / time.strftime("%Y%m%dT%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    results = []
    try:
        for provider, model in tests.items():
            results.append(asyncio.run(_one(provider, model, args.usd_per_test, out)))
    finally:
        if rec is not None:
            rec.close()
    report = {"live": live, "key_sources": sources, "aggregate_envelope_usd": aggregate,
              "results": results,
              "total_calculated_usd": round(sum(r["calculated_usd"] for r in results), 4),
              "within": all(r["spent_usd"] <= r["envelope_usd"] + 1e-9 for r in results)}
    (out / "report.json").write_text(json.dumps(report, indent=1))
    print(json.dumps(report, indent=1))
    return 0 if report["within"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
