# tests/research_vision/test_research_in_run.py
# Purpose: Checks research inside a run along the production path from a role's profile
#   to the web tools, the ledger and the record.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The research role runs on the Kimi Platform (a local stand-in in Kimi's
# documented shape) through the egress proxy, with the web tools its profile
# declares: a search through Kimi Platform search (a second stand-in) is
# admitted against the allowance and charged once, the page it reads is
# recorded with its hash, and the approach it returns cites that page as a
# finding. Nothing leaves the machine.

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.record.audit import AuditLog
from harness.record.budget import Hold, Ledger
from tests.support.paid_search import approve

ROOT = Path(__file__).resolve().parents[2]


# Returns: The audit rows of run_dir whose event is name, or [] when there is no audit.
def _events(run_dir: Path, name: str) -> list[dict]:
    path = run_dir / "audit.jsonl"
    return [e for e in (json.loads(ln) for ln in path.read_text().splitlines())
            if e.get("event") == name] if path.exists() else []


# Returns: The rows of run_dir/research.jsonl, or [] when there are none.
def _research(run_dir: Path) -> list[dict]:
    p = run_dir / "research.jsonl"
    return [json.loads(ln) for ln in p.read_text().splitlines()] if p.exists() else []


# Reply list the stand-in pops in order; a callable item is called when popped, so a
# reply can name what the run recorded before it.
class _Lazy(list):
    # Returns: The item at i, called first when it is callable.
    def pop(self, i=0):
        item = super().pop(i)
        return item() if callable(item) else item


# Function-scoped fixture: the Kimi Platform stand-in as the proxy's upstream with its
# key, and the research web stand-in.
# Returns: (the Kimi stand-in, the web stand-in); both shut down afterwards.
@pytest.fixture
def stands(monkeypatch):
    from harness.runtime import credentials
    from harness.runtime import proxy as proxy_mod
    from tests.support import kimi_standin, research_standin

    kimi, web = kimi_standin.start(), research_standin.start()
    monkeypatch.setitem(proxy_mod.UPSTREAM, "kimi", kimi.base + "/v1")
    monkeypatch.setitem(credentials._SECRETS, "KIMI_API_KEY", kimi_standin.PLATFORM_KEY)
    yield kimi, web
    kimi.shutdown()
    web.shutdown()


# Research on the Kimi Platform searches once (charged $0.002 to its call on the ledger
# and record), reads the page with its hash, cites it in one approach, flags an unread
# source in another, and the search key never reaches the model.
@pytest.mark.usefixtures("web_search_on")
def test_the_research_role_searches_reads_and_cites_through_the_real_path(stands, tmp_path,
                                                                          config):
    from harness.agents import sdk_stages
    from harness.agents.schemas import CompareOut
    from harness.config import ModelSpec
    from harness.decide import postrun
    from harness.models import Role
    from harness.record import prices
    from harness.research import run as research_run
    from harness.research.search import KimiSearch
    from harness.runtime import proxy as proxy_mod
    from tests.support import research_standin

    kimi, web = stands
    runs, run_id = tmp_path / "runs", "run-w"
    run_dir = runs / run_id
    config = config.model_copy(update={"runs_root": runs})
    ledger = Ledger(run_usd_ceiling=2.0, envelope_usd=2.0,
                    stage_usd_ceilings={"compare": 1.0},
                    prices=prices.snapshot_for(["kimi/kimi-k3"]))
    audit = AuditLog(runs, run_id)
    page = f"{web.base}/page"

    # Returns: The finish answer, citing the source the run recorded.
    def cite():
        src = next(r["id"] for r in _research(run_dir) if r["kind"] == "source")
        return {"tool_call": ("finish", {
            "message": "done", "note": "", "ticket_invalid": False, "invalid_reason": "",
            "approaches": [
                {"id": "A1", "overview": "Follow the documented setup", "tradeoffs": "simple",
                 "risks": "none known", "sources": [src]},
                {"id": "A2", "overview": "Vendor the tool", "tradeoffs": "heavier",
                 "risks": "drift", "sources": ["src-0000000000"]},
                {"id": "A3", "overview": "Script it", "tradeoffs": "custom", "risks": "upkeep",
                 "sources": []}]})}

    kimi.replies = _Lazy([
        {"tool_call": ("web_search", {"query": "haskap install", "limit": 2})},
        {"tool_call": ("fetch_url", {"url": page})},
        cite,
    ])
    spec = ModelSpec(model="kimi/kimi-k3", api_key_env="KIMI_API_KEY", temperature=1.0,
                     max_output_tokens=4000, num_retries=0)
    rr = research_run.RunResearch(
        run_dir=run_dir, roles=research_run.web_tools_by_role(None),
        backend=approve(KimiSearch(research_standin.KEY, base_url=web.base + "/v1")),
        audit=audit)

    # Runs the research role with the run's research installed inside the egress proxy.
    # Returns: The result of run_traced_role.
    async def go():
        tok = research_run.RESEARCH.set(rr)
        try:
            with proxy_mod.egress(runs_root=runs, run_id=run_id, ledger=ledger):
                return await sdk_stages.run_traced_role(
                    stage="compare", tracer=None, ledger=ledger, run_id=run_id, audit=audit,
                    ticket_id="T-1", role=Role.RND_COMPARE, spec=spec,
                    message="How should setup work?", response_schema=CompareOut,
                    config=config, config_path=ROOT / "config/pipeline.yaml")
        finally:
            research_run.RESEARCH.reset(tok)

    out, _ = asyncio.run(go())
    assert out is not None and len(out.approaches) == 3
    entries = _research(run_dir)
    search = next(r for r in entries if r["kind"] == "search")
    source = next(r for r in entries if r["kind"] == "source")
    assert search["query"] == "haskap install" and search["cost_usd"] == pytest.approx(0.002)
    assert source["via"] == "search" and source["query"] == "haskap install"
    assert len(source["sha256"]) == 64
    findings = [r for r in entries if r["kind"] == "finding"]
    a1 = next(f for f in findings if f["question"] == "Approach A1")
    assert a1["source_ids"] == [source["id"]]
    a2 = next(f for f in findings if f["question"] == "Approach A2")
    assert a2["source_ids"] == [] and "not read in this run: src-0000000000" in a2["uncertainty"]
    # Charged once, to the research call, on the ledger and on the record.
    charged = _events(run_dir, "research_charged")
    dispatched = _events(run_dir, "call_dispatched")[0]
    assert len(charged) == 1 and charged[0]["cost_usd"] == pytest.approx(0.002)
    assert charged[0]["call_id"] == dispatched["call_id"] and charged[0]["stage"] == "compare"
    rows = [json.loads(ln) for ln in (run_dir / "proxy.jsonl").read_text().splitlines()]
    model_usd = sum(r["calculated_usd"] or 0 for r in rows)
    assert ledger.usd == pytest.approx(model_usd + 0.002, rel=1e-6)
    assert ledger.usd_by_stage["compare"] == pytest.approx(model_usd + 0.002, rel=1e-6)
    assert postrun.check_research(audit.entries(), entries) == []
    # The search service got the run's key from the harness, never the model.
    posts = [s for s in web.seen if s["path"] == "/v1/tools/search"]
    assert len(posts) == 1 and posts[0]["headers"]["Authorization"] == f"Bearer {research_standin.KEY}"
    assert posts[0]["headers"]["User-Agent"].startswith("Haskap/")
    sent = json.dumps([s.get("body") for s in kimi.seen])
    assert research_standin.KEY not in sent, "the search key never reaches the model"


# A paid search is refused when other holds leave no room in the run's allowance, while
# the caller's own hold is not counted twice and a free fetch is permitted.
def test_a_search_is_refused_when_the_allowance_cannot_take_it(tmp_path):
    from harness.research import run as research_run
    from harness.research.tools import _setup, uninstall

    led = Ledger(run_usd_ceiling=1.0)
    led.holds["call-other"] = Hold("call-other", "build", "builder", "m", 0.999, 0.0, "x")
    led.holds["call-mine"] = Hold("call-mine", "compare", "rnd_compare", "m", 0.0005, 0.0, "x")
    rr = research_run.RunResearch(run_dir=tmp_path, roles={}, backend=None)
    handle, ctx = rr.install(web=frozenset({"web_search"}), label="rnd_compare",
                             stage="compare", role="rnd_compare", ledger=led)
    ctx["call_id"] = "call-mine"
    try:
        why = _setup(handle).permit("web_search", 0.002)
        assert why and "$0.002" in why and "run's working allowance" in why
        # The caller's own hold is its model requests': not counted twice.
        del led.holds["call-other"]
        led.holds["call-mine"] = Hold("call-mine", "compare", "rnd_compare", "m", 0.9, 0.0, "x")
        assert _setup(handle).permit("web_search", 0.002) is None
        assert _setup(handle).permit("fetch_url", 0.0) is None
    finally:
        uninstall(handle)


# A run with no allowance refuses a paid search but permits reading a page, which is
# free.
def test_a_run_that_may_spend_nothing_searches_nothing(tmp_path):
    from harness.research import run as research_run
    from harness.research.tools import _setup, uninstall

    led = Ledger(run_usd_ceiling=0.0)
    rr = research_run.RunResearch(run_dir=tmp_path, roles={}, backend=None)
    handle, _ctx = rr.install(web=frozenset({"web_search", "fetch_url"}), label="x",
                              stage="compare", role="rnd_compare", ledger=led)
    try:
        assert _setup(handle).permit("web_search", 0.002)
        assert _setup(handle).permit("fetch_url", 0.0) is None, "reading a page is free"
    finally:
        uninstall(handle)


# Research gets the web tools its profile declares, a builder gets none, and a helper
# gets only what its parent passed it (held to the run's kept permissions, which allow
# Research both tools).
@pytest.mark.usefixtures("web_search_on")
def test_web_tools_follow_the_profile_and_a_helper_gets_what_its_parent_had(monkeypatch,
                                                                            tmp_path):
    from harness.agents import sdk_stages
    from harness.models import Role
    from harness.research import run as research_run
    from harness.research.tools import _setup

    seen: list[dict] = []

    # Records the role and the web tools of its research setup instead of calling a
    # model.
    # Returns: (None, None).
    async def fake_call(**kw):
        seen.append({"role": kw["role"], "research": kw.get("research"),
                     "web": _setup(kw["research"]).web if kw.get("research") else None})
        return None, None

    monkeypatch.setattr(sdk_stages, "_run_traced_role_call", fake_call)
    entry = {"profile": "research", "setting": "on", "search": True, "fetch": True,
             "reason": "profile_on"}
    kept = {"parameters": {"search_policy": {"agents": {"research": entry}}}}
    rr = research_run.RunResearch(run_dir=tmp_path, roles=research_run.web_tools_by_role(None),
                                  backend=None, policy=research_run.policy_for(kept, None))

    # Runs four role calls with the run's research installed.
    async def go():
        tok = research_run.RESEARCH.set(rr)
        try:
            for role, extra in ((Role.RND_COMPARE, {}), (Role.BUILDER, {}),
                                (Role.HELPER, {"_web": frozenset({"fetch_url"})}),
                                (Role.HELPER, {})):
                await sdk_stages.run_traced_role(stage="compare", tracer=None, ledger=None,
                                                 role=role, message="m", **extra)
        finally:
            research_run.RESEARCH.reset(tok)

    asyncio.run(go())
    assert seen[0]["web"] == frozenset({"web_search", "fetch_url"})
    assert seen[1]["research"] is None, "a builder's profile declares no web tools"
    assert seen[2]["web"] == frozenset({"fetch_url"}), "a helper has its parent's, no more"
    assert seen[3]["research"] is None


# The path guard lets fetch_url and web_search through on a read-only role even when the
# URL or query looks like a protected path, and still refuses the terminal.
def test_the_path_guard_reads_a_url_as_a_page_not_a_path():
    env = dict(os.environ, OPENHANDS_SUPPRESS_BANNER="1",
               HARNESS_CONFIG=str(ROOT / "config/pipeline.yaml"), HARNESS_READ_ONLY="1")
    for tool, url in (("fetch_url", "https://example.com/auth/login"),
                      ("fetch_url", "https://example.com/certs/key.pem"),
                      ("web_search", "what is in .env files")):
        event = json.dumps({"event_type": "PreToolUse", "tool_name": tool,
                            "tool_input": {"url": url, "query": url}, "working_dir": str(ROOT)})
        proc = subprocess.run([sys.executable, "-m", "harness.runtime.pathguard"], input=event,
                              capture_output=True, text=True, cwd=ROOT, env=env, check=False)
        assert proc.returncode == 0, (tool, url, proc.stdout)
    # The terminal on a read-only role is still refused.
    event = json.dumps({"event_type": "PreToolUse", "tool_name": "terminal",
                        "tool_input": {"command": "ls"}, "working_dir": str(ROOT)})
    proc = subprocess.run([sys.executable, "-m", "harness.runtime.pathguard"], input=event,
                          capture_output=True, text=True, cwd=ROOT, env=env, check=False)
    assert proc.returncode == 2


# check_research passes when paid searches and charges match and reports
# research-unaccounted when a charge is missing.
def test_a_charge_on_one_side_only_fails_the_record():
    from harness.decide import integrity, postrun

    research = [{"kind": "search", "cost_usd": 0.002}, {"kind": "search", "cost_usd": 0.0}]
    charged = [{"event": "research_charged", "cost_usd": 0.002}]
    assert postrun.check_research(charged, research) == []
    bad = postrun.check_research([], research)
    assert bad and bad[0].invariant == "research-unaccounted"
    assert "research-unaccounted" in integrity.FAILED_CHECKS


# The catalogue's research profile lists the file viewer, both web tools and finish, and
# says it searches on its own subscription first and pays $0.002 only when selected.
def test_the_library_says_what_research_needs_and_costs():
    from harness import catalog

    d = catalog.catalog().profile("research").describe()
    # The repository too, view only.
    assert d["tool_ids"] == ["file_viewer", "web_search", "fetch_url", "finish"]
    text = " ".join(d["tools"]) + " ".join(r["what"] for r in d["restrictions"])
    # Its own subscription's search first; the paid search only when selected.
    assert "subscription" in text and "only when selected" in text and "$0.002" in text
    assert "billed to" not in text
    assert "private" in text.lower() and "refused" in text
