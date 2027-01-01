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
import random
import re
import string
import subprocess
import time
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
    for cut in (key[:21], key[:30], key[-8:], key[-20:]):      # (sk-ant-api03- and eight more, or its last eight.)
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
    more = {"said": "the customer said", "paid": "customer", "valid": "a customer", "id": "customer", "node_id": "customer-2"}
    assert redaction.hidden_in(more, redaction.hiding()) == {
        **more, "said": "the [redacted secret] said", "paid": "[redacted secret]", "valid": "a [redacted secret]"}
    assert redaction.hidden_in(e, redaction.hiding(ends=True)) == {
        **e, "detail": "wrote the [redacted secret] list", "problems": ["no [redacted secret]"]}


# An agent is shown a mark where a file holds a key. It cannot write the mark over the key.
def test_no_agent_writes_the_mark_over_a_key(tmp_path):
    space = workspace.Workspace("chat-0123456789abcdef", root=tmp_path / "convs")
    held = f"PAY_KEY={KEY}\nMODE=test\nABOUT=a {redaction.KNOWN} is shown for a key\n"
    space.write("deploy.env", held)
    mark, shown = redaction.KNOWN, redaction.hiding()(held)
    assert shown.count(mark) == 2
    for change in (lambda: space.write("deploy.env", shown.replace("test", "live")),
                   # (The line that held the mark itself left out: as many marks as before, and no key.)
                   lambda: space.write("deploy.env", f"PAY_KEY={mark}\nMODE=test\n"),
                   lambda: space.edit("deploy.env", shown, shown.replace("test", "live"))):
        with pytest.raises(workspace.WorkspaceError, match="the key would be lost"):
            change()
        assert space.path("deploy.env").read_text(encoding="utf-8") == held
    # (What it says to do works, and so does taking the key out on purpose.)
    space.edit("deploy.env", "MODE=test", "MODE=live")
    assert space.path("deploy.env").read_text(encoding="utf-8") == held.replace("test", "live")
    space.edit("deploy.env", "is shown for a key", "stands for a key")
    space.write("deploy.env", "MODE=live\n")


# The mark itself is only words: whoever writes about it writes it, until the conversation was told one for a key.
def test_an_agent_writes_about_the_mark(tmp_path):
    space = workspace.Workspace("chat-0123456789abcdef", root=tmp_path / "convs")
    mark = redaction.KNOWN
    words = f"# How it is hidden\n\nEach key is shown as {mark}.\n"

    def all_of_it():
        space.write("about.md", words)
        space.write("about.md", f"See {mark}.\n", append=True)
        space.edit("about.md", "Each key", f"A {mark}: each key")
        space.write("about.md", f"Only {mark}.\n")
        assert space.run(f"grep -c '{mark}' about.md")["stdout"].strip() == "1"

    all_of_it()                                     # (With a key saved, and none told.)
    server = tools.Server([tools.Spec("read", "", {"type": "object"}, lambda a: (words if a.get("about") else f"PAY_KEY={KEY}", False))],
                          marked=space.mark)
    try:
        server.call("read", {"about": True})
        all_of_it()
        server.call("read", {})
    finally:
        server.close()
    for change in (lambda: space.write("new.env", f"PAY_KEY={mark}\n"),
                   lambda: space.write("about.md", f"PAY_KEY={mark}\n", append=True),
                   lambda: space.run(f"printf '%s' 'PAY_KEY={mark}' > new.env")):
        with pytest.raises(workspace.WorkspaceError, match="read the key by its name"):
            change()
    space.edit("about.md", "Only", "Always")        # (Its own mark was there before.)
    space.path("deploy.env").write_text(f"PAY_KEY={KEY}\n", encoding="utf-8")
    space.run("cp deploy.env copy.env")
    assert KEY in space.path("copy.env").read_text(encoding="utf-8") and not space.path("new.env").exists()


def test_an_agent_writes_about_the_mark_with_no_key_saved(tmp_path):
    for name in ("DB_WORDS", "ODD_WORDS"):
        run_keys.remove(name)
    run_keys._seen.clear()
    space = workspace.Workspace("chat-0123456789abcdef", root=tmp_path / "convs")
    space.mark()                                    # (One it was told of a key that is gone since.)
    space.write("about.md", f"A key is shown as {redaction.KNOWN}.\n")
    space.edit("about.md", "A key", f"{redaction.KNOWN}: a key")


# Every session an agent of a conversation has says when it is told a mark in the place of a key.
def test_a_session_says_when_it_is_told_a_mark(monkeypatch):
    marked = []
    monkeypatch.setattr(hosting, "refusal", lambda ref: "")
    monkeypatch.setattr(hosting, "through_gateway", lambda ref: False)
    session = hosting.open_session("claude-plan/claude-sonnet-5-5", "Be kind", "/s", marked=lambda: marked.append(1), opener=lambda **_: (
        SimpleNamespace(turn=lambda **_kw: {}, close=lambda: None), None))
    session.turn(text=f"Write about {redaction.KNOWN} for me.")
    assert not marked
    session.turn(text=f"The key is {KEY}.")
    session.turn(text="Then: " + redaction.hiding()(f"USED={ODD}!"))
    assert len(marked) == 2


# An address has parts that others share. Only its secret one is known by a piece.
def test_an_address_as_a_key_takes_no_other_address_with_it():
    run_keys.save("DB_URL", "postgres://app:qz7Vw93kLmR0pTx8@localhost:5432/app", "db.example.org")
    run_keys.save("HOOK", "https://hooks.example.com/services/T0A1/B0C2/qZ7vW93kLmR0pTx8Yb4c", "hooks.example.com")
    run_keys.save("MAIL_USER", "ann.lee@example.com", "mail.example.com")
    said = ("postgres://ci:ci@localhost:5432/app\nhttps://hooks.example.com/docs\nhttps://hooks.example.com/services/new\n"
            "bob.lee@example.com, ann.li@example.com\nwrite to ann.lee\nexample.com is down\nsee postgres://\nlocalhost:5432/app")
    for hide in (redaction.hiding(), redaction.hiding(ends=True)):
        assert hide(said) == said
        for key in ("postgres://app:qz7Vw93kLmR0pTx8@localhost:5432/app", "ann.lee@example.com",
                    "https://hooks.example.com/services/T0A1/B0C2/qZ7vW93kLmR0pTx8Yb4c"):
            assert hide(f"x {key} y") == f"x {redaction.KNOWN} y"
        for part in ("postgres://app:qz7Vw93kLm", "password qz7Vw93kLmR0pTx8 failed", "93kLmR0pTx8@localhost:5432/app and more",
                     "https://hooks.example.com/services/T0A1/B0C2/qZ7vW93kLmR0p"):
            got = hide(f"x\n{part}\ny")
            assert redaction.KNOWN in got and "Vw93" not in got and "vW93" not in got and "R0pTx8" not in got, part
    # (One without its scheme, and one whose password has a "/" in it.)
    run_keys.save("DB_URL", "app:hG5/tR8wQ1nM4bC7@localhost:5432/app", "db.example.org")
    run_keys.save("HOOK", "postgres://app:jK9/xL2vP6sD3fZ8@db.example.org/app", "db.example.org")
    for hide in (redaction.hiding(), redaction.hiding(ends=True)):
        for text in ("ci:ci@localhost:5432/app", "postgres://ci:ci@db.example.org/app", "a@db.example.org/app"):
            assert hide(text) == text
        assert "tR8w" not in hide("it said hG5/tR8wQ1nM4bC7 is wrong") and "xL2v" not in hide("it said jK9/xL2vP6sD3fZ8 is wrong")
    run_keys.save("AI_KEY", "sk-ant-api03-Zk3vWq8LmT0xR5yB7nHd", "api.example.org")
    code = "if key.startswith('sk-ant-'):  # as in sk-ant-api03-\n    return 'sk-ant-api03-'"
    assert redaction.hiding(ends=True)(code) == code


# An address written a little differently still shows no password, however ordinary: with its two signs it is that one.
def test_an_ordinary_password_is_known_in_every_address():
    run_keys.save("DB_URL", "postgres://app:letmein@db.example.com/main", "db.example.com")
    mark = redaction.KNOWN
    for hide in (redaction.hiding(), redaction.hiding(ends=True)):
        for said in ("postgresql://app:letmein@db.example.com/main", "postgres://app:letmein@db.example.com/other",
                     "x mysql://root:letmein@127.0.0.1 y", "app:letmein@db"):
            assert "letmein" not in hide(said) and hide(said).replace(mark, "letmein") == said
        assert hide("Authorization: Basic " + base64.b64encode(b"app:letmein").decode()) == f"Authorization: Basic {mark}"
        words = "say letmein to app:letmeout@db.example.com"
        assert hide(words) == words
    run_keys.save("DB_URL", "app:let/me@db.example.com", "db.example.com")
    assert redaction.hiding()("x://app:let%2Fme@db2") == f"x://app:{mark}@db2"


# Every part of an address that is a secret is known, and no name in it.
def test_each_secret_part_of_an_address_is_known_and_no_name():
    mark = redaction.KNOWN

    def hides(url, secrets, words):
        run_keys.save("HOOK", url, "hub.example.com")
        for hide in (redaction.hiding(), redaction.hiding(ends=True)):
            for s in secrets:
                assert hide(f"it is {s} there") == f"it is {mark} there", (url, s)
            for w in words:
                assert hide(f"it is {w} there") == f"it is {w} there", (url, w)

    hides("https://hub.example.com/my-long-project-name-here/k9Xz82LmQ1", ["k9Xz82LmQ1"],
          ["my-long-project-name-here", "https://hub.example.com/my-long-project-name-here/docs"])
    hides("https://hub.example.com/app_2024/v1?key=a1B2c3D4e5&secret=Zx9Yw8Vu7Ts6Rq5&page=customers", ["a1B2c3D4e5", "Zx9Yw8Vu7Ts6Rq5"],
          ["app_2024", "customers", "page=customers"])
    hides("https://hub.example.com?token=qzvwkxmlrtpnbyhd", ["qzvwkxmlrtpnbyhd"], ["hub.example.com?token="])
    hides("https://hub.example.com/x?api_key=customer&n=1", [], ["customer", "api_key=customers"])
    assert redaction.hiding()("GET /y?api_key=customer&n=2") == f"GET /y?api_key={mark}&n=2"
    hides("https://hub.example.com/3f2a9c1e-77b0-4d1c-9e55-0a1b2c3d4e5f/AbCdEfGhIj", ["3f2a9c1e-77b0-4d1c-9e55-0a1b2c3d4e5f", "AbCdEfGhIj"], [])
    hides("https://ghtok3n9Zx8Yw7Vu6T@hub.example.com/team/project", ["ghtok3n9Zx8Yw7Vu6T"], ["team/project"])


# What a database or a cloud takes as one line of settings: the password or key in it is known by itself, its other words are not.
def test_the_secret_of_a_line_of_settings_is_known():
    mark = redaction.KNOWN
    for line, secret, others in (
            ("host=localhost password=Xk92mLqP77v user=app dbname=main", "Xk92mLqP77v", "host=localhost password="),
            ("AccountName=shop;AccountKey=qz7Vw93kLmR0pTx8Yb4c==;Endpoint=https://shop.example.com/", "qz7Vw93kLmR0pTx8Yb4c==", "AccountName=shop;"),
            ("Server=tcp:db.example.com;User Id=app;Password=Xk92mLqP77v;", "Xk92mLqP77v", "Server=tcp:db.example.com;")):
        run_keys.save("DB_LINE", line, "db.example.com")
        for hide in (redaction.hiding(), redaction.hiding(ends=True)):
            assert hide(f"it is {secret} there") == f"it is {mark} there" and hide(f"it is {others} there") == f"it is {others} there"
            assert secret not in hide(line)
    run_keys.save("DB_LINE", "host=localhost password=letmein user=app", "db.example.com")
    assert redaction.hiding()("user=app password=letmein, letmein") == f"user=app password={mark}, letmein"


# What stands in a person's code, and keys made by chance (from a fixed seed), in the places of an address.
NAMES = ["customerData", "tenantOne", "getUserById", "created_at", "oauth2callback", "sort_key_asc", "my-long-project-name", "userProfileId", "MyProject", "app_2024", "CustomerDataArchive", "x509Certificate", "base64Encode", "utf8mb4_general_ci", "sha256sum", "http2server", "listAllOrders", "updatedAtDesc", "order-items", "production_replica", "tenant42", "PaymentProvider", "STAGING_DATABASE", "webhookHandler", "v1beta1", "getHTTPResponse", "parseJSONBody", "userID", "clientSecretName", "invoice-2024-12-31", "searchResults", "session_storage", "readOnlyUser", "eu-west-1-cluster", "notifications", "internationalization", "api_gateway_v2", "monthlyReports2024", "isActiveMember", "newsletter"]


def _by_chance() -> list[str]:
    letters, digits = string.ascii_letters, string.digits
    made, kinds = random.Random(41), (letters + digits, letters, "0123456789abcdef", letters + digits + "-_")
    return ["xKdPqRtLmNbVcZ", *("".join(made.choices(kinds[i % 4], k=10 + i * 30 // 38)) for i in range(39))]


# A name that stands in an address or a key file, where it may well be a secret's place, is no key: code that holds it is
# read as it is. What came by chance is known by itself.
def test_names_in_an_address_stay_and_keys_by_chance_do_not():
    mark = redaction.KNOWN
    assert len(NAMES) == 40 == len(_by_chance())

    def saved(value):
        run_keys.save("HOOK", value, "api.example.com")
        return redaction.hiding(), redaction.hiding(ends=True)

    for name in NAMES:
        code = f"class {name}:\n    def {name}(x): return '/{name}'  # ORDER BY {name}\n{name}"
        for value in (f"https://api.example.com/v1/{name}", f"https://api.example.com/{name}/x?sort_key={name}&code={name}",
                      f"postgres://app:Xk92mLqP77v@db.example.com/{name}?currentSchema={name}", f"https://{name}@api.example.com/x",
                      json.dumps({"sort_key": name, "token": "Xk92mLqP77v", "table": name})):
            for hide in saved(value):
                assert hide(code) == code, (value, name)
                assert "?sort_key=" not in value or hide(f"?sort_key={name}&x=1") == f"?sort_key={mark}&x=1"
    for key in _by_chance():
        for value in (f"https://api.example.com/v1/{key}", f"https://api.example.com/x?token={key}", f"https://{key}@api.example.com/x",
                      json.dumps({"token": key}), f"Server=db;AccountKey={key}"):
            for hide in saved(value):
                assert hide(f"it is {key} there") == f"it is {mark} there", (value, key)
    # (A part of a path is one only where nothing else in the address is the secret, or when it is long.)
    for hide in saved("https://api.example.com/m4Rt71QpZ8/Pd6hJs2Wf9KtX4cV8bNq?token=Xk92mLqP77v"):
        assert hide("m4Rt71QpZ8") == "m4Rt71QpZ8" and hide("a Pd6hJs2Wf9KtX4cV8bNq b Xk92mLqP77v") == f"a {mark} b {mark}"


# An ordinary password is known behind any name of a password, however that is written.
def test_an_ordinary_password_is_known_behind_its_name():
    mark = redaction.KNOWN
    for value in ("Server=db;Password=letmein", "postgres://app:letmein@db.example.com/main", '{"db_password": "letmein"}'):
        run_keys.save("DB", value, "db.example.com")
        for hide in (redaction.hiding(), redaction.hiding(ends=True)):
            for said in ("password=letmein", "Password = letmein", "PASSWORD: letmein", "PGPASSWORD=letmein", 'db_password: "letmein"',
                         r'{\"pwd\":\"letmein\"}', "x?password=letmein&a=1", "//x:letmein@y" if "//" in value else "pass=letmein"):
                assert hide(said) == said.replace("letmein", mark), (value, said)
            for said in ("letmein", "password=letmeinside", "password=Letmein", "def letmein(password):"):
                assert hide(said) == said, (value, said)


# However long a value or a text is, the time it takes grows with it and not with its square.
def test_long_values_and_texts_take_no_time(monkeypatch):
    long = ("a " * 20_000).strip()
    monkeypatch.setattr(redaction, "known_secrets", lambda: (long, *(f"k{i:03}Zk3vWq8LmT0xR5yB7nHd" for i in range(200))))
    text = f"def handle(self): return a a a a\n{long}\na a a a a a\n" + "what it returns is made of a list\n" * 20_000
    began = time.process_time()
    for ends in (False, True):
        said = redaction.hiding(ends=ends)(text + "k007Zk3vWq8LmT0xR5yB7nHd")
        assert said.count(redaction.KNOWN) == 2 and said.startswith("def handle(self): return a a a a\n")
    assert time.process_time() - began < 10


# The body of a made-up private key, in lines as a file has them: the first begins as that of every such key does.
BODY = ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7" + "x9Qz3Lm0Tb2V", "kT8vR2nQ5wY7zL3mB9cX1dF6gH4jK0pS8uW2eA5rT7yU3iO6lZ9xC1vB4nM8qD2f",
        "G7hJ5kL0aS3dF9gH2jK6lQ8wE1rT4yU7iO3pZ5xC0vB8nM2qW6eR9tY1uI4oP7aS", "Vb8Nm3Qw7Er2Ty=="]


# A cloud's key is a whole JSON file, and a program shows or rewrites a part of it: each secret in it is known by itself.
def test_each_secret_in_a_key_file_is_known_and_its_names_are_not():
    mark = redaction.KNOWN
    pem = "-----BEGIN PRIVATE KEY-----\n" + "\n".join(BODY) + "\n-----END PRIVATE KEY-----\n"
    doc = {"type": "service_account", "project_id": "shop-prod-4711", "private_key_id": "3f2a9c1e77b04d1c9e550a1b2c3d4e5f60718293",
           "private_key": pem, "client_email": "robot@shop-prod-4711.iam.example.com", "client_id": "104857600104857600104",
           "auth_uri": "https://accounts.example.com/o/oauth2/auth", "token_uri": "https://oauth2.example.com/token",
           "more": [{"client_secret": "GX-Zk3vWq8LmT0xR5yB7nHd", "refresh_token": "1//0gZk3vWq8LmT0xR5yB7nHd", "password": "letmein"}],
           "db": "postgres://app:Xk92mLqP77v@db.example.com/main"}
    secrets = [doc["private_key_id"], *BODY, "GX-Zk3vWq8LmT0xR5yB7nHd", "1//0gZk3vWq8LmT0xR5yB7nHd", "Xk92mLqP77v"]
    names = [doc[k] for k in ("project_id", "client_email", "client_id", "auth_uri", "token_uri", "type")]
    for said in (json.dumps(doc), json.dumps(doc, indent=2).replace("\n", "")):
        run_keys.save("CLOUD_KEY", said, "cloud.example.com")
        for hide in (redaction.hiding(), redaction.hiding(ends=True)):
            for s in secrets:
                assert hide(f"it is {s} there") == f"it is {mark} there", s
            for text in (pem, json.dumps(doc, indent=4), json.dumps({"key": pem}), json.dumps(json.dumps(doc)), "\n".join("  " + x for x in BODY)):
                assert not [s for s in secrets if s in hide(text)], text
            for n in names:
                assert hide(f"it is {n} there") == f"it is {n} there", n
            assert hide('{"password": "letmein"}') == '{"password": "' + mark + '"}' and hide("letmein") == "letmein"
            assert hide("a MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----BEGIN PRIVATE KEY-----") == "a MIIEvQIBADANBgkqhkiG9w0BAQEFAASC\n-----BEGIN PRIVATE KEY-----"
            # (A line that was cut is known by its larger part.)
            assert BODY[1][:40] not in hide(f"k: {BODY[1][:44]}") and BODY[2][-30:] not in hide(f"k: {BODY[2][-34:]}")
    for odd in ("{" * 5000, '{"a":' * 1200 + "1" + "}" * 1200, '{"password": 12345678, "token": null, "x": {}}'):
        run_keys.save("CLOUD_KEY", odd, "cloud.example.com")
        assert redaction.hiding()(f"a {odd} b") == f"a {mark} b"


# A private key by itself, saved with its line ends written out or lost: each line of the file is known.
@pytest.mark.parametrize("ends", ["\\n", "", " "])
def test_each_line_of_a_private_key_is_known(ends):
    run_keys.save("SIGN_KEY", f"-----BEGIN RSA PRIVATE KEY-----{ends}{ends.join(BODY)}{ends}-----END RSA PRIVATE KEY-----", "ci.example.com")
    for hide in (redaction.hiding(), redaction.hiding(ends=True)):
        for text in ("\n".join(BODY), "\\n".join(BODY), f"it is {BODY[2]}"):
            assert not [s for s in BODY[:3] if s in hide(text)], text
        assert hide("-----BEGIN RSA PRIVATE KEY-----") == "-----BEGIN RSA PRIVATE KEY-----"


# A password that an address writes with %40 is the same one without.
def test_a_password_written_for_an_address_is_known_as_it_is():
    run_keys.save("DB_URL", "postgres://app:Ab%40cD12xy9@db.example.com/main", "db.example.com")
    for hide in (redaction.hiding(), redaction.hiding(ends=True)):
        for said in ("Ab@cD12xy9", "Ab%40cD12xy9", "mysql://app:Ab%40cD12xy9@other"):
            assert "cD12" not in hide(f"it is {said} there"), said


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
