# tests/security/test_record_isolation_runs.py
# Purpose: Checks that the history browser, outside every sandbox and behind the owner
#   session, still lists and opens another conversation, with no record scope set in its own
#   process (harness.runtime.record_scope).
# Used by: pytest (scripts/run_tests.py collects it).
#
# The tickets folder holds two conversations: A, which wrote a ticket (its transcript and an
# attachment bound to it), and B (its own ticket, transcript and attachment), each carrying
# markers of their own; the runs folder holds an unrelated run with a marker of its own. (The
# real sandboxed `harness run` / `harness resume` this world drove, whose requests never
# carried B's markers, went with those commands, M13 S5: no loop run can start any more.)

from __future__ import annotations

import ast
import json
import os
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


# ------------------------------------------------------------------ the tests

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
