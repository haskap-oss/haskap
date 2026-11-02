# tests/execution/test_doc_example_kinds.py
# Purpose: Checks how documentation examples are told apart (multiline, fragment, needing an
#   earlier step, long-running), how they are checked without running (shell syntax, code-block
#   parsers, Makefile, Haskap's argparse, a pinned CLI's --help), and what the record and the
#   correction then say.
# Used by: pytest (scripts/run_tests.py collects it).
# Uses the production harness.specialists.doc_examples, doc_checks and doc_haskap, the real
# confinement, the real argparse (harness.cli.build_parser) and Haskap's own Makefile, setup.sh
# and documentation; the pinned Claude Code where it is installed. Nothing here runs a
# provider or a model.

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from harness.runtime import confine
from harness.specialists import doc_checks as dc
from harness.specialists import doc_examples as dx
from harness.specialists import doc_haskap as dh
from harness.specialists import documentation as docs
from tests.support.claude_fixture import needs_claude, real_claude

ROOT = Path(__file__).resolve().parents[2]
CAN_CONFINE = confine.abi() >= 4
needs_confine = pytest.mark.skipif(not CAN_CONFINE, reason="no Landlock with network rules")
OWN = dx.project(ROOT, own=True)


# Runner for dx.run that fails the test if any example is run.
def _never(script, cwd, timeout):
    raise AssertionError(f"ran {script!r}")


# Returns a runner for dx.run that records each script in `calls` and reports exit 0.
def _ok(calls):
    # Records the script and returns a successful CompletedProcess.
    def runner(script, cwd, timeout):
        calls.append(script)
        return subprocess.CompletedProcess([], 0, "", "")
    return runner


# ------------------------------------------------------------------ what each one is

# A backslash continuation or a heredoc makes one multiline example; code fed to an
# interpreter through a heredoc is classified unknown.
def test_a_command_over_several_lines_is_one_multiline_command():
    text = ("```sh\nls src \\\n  && grep -c def src/app.py\ncat > notes.txt <<'EOF'\n"
            "# not a command\none; rm -rf /\nEOF\nls\n```\n")
    found = dx.extract(text, "README.md")
    assert [(e.line, e.multiline, e.cls) for e in found] == [
        (2, True, dx.SAFE), (4, True, dx.SAFE), (8, False, dx.SAFE)], found
    assert dx.summary(found)["kinds"]["multiline"] == 2
    # Fed to an interpreter they are code, which is not run.
    assert dx.classify("python - <<EOF\nimport os\nEOF")[0] == dx.UNKNOWN


# A placeholder template or a usage line is a fragment: it is not run, and neither is the step
# after it in its block.
@pytest.mark.parametrize("text,why", [
    ("cat <config-file>", "a template: <config-file>"),
    ("widgets sync --since …", "a template: …"),
    ("widgets status [--json]", "a usage line"),
])
def test_a_template_or_usage_line_is_a_fragment_and_never_run(tmp_path, text, why):
    found = dx.extract(f"```sh\n{text}\nls\n```\n", "README.md", dx.Project(frozenset(
        {"widgets"})))
    assert found[0].fragment.startswith(why), found[0]
    calls: list[str] = []
    dx.run(tmp_path, found, runner=_ok(calls))
    # Not run, nor the step after it in its block.
    assert calls == [] and [e.result for e in found] == ["not_executed"] * 2


# A program and option named inline (`sed -i`) is a mention fragment and is not run; a whole
# command written inline is not a fragment.
def test_a_program_and_an_option_named_in_the_text_is_a_mention():
    found = dx.extract("Edit in place with `sed -i`, or search with `grep -r`; "
                       "`grep -c def src/app.py` counts them.", "README.md")
    assert [(e.text, bool(e.fragment)) for e in found] == [
        ("sed -i", True), ("grep -r", True), ("grep -c def src/app.py", False)]
    calls: list[str] = []
    dx.run(Path("/nonexistent"), found[:2], runner=_ok(calls), inline=True)
    assert calls == [], calls
    assert found[0].not_executed == ("names sed and an option, not a whole command; an inline "
                                     "mention in the text"), found[0]


# A step that needs an earlier one (a clone, a variable, a copied-out file) names that step,
# also across sections and from an inline mention.
def test_a_step_needing_an_earlier_one_is_said_and_follows_it():
    text = ("## One\n\n```sh\ngit clone https://example.com/widgets.git\ncd widgets\n```\n\n"
            "```sh\nS=$(jq -r .id run.json)\njq --arg s \"$S\" .x run.json\n```\n\n"
            "## Two\n\n```sh\ndocker cp box:/root.crt ./\nopenssl x509 -in root.crt -noout\n```\n"
            "\n## Three\n\nThen `openssl x509 -in root.crt -noout -fingerprint` again.\n")
    found = dx.extract(text, "README.md")
    needs = {e.line: [n["line"] for n in e.needs] for e in found if e.needs}
    # cd needs the clone; the jq step the variable; the openssl steps the
    # file copied out (the mention in the text too: a file stays, in
    # another section as well).
    assert needs == {5: [4], 10: [9], 17: [16], 22: [16]}, needs
    assert dx.summary(found)["kinds"] == {"multiline": 0, "fragment": 0,
                                          "needs_earlier_step": 4}
    # The variable's command substitution is classified for its own command.
    assert found[2].cls == dx.SAFE and found[2].reason == "sets a variable"


# Under confinement a variable set by one step reaches the next in the same block, while a step
# in another block that needs a file made earlier is not run.
@needs_confine
def test_a_variable_set_by_one_step_reaches_the_next_and_a_step_in_another_block_is_not_run(
        tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    (root / "run.json").write_text('{"id": "abc", "x": 1}\n')
    text = ("```sh\nS=$(jq -r .id run.json)\necho \"got:$S\"\ntouch made.txt\n```\n\n"
            "```sh\nls made.txt\n```\n")
    found = dx.extract(text, "README.md")
    dx.run(root, found)
    assert [e.result for e in found] == ["passed", "passed", "passed", "not_executed"], found
    assert found[1].excerpt == "got:abc"
    assert "needs an earlier step in another place: made.txt" in found[3].not_executed


# Make functions ($(if), $(or)) and variables expand as make expands them, and a target's class
# follows what its recipe expands to.
def test_make_functions_expand_as_make_does():
    make = dx._makefile("PY := .venv/bin/python\nFLAG := $(if $(REPO),--repo \"$(REPO)\",)\n"
                        "run:\n\t$(PY) -m pytest $(FLAG) $(or $(N),-q) $$(echo tests)\n"
                        "srv:\n\t$(if $(DEV),uvicorn app:app,ls)\n")
    vars_ = dict(dict(make)["run"][2])
    assert dx._expand(dict(make)["run"][1][0], vars_) == \
        ".venv/bin/python -m pytest  -q $(echo tests)"
    assert dx._expand(dict(make)["run"][1][0], {**vars_, "REPO": "/r", "N": "-x"}) == \
        '.venv/bin/python -m pytest --repo "/r" -x $(echo tests)'
    proj = dx.Project(frozenset(), make)
    assert dx.classify("make run", proj)[0] == dx.SAFE
    assert dx.classify("make srv", proj)[0] == dx.SAFE
    assert dx.classify("make srv DEV=1", proj)[0] == dx.LONG_RUNNING


# ------------------------------------------------------------------ Haskap's own command line

# Every leaf subcommand of Haskap's argparse is covered by doc_haskap.EFFECTS (itself or a parent
# group) and every EFFECTS key is a leaf subcommand; an uncovered one would read as unknown.
def test_every_haskap_subcommand_says_what_it_does():
    leaves = dh.commands()
    missing = [c for c in leaves if not any(" ".join(c.split()[:k]) in dh.EFFECTS
                                            for k in range(1, len(c.split()) + 1))]
    assert len(leaves) > 30 and missing == [], missing
    assert set(dh.EFFECTS) <= set(leaves), set(dh.EFFECTS) - set(leaves)


# setup.sh's command case lists exactly doc_haskap.SETUP_COMMANDS and hands them to
# `harness.cli setup`; every script in doc_haskap.SCRIPTS exists.
def test_setup_sh_hands_its_commands_to_harness_setup_as_the_table_says():
    text = (ROOT / "setup.sh").read_text()
    case = next(ln for ln in text.splitlines() if 'COMMAND="$1"; shift' in ln)
    assert set(case.split(")")[0].replace("|", " ").split()) == set(dh.SETUP_COMMANDS)
    assert 'exec "$PY" -m harness.cli setup "$COMMAND"' in text
    assert all((ROOT / s).is_file() for s in dh.SCRIPTS)


# Haskap commands get the expected class, and the argparse reference check rates each ok,
# wrong (sent back) or incomplete.
@pytest.mark.parametrize("command,cls,status", [
    ("harness usage endpoints", dx.SAFE, "ok"),
    ("harness usage refresh --route chatgpt", dx.CREDENTIALS, "ok"),
    ("harness prune --keep-newest 200", dx.SAFE, "ok"),
    ("harness prune --delete", dx.CONSEQUENTIAL, "ok"),
    ("harness ui --port 8770", dx.LONG_RUNNING, "ok"),
    ("./setup.sh status --json", dx.SAFE, "ok"),
    ("./setup.sh --restart", dx.CONSEQUENTIAL, "ok"),
    ("./setup.sh install codex", dx.CONSEQUENTIAL, "ok"),
    (".venv/bin/python -m harness.cli --config c.yaml preflight", dx.CREDENTIALS, "ok"),
    ("harness usage refresh --everything", dx.CREDENTIALS, "wrong"),
    ("harness frobnicate", dx.UNKNOWN, "wrong"),
    ("harness usage", dx.UNKNOWN, "incomplete"),
    ("./setup.sh install vim", dx.CONSEQUENTIAL, "wrong"),
    ("harness audit", dx.SAFE, "incomplete"),
])
def test_haskap_commands_are_classified_and_checked_by_its_argparse(command, cls, status):
    got, why = dx.classify(command, OWN)
    assert got == cls, (command, got, why)
    [ex] = dx.extract(f"```sh\n{command}\n```\n", "README.md", OWN)
    dc.verify([ex], OWN)
    [ref] = [c for c in ex.checks if c["check"] == "reference"]
    assert (ref["status"], ref["ok"], ref.get("send")) == (
        status, status != "wrong", status == "wrong"), ref


# A command group named without a subcommand is described as the group, with its commands.
def test_a_group_of_haskap_commands_is_said_to_be_one():
    assert dx.classify("harness usage", OWN)[1] == (
        "names the group harness usage, not one of its commands (refresh, show, endpoints)")


# Inline Haskap mentions missing an argument are fragments (not a whole command, a template, a
# usage line) whose references still check out against argparse.
def test_haskap_mentions_missing_an_argument_are_fragments_and_templates_are_checked():
    found = dx.extract("Run `harness audit`, `harness audit <run_id> --summary`, "
                       "`harness resume-preview RUN_ID` or `./setup.sh status [--json]`.",
                       "README.md", OWN)
    assert [e.fragment.split(":")[0] for e in found] == [
        "not a whole command", "a template", "a template", "a usage line"], found
    dc.verify(found, OWN)
    assert all(c["ok"] for e in found for c in e.checks if c["check"] == "reference"), [
        e.checks for e in found]
    assert dx.extract("`./setup.sh install NAME...`", "a.md", OWN)[0].fragment


# In Haskap's own documentation the whole suite (pytest -q, make test, a marker-filtered run) is
# long-running and a named test file is safe; in other documentation a bare pytest is safe.
def test_the_whole_suite_runs_until_long_after_the_limit_and_named_tests_run():
    assert dx.classify("pytest -q", OWN)[0] == dx.LONG_RUNNING
    assert dx.classify("make test", OWN)[0] == dx.LONG_RUNNING
    assert dx.classify("pytest -q -m 'not slow' tests/", OWN)[0] == dx.LONG_RUNNING
    assert dx.classify(".venv/bin/python -m pytest -q tests/x/test_y.py", OWN)[0] == dx.SAFE
    # Elsewhere (a candidate's documentation) a suite is safe.
    assert dx.classify("pytest -q")[0] == dx.SAFE


# Haskap's make targets are classified by what their recipes run.
def test_haskap_make_targets_are_what_their_recipes_run():
    assert dx.classify("make preflight", OWN)[0] == dx.CREDENTIALS
    assert dx.classify("make ui", OWN)[0] == dx.LONG_RUNNING
    assert dx.classify("make demo", OWN)[0] == dx.LONG_RUNNING
    assert dx.classify("make weekly", OWN)[0] == dx.SAFE
    assert dx.classify("make prune ARGS=--delete", OWN)[0] == dx.CONSEQUENTIAL
    assert dx.classify("make setup", OWN)[0] == dx.CONSEQUENTIAL


# Every command in README, CONTRIBUTING and docs/ passes its shell syntax check and its
# references (make targets and variables, harness subcommands and options, ./setup.sh commands)
# against the real Makefile and argparse, without being run and without pinned CLI help;
# more than 100 are reference-checked. A command no rule can check (npm, node or python3 on
# a file) still names only scripts that exist, so a moved or deleted one fails here.
def test_haskap_own_documentation_names_nothing_that_does_not_exist():
    files = ["README.md", "CONTRIBUTING.md",
             *sorted(str(p.relative_to(ROOT)) for p in (ROOT / "docs").rglob("*.md"))]
    found = []
    for rel in files:
        found += dx.extract((ROOT / rel).read_text(encoding="utf-8"), rel, OWN)
    cmds = [e for e in found if e.kind != "code"]
    dc.verify(cmds, OWN)
    bad = [(e.file, e.line, e.text, c) for e in cmds for c in e.checks if c["ok"] is False]
    assert bad == [], bad
    assert sum(1 for e in cmds if e.verified == "reference_checked") > 100
    import re
    import shlex

    missing = []
    for e in cmds:
        if e.cls != dx.UNKNOWN or e.fragment:
            continue
        try:
            words = shlex.split(e.text, comments=True)
        except ValueError:
            words = e.text.split()
        for w in words:
            if re.fullmatch(r"[\w./*-]+\.(?:py|js|cjs|mjs|sh)", w) and not list(ROOT.glob(w)):
                missing.append((e.file, e.line, w))
    assert missing == [], missing


# ------------------------------------------------------------------ checked without running

# A json, yaml, toml or python code block is parsed for syntax, not run; a language without a
# parser gets no check (None).
@pytest.mark.parametrize("lang,body,ok", [
    ("json", '{"a": 1}', True),
    ("json", '"variants": {"builder": "lead-builder"}', True),     # an object's members
    ("json", '{"a": 1,}', False),
    ("yaml", "a:\n  b: [1, 2]\nc: |\n  text\n", True),
    ("yaml", "a: [1, 2\n", False),
    ("toml", "[x]\ny = 1\n", True),
    ("python", "def f():\n    return ...\n", True),
    ("python", "def f(:\n", False),
    ("text", "anything", None),
])
def test_a_code_block_is_parsed_not_run(lang, body, ok):
    got = dc.block_syntax(lang, body)
    assert (got and got["ok"]) == ok if ok is not None else got is None, got


# A yaml block keeps its indentation in the extracted text and parses.
def test_a_yaml_block_keeps_its_indentation():
    [ex] = dx.extract("```yaml\na:\n  b: 1\nc: |\n  two words\n```\n", "a.md")
    dc.verify([ex], dx.Project())
    assert ex.text == "a:\n  b: 1\nc: |\n  two words" and ex.checks[0]["ok"] is True


# Commands not run are syntax-checked (bash -n) and make commands checked against the Makefile;
# wrong ones in a block are sent back, an unparsable code block is only recorded, and the
# summary and its words count each kind.
def test_a_command_not_run_is_syntax_checked_and_a_bad_one_in_a_block_is_sent_back(tmp_path):
    text = ("```sh\npip install widgets\necho \"unterminated\n```\n\n"
            "```sh\nmake tset\nmake build MODE=x\n```\n\n`git push origin main`\n\n"
            "```json\n{\"an\": excerpt}\n```\n")
    (tmp_path / "Makefile").write_text("build:\n\techo $(MODE) $(OTHER)\n")
    proj = dx.project(tmp_path)
    found = dx.extract(text, "README.md", proj)
    dx.run(tmp_path, found, runner=_never)
    dc.verify(found, proj)
    got = [(e.text, e.verified, [(c["check"], c["ok"]) for c in e.checks]) for e in found]
    assert got == [
        ("pip install widgets", "syntax_checked", [("syntax", True)]),
        ('echo "unterminated', "syntax_checked", [("syntax", False)]),
        ("make tset", "reference_checked", [("syntax", True), ("reference", False)]),
        ("make build MODE=x", "reference_checked", [("syntax", True), ("reference", True)]),
        ("git push origin main", "syntax_checked", [("syntax", True)]),
        ('{"an": excerpt}', "syntax_checked", [("syntax", False)]),
    ], got
    # A make variable the Makefile never reads is named wrong too.
    [extra] = dx.extract("```sh\nmake build NOPE=1\n```\n", "README.md", proj)
    dc.verify([extra], proj)
    assert extra.checks[-1]["detail"] == "the Makefile does not read NOPE", extra.checks
    summary = dx.summary(found)
    assert (summary["executed"], summary["syntax_checked"], summary["reference_checked"],
            summary["checks_failed"]) == (0, 3, 2, 2)
    # A code block that does not parse is recorded, not sent back (often an excerpt).
    assert summary["code_blocks_unparsed"] == 1
    wrong = dx.wrong(summary)
    assert [(w["text"], w["wrong"]["how"]) for w in wrong] == [
        ('echo "unterminated', "bash -n"), ("make tset", "Makefile")], wrong
    assert "the Makefile has no target 'tset'" in wrong[1]["wrong"]["detail"]
    words = dx.words(summary)
    for fact in ("Haskap ran 0 of 5 commands", "1 external access", "2 unknown",
                 "1 safe but not run", "1 mentioned in the text", "2 by reference",
                 "3 by syntax (2 wrong)", "1 code or data block(s) not run (1 did not parse)"):
        assert fact in words, (fact, words)


# ------------------------------------------------------------------ a pinned CLI's help

# Recorded --help texts of a pinned Claude Code: top level, `auth` and `auth login`.
CLAUDE_HELP = """Usage: claude [options] [command] [prompt]

Options:
  -p, --print           Print response and exit
  -h, --help            Display help for command

Commands:
  auth [options]        Manage authentication
  setup-token           Set up a long-lived token
  update|upgrade        Check for updates
"""
AUTH_HELP = """Usage: claude auth [options] [command]

Commands:
  login [options]   Sign in
  status [options]  Show status
"""
LOGIN_HELP = "Usage: claude auth login [options]\n\nOptions:\n  --claudeai  Use a subscription\n"


# A provider command is checked against its pinned CLI's --help at each subcommand level, each
# help read once; an unknown option fails without being sent back, and an uninstalled CLI is
# not checked.
def test_a_provider_command_is_checked_against_its_pinned_help():
    helps = {(): CLAUDE_HELP, ("auth",): AUTH_HELP, ("auth", "login"): LOGIN_HELP}
    asked = []

    # Serves the canned help for the subcommand path in argv (exit 1 when unknown) and records it.
    def runner(argv, timeout):
        sub = tuple(argv[1:-1])
        asked.append(sub)
        return subprocess.CompletedProcess(argv, 0 if sub in helps else 1, helps.get(sub, ""), "")

    h = dc.PinnedHelp(runner=runner)
    h._found["claude"] = (["/pinned/claude"], "Claude Code 9.9")
    assert dc.commands_in(CLAUDE_HELP) == {"auth", "setup-token", "update", "upgrade"}
    ok = h.check("claude", ["auth", "login", "--claudeai"])
    assert ok["ok"] and ok["how"] == "Claude Code 9.9 --help", ok
    assert h.check("claude", ["-p", "hello world"])["ok"]
    bad = h.check("claude", ["auth", "login", "--console-x"])
    assert not bad["ok"] and bad["send"] is False and "--console-x" in bad["detail"]
    # Each help once.
    assert asked == [(), ("auth",), ("auth", "login")], asked
    # Not installed: not checked.
    h._found["codex"] = None
    assert h.check("codex", ["login"]) is None


# The installed pinned Claude Code's real --help, read under confinement, accepts real auth
# subcommands and options and rejects an unknown flag.
@needs_confine
@needs_claude()
@pytest.mark.toolchain
def test_the_real_pinned_claude_code_help_is_read_confined(monkeypatch):
    t = real_claude()
    monkeypatch.setattr(dc, "HELP_TIMEOUT", 300)        # a loaded machine; ~0.1 s idle
    h = dc.PinnedHelp()
    h._found["claude"] = ([str(t["binary"])], f"Claude Code {t['version']}")
    got = h.check("claude", ["auth", "status", "--json"])
    assert got is not None and got["ok"], (got, h.cache)
    assert h.check("claude", ["auth", "login", "--claudeai"])["ok"]
    assert not h.check("claude", ["auth", "login", "--no-such-flag"])["ok"]


# ------------------------------------------------------------------ the Documentation role

# Without wrong examples the correction equals _correction's text; with them it adds a FOUND
# THEM WRONG section after the failures and keeps a single closing instruction.
def test_the_correction_says_what_was_found_wrong_and_is_unchanged_without_it():
    links = {"broken": [{"file": "README.md", "line": 3, "target": "x.md", "why": "no such file"}]}
    failed = [{"file": "README.md", "line": 5, "text": "pytest -q", "exit_code": 1,
               "excerpt": "1 failed"}]
    w = [{"file": "README.md", "line": 9, "text": "make tset",
          "wrong": {"check": "reference", "how": "Makefile",
                    "detail": "the Makefile has no target 'tset'"}}]
    assert docs.correction(links, {}) == docs._correction(links, {})
    assert docs.correction(links, {}, failed) == docs._correction(links, {}, failed)
    said = docs.correction(links, {}, failed, w)
    assert said.count("Correct them in your copy") == 1
    assert said.index("THESE FAILED") < said.index("FOUND THEM WRONG") < said.index("Correct")
    assert "- README.md:9: `make tset`: the Makefile has no target 'tset' (Makefile)" in said
    only = docs.correction({}, {}, [], w)
    assert only.startswith("\nHASKAP CHECKED THESE EXAMPLES WITHOUT RUNNING THEM")


# Writes tmp_path/runs/run-origin with an audit.jsonl holding one documentation_update for T-1
# carrying the given examples record.
# Returns: the run directory.
def _origin(tmp_path, examples):
    import json

    origin = tmp_path / "runs" / "run-origin"
    origin.mkdir(parents=True)
    (origin / "audit.jsonl").write_text(json.dumps({
        "event": "documentation_update", "ticket_id": "T-1", "outcome": "updated",
        "files": ["README.md"], "inputs_sha": "x", "examples": examples}) + "\n")
    return origin


# A take-up counts the origin's examples as checked only when the origin's examples record has at
# least the required version (a record without a version is version 1).
def test_a_take_up_counts_examples_as_checked_only_from_a_record_of_the_required_version(tmp_path):
    origin = _origin(tmp_path, {"found": 1})
    assert docs._origin_ran_examples(origin, "T-1", "x")
    assert not docs._origin_ran_examples(origin, "T-1", "x", 2)
    newer = _origin(tmp_path / "b", {"found": 1, "version": 2})
    assert docs._origin_ran_examples(newer, "T-1", "x", 2)


# A documentation run sends an example found wrong by reference (make biuld) back to the model
# without running it; once corrected, the example runs and the record is version 2.
# Setup: test_doc_examples' repository builder, with a Makefile added to its BASE for the call.
@needs_confine
def test_a_documentation_run_sends_back_an_example_found_wrong_without_running_it(tmp_path):
    import asyncio
    from types import SimpleNamespace

    from harness.agents.chain import Entry
    from harness.agents.schemas import DocumentationOut
    from harness.models import Ticket
    from tests.execution import test_doc_examples as examples_tests

    examples_tests.BASE["Makefile"] = "build:\n\techo built\n"
    try:
        w = examples_tests._repo(tmp_path)
    finally:
        examples_tests.BASE.pop("Makefile")
    messages: list[str] = []

    # Stand-in for the traced model call: writes a README with a misspelt make target on the first
    # call and the right one after, records the entry used, and returns a DocumentationOut.
    async def traced(**kw):
        messages.append(kw["message"])
        (Path(kw["workspace"]) / "README.md").write_text(
            "# w\n\n```sh\nmake biuld\n```\n" if len(messages) == 1 else
            "# w\n\n```sh\nmake build\n```\n")
        kw["entries_used"].append(Entry("claude-code", "anthropic/claude-sonnet-5-5"))
        return DocumentationOut(files=[{"path": "README.md", "change": "updated",
                                        "reason": "build"}]), None

    audit = examples_tests._Audit()
    out = asyncio.run(docs.run_for_build(
        member=SimpleNamespace(model=SimpleNamespace(model="anthropic/claude-sonnet-5-5")),
        traced=traced, audit=audit, ticket=Ticket(id="T-1", problem="p", definition_of_done="d"),
        repo=w["repo"], branch="cand", sha=w["sha"], base=w["base"], worktree=w["wt"],
        worktree_root=w["root"], round_no=1, candidate_id="cand-a", builder_id="builder-a"))
    assert out.outcome == "updated" and len(messages) == 2
    assert "README.md:4: `make biuld`: the Makefile has no target 'biuld' (Makefile)" \
        in messages[1]
    [upd] = audit.of("documentation_update")
    assert [(b["target"], b["check"]) for b in upd["sent_back"]] == [
        ("make biuld", "example_reference")]
    # After the correction: make build is safe (it echoes), so it ran.
    [item] = upd["examples"]["items"]
    assert (item["text"], item["result"], item["verified"]) == ("make build", "passed",
                                                                "executed")
    assert upd["examples"]["version"] == 2


# An example runs with HASKAP_LAYOUT=xdg and HASKAP_HOME and XDG_DATA_HOME inside its scratch
# home.
@needs_confine
def test_an_example_runs_with_haskap_places_in_its_scratch_home(tmp_path):
    found = dx.extract('```sh\necho "$HASKAP_LAYOUT:${HASKAP_HOME#$HOME}:${XDG_DATA_HOME#$HOME}"'
                       '\n```\n', "README.md")
    dx.run(tmp_path, found)
    assert found[0].excerpt == "xdg:/haskap:/.local/share", found[0]
