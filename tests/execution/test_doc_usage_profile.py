# tests/execution/test_doc_usage_profile.py
# Purpose: Checks how the Documentation role spends its requests on a plan route: a Kimi Code
#   turn's answer taken from its last step, refused repeat reads and shaped terminal output in
#   its tools, what its brief says, and which tools the role holds.
# Used by: pytest (scripts/run_tests.py collects it).
# Production code on synthetic files, with the stand-in Kimi Code CLI (and, marked toolchain,
# the pinned Kimi Code CLI) against the stand-in Kimi account, and the role's real confined
# tools. Nothing measures how a real model documents.

from __future__ import annotations

import json

import pytest

from harness.subscription import broker
from tests.execution.test_doc_usage import (
    README,
    _add_sentence,
    _Audit,
    _build,
    _repo,
    _stand_in,
)
from tests.support.kimi_fixture import needs_real_cli
from tests.support.kimi_world import reply_call, reply_text

MODEL = "kimi-code/kimi-for-coding"
# Each Kimi test runs on the stand-in CLI and, marked toolchain, on the pinned one.
CLIS = ["standin", pytest.param("pinned", marks=[pytest.mark.toolchain, needs_real_cli()])]
ANSWER = {"files": [{"path": "README.md", "change": "updated", "reason": "the slug"}],
          "statements": [], "checks": [], "unchanged_because": None, "uncertainties": [],
          "outside_docs": []}


# ------------------------------------------------------------------ the answer of a turn

# A Kimi Code turn that narrates between tool calls is answered by its last step's JSON, so no
# second turn asks for it; the narration stays on the record before the answer.
@pytest.mark.parametrize("cli", CLIS)
def test_a_turn_that_narrates_between_tool_calls_is_answered_by_its_last_step(kimi, cli):
    from harness.agents.schemas import DocumentationOut
    from harness.subscription import schema

    if cli == "pinned":
        kimi.real()
    answer = json.dumps(ANSWER)
    steps = [{**reply_call("file_editor", {"command": "view", "path": "README.md"}),
              "text": "Let me read the README first."},
             {**reply_call("terminal", {"command": "pytest -q"}),
              "text": "All 8 tests pass. Now the example."},
             reply_text(answer)]
    # Each request's reply by the tool results already in it.
    kimi.world.script = lambda body, n: steps[min(sum(
        m["role"] == "tool" for m in body["messages"]), len(steps) - 1)]
    kimi.sign_in()
    s = broker.Session(provider=broker.KIMI, model=MODEL, instructions="Document.",
                       tools_socket=None)
    items: list = []
    s.on_item = items.append
    s.open()
    try:
        out = s.turn(text="DOCUMENT", images=[],
                     output_schema=schema.strict(DocumentationOut))
    finally:
        s.close()
    assert out["status"] == "completed"
    assert out["text"] == answer
    assert schema.parse(DocumentationOut, out["text"]) is not None
    said = [i["text"] for i in items if i["type"] == "agentMessage"]
    assert said == ["Let me read the README first.\n\nAll 8 tests pass. Now the example.", answer]
    assert out["collection"]["answer_from_last_step"] is True
    assert out["collection"]["recorded_chars"] == len(said[0]) - 2 + len(answer)


# answer_step splits narration from the answer only when the last step's text is the answer:
# a whole answer split over steps stays whole, and records without step numbers, a non-JSON
# last step or another turn's parts give the text unchanged.
def test_the_answer_step_keeps_a_whole_answer_and_text_it_cannot_divide():
    from harness.subscription.kimi_runtime import answer_step

    # Builds a context.append_loop_event record carrying one text part of a turn, with a step
    # number unless step is None.
    def part(step, text, turn="0"):
        ev = {"type": "content.part", "turnId": turn, "part": {"type": "text", "text": text}}
        if step is not None:
            ev["step"] = step
        return {"type": "context.append_loop_event", "event": ev}

    answer = json.dumps(ANSWER)
    # A whole answer stays whole, even split over steps.
    recs = [part(1, answer[:10]), part(2, answer[10:])]
    assert answer_step(recs, "0", answer) == ("", answer)
    # Words, then the answer: divided.
    recs = [part(1, "Reading."), part(2, "Checking."), part(3, answer)]
    assert answer_step(recs, "0", "Reading.Checking." + answer) == ("Reading.\n\nChecking.",
                                                                     answer)
    # A record without step numbers, a last step that is not JSON, another
    # turn's parts: the text as it is.
    for recs, text in (([part(1, "Reading."), part(None, answer)], "Reading." + answer),
                       ([part(1, answer), part(2, "Done.")], answer + "Done."),
                       ([part(1, "Reading.", "1"), part(2, answer, "1")], "x")):
        assert answer_step(recs, "0", text) == ("", text)


# ------------------------------------------------------------------ its tools on a plan route

# Builds a ToolServer over a confined Documentation agent working in a fresh copy that holds a
# README, with doc_tools.ACTIVE set to `active` while the server is created.
# Returns: (server, copy directory); server.close also closes the tools' confined workers.
def _server(tmp_path, *, active: bool):
    from openhands.sdk import Conversation

    from harness.agents import roles
    from harness.agents.schemas import DocumentationOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.specialists import doc_tools
    from harness.subscription.plan_role import _placeholder_llm
    from harness.subscription.tool_server import ToolServer
    from tests.support import testroot

    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "README.md").write_text("# Notes\n\nRun `pytest -q`.\n")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    agent = roles.build_agent(
        role=Role.DOCUMENTATION, spec=ModelSpec(model=MODEL, api_key_env="K"),
        response_schema=DocumentationOut, usage_id="t", llm=_placeholder_llm(),
        sandbox_root=copy, confined=([copy], scratch))
    conv = Conversation(agent=agent, workspace=str(copy), max_iteration_per_run=1,
                        stuck_detection=False)
    tok = doc_tools.ACTIVE.set(active)
    try:
        server = ToolServer(conv, socket_path=testroot.tools_socket(), on_event=None)
    finally:
        doc_tools.ACTIVE.reset(tok)
    # Closed as plan_role closes it: the server, then the tools' confined
    # workers, which would otherwise outlive the test in this process.
    close = server.close

    # Closes the server, then the agent's confined tool workers.
    def _close():
        try:
            close()
        finally:
            roles._close_tools(conv)

    server.close = _close
    return server, copy


# Joins the text parts of a tool call's result.
def _text(out: dict) -> str:
    return "".join(c.get("text") or "" for c in out["content"])


# On a plan route a second whole view of an unchanged file, also right after its own edit, is
# refused; a ranged view, a view after a change made elsewhere and directory listings are not.
def test_a_second_whole_read_of_a_file_it_already_has_is_refused(tmp_path):
    from harness.specialists import doc_tools

    server, copy = _server(tmp_path, active=True)
    view = {"command": "view", "path": "README.md"}
    try:
        first = server.call("file_editor", view)
        again = server.call("file_editor", view)
        part = server.call("file_editor", {**view, "view_range": [1, 2]})
        edit = server.call("file_editor", {"command": "str_replace", "path": "README.md",
                                           "old_str": "Run `pytest -q`.",
                                           "new_str": "Run `pytest -q` (8 tests)."})
        after_edit = server.call("file_editor", view)
        # Changed by something else (a shell command): read whole again.
        (copy / "README.md").write_text("# Notes\n\nChanged elsewhere.\n")
        changed = server.call("file_editor", view)
        listing = [server.call("file_editor", {"command": "view", "path": "."})
                   for _ in range(2)]
    finally:
        server.close()
    assert not first["isError"] and "Run `pytest -q`." in _text(first)
    assert again["isError"] and _text(again) == doc_tools.refused_view(str(copy / "README.md"))
    assert server.calls[1]["blocked"].startswith(f"{copy / 'README.md'} has not changed")
    assert not part["isError"] and "# Notes" in _text(part)
    assert not edit["isError"]
    assert after_edit["isError"] and "has not changed since you read it" in _text(after_edit)
    assert not changed["isError"] and "Changed elsewhere." in _text(changed)
    assert not any(o["isError"] for o in listing)


# Outside a documentation call the server has no shaper and repeated views are not refused.
def test_without_a_documentation_call_nothing_is_refused_or_shaped(tmp_path):
    server, _copy = _server(tmp_path, active=False)
    try:
        outs = [server.call("file_editor", {"command": "view", "path": "README.md"})
                for _ in range(2)]
    finally:
        server.close()
    assert server.shaper is None
    assert not any(o["isError"] for o in outs)


# Terminal output in a documentation call loses colour sequences, states the working directory
# and the exit code once, does not echo a multi-line command, and is capped keeping both ends.
def test_terminal_output_loses_its_noise_and_is_capped(tmp_path):
    from harness.runtime import terminal_net
    from harness.specialists import doc_tools

    script = "python3 - <<'EOF'\nprint('first')\nprint('second')\nEOF"
    # In its call's scope, as sdk_stages makes every call.
    with terminal_net.recording(tmp_path / "call-run", "documentation"):
        server, copy = _server(tmp_path, active=True)
        try:
            a = _text(server.call("terminal", {"command": "printf '\\033[32mgreen\\033[0m\\n'"}))
            b = _text(server.call("terminal", {"command": "echo again"}))
            c = _text(server.call("terminal", {"command": script}))
            big = _text(server.call("terminal", {
                "command": "python3 -c \"print('A' * 3000); print('B' * 3000)\""}))
        finally:
            server.close()
    assert "\x1b" not in a and "green" in a
    # The working directory is said once, not again for the same one.
    assert f"[Current working directory: {copy}]" in a
    assert "Current working directory" not in b and "again" in b
    # One statement of the exit code.
    assert b.count("exit code 0") == 1
    # A multi-line command is not echoed back before its output.
    assert "print('first')" not in c and c.splitlines()[:2] == ["first", "second"]
    # Capped: its start and its end, what was left out named.
    assert len(big) < doc_tools.TERMINAL_CHARS + 300
    assert big.startswith("A" * 100) and "B" * 100 in big[-2600:]
    assert "characters of this output not shown" in big


# Shaper.terminal on synthetic output shaped like live results drops bracketed-paste and colour
# sequences, the repeated exit-code line, status lines already said, and an echoed heredoc.
def test_terminal_shaping_on_the_live_kind_of_output():
    from harness.specialists.doc_tools import Shaper

    sh = Shaper("/w")
    tail = ("\x1b[?2004h\n[The command completed with exit code 0.]\n"
            "[Current working directory: /w]\n[Python interpreter: /venv/bin/python]\n"
            "[Command finished with exit code 0]")
    first = sh.terminal("\x1b[?2004l\x1b[32m8 passed\x1b[0m\n" + tail, "pytest -q")
    assert first == ("8 passed\n\n[The command completed with exit code 0.]\n"
                     "[Current working directory: /w]\n[Python interpreter: /venv/bin/python]")
    cmd = "cd /w && python - <<'EOF'\nprint(1)\nEOF"
    echoed = ("cd /w && python - <<'EOF'\n\x1b[?2004l\x1b[?2004hprint(1)\n\x1b[?2004l"
              "\x1b[?2004hEOF\n\x1b[?2004l1\n" + tail)
    assert sh.terminal(echoed, cmd) == "1\n\n[The command completed with exit code 0.]"


# ------------------------------------------------------------------ the brief, the call, resume

# Returns the brief section of a message, from doc_brief.HEAD up to doc_brief.END.
def _brief(msg: str) -> str:
    from harness.specialists import doc_brief

    return msg[msg.index(doc_brief.HEAD):msg.index(doc_brief.END)]


# The brief says the terminal is offline, that only Markdown may be written and when to stop; a
# short document gets no sections line, and doc_tools.ACTIVE is set only inside the call.
def test_the_brief_says_what_its_terminal_cannot_do_and_when_it_is_done(tmp_path):
    from types import SimpleNamespace

    from harness.specialists import doc_brief, doc_tools

    w = _repo(tmp_path)
    seen: list = []

    # Stand-in edit: records whether doc_tools.ACTIVE is set inside the call, then adds a sentence.
    def writes(copy, n, message):
        # Inside the call: its plan sessions shape their tools' results.
        seen.append(doc_tools.ACTIVE.get())
        _add_sentence(copy, n, message)

    traced, calls = _stand_in(writes)
    out = _build(w, traced, _Audit(), config=SimpleNamespace(max_iterations_per_agent=40))
    assert out.outcome == "updated" and seen == [True] and doc_tools.ACTIVE.get() is False
    brief = _brief(calls[0]["message"])
    how = brief[brief.index("HOW TO WORK IN THIS CALL"):]
    for line in (doc_brief.OFFLINE, doc_brief.WRITES, doc_brief.STOP):
        assert line in how
    assert "no network" in doc_brief.OFFLINE and "serve on a port" in doc_brief.OFFLINE
    assert "do not read the file whole again" in doc_brief.STOP
    assert "do not run the tests again" in doc_brief.STOP
    # Short documents: no sections line.
    assert doc_brief.SECTIONS_SAY not in brief


# A long document that names the change is listed in the brief with its sections' line ranges
# at the base commit, under that document's entry.
def test_a_long_document_that_names_the_change_is_given_with_its_sections(tmp_path):
    from types import SimpleNamespace

    from harness.specialists import doc_brief
    from tests.execution.test_doc_usage import BASE

    filler = "".join(f"Line {i} of the guide.\n" for i in range(90))
    long_readme = README.replace("## Slugs", filler + "## Slugs")
    w = _repo(tmp_path, base={**BASE, "README.md": long_readme})
    traced, calls = _stand_in()
    _build(w, traced, _Audit(), config=SimpleNamespace(max_iterations_per_agent=40))
    brief = _brief(calls[0]["message"])
    rows = long_readme.splitlines()
    install = rows.index("## Install") + 1
    slugs = rows.index("## Slugs") + 1
    tests = rows.index("## Tests") + 1
    line = next(ln for ln in brief.splitlines() if ln.startswith("  " + doc_brief.SECTIONS_SAY))
    assert line == (f"  {doc_brief.SECTIONS_SAY} {w['base'][:12]}): "
                    f"\"Install\" {install}-{slugs - 1}; \"Slugs\" {slugs}-{tests - 1}")
    # Under the document it is about.
    lines = brief.splitlines()
    assert lines[lines.index(line) - 1].startswith("- README.md: ")


# The Documentation role holds only the terminal, the file editor, the read-only code search and
# git history, and finish: no task tracker and no archive reader, which the Builder holds.
def test_the_documentation_role_holds_no_task_list_or_archive_reader():
    from harness.agents import roles
    from harness.agents.archive_tool import ARCHIVE_TOOL
    from harness.agents.schemas import BuilderOut, DocumentationOut
    from harness.config import ModelSpec
    from harness.models import Role
    from harness.subscription.plan_role import _placeholder_llm

    # Returns the tool names of an agent built for the role and response schema.
    def names(role, schema):
        agent = roles.build_agent(role=role, spec=ModelSpec(model=MODEL, api_key_env="K"),
                                  response_schema=schema, usage_id="t", llm=_placeholder_llm())
        return {t.name for t in agent.tools}

    doc = names(Role.DOCUMENTATION, DocumentationOut)
    assert doc == {"terminal", "HaskapFileEditorTool", "HaskapCodeSearchTool",
                   "HaskapGitHistoryTool", "FinishTool"}
    assert not {"task_tracker", ARCHIVE_TOOL} & doc
    assert {"task_tracker", ARCHIVE_TOOL} <= names(Role.BUILDER, BuilderOut)
