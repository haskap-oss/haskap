# tests/haskap_agents/test_activity.py
# Purpose: Checks that every tool call Haskap or a guest makes is recorded on the conversation
#   while the turn runs (harness.haskap_agents.activity, through tools.Server): start and end
#   times, the tool, a short safe summary of its arguments (never a file's contents or a secret),
#   a summary of its result, its state (done, failed, or refused with why), an edit's diff (capped,
#   the whole of it kept and served on demand) and a command's output tail, live while it runs;
#   returned in the conversation's view by turn, the running turn included; the readers, catalog
#   lookups and guests' calls recorded too; the workspace audit and the chat's quiet notes kept as
#   they were; the record gone with its conversation.
# Used by: pytest (scripts/run_tests.py collects it).
# Nothing reaches a provider: Haskap's turn is the fake host session of tests/haskap_agents.

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.haskap_agents import activity, conversation, planner, tools
from harness.haskap_agents import workspace as ws_mod
from harness.record import library_inputs
from harness.runtime import toolchains
from tests.haskap_agents.test_haskap_agents import CLAUDE, opener

# Commands in the workspace run through a POSIX shell: on Windows BusyBox's, which Haskap installs
# (.\setup.ps1 install busybox). Without it Haskap refuses them there (workspace.NO_SHELL_HERE,
# checked in test_refusals_say_why_and_failures_are_kept_apart).
NO_SHELL = sys.platform == "win32" and toolchains.busybox() is None
POSIX_SHELL = pytest.mark.skipif(NO_SHELL, reason="BusyBox, Windows' workspace shell, is not "
                                                  "installed (setup.ps1 install busybox)")


SECRET = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(library_inputs, "_PLACES", [])
    library_inputs.register([tmp_path / "runs"], tmp_path / "tickets")
    return tmp_path


def _acts(view: dict) -> list[dict]:
    return [a for t in view["activity"]["turns"] for a in t["actions"]]


# ----------------------------------------------------------------- what is recorded

def test_each_call_of_a_turn_is_recorded_with_its_times_summary_result_and_diff(home):
    root = home / "convs"
    op, _made = opener([[
        ("call", "workspace_write", {"path": "notes/findings.md", "about": "what I found",
                                     "text": "# Findings\nThe laptop is slow.\nPLAIN-CONTENT\n"}),
        ("call", "workspace_edit", {"path": "notes/findings.md", "find": "The laptop is slow.",
                                    "replace": "Energy Saver caps it at 30 fps."}),
        ("call", "workspace_read", {"path": "notes/findings.md"}),
        ("call", "workspace_search", {"text": "fps"}),
        ("call", "workspace_list", {}),
        ("call", "read_document", {"path": "@workspace/notes/findings.md"}),
        ("call", "list_entries", {}),
        ("text", "I noted what I found.")]])
    before = time.time()
    view = planner.first_turn(planner.create("Why does Tide stutter?", CLAUDE, root=root), op)
    turns = view["activity"]["turns"]
    assert len(turns) == 1 and view["activity"]["working"] is False
    t = turns[0]
    assert t["who"] == "haskap" and t["name"] == "Haskap" and t["state"] == "done"
    assert before <= t["t0"] <= t["t1"] <= time.time() + 1
    tools_ = [a["tool"] for a in t["actions"]]
    assert tools_ == ["workspace_write", "workspace_edit", "workspace_read", "workspace_search",
                      "workspace_list", "read_document", "list_entries"]
    for a in t["actions"]:
        assert a["state"] == "done", a
        assert a["t0"] <= a["t1"] and a["turn"] == t["id"] and a["who"] == "haskap"
    w, e, r, s, ls, rd, le = t["actions"]
    # A write: its path and what it holds, never its text (only how long it is).
    assert w["kind"] == "write" and w["target"] == "notes/findings.md"
    assert w["args"] == {"path": "notes/findings.md", "about": "what I found",
                         "text_chars": len("# Findings\nThe laptop is slow.\nPLAIN-CONTENT\n")}
    assert w["meta"].startswith("new · ") and w["files"] == [{"path": "notes/findings.md",
                                                              "change": "new"}]
    assert w["diff"]["status"] == "added" and w["diff"]["added"] == 3
    # An edit: its diff, without the find and replace in its arguments.
    assert e["kind"] == "edit" and e["meta"] == "1 place"
    assert set(e["args"]) == {"path", "find_chars", "replace_chars"}
    lines = [ln for h in e["diff"]["hunks"] for ln in h["lines"]]
    assert ["del", 2, None, "The laptop is slow."] in lines
    assert ["add", None, 2, "Energy Saver caps it at 30 fps."] in lines
    assert e["diff"]["whole"] is True and e["files"] == [{"path": "notes/findings.md",
                                                          "change": "changed"}]
    assert r["group"] == "read" and r["meta"].endswith("characters")
    assert s["kind"] == "search" and s["target"] == "“fps”" and s["meta"] == "1 match"
    assert ls["kind"] == "list" and ls["meta"].startswith("1 files")
    assert rd["kind"] == "read" and rd["target"] == "notes/findings.md"
    assert le["group"] == "look" and le["target"] == "catalog entries"
    # The contents are in the diff (shown to the person), never in a summary or a result line.
    for a in t["actions"]:
        assert "PLAIN-CONTENT" not in json.dumps({k: v for k, v in a.items() if k != "diff"})
    # The chat's messages are tagged with the turn; the quiet notes and the audit are kept.
    msgs = view["messages"]
    assert msgs[-1]["who"] == "planner" and msgs[-1]["turn"] == t["id"]
    assert [m["text"] for m in msgs if m.get("workspace")] == ["Wrote notes/findings.md",
                                                               "Edited notes/findings.md"]
    audit = ws_mod.audit_path(view["id"], root).read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["tool"] for x in audit][:2] == ["workspace_write", "workspace_edit"]
    assert all(m.get("turn") is None for m in msgs if m["who"] == "person")


def test_the_whole_diff_is_kept_and_the_view_carries_only_its_start(home):
    root = home / "convs"
    big = "".join(f"line {i}\n" for i in range(400))
    op, _made = opener([[("call", "workspace_write", {"path": "big.txt", "text": big}),
                         ("call", "workspace_write", {"path": "big.txt",
                                                      "text": big.replace("line", "row")}),
                         ("text", "Done.")]])
    view = planner.first_turn(planner.create("Rewrite it", CLAUDE, root=root), op)
    _w, e = _acts(view)
    shown = sum(len(h["lines"]) for h in e["diff"]["hunks"])
    assert shown == activity.DIFF_LINES and e["diff"]["cut"] > 0
    assert e["diff"]["added"] == 400 and e["diff"]["removed"] == 400
    whole = activity.diff_of(view["id"], e["id"], root)
    assert sum(len(h["lines"]) for h in whole["hunks"]) == 800 and whole["cut"] == 0
    assert activity.diff_of(view["id"], "../../etc/passwd", root) is None


@POSIX_SHELL
def test_a_command_records_its_exit_its_output_tail_and_what_it_made(home):
    root = home / "convs"
    op, _made = opener([[
        ("call", "workspace_run", {"command": f"echo token={SECRET}; for i in $(seq 1 60); "
                                              "do echo row $i; done; echo out > made.txt"}),
        ("call", "workspace_run", {"command": "echo oops >&2; exit 3"}),
        ("text", "Ran them.")]])
    view = planner.first_turn(planner.create("Run it", CLAUDE, root=root), op)
    ok, bad = _acts(view)
    assert ok["kind"] == "run" and ok["code"] is True and ok["state"] == "done"
    assert SECRET not in json.dumps(ok), "a secret in the command or its output is removed"
    assert ok["target"].startswith("echo token=")
    assert ok["out"]["code"] == 0 and ok["out"]["total"] == 61
    assert ok["out"]["lines"][-1] == "row 60" and len(ok["out"]["lines"]) == activity.TAIL_LINES
    assert ok["out"]["more"] is True
    assert ok["meta"].startswith("exit 0 · ") and ok["meta"].endswith(" · 61 lines")
    assert {"path": "made.txt", "change": "new"} in ok["files"]
    # A command that ends with another code failed: why, and its errors marked in its tail.
    assert bad["state"] == "failed" and bad["why"] == "It ended with exit code 3."
    assert bad["out"]["lines"] == ["!oops"] and bad["meta"].startswith("exit 3")


def test_only_the_lines_shown_are_gone_over_for_secrets():
    text = "".join(f"row {i} token={SECRET}\n" for i in range(50000))
    out = activity.tail(text, f"oops token={SECRET}\n")
    assert len(out["lines"]) == activity.TAIL_LINES and out["total"] == 50001 and out["more"] is True
    assert out["lines"][-1].startswith("!oops") and out["lines"][-2].startswith("row 49999 ")
    assert SECRET not in json.dumps(out)

    # Returns: The shortest of three times ``fn`` takes.
    def takes(fn) -> float:
        times = []
        for _ in range(3):
            began = time.perf_counter()
            fn()
            times.append(time.perf_counter() - began)
        return min(times)

    # (To go over all of it takes a hundred times as long.)
    assert takes(lambda: activity.tail(text, "")) * 10 < takes(lambda: activity.safe(text, len(text), fold=False))


def test_refusals_say_why_and_failures_are_kept_apart(home, monkeypatch):
    from harness.runtime import download_scope

    root = home / "convs"
    monkeypatch.setattr(download_scope, "check_command", lambda *a, **k: SimpleNamespace(
        allowed=False, reason="it installs packages from the internet"))
    op, _made = opener([[("call", "workspace_run", {"command": "pip install matplotlib"}),
                         ("call", "workspace_read", {"path": "../outside.txt"}),
                         ("call", "workspace_read", {"path": "missing.txt"}),
                         ("call", "no_such_tool", {}),
                         ("text", "I could not.")]])
    view = planner.first_turn(planner.create("Plot it", CLAUDE, root=root), op)
    run, out, missing, unknown = _acts(view)
    assert run["state"] == "refused"
    if NO_SHELL:
        assert run["why"] == ws_mod.NO_SHELL_HERE           # no command runs there at all
    else:
        assert run["why"] == "The command was not run: it installs packages from the internet"
    assert out["state"] == "refused" and "outside your workspace" in out["why"]
    assert missing["state"] == "failed" and "There is no file" in missing["why"]
    assert unknown["state"] == "failed" and unknown["kind"] == "tool"
    # Nothing a control enforces changed: the refused command never ran.
    assert not ws_mod.Workspace(view["id"], root).dir.joinpath("matplotlib").exists()


# ----------------------------------------------------------------- while it runs

@POSIX_SHELL
def test_the_view_shows_the_running_turn_and_a_commands_live_output(home):
    root = home / "convs"
    op, _made = opener([[("call", "workspace_list", {}),
                         ("call", "workspace_run", {"command": "for i in 1 2 3 4 5 6 7 8; do "
                                                               "echo step $i; sleep 0.4; done"}),
                         ("text", "Done.")]])
    conv = planner.create("Count", CLAUDE, root=root)
    cid = conv["id"] if isinstance(conv, dict) else conv.id
    th = threading.Thread(target=planner.first_turn, args=(conv, op), daemon=True)
    th.start()
    seen = None
    deadline = time.time() + 30
    while time.time() < deadline:
        v = activity.view(cid, root)
        acts = [a for t in v["turns"] for a in t["actions"]]
        running = [a for a in acts if a["state"] == "running" and a["tool"] == "workspace_run"]
        if running and (running[0].get("out") or {}).get("lines"):
            seen = v
            break
        time.sleep(0.1)
    th.join(30)
    assert seen is not None, "the running command's output was never seen"
    assert seen["working"] is True and seen["turns"][-1]["state"] == "working"
    t = seen["turns"][-1]
    assert t["actions"][0]["state"] == "done" and t["actions"][1]["state"] == "running"
    live = t["actions"][1]["out"]
    assert live["running"] is True and live["lines"][0] == "step 1"
    assert t["actions"][1]["t1"] is None
    after = activity.view(cid, root)
    assert after["working"] is False and after["turns"][-1]["state"] == "done"
    done = after["turns"][-1]["actions"][1]
    assert done["state"] == "done" and done["out"]["lines"][-1] == "step 8"
    assert "live" not in done and "running" not in done["out"]


def test_a_turn_cut_off_is_stopped_and_a_stopped_turn_says_so(home):
    root = home / "convs"
    cid = "planner-00000000000000aa"
    t = activity.begin_turn(cid, root, "haskap", "Haskap")
    rec = activity.Recorder(cid, root)
    a = rec.start("workspace_list", {})
    rec.finish(a, json.dumps({"files": 2, "bytes": "1 KB", "rows": []}), False)
    # (A restart: the turn held in this process is gone, its end never written.)
    with activity._MU:
        activity._TURNS.pop(cid)
    v = activity.view(cid, root)
    assert v["turns"][0]["state"] == "stopped" and v["turns"][0]["actions"][0]["meta"] == \
        "2 files · 1 KB"
    del t


# A question for the person's yes (a voice call's) is a step that waits: its words are what would
# be done, it stays waiting after its tool answered and after its turn ended, and answered says
# how it ended (in the running turn and in the record); one whose question went with a restart
# shows as not answered. The running turn alone, brief, carries no diff, output or arguments.
def test_a_step_waits_for_the_persons_yes_until_answered(home):
    root = home / "convs"
    cid = "planner-00000000000000ab"
    t = activity.begin_turn(cid, root, "haskap", "Haskap")
    rec = activity.Recorder(cid, root)
    a = rec.start("ask_to_do", {"action": "merge"})
    aid = activity.wait_for_yes("Merge pull request #12", cid)
    rec.finish(a, "The call asks the person.", False)
    assert aid == a["id"] and activity.wait_for_yes("x", cid) == ""        # no call under way now
    live = activity.running(cid, brief=True)
    step = live["actions"][0]
    assert (step["kind"], step["state"], step["target"]) == ("ask_yes", "waiting",
                                                            "Merge pull request #12")
    assert "args" not in step and live["state"] == "working"
    activity.end_turn(cid, root, t)
    assert _acts({"activity": activity.view(cid, root)})[0]["state"] == "waiting"
    activity.answered(aid, "done", "you said no")
    got = _acts({"activity": activity.view(cid, root)})[0]
    assert (got["state"], got["meta"]) == ("done", "you said no") and got["t1"] >= got["t0"]
    activity.answered(aid, "done", "you said yes")                   # answered once
    assert _acts({"activity": activity.view(cid, root)})[0]["meta"] == "you said no"
    # Answered while its turn still runs: in the turn held here, then in the record.
    t2 = activity.begin_turn(cid, root, "haskap", "Haskap")
    b = rec.start("ask_person", {"action": "start_run"})
    bid = activity.wait_for_yes("Start the plan's run", cid)
    rec.finish(b, "Asked.", False)
    activity.answered(bid, "failed", "you approved it", why="The run did not start.")
    now = activity.running(cid)["actions"][0]
    assert (now["state"], now["why"]) == ("failed", "The run did not start.")
    activity.end_turn(cid, root, t2)
    # A question nobody can answer any more (Haskap restarted): not answered.
    t3 = activity.begin_turn(cid, root, "haskap", "Haskap")
    c = rec.start("ask_to_do", {})
    activity.wait_for_yes("Pause the run", cid)
    rec.finish(c, "Asked.", False)
    activity.end_turn(cid, root, t3)
    with activity._MU:
        activity._WAITING.clear()
    last = _acts({"activity": activity.view(cid, root)})[-1]
    assert (last["state"], last["meta"]) == ("stopped", "not answered")
    assert activity.running(cid) is None


# ----------------------------------------------------------------- guests and readers

def test_a_guests_calls_are_its_own_turn_and_readers_and_lookups_are_recorded(home):
    root = home / "convs"
    cid = "planner-00000000000000bb"
    card: dict = {}

    def give(a):
        card.update(a)
        return "Recorded.", False

    rec = activity.Recorder(cid, root, "critic", "Critic")
    srv = tools.Server(tools.guest_tools(give, None), recorder=rec)
    try:
        with activity.turn(cid, root, "critic", "Critic") as t:
            r1 = srv.call("read_entry", {"id": "no-such-entry"})
            r2 = srv.call("give_verdict", {"verdict": "concerns", "summary": "Add a check at "
                                           "30 fps.", "points": ["tests pass with the bug"]})
    finally:
        srv.close()
    assert r1["isError"] and not r2["isError"]
    v = activity.view(cid, root)
    assert len(v["turns"]) == 1 and v["turns"][0]["who"] == "critic"
    read, verdict = v["turns"][0]["actions"]
    assert read["kind"] == "read_entry" and read["group"] == "look" and read["state"] == "failed"
    assert read["name"] == "Critic" and verdict["target"] == "concerns"
    assert "30 fps" not in json.dumps(verdict), "a verdict's words are its card's, not a summary"
    assert verdict["args"] == {"verdict": "concerns", "summary_chars": 22, "points_count": 1}
    assert t["id"] == v["turns"][0]["id"]


def test_a_call_marked_refused_by_its_tool_says_why(home):
    root = home / "convs"
    cid = "planner-00000000000000cc"

    def search(_a):
        activity.refuse("the query names a private address")
        return "Refused: the query names a private address", True

    srv = tools.Server([tools.Spec("web_search", "", tools._obj({"query": {"type": "string"}}),
                                   search)], recorder=activity.Recorder(cid, root, "critic",
                                                                        "Critic"))
    try:
        srv.call("web_search", {"query": "intranet login page"})
    finally:
        srv.close()
    (a,) = activity.view(cid, root)["turns"][0]["actions"]
    assert a["state"] == "refused" and a["why"] == "the query names a private address"
    assert a["group"] == "web" and a["target"] == "“intranet login page”"


def test_a_recorder_that_cannot_write_never_fails_the_call(home, monkeypatch):
    cid = "planner-00000000000000dd"

    def broken(*_a, **_k):
        raise OSError("disk full")

    from harness.record import jsonl

    monkeypatch.setattr(jsonl, "append", broken)
    srv = tools.Server([tools.Spec("list_machines", "", tools._obj({}),
                                   lambda a: ("[]", False))],
                       recorder=activity.Recorder(cid, home / "convs"))
    try:
        r = srv.call("list_machines", {})
    finally:
        srv.close()
    assert r == {"content": [{"type": "text", "text": "[]"}], "isError": False}


# ----------------------------------------------------------------- safe summaries

def test_argument_summaries_never_carry_contents_or_secrets():
    s = activity.summarize_args
    assert s("workspace_write", {"path": "@workspace/a.md", "text": "secret plan"}) == \
        {"path": "a.md", "text_chars": 11}
    assert s("workspace_edit", {"path": "a.md", "find": "x", "replace": "yy"}) == \
        {"path": "a.md", "find_chars": 1, "replace_chars": 2}
    run = s("workspace_run", {"command": f"curl -H 'Authorization: Bearer {SECRET}' x"})
    assert SECRET not in run["command"]
    long = s("workspace_run", {"command": "echo " + "y" * 2000})
    assert len(long["command"]) == activity.ARG_CHARS and long["command"].endswith("…")
    assert s("read_page", {"url": "https://example.com/a/b?token=abc123#x"}) == \
        {"url": "example.com/a/b"}
    assert s("read_document", {"path": "@attachments/att-0000000000000001/budget.xlsx"}) == \
        {"path": "budget.xlsx"}
    assert s("remember", {"text": "my password is hunter2", "files": ["a.py"]}) == \
        {"text_chars": 22, "files_count": 1}
    assert s("some_new_tool", {"api_key": "sk-abc", "name": "ok", "body": "x" * 100}) == \
        {"name": "ok", "body_chars": 100}
    assert s("query_data", {"sources": [{"path": "@workspace/a.csv"}],
                            "sql": "SELECT 1"}) == {"sources": ["a.csv"], "sql": "SELECT 1"}


def test_the_record_goes_with_its_conversation(home):
    root = home / "convs"
    op, _made = opener([[("call", "workspace_write", {"path": "a.md", "text": "a\n"}),
                         ("call", "workspace_edit", {"path": "a.md", "find": "a",
                                                     "replace": "b"}),
                         ("text", "Done.")]])
    view = planner.first_turn(planner.create("Write", CLAUDE, root=root), op)
    path = activity.record_path(view["id"], root)
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert path.is_file() and oct(path.stat().st_mode & 0o777) == "0o600"
    assert (path.parent / activity.DIFFS).is_dir()
    conversation.delete(view["id"], root)
    assert not path.exists() and not (path.parent / activity.DIFFS).exists()


# A file called after a key, or a command with one in it: in no path, line or word that is shown, and its change still opens.
@POSIX_SHELL
def test_a_secret_in_a_path_is_shown_nowhere_and_its_change_still_opens(home):
    root = home / "convs"
    path = f"notes/token={SECRET}.txt"
    op, _made = opener([[("call", "workspace_write", {"path": path, "text": "one\ntwo\n"}),
                         ("call", "workspace_edit", {"path": path, "find": "two", "replace": "three"}),
                         ("call", "workspace_read", {"path": path}),
                         ("call", "workspace_run", {"command": f"echo done > made-{SECRET}.txt; true {SECRET}"}),
                         ("call", "workspace_delete", {"path": path}),
                         ("text", "Done.")]])
    view = planner.first_turn(planner.create("Name it", CLAUDE, root=root), op)
    write, edit, _read, run, delete = acts = _acts(view)
    assert [a["state"] for a in acts] == ["done"] * 5
    assert SECRET not in json.dumps(view["activity"])
    assert SECRET not in json.dumps([m for m in view["messages"] if m["who"] == "system"])
    shown = "notes/token=[redacted "
    for a in (write, edit, delete):
        assert a["diff"]["path"] == a["files"][0]["path"] and a["diff"]["path"].startswith(shown), a
    assert run["files"][0]["path"].startswith("made-[redacted")
    for a in (write, edit):
        whole = activity.diff_of(view["id"], a["id"], root)
        assert SECRET not in json.dumps(whole) and whole["path"].startswith(shown)
        assert next(x[3] for h in whole["hunks"] for x in h["lines"]) == "one"
    # (In the workspace it is called what it was called.)
    audit = ws_mod.audit_path(view["id"], root).read_text(encoding="utf-8")
    assert path in audit


# What was recorded before today's rules for secrets is shown by them all the same, in a command's output, in a change and
# in a path, and the record itself stays as it was written.
def test_an_old_record_is_shown_by_the_rules_of_now(tmp_path):
    cid, name = "c-" + "0" * 16, "PRIVATE" + " KEY"
    lines = [f"Zx{i:02d}Qw" + "aB3/5" * 11 + "xYz" for i in range(12)]
    token = "ghp_" + "aB3d" * 9
    aid, t0 = "a" + "0" * 12, time.time()
    hunk = {"head": "@@ -1,14 +0,0 @@", "lines": [{"kind": "del", "old": i, "new": None, "text": text}
                                                 for i, text in enumerate([*lines, f"-----END {name}-----", "kept = 1"])]}
    act = {"e": "act", "id": aid, "turn": "t1", "who": "haskap", "name": "Haskap", "tool": "workspace_run", "kind": "edit", "t0": t0,
           "t1": t0 + 1, "state": "done", "target": f"notes/{token}.md", "meta": f"{token}.md", "result": {"code": 482913},
           "files": [{"path": f"notes/{token}.md", "change": "new"}],
           "out": {"lines": [*lines, f"-----END {name}-----", "finished"], "total": 900, "code": 0},
           "diff": {"path": f"notes/{token}.md", "status": "changed", "added": 0, "removed": 14, "hunks": [hunk]}}
    path = activity.record_path(cid, tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [{"e": "turn", "turn": "t1", "who": "haskap", "name": "Haskap", "t0": t0}, act, {"e": "end", "turn": "t1", "t1": t0 + 2,
                                                                                         "state": "done"}]
    written = "".join(json.dumps(r) + "\n" for r in rows)
    path.write_text(written, encoding="utf-8")
    got = activity.view(cid, tmp_path)["turns"][0]["actions"][0]
    assert "Qw" not in json.dumps(got) and token not in json.dumps(got)
    assert got["out"]["lines"][-1] == "finished" and got["diff"]["hunks"][0]["lines"][-1]["text"] == "kept = 1"
    assert (got["id"], got["t0"], got["result"], len(got["out"]["lines"])) == (aid, t0, {"code": 482913}, 14)
    whole = f"diff --git a/{token} b/{token}\n--- a/{token}\n+++ /dev/null\n@@ -1,14 +0,0 @@\n" + "".join(
        f"-{x}\n" for x in [*lines, f"-----END {name}-----", "kept = 1"])
    assert activity.keep_diff(cid, tmp_path, aid, whole)
    change = json.dumps(activity.diff_of(cid, aid, tmp_path))
    assert "Qw" not in change and token not in change and "kept = 1" in change
    assert path.read_text(encoding="utf-8") == written
    # Looked at again it is as it was, also as the record grows (it is cleaned once); and a change is found by its real path.
    jsonl_row = {"e": "act", "id": "b" + "0" * 12, "turn": "t1", "who": "haskap", "name": "Haskap", "kind": "run", "t0": t0 + 1,
                 "t1": t0 + 2, "state": "done", "target": f"echo {token}"}
    for more in ("", json.dumps(jsonl_row) + "\n"):
        with path.open("a", encoding="utf-8") as f:
            f.write(more)
        for _ in range(2):
            acts = activity.view(cid, tmp_path)["turns"][0]["actions"]
            assert acts[0] == got and [a["target"].startswith("echo [redacted") for a in acts[1:]] == [True] * bool(more)
            acts[0]["out"]["lines"].append("what a caller does with it")
    assert activity._native.last(path, activity.READ_BYTES, aid)["files"][0]["path"] == f"notes/{token}.md"


# A call that was cleaned says by which rules: another word when any file they are made with changes.
def test_the_rules_word_covers_every_file_they_are_made_with():
    src = Path(activity.__file__).parents[1] / "platform/shared/native/src"
    listed = re.search(r"const RULES[^=]*= \[(.*?)\];", (src.parent / "build.rs").read_text(encoding="utf-8"), re.DOTALL)[1]
    files = re.findall(r'"src/([^"]+)\.rs"', listed)
    # (hash.rs marks the texts that were gone over already.)
    used = {"/".join(x.split("::")) for f in files if f != "py" for x in re.findall(
        r"crate::((?:record::)?[a-z_]+)", (src / f"{f}.rs").read_text(encoding="utf-8"))}
    assert used - {"hash"} | {"record/redaction"} == set(files), (used, files)


# Haskap's own lines and the task's title, recorded before, are shown by today's rules; what the person and Haskap said to each
# other is shown as they said it, and the record stays.
def test_old_quiet_lines_and_a_title_are_shown_without_a_secret(tmp_path):
    conv = planner.create(f"Use {SECRET}", CLAUDE, root=tmp_path)
    conv.add("system", f"Wrote notes/{SECRET}.md", workspace={"tool": "write_file", "ok": True})
    conv.add("planner", f"I used {SECRET}.")
    conv.add("system", "Wrote the login page at 1440 and 390 wide.")
    conv.doc["task"] = {"title": f"Login page at 1440 and 390 wide, sign in with {SECRET}", "version": 1}
    conv.save()
    got = conv.view()
    texts = [m["text"] for m in got["messages"]]
    assert texts == [f"Use {SECRET}", "Wrote notes/[redacted github_token].md", f"I used {SECRET}.",
                     "Wrote the login page at 1440 and 390 wide."]
    # (The widths are no code to sign in with.)
    assert got["task"]["title"] == "Login page at 1440 and 390 wide, sign in with [redacted github_token]"
    assert (tmp_path / f"{conv.id}.json").read_text(encoding="utf-8").count(SECRET) == 5
