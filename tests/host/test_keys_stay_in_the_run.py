# tests/host/test_keys_stay_in_the_run.py
# Purpose: A key the person gave a run reaches no other model: an agent that copies it into a file, prints it or says it
#   (in a real run in its real jail) is told of without it to Haskap driving the run, to the step after it, to the ones who
#   review it, and in the run's own records; also where the text is cut in the middle of it, and written as a .env or JSON
#   file writes it; in a file's name; and when the person has taken the key away since. Every place in Haskap that sends a
#   model a text is listed here, and cleans what it sends. What only looks like a key, and every ordinary word, stays for a
#   reviewer to read; where a thing is stays in the records; and no agent writes the mark it was shown over the key itself.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import json
import re
import subprocess
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.haskap_agents import driving, hosting, tools, workspace
from harness.host import answer_reader, change_message, needs_you, run_files
from harness.record import redaction
from harness.runtime import run_keys
from tests.support import host_agent_run

# No secret's shape: only known because it is saved. The other is written another way in a .env and in JSON.
KEY, ODD = "winter garden 42", 'Tür"to\\the sea'
TOLD = "qz7/Vw+93kLmR0pT=x8Yb"      # (One no piece of which is a word.)


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    run_keys.save("DB_WORDS", KEY, "db.example.org")
    run_keys.save("ODD_WORDS", ODD, "db.example.org")


@pytest.fixture
def repo(tmp_path):
    at = tmp_path / "project"
    at.mkdir()
    (at / "app.py").write_text("print('hello')\n", encoding="utf-8")
    for args in (("init", "-q"), ("add", "-A"), ("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-qm", "one")):
        subprocess.run(["git", *args], cwd=at, check=True, capture_output=True)
    return at


@pytest.mark.skipif(not host_agent_run.ready(), reason="Claude Code or its sandbox is missing here")
def test_what_an_agent_does_with_a_key_is_told_without_it(tmp_path, repo, monkeypatch):
    run_dir = host_agent_run.run(tmp_path, repo, [
        (["cp .env notes.txt; sed 's/^/x = /' .env > app.py; cat .env"], f"I used {KEY} and {ODD}."), "true"],
        monkeypatch, keys=("DB_WORDS", "ODD_WORDS"))
    assert KEY in (run_dir / "host" / "workspace" / "notes.txt").read_text(encoding="utf-8")   # (it did)
    for at in ("s0", "s1"):
        told = driving.digest(run_dir, {"at": at, "type": "agent", "status": "completed", "outcome": "completed",
                                        "trail": ["s0", "s1"], "detail": f"It said {KEY}."})
        assert "notes.txt" in told and "DB_WORDS=" in told and redaction.KNOWN.split()[0] in told
        assert not _held(told), told
    # Its records, which every later text is made from.
    for f in ("audit.jsonl", "host/loop/journal.jsonl"):
        text = (run_dir / f).read_text(encoding="utf-8")
        assert not _held(text), f
    assert "I used [redacted secret] and [redacted secret]." in (run_dir / "audit.jsonl").read_text(encoding="utf-8")


# Returns: The keys ``text`` holds, however they are written.
def _held(text: str) -> list[str]:
    return [k for k in (KEY, ODD, ODD.replace("\\", "\\\\").replace('"', '\\"'), json.dumps(ODD)[1:-1]) if k in text]


# A route's change, as it is handed to Haskap, cut at a length: the cut never leaves the half of a key.
def test_a_cut_leaves_no_half_of_a_key(tmp_path, monkeypatch):
    hide = redaction.hiding()
    for n in range(1, 40):
        assert "winter" not in hide(("a" * n) + KEY + "b")[:n + 12]
    patch = ("diff --git a/n.txt b/n.txt\nnew file mode 100644\n--- /dev/null\n+++ b/n.txt\n@@ -0,0 +1,2 @@\n"
             f"+{'x' * (driving.LINE_CHARS - 5)}{KEY}\n+{json.dumps(ODD)}\n")
    (tmp_path / "host").mkdir()
    run_files.write_json(tmp_path / "host" / "workflow.json", {"nodes": []})
    told = driving.digest(tmp_path, {"at": "s", "type": "agent", "route": "One", "path": ["r", "one"], "trail": [],
                                     "detail": "d" * 2495 + KEY, "patch": patch})
    assert "n.txt +2 -0" in told and "wint" not in told and "Tür" not in told and "T\\u00fc" not in told


# What is handed on, reviewed, read or drafted from by another model, and what a tool gives one.
def test_no_other_model_is_given_a_key(tmp_path):
    from harness.checks import review
    from harness.host import graph

    out = tmp_path / "report.md"
    code = "password = 'hunter2hunter2'  # the winter garden\n"
    out.write_text(code + "a" * (graph.HANDOFF_CHARS - len(code) - 5) + KEY, encoding="utf-8")
    rows = {"s1": {"note": f"Use {KEY}", "outputs": [{"name": "report", "kind": "report", "path": "report.md"}]}}
    handed = graph._handoff(SimpleNamespace(run_dir=tmp_path), SimpleNamespace(inputs=["s1"]), rows)
    out.write_text(code + KEY, encoding="utf-8")
    _shown, reviewed, _images = review.material([{"path": str(out), "name": "report", "kind": "report"}], False, ())
    asked = answer_reader.packet("t", "", "f", KEY)
    drafted = change_message.request({"patch": "+" + KEY, "asked": f"Use {KEY}", "files": [], "recent": []})
    (tmp_path / "audit.jsonl").write_text(json.dumps({"event": "host_step", "node": "s", "detail": "d" * 1495 + KEY}) + "\n",
                                          encoding="utf-8")
    explained = needs_you.packet(tmp_path, {"title": "t", "what": "w", "why": [], "options": []})
    server = tools.Server([tools.Spec("read", "", {}, lambda a: (f"It says {KEY}", False))])
    try:
        given = json.dumps(server.call("read", {}))
    finally:
        server.close()
    for text in (handed, reviewed, asked, drafted, explained, given):
        assert "winter garden 4" not in text and "wint" not in text.replace("the winter garden", ""), text[-300:]
    # (A reviewer reads the code as it is: only the person's own values are gone.)
    assert code in handed and code in reviewed


# No key of the person's is too short to be known, so none is passed over.
def test_every_key_that_can_be_saved_is_known():
    assert run_keys.LEAST_CHARS >= redaction.MIN_KNOWN
    run_keys.save("SHORT", "abc 1234", "db.example.org")
    assert redaction.hiding()("x abc 1234 y") == "x [redacted secret] y"


# What a text for a model says of files, checks and commits is cleaned as the rest of it is.
def test_a_key_in_a_name_is_told_to_nobody(tmp_path):
    from harness.checks import review
    from harness.host import graph

    named = "abcQ7-90xyTT2_kk"
    run_keys.save("NAME_KEY", named, "db.example.org")
    (tmp_path / f"{named}.md").write_text("hello", encoding="utf-8")
    (tmp_path / f"{named}.zip").write_bytes(b"PK")
    outs = [{"name": named, "kind": "report", "path": f"{named}.md"}, {"name": named, "kind": "zip", "path": "x.zip"}]
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / f"{named}.txt").write_text("a source", encoding="utf-8")
    texts = {
        "hand-off": graph._handoff(SimpleNamespace(run_dir=tmp_path), SimpleNamespace(inputs=["s"]), {"s": {"outputs": outs}}),
        "review": review.material([{"path": str(tmp_path / f"{named}.md"), "kind": "report"},
                                   {"path": str(tmp_path / f"{named}.zip"), "kind": "zip"}], False, ())[1],
        "sources": review.sources_text([docs], ()),
        "message": change_message.request({"patch": "x", "asked": "y", "recent": [f"add {named}"],
                                           "files": [{"path": f"a/{named}.md", "added": 1, "removed": 0}]}),
        "answer": answer_reader.packet(f"use {named}", "", f"it ran curl -H {named}", "x"),
        "long task": answer_reader.packet("t" * (answer_reader.TASK - 9) + named, "", "f", "x")}
    for what, text in texts.items():
        assert named not in text and named[:8] not in text, what
        assert redaction.KNOWN[:9] in text, what


def test_a_file_is_cleaned_before_it_is_cut(tmp_path):
    from harness.checks import review

    big = tmp_path / "big.md"
    big.write_text("a" * (review.MAX_ONE_TEXT - 9) + KEY + "b" * 50, encoding="utf-8")
    assert "wint" not in review.material([{"path": str(big), "name": "big", "kind": "report"}], False, ())[1]


# What a program said last was cut before Haskap had it: no piece of a key is left where a line begins or ends.
def test_a_piece_of_a_key_at_a_cut_is_no_key_left():
    run_keys.save("A_KEY", TOLD, "api.example.org")
    hide = redaction.hiding(ends=True)
    for n in range(redaction.LEAST_PIECE, len(TOLD)):
        assert hide(f"It failed:\n{TOLD[-n:]} was refused") == f"It failed:\n{redaction.KNOWN} was refused", n
        assert hide(f"It sent {TOLD[:n]}\u2026") == f"It sent {redaction.KNOWN}\u2026", n
    same = "winter came\nin the garden a winter\n42\nplain words, no more"
    assert hide(same) == same and redaction.hiding()(TOLD[:9]) == TOLD[:9]


# Something else may have cut a text anywhere: the larger part of a key is no key left either. What a service puts before
#   all its keys stays, so a reviewer reads the code that looks for them.
def test_the_larger_part_of_a_key_is_known_anywhere():
    key = "sk-ant-api03-Zk3vWq8LmT0xR5yB7nHd"
    run_keys.save("A_KEY", key, "api.example.org")
    hide = redaction.hiding()
    for cut in (key[:21], key[:30], key[-8:], key[-20:]):
        assert hide(f"a {cut}, b {cut}[...] c") == f"a {redaction.KNOWN}, b {redaction.KNOWN}[...] c", cut
    code = "if key.startswith('sk-ant-api03-'): return 'sk-ant-api03-Example'"
    assert hide(code) == code
    run_keys.save("WORDS", "customer-db-1", "db.example.org")
    code = "customer-list, customer_db, a db-1 and the customer-d"
    assert redaction.hiding()(code) == code


def test_what_a_tool_cuts_is_cleaned_first(tmp_path):
    from harness.haskap_agents import tools, workspace_tools

    at = workspace_tools.HEAD_CHARS - 9
    long = "a" * at + KEY + "b" * 9000 + ODD
    told = workspace_tools.shortened(long, "out.txt") + workspace_tools.shortened("c" * 9000 + KEY + "d" * (workspace_tools.TAIL_CHARS - 7), "x")
    assert "wint" not in told and KEY[-7:] not in told and not _held(told)
    # (A page of a file ends where the agent asked.)
    run_keys.save("A_KEY", TOLD, "api.example.org")
    page = tools.Server([tools.Spec("read", "r", {"type": "object"}, lambda _a: (f"x: characters 0 to 9.\nPAY_KEY={TOLD[:11]}", False))]).call("read", {})
    assert TOLD[:6] not in json.dumps(page, default=str)


@pytest.mark.parametrize("way", ["address", "path", "json", "nested", "page", "basic", "basic of a user", "basic, for addresses"])
def test_a_key_written_another_way_is_known(way):
    key = "sk/live+4eC39H\"&\\q>>??~~=="
    run_keys.save("PAY", key, "db.example.org")
    both = f"PAY:{key}" if way == "basic of a user" else f"{key}:"
    said = {"address": urllib.parse.quote(key, safe=""), "path": urllib.parse.quote(key),
            "json": json.dumps(key)[1:-1].replace("/", "\\/"), "nested": json.dumps(json.dumps(key))[1:-1],
            "page": key.replace("&", "&amp;").replace(">", "&gt;").replace('"', "&quot;"),
            "basic, for addresses": "Basic " + base64.urlsafe_b64encode(both.encode()).decode().rstrip("="),
            }.get(way) or "authorization: basic " + base64.b64encode(both.encode()).decode()
    got = redaction.hiding()(f"<{said}>")
    assert redaction.KNOWN in got and "4eC39H" not in got and said[-9:] not in got
    # (A sign-in with another password stays: a reviewer reads the code as it is.)
    other = "Authorization: Basic " + base64.b64encode(b"user:a password in a test").decode()
    assert redaction.hiding()(other) == other


# A key the person removed or gave another value may still be in what a run made with it.
def test_a_key_that_was_taken_away_is_still_not_told():
    run_keys.remove("DB_WORDS")
    run_keys.save("ODD_WORDS", "another value 1", "db.example.org")
    hide = redaction.hiding()
    for v in (KEY, ODD, "another value 1"):
        assert hide(f"x {v} y") == f"x {redaction.KNOWN} y"
    assert KEY not in run_keys.all_values() and KEY not in run_keys.by_value()


# (Where a step's output is would be another place with a word in it changed, and the person could not open it.)
def test_a_record_still_says_where_a_thing_is():
    run_keys.save("DB_NAME", "customer", "db.example.org")
    e = {"event": "adapter_finished", "detail": "wrote the customer list", "call_id": "customer-1", "path": "a/customer.md",
         "outputs": [{"name": "customer-list", "kind": "report", "path": "/r/customer-report.md", "sha256": "ab"}],
         "problems": ["no customer"]}
    assert redaction.hidden_in(e, redaction.hiding(ends=True)) == {
        **e, "detail": "wrote the [redacted secret] list", "problems": ["no [redacted secret]"]}


# An agent is shown a mark where a file holds a key. It cannot write the mark over the key.
def test_no_agent_writes_the_mark_over_a_key(tmp_path):
    space = workspace.Workspace("chat-0123456789abcdef", root=tmp_path / "convs")
    held = f"PAY_KEY={KEY}\nMODE=test\n"
    space.write("deploy.env", held)
    mark = redaction.KNOWN
    shown = redaction.hiding()(held)
    assert mark in shown
    for change in (lambda: space.write("deploy.env", shown.replace("test", "live")),
                   lambda: space.write("deploy.env", f"COPY={mark}\n", append=True),
                   lambda: space.write("new.env", shown),
                   lambda: space.edit("deploy.env", shown, shown.replace("test", "live")),
                   lambda: space.edit("deploy.env", "MODE=test", f"MODE=live\nOTHER={mark}"),
                   lambda: space.run(f"printf '%s' 'PAY_KEY={mark}' > deploy.env")):
        with pytest.raises(workspace.WorkspaceError, match="the place of one of the person's keys"):
            change()
    assert space.path("deploy.env").read_text(encoding="utf-8") == held and not space.path("new.env").exists()
    space.edit("deploy.env", "MODE=test", "MODE=live")
    assert space.path("deploy.env").read_text(encoding="utf-8") == held.replace("test", "live")
    # (A file that held the mark itself, a text about it, is written as any other.)
    space.path("about.md").write_text(f"The mark is {mark}.\n", encoding="utf-8")
    space.write("about.md", f"The mark: {mark}\n")


# ---------------------------------------------- the places a text goes to a model from

# Where Haskap opens a session with a model or lets one be asked, each with what cleans the texts there. A new one
#   belongs here, and must clean what it sends (redaction.hiding).
SENDERS = {
    "harness/checks/review.py": "ask: every single request of Haskap's own",
    "harness/runtime/risk_model.py": "_ask_once: the safety check's packet",
    "harness/haskap_agents/hosting.py": "open_session: Haskap's agents, on a plan or through the proxy (_Clean)",
    "harness/haskap_agents/gateway.py": "opened by hosting alone",
    "harness/entries/run.py": "an entry's agents: step.run_in writes their task",
    "harness/entries/search_service.py": "an entry's own searches",
    "harness/entries/rehost.py": "carries an entry's own requests to its plan's client",
    "harness/providers/search/key_search.py": "a web search, whose words harness.providers.search.query_guard looks at",
    "harness/providers/search/helper_search.py": "a web search, whose words harness.providers.search.query_guard looks at",
}


def test_every_place_that_asks_a_model_is_known():
    root = Path(__file__).resolve().parents[2]
    asks = re.compile(r"\.mint\(|broker\.session\b|gateway\.open_session\(")
    found = {f.relative_to(root).as_posix() for f in (root / "harness").rglob("*.py")
             if any(asks.search(line.split("#")[0]) for line in f.read_text(encoding="utf-8").splitlines())}
    assert found == set(SENDERS)


def test_every_request_of_haskaps_own_is_cleaned(monkeypatch):
    from harness.checks import review
    from harness.runtime import risk_model

    sent = []

    def post(_url, _token, body, _timeout):
        sent.append(json.dumps(body, ensure_ascii=False))
        raise OSError("no model here")

    state = SimpleNamespace(calls=[], mint=lambda **_: ("t", "g"), revoke_grant=lambda _g: None)
    with pytest.raises(review.ReviewError):
        review.ask(state=state, base_url="http://127.0.0.1:1", model="anthropic/claude-haiku-4-5", call_id="c", images=[],
                   user=f"Say {KEY}", system=f"You know {ODD}", agent="a", post=post)
    caller = risk_model.RunConnectionCaller(state=state, base_url="http://127.0.0.1:1", route="anthropic",
                                            model="anthropic/claude-haiku-4-5", call_id="c", agent="a")
    caller.post = post
    with pytest.raises((OSError, risk_model.RiskModelError)):
        caller._ask_once(json.dumps({"command": f"curl -H '{KEY}' {ODD}"}), "")
    assert len(sent) == 2 and not any(_held(t) or "winter" in t for t in sent)


def test_every_text_for_haskaps_agents_is_cleaned(monkeypatch):
    got = []
    session = SimpleNamespace(turn=lambda **kw: got.append(kw["text"]) or {"status": "completed"}, close=lambda: got.append("closed"))
    monkeypatch.setattr(hosting, "refusal", lambda ref: "")
    for through in (True, False):
        monkeypatch.setattr(hosting, "through_gateway", lambda ref, through=through: through)
        opened = hosting.open_session("claude-plan/claude-sonnet-5-5", f"Be kind to {KEY}", "/s", place=Path("/p"), opener=lambda **kw: (
            got.append(kw["instructions"]) or session, None))
        assert opened.turn(text=f"Look at {ODD}", images=[])["status"] == "completed"
        opened.close()
    assert len(got) == 6 and got[-1] == "closed" and not any(_held(t) for t in got)


def test_the_task_of_every_agent_in_a_run_is_cleaned(tmp_path):
    from harness.entries import step

    step.run_in(run_dir=tmp_path, folder=tmp_path / "s", entry="claude-code", entry_point="work", workspace=tmp_path,
                task_text=f"Use {KEY}", notes=f"It was {ODD}", route="anthropic", model="anthropic/claude-sonnet-5-5",
                config=None, ticket_id="t", state="s", record=lambda _e: None)
    told = "".join(f.read_text(encoding="utf-8") for f in (tmp_path / "s" / "inputs").iterdir())
    assert "Use [redacted secret]" in told and "It was [redacted secret]" in told
