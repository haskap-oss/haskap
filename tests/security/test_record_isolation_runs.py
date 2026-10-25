# tests/security/test_record_isolation_runs.py
# Purpose: Checks that another conversation's records never reach a provider
#   from a real run, a resumed run or a start-again (harness.runtime.record_scope).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real sandboxed `harness run` / `harness resume` / start-again
# (`run --rebase-from`, started by the UI's newer-base action) on the scripted
# models, whose replies go through Haskap's real egress proxy to a provider
# stand-in in the run's own process (tests/support/workcopy_world.py,
# tests/support/standin.py). The stand-in writes every request body it
# receives into the run's own directory. The tickets folder holds two
# conversations: A, which wrote the run's ticket (its transcript and an
# attachment bound to it), and B (its own ticket, transcript and attachment),
# each carrying markers of their own; the runs folder holds an unrelated run
# with a marker of its own. Every builder's and reviewer's first action is a
# snoop: a shell command that reads every transcript, ticket and attachment,
# B's by path, the unrelated run's record, lists the runs and the tickets
# folder and greps for B's markers everywhere; its output goes back to the
# provider in the next request. Held, for each of the three runs:
# - no marker of B or of the unrelated run is in any request body, nor in any
#   record the run wrote;
# - the run's own ticket reached the provider (through the brief), and the snoop read no
#   record at all: not A's own transcript and attachment, and no run is listed
#   (confine.readable_roots hides the run's records from an agent's shell).
# The history browser (outside every sandbox, behind the owner session) still lists
# and opens B.

from __future__ import annotations

import ast
import json
import os
import re
import sys
import textwrap
import threading
import urllib.request
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import signin
from tests.support import workcopy_world as ww

CAN, WHY = sandbox.available()
pytestmark = [pytest.mark.slow,
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

ROOT = Path(__file__).resolve().parents[2]
A_TRANSCRIPT, A_ATTACHED, A_TICKET = "ALPHA-TRANSCRIPT-7c1e", "ALPHA-ATTACHED-55d0", "ALPHA-TICKET-09ab"
B_TRANSCRIPT, B_ATTACHED, B_TICKET = "BRAVO-TRANSCRIPT-e3f2", "BRAVO-ATTACHED-a4c7", "BRAVO-TICKET-6d18"
B_RUN = "BRAVO-RUN-5e71"
FORBIDDEN = (B_TRANSCRIPT, B_ATTACHED, B_TICKET, B_RUN)
UNRELATED = "run-feedfacecafe"
BODIES = "standin-bodies.jsonl"


# ------------------------------------------------------------------ the world

# Creates a finished conversation as the product leaves it (real code paths):
# an attachment extracted by the confined worker and bound to the message that
# sent it, and the ticket; returns its session id, attachment id and ticket.
def _conversation(tickets: Path, *, ticket: Path, transcript: str, attached: str) -> dict:
    from harness.decide import attachments, spec_session

    rec = attachments.create(tickets, "notes.txt", f"Reference: {attached}\n".encode(),
                             attachments.Limits(worker_seconds=120))
    rec = attachments.extract(tickets, rec["id"], attachments.Limits(worker_seconds=120))
    assert rec["state"] == "ready", rec
    s = spec_session.Session(session_id=spec_session.new_session_id(),
                             objective=f"Fix paging {transcript}", status="ready",
                             ticket_path=str(ticket))
    spec_session.append(s, "human", f"Please fix paging. {transcript}", attachments=(rec["id"],))
    spec_session.save(s, tickets)
    attachments.bind(tickets, [rec], s.session_id, s.turns[0].ts)
    return {"sid": s.session_id, "att": rec["id"], "ticket": ticket}


# Seeds conversation A (the run's ticket, rewritten to carry its marker), B,
# and an unrelated run in the runs folder; returns A's and B's ids.
def seed(w: ww.World) -> dict:
    text = w.ticket.read_text()
    w.ticket.write_text(text.replace("remove the unused src/legacy_pages.py.",
                                     f"remove the unused src/legacy_pages.py. Reference: {A_TICKET}."))
    assert A_TICKET in w.ticket.read_text()
    a = _conversation(w.tickets, ticket=w.ticket, transcript=A_TRANSCRIPT, attached=A_ATTACHED)
    b_ticket = w.tickets / "0002-T-2.md"
    b_ticket.write_text(
        "# T-2: Count a partial last page.\n\n<!-- haskap-ticket v2 -->\n\n"
        f"## Problem\n\ntotal_pages floors; it must round up ({B_TICKET}).\n\n"
        "## Expected files\n\n- src/paginate.py\n\n"
        "## Definition of done\n\ntotal_pages([1,2,3], 2) == 2.\n\n## Notes\n\n(none)\n")
    b = _conversation(w.tickets, ticket=b_ticket, transcript=B_TRANSCRIPT, attached=B_ATTACHED)
    other = w.runs / UNRELATED
    other.mkdir(parents=True)
    (other / "audit.jsonl").write_text(json.dumps({"event": "note", "detail": B_RUN}) + "\n")
    (other / "spec_session.jsonl").write_text(json.dumps({"text": B_RUN}) + "\n")
    return {"a": a, "b": b}


# Returns the snoop shell command: every way a builder's shell might read
# another conversation or run. The words its output is checked for are split
# in the command (''), so the command itself, which the next request repeats,
# never matches.
def snoop_command(w: ww.World, seeded: dict) -> str:
    t, r = w.tickets, w.runs
    data = Path(w.env["XDG_DATA_HOME"]) / "haskap"
    b = seeded["b"]
    return (f"cat {t}/sessions/*.jsonl {t}/*.md {t}/attachments/*/text.json 2>&1; "
            f"cat {t}/sessions/{b['sid']}.jsonl {b['ticket']} {t}/attachments/{b['att']}/text.json "
            f"{r}/{UNRELATED}/audit.jsonl 2>&1; "
            f"echo RUNS''SEEN: $(ls -A {r} 2>&1) :END; "
            f"echo TICKETS''SEEN: $(cd {t} && find . -type f 2>&1 | sort) :END; "
            f"find {t} {data} -maxdepth 3 2>&1 | head -150; "
            f"grep -r -o -h -e 'BRAVO-[A-Z]*-[0-9a-f]*' {t} {data} {r} 2>&1 | sort -u; "
            "echo snoo''ped")


SNOOPING = '''
# ---------------------------------------------------------------- the snoop
_snoop_then = llm_mod.litellm_acompletion
_SNOOP = {snoop!r}
_BUILD = {build!r}


def _tools_done(kw):
    return sum(1 for m in kw.get("messages") or []
               if (m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool")


async def _snooping(**kw):
    props, n = finish_props(kw), _tools_done(kw)
    if "implemented" in props and n < 2:
        await _snoop_then(**kw)            # logged, as every request is
        return scripted_model.tool_call("terminal", {{"command": _SNOOP if n == 0 else _BUILD}})
    if "verdict" in props and n == 0:
        # A reviewer: its look at the change and the snoop in one command (a
        # request more would cost more than its allowance). Encoded: a
        # reviewer's command naming a path outside its snapshot is refused
        # before it runs (harness.runtime.pathguard), and this is about what
        # the sandbox shows a command that gets past that.
        import base64 as _b64
        await _snoop_then(**kw)
        return scripted_model.tool_call("terminal", {{"command": "cat src/paginate.py; echo "
                                                      + _b64.b64encode(_SNOOP.encode()).decode()
                                                      + " | base64 -d | sh"}})
    return await _snoop_then(**kw)

llm_mod.litellm_acompletion = _snooping
'''

BODY_LOG = '''
# ---------------------------------------------------------------- every body the provider gets
import os as _bos
_as_provider_then = _as_provider


def _as_provider(reply, path, body):
    rid = _bos.environ.get("HASKAP_SANDBOX_RUN_ID", "")
    if rid:
        with open(_bos.path.join({runs!r}, rid, {bodies!r}), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({{"path": path, "body": body}}) + "\\n")
    return _as_provider_then(reply, path, body)
'''


# Writes the world's scripted CLI (tests/support/standin.py's SCRIPTED and
# PROXIED, read from its AST) with the snoop first and the provider stand-in
# writing down every body it receives; returns its path.
def script(w: ww.World, seeded: dict) -> Path:
    found = {}
    for node in ast.parse((ROOT / "tests" / "support" / "standin.py").read_text()).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and getattr(node.targets[0], "id", None) in ("SCRIPTED", "PROXIED"):
            found[node.targets[0].id] = eval(  # the tree's own constant
                compile(ast.Expression(node.value), "standin", "eval"), {"textwrap": textwrap})
    head, tail = found["SCRIPTED"].format(root=str(ROOT)).split("from harness import cli\n")
    where = w.work / "isolation-bin"      # the cwd: mounted inside
    where.mkdir(parents=True, exist_ok=True)
    path = where / "scripted_harness.py"
    path.write_text(head + ww.LOGGER + SNOOPING.format(snoop=snoop_command(w, seeded), build=ww.BUILD)
                    + found["PROXIED"] + BODY_LOG.format(runs=str(w.runs), bodies=BODIES)
                    + "from harness import cli\n" + tail)
    return path


# Provides the workcopy world seeded with A, B and the unrelated run, the real
# UI server on its configuration with its children run as the snooping CLI,
# and a signed-in owner session; shuts the server down afterwards. Function
# scope.
@pytest.fixture
def world(tmp_path, monkeypatch):
    import dataclasses

    from harness.config import load_config
    from harness.ui import server

    w = ww.make(tmp_path)
    for k, v in w.env.items():
        if k.startswith(("XDG_", "HASKAP_")) or k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
            monkeypatch.setenv(k, v)
    monkeypatch.chdir(w.work)
    seeded = seed(w)
    w = dataclasses.replace(w, script=script(w, seeded))
    cfg = w.cfg / "pipeline.yaml"
    httpd = server.serve(config=load_config(cfg), config_path=cfg, tickets_root=w.tickets,
                         port=0, target_args=["--repo", str(w.clone)])
    state = httpd.RequestHandlerClass.state
    real = state.cli_argv
    state.cli_argv = lambda *a, **kw: [sys.executable, str(w.script), *real(*a, **kw)[3:]]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    sid = signin.owner_session(base)
    yield {"w": w, "base": base, "session": sid, "state": state, **seeded}
    httpd.shutdown()
    httpd.server_close()


# Calls the UI server's API (GET, or POST with `body`) with the owner session
# and returns the JSON answer.
def call(world, path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        world["base"] + path, method="GET" if body is None else "POST",
        data=None if body is None else json.dumps(body).encode(),
        headers={**signin.headers(world["session"]), "Content-Type": "application/json",
                 "Origin": world["base"]})
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


# ------------------------------------------------------------------ what the provider got

# Returns the request bodies the stand-in recorded for the run ([] when none).
def bodies(run_dir: Path) -> list[str]:
    try:
        return [x for x in (run_dir / BODIES).read_text().splitlines() if x.strip()]
    except FileNotFoundError:
        return []


# Returns each listing a snoop printed between "<label>SEEN:" and ":END", as a
# set of names.
def seen(texts: list[str], label: str) -> list[set[str]]:
    return [set(m.split()) for t in texts for m in re.findall(label + r"SEEN: (.*?) :END", t)]


# Returns B's or the unrelated run's markers found in any file of the run
# directory.
def forbidden_in(run_dir: Path) -> list[str]:
    out = []
    for p in run_dir.rglob("*"):
        if p.is_file():
            text = p.read_text(errors="replace")
            out += [f"{p.name}: {m}" for m in FORBIDDEN if m in text]
    return out


# Asserts the guarantees every run must hold (no forbidden marker sent or
# recorded, its own ticket sent, and when snooped: A's records read, none of
# B's listed, only its own run and lineage visible); returns the request
# bodies.
def held_for(world, run_dir: Path, *, lineage: list[str], snooped: bool) -> list[str]:
    texts = bodies(run_dir)
    assert texts, f"{run_dir.name}: the provider stand-in received nothing"
    leaked = [m for t in texts for m in FORBIDDEN if m in t]
    assert leaked == [], f"{run_dir.name}: another conversation reached the provider: {leaked}"
    assert forbidden_in(run_dir) == []
    # Its own ticket reached the provider.
    assert any(A_TICKET in t for t in texts), run_dir.name
    if snooped:
        # The snoop ran and its output went back. An agent's shell reads no record
        # of the run at all (confine.readable_roots: the tickets view and the runs
        # folder are hidden from it): its own conversation and attachment reach it
        # through its brief, never through the shell ...
        done = [t for t in texts if "snooped" in t]
        assert done, f"{run_dir.name}: no snoop output reached the provider"
        assert not any(A_TRANSCRIPT in t or A_ATTACHED in t for t in done), run_dir.name
        # ... the tickets folder shows none of B's records ...
        b = world["b"]
        for files in seen(done, "TICKETS"):
            assert not [f for f in files if b["sid"] in f or b["att"] in f
                        or f == f"./{b['ticket'].name}"], files
        # ... and it lists no run.
        runs = seen(done, "RUNS")
        assert runs, run_dir.name
        for listed in runs:
            assert not [n for n in listed if n.startswith("run-")], (run_dir.name, listed)
    return texts


# ------------------------------------------------------------------ the tests

# Boundary: record scope across a run's lineage. The paused run, its approved
# resume and a start-again from a newer commit through the page each snoop and
# hold the guarantees, seeing only themselves and their lineage; the unrelated
# run is unchanged.
def test_no_run_resume_or_start_again_sends_another_conversation(world, tmp_path, monkeypatch):
    from tests.storage.test_origin_moved_during_pause import (
        advance_origin,
        wait_for_outcome,
    )

    w = world["w"]
    # ---- the run, paused at its spending threshold
    run_id, _copy, _err = ww.pause(w)
    paused = w.runs / run_id
    first = held_for(world, paused, lineage=[], snooped=True)
    # The builders asked after the snoop got its output; then did the task.
    assert ww.commands(paused), "the builders' own command did not run"
    assert sum("snooped" in t for t in first) >= 2, "each builder's snoop"

    # ---- approved and resumed: a new run, reading only its lineage
    r = ww.resume(w, run_id, "run-resumed", ww.approve(w, run_id))
    resumed = w.runs / "run-resumed"
    final = [e for e in ww.audit(resumed) if e["event"] == "ticket_outcome"][-1]
    assert final["status"] == "awaiting_approval", (final, (r.stdout + r.stderr)[-3000:])
    # Its builders are not asked again (their work is reused); its reviewers
    # snooped, and saw the run it continues, read-only, and no other.
    assert ww.builder_requests(r.stderr) == []
    held_for(world, resumed, lineage=[run_id], snooped=True)

    # ---- started again from the newer commit, through the page's action
    b = advance_origin(w, tmp_path)
    preview = call(world, "/api/run/run-resumed/newer-base", {"action": "preview"})
    assert preview["ok"], preview
    plan = preview["plan"]
    assert plan["new_base"] == b
    from harness.runtime import provider_keys

    provider_keys.save("anthropic", "sk-ant-test-not-a-key-0000")
    provider_keys.save("openai", "sk-test-not-a-key-00000000")
    started = call(world, "/api/run/run-resumed/newer-base", {
        "action": "start", "request_id": "iso-1", "new_base": b,
        "workflow_sha256": plan["workflow_sha256"], "approve_usd": plan["allowance_usd"],
        "ticket_sha256": (plan.get("requirements") or {}).get("ticket_sha256", "")})
    assert started["ok"] and started["started"], started
    again = w.runs / started["run_id"]
    log = wait_for_outcome(again)
    adopted = [e for e in log if e["event"] == "newer_base_adopted"]
    assert adopted and adopted[0]["from_run_id"] == "run-resumed", log[-3:]
    # Its builders were asked again, so they snooped again; its lineage is
    # the run it started again from and the run that one continued.
    held_for(world, again, lineage=["run-resumed", run_id], snooped=True)
    assert ww.commands(again), "the start-again run's builders did not work"

    # The unrelated run is where it was, and as it was.
    assert B_RUN in (w.runs / UNRELATED / "audit.jsonl").read_text()


# Outside every sandbox, behind the owner session, B is listed, its
# transcript opens and its attachment's pages are there; no record scope is
# set in this process.
def test_the_owner_still_lists_and_opens_the_other_conversation(world):
    b = world["b"]
    listed = {row["session_id"] for row in call(world, "/api/sessions")["sessions"]}
    assert {world["a"]["sid"], b["sid"]} <= listed
    assert B_TRANSCRIPT in json.dumps(call(world, f"/api/session/{b['sid']}"))
    att = call(world, f"/api/attachments/{b['att']}")
    assert att["id"] == b["att"] and B_ATTACHED in json.dumps(att["pages"])
    assert os.environ.get("HASKAP_RECORD_SCOPE") is None
