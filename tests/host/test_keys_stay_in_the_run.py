# tests/host/test_keys_stay_in_the_run.py
# Purpose: A key the person gave a run reaches no other model: an agent that copies it into a file, prints it or says it
#   (in a real run in its real jail) is told of without it to Haskap driving the run, to the step after it, to the ones who
#   review it, and in the run's own records; also where the text is cut in the middle of it, and written as a .env or JSON
#   file writes it. What only looks like a key, and every ordinary word, stays for a reviewer to read.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from harness.haskap_agents import driving, tools
from harness.host import answer_reader, change_message, needs_you, run_files
from harness.record import redaction
from harness.runtime import run_keys
from tests.support import host_agent_run

# No secret's shape: only known because it is saved. The other is written another way in a .env and in JSON.
KEY, ODD = "winter garden 42", 'Tür"to\\the sea'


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
