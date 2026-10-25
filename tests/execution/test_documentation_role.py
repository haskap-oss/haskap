# tests/execution/test_documentation_role.py
# Purpose: Checks the Documentation role: when its rule applies, that it may change only
#   Markdown, Haskap's own link and reference check, what is recorded, and resume take-up.
# Used by: pytest (scripts/run_tests.py collects it).
# Everything runs the production functions on real git repositories in a temporary
# directory: harness.specialists.documentation.run_for_build with a stand-in call in place of
# a model (it edits the copy it is given as a model would through its tools, and returns the
# schema the role answers in), and the path guard as the subprocess every route runs.
# Nothing measures how a real model documents.

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents.schemas import DocumentationOut
from harness.models import Ticket
from harness.specialists import documentation as docs

ROOT = Path(__file__).resolve().parents[2]


# Runs git with `args` in `cwd`.
# Returns: its stripped standard output.
# Errors: CalledProcessError on a non-zero exit.
def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


# A ticket T-1 with the given problem and definition of done.
def _ticket(problem: str = "Count a partial last page.", dod: str = "The suite passes.") -> Ticket:
    return Ticket(id="T-1", problem=problem, definition_of_done=dod)


# ------------------------------------------------------------------ the rule

BASE = {"src/paginate.py": "def total_pages(items, per_page):\n    return len(items) // per_page\n",
        "README.md": "# widgets\n"}


# Applies docs.rule to a change set over BASE.
# Inputs: `changes` maps path to (git status letter, text after, None when deleted).
def _rule(changes: dict[str, tuple[str, str | None]], ticket: Ticket | None = None):
    # Reads a file's text on the base side (BASE) or the changed side.
    def read(path, side):
        return BASE.get(path) if side == "base" else (changes.get(path, ("", BASE.get(path)))[1])
    return docs.rule(ticket or _ticket(), [(s, p) for p, (s, _t) in changes.items()], read)


# Each clause of the rule (public interface, new module, setup or configuration, command
# line) holds for a change of its kind.
@pytest.mark.parametrize("changes,clause", [
    ({"src/paginate.py": ("M", "def total_pages(items, per_page, *, strict=False):\n    return 0\n")},
     "public_interface"),
    ({"src/paginate.py": ("D", None)}, "public_interface"),
    ({"src/export.py": ("A", "def export():\n    pass\n")}, "new_module"),
    ({"pyproject.toml": ("M", "[project]\nname='w'\n")}, "setup_or_configuration"),
    ({"config/app.yaml": ("A", "port: 1\n")}, "setup_or_configuration"),
    ({"scripts/tool.sh": ("M", "echo\n")}, "command_line"),
    ({"src/__main__.py": ("M", "print(1)\n")}, "command_line"),
])
def test_the_rule_holds_for_each_clause(changes, clause):
    got = _rule(changes)
    assert got.applies and clause in {r["clause"] for r in got.reasons}, got


# A changed function body, a private helper, tests only, Markdown only, or no change does
# not make the rule apply, and the rule says why.
@pytest.mark.parametrize("changes", [
    # The body of a public function: its interface is the same.
    {"src/paginate.py": ("M", "def total_pages(items, per_page):\n    return -(-len(items) // per_page)\n")},
    # A private helper added.
    {"src/paginate.py": ("M", BASE["src/paginate.py"] + "\ndef _ceil(a, b):\n    return -(-a // b)\n")},
    # Tests only.
    {"tests/test_paginate.py": ("A", "def test_x():\n    pass\n"), "test_more.py": ("A", "x = 1\n")},
    # Markdown only.
    {"README.md": ("M", "# widgets\n\nMore.\n")},
    {},
])
def test_the_rule_does_not_hold_for_tests_private_code_or_markdown(changes):
    got = _rule(changes)
    assert not got.applies and not got.reasons and got.detail, got


# The rule holds when the task asks for documentation, whatever changed; a mere mention of
# "docstring" in the task does not count.
def test_the_rule_holds_when_the_task_asks_for_documentation_whatever_changed():
    got = _rule({"tests/test_x.py": ("A", "x = 1\n")},
                _ticket(problem="Fix the count. Update its documentation in the README."))
    assert got.applies and [r["clause"] for r in got.reasons] == ["task_asks"], got
    assert not _rule({"tests/test_x.py": ("A", "x = 1\n")},
                     _ticket(problem="Fix the docstring-free count.")).applies


# ------------------------------------------------------------------ Haskap's own check

# check_markdown reports broken file links, missing headings and links leaving the copy,
# counts external links, flags missing referenced files, and ignores fenced code.
def test_haskap_finds_broken_links_missing_headings_and_missing_files(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "guide.md").write_text("# Guide\n\n## Running it\n\ntext\n")
    (tmp_path / "README.md").write_text(
        "# App\n\n"
        "See [the code](src/app.py), [the guide](docs/guide.md#running-it) and "
        "[the site](https://example.org/x).\n"
        "Broken: [old](src/old.py), [anchor](docs/guide.md#installing), [up](../../etc/passwd).\n"
        "Files: `src/app.py`, `src/gone.py`, `pyproject.toml`, `/api/notes` and `-q`.\n"
        "```\n[not a link](nowhere.md) `src/also_gone.py`\n```\n"
        "[ref]: docs/missing.md\n")
    links, refs = docs.check_markdown(tmp_path, ["README.md"])
    broken = {(b["target"], b["why"].split(" ")[0]) for b in links["broken"]}
    assert broken == {("src/old.py", "no"), ("docs/guide.md#installing", "no"),
                      ("../../etc/passwd", "points"), ("docs/missing.md", "no")}, links
    assert links["checked"] == 6 and links["external"] == 1
    assert {m["target"] for m in refs["missing"]} == {"src/gone.py", "pyproject.toml"}, refs
    assert all(b["line"] == 4 for b in links["broken"] if b["target"] != "docs/missing.md")


# ------------------------------------------------------------------ what is taken back

# compare takes back only Markdown changes, leaves other files out, and refuses everything
# when a code file changed.
def test_only_markdown_is_taken_back_and_a_code_change_refuses_the_whole_contribution():
    before = {"a.py": "1", "README.md": "2", "docs/x.md": "3"}
    ok = docs.compare(before, {"a.py": "1", "README.md": "9", "docs/new.md": "4",
                               "out.json": "5"})
    assert ok.docs == {"README.md": "updated", "docs/new.md": "created", "docs/x.md": "removed"}
    assert ok.changed_code == [] and ok.left_out == ["out.json"]
    bad = docs.compare(before, {"a.py": "CHANGED", "README.md": "2", "docs/x.md": "3"})
    assert bad.changed_code == ["a.py"] and bad.docs == {}


# transfer refuses to write a Markdown file that is a symlink in the builder's copy, so the
# target outside is untouched, and still takes the other files.
def test_a_link_in_the_builders_copy_is_never_written_through(tmp_path):
    src, dest, outside = tmp_path / "src", tmp_path / "dest", tmp_path / "outside"
    for d in (src, dest, outside):
        d.mkdir()
    (src / "README.md").write_text("new\n")
    (src / "GUIDE.md").write_text("guide\n")
    (outside / "target.md").write_text("keep\n")
    (dest / "README.md").symlink_to(outside / "target.md")
    taken, refused = docs.transfer(src, dest, {"README.md": "updated", "GUIDE.md": "created"})
    assert taken == ["GUIDE.md"] and refused == ["README.md"]
    assert (outside / "target.md").read_text() == "keep\n"
    assert (dest / "GUIDE.md").read_text() == "guide\n"


# ------------------------------------------------------------------ the path guard

# Runs harness/runtime/pathguard.py as a hook subprocess on one tool event for the
# documentation role, with or without HARNESS_DOCS_ONLY.
# Returns: the guard's exit code (2 denies, 0 allows).
def _guard(tool: str, tool_input: dict, workspace: Path, *, docs_only: bool, tmp: Path) -> int:
    cfg = ROOT / "config" / "pipeline.yaml"
    env = {k: v for k, v in os.environ.items() if not k.startswith("HARNESS_")}
    env.update(HARNESS_CONFIG=str(cfg), HARNESS_HOOK_LOG=str(tmp / "hooks.jsonl"),
               HARNESS_RUN_ID="run-x", HARNESS_ROLE="documentation")
    if docs_only:
        env["HARNESS_DOCS_ONLY"] = "1"
    event = {"tool_name": tool, "tool_input": tool_input, "working_dir": str(workspace)}
    proc = subprocess.run([sys.executable, str(ROOT / "harness/runtime/pathguard.py")],
                          input=json.dumps(event), capture_output=True, text=True, env=env,
                          check=False)
    return proc.returncode


# Under the docs-only guard the role may write Markdown and run read-only commands, but no
# code or configuration edit by file editor or shell; without it a file edit is allowed.
@pytest.mark.parametrize("tool,tool_input,denied", [
    ("file_editor", {"command": "create", "path": "{ws}/src/app.py", "file_text": "x"}, True),
    ("file_editor", {"command": "str_replace", "path": "{ws}/setup.cfg", "old_str": "a",
                     "new_str": "b"}, True),
    ("file_editor", {"command": "create", "path": "{ws}/docs/usage.md", "file_text": "x"}, False),
    ("file_editor", {"command": "view", "path": "{ws}/src/app.py"}, False),
    ("terminal", {"command": "echo x > src/app.py"}, True),
    ("terminal", {"command": "sed -i s/a/b/ src/app.py"}, True),
    ("terminal", {"command": "mv README.md app.py"}, True),
    ("terminal", {"command": "echo x >> README.md && sed -i s/a/b/ docs/usage.md"}, False),
    ("terminal", {"command": "python -m pytest -q 2>&1 | tail -3"}, False),
])
def test_the_path_guard_lets_the_documentation_role_change_markdown_and_nothing_else(
        tmp_path, tool, tool_input, denied):
    ws = tmp_path / "copy"
    (ws / "src").mkdir(parents=True)
    raw = {k: (v.replace("{ws}", str(ws)) if isinstance(v, str) else v)
           for k, v in tool_input.items()}
    got = _guard(tool, raw, ws, docs_only=True, tmp=tmp_path)
    assert got == (2 if denied else 0), (tool, raw, got)
    # Without the docs-only setting (a builder) the same code edit is allowed.
    if denied and tool == "file_editor":
        assert _guard(tool, raw, ws, docs_only=False, tmp=tmp_path) == 0


# roles.pathguard_hooks, the hook every route uses (API hooks and a subscription runtime's
# tool server alike), sets HARNESS_DOCS_ONLY for the Documentation role only, and the
# role may write only its copy (no git directory).
def test_every_route_runs_the_documentation_role_under_the_docs_only_guard(tmp_path):
    from harness.agents import roles

    # The path guard hook command built for `role`.
    def command(role: str) -> str:
        cfg = roles.pathguard_hooks(ROOT / "config/pipeline.yaml", None,
                                    (tmp_path / "h.jsonl").resolve(), role=role)
        return cfg.pre_tool_use[0].hooks[0].command

    assert "HARNESS_DOCS_ONLY=1" in command("documentation")
    assert "HARNESS_DOCS_ONLY" not in command("builder")
    assert "HARNESS_DOCS_ONLY" not in command("test_engineer")
    # And it writes nowhere but its copy: no git directory, unlike a builder.
    from harness.models import Role

    ws = tmp_path / "copy"
    ws.mkdir()
    assert roles.writable_for(Role.DOCUMENTATION, ws, ROOT) == [ws]


# ------------------------------------------------------------------ a build, end to end

# Audit stand-in: keeps each recorded event as its JSON record for run-x.
class _Audit:
    # Starts with no rows.
    def __init__(self):
        self.rows = []

    # Appends the event's record, round-tripped through JSON.
    def record(self, e):
        self.rows.append(json.loads(json.dumps(e.to_record("run-x"))))

    # The recorded rows whose event is `name`.
    def of(self, name):
        return [r for r in self.rows if r["event"] == name]


# Makes a repository with BASE committed on main and a worktree on branch cand where
# `change(wt)` is applied and committed.
# Returns: dict with repo, wt, base and sha (the commits), and root (the worktrees' parent).
def _repo(tmp_path: Path, change) -> dict:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    for p, t in BASE.items():
        (repo / p).write_text(t)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    wt = tmp_path / "wts" / "cand"
    _git(repo, "worktree", "add", "-q", "-b", "cand", str(wt), base)
    change(wt)
    _git(wt, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(wt, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "build")
    return {"repo": repo, "wt": wt, "base": base, "sha": _git(wt, "rev-parse", "HEAD"),
            "root": tmp_path / "wts"}


# Change that adds a keyword-only strict parameter to total_pages (a public interface).
def _new_param(wt: Path) -> None:
    (wt / "src" / "paginate.py").write_text(
        "def total_pages(items, per_page, *, strict=False):\n    return -(-len(items) // per_page)\n")


# A stand-in Documentation call: `writes(copy, call_index, message)` edits the copy as a
# model's tools would, the call records its chain entry as the one that worked, and it
# answers with `account` or a README update.
# Returns: (the traced call, the list of keyword arguments of each call).
def _stand_in(writes, *, account=None):
    from harness.agents.chain import Entry

    calls: list[dict] = []

    # The stand-in traced role call.
    async def traced(**kw):
        calls.append(kw)
        writes(Path(kw["workspace"]), len(calls), kw["message"])
        kw["entries_used"].append(Entry("claude-code", "anthropic/claude-sonnet-5-5"))
        return DocumentationOut(**(account or {"files": [
            {"path": "README.md", "change": "updated", "reason": "new strict option"}]})), None
    return traced, calls


# Runs docs.run_for_build for candidate cand-a of the repository `w` from _repo.
# Returns: run_for_build's result (None when the role is not asked).
def _build(w, traced, audit, ticket=None, origin_dir=None):
    return asyncio.run(docs.run_for_build(
        member=SimpleNamespace(model=SimpleNamespace(model="anthropic/claude-sonnet-5-5")),
        traced=traced, audit=audit, ticket=ticket or _ticket(), repo=w["repo"], branch="cand",
        sha=w["sha"], base=w["base"], worktree=w["wt"], worktree_root=w["root"], round_no=1,
        candidate_id="cand-a", builder_id="builder-a", origin_dir=origin_dir))


# When the rule holds, the role's Markdown is taken into the builder's copy uncommitted,
# its broken link is corrected in one more turn, and rule and update are recorded.
def test_when_the_rule_holds_the_markdown_is_taken_checked_corrected_and_recorded(tmp_path):
    w = _repo(tmp_path, _new_param)

    # First call writes a README with a broken link; the second corrects it.
    def writes(copy, n, message):
        if n == 1:
            assert "WHY THE DOCUMENTATION RULE APPLIES" in message and "strict" in message
            assert str(copy) in message and "INPUTS " in message
            (copy / "README.md").write_text(
                "# widgets\n\n`total_pages(items, per_page, *, strict=False)`: see "
                "[the code](src/pagination.py).\n")
        else:
            # Its one turn to correct what Haskap found broken.
            assert "HASKAP CHECKED THE MARKDOWN FILES" in message and "src/pagination.py" in message
            text = (copy / "README.md").read_text()
            (copy / "README.md").write_text(text.replace("src/pagination.py", "src/paginate.py"))

    traced, calls = _stand_in(writes)
    audit = _Audit()
    out = _build(w, traced, audit)
    assert out.outcome == "updated" and out.files == ["README.md"] and len(calls) == 2
    # Into the builder's copy, uncommitted: the build commits it with the candidate.
    assert "src/paginate.py" in (w["wt"] / "README.md").read_text()
    assert _git(w["wt"], "status", "--porcelain") == "M README.md"
    [rule] = audit.of("documentation_rule")
    assert rule["applies"] and rule["rule"] == docs.RULE_ID
    assert [r["clause"] for r in rule["reasons"]] == ["public_interface"]
    [upd] = audit.of("documentation_update")
    assert upd["outcome"] == "updated" and upd["files"] == ["README.md"] and upd["corrected"]
    assert upd["links"]["checked"] == 1 and upd["links"]["broken"] == []
    assert (upd["model"], upd["route"], upd["family"]) == (
        "anthropic/claude-sonnet-5-5", "claude-code", "anthropic")
    assert upd["account"]["files"][0]["path"] == "README.md"
    assert "STE100 baseline" in upd["style"] and "not checked" in upd["style"]
    # Asked as the documentation role, on its own stage.
    from harness.models import Role

    assert {c["role"] for c in calls} == {Role.DOCUMENTATION} and calls[0]["stage"] == "document"


# A Documentation call that moved along its chain names every entry that worked on its
# copy (Outcome.ran), not only the one that answered: each wrote part of the Markdown, so
# each family joins the candidate's authors (sdk_stages builds its contributors from it).
def test_a_documentation_call_that_moved_names_every_entry_that_wrote(tmp_path):
    from harness.agents.chain import Entry

    w = _repo(tmp_path, _new_param)

    # Writes the README as the first entry, then answers on the backup that took over.
    async def traced(**kw):
        (Path(kw["workspace"]) / "README.md").write_text(
            "# widgets\n\n`total_pages(items, per_page, *, strict=False)`.\n")
        kw["entries_used"].extend([Entry("chatgpt", "openai/gpt-5.6-terra"),
                                   Entry("claude-code", "anthropic/claude-sonnet-5-5")])
        return DocumentationOut(files=[{"path": "README.md", "change": "updated",
                                        "reason": "new strict option"}]), None

    out = _build(w, traced, _Audit())
    assert out.outcome == "updated" and out.files == ["README.md"]
    assert out.ran == (("openai/gpt-5.6-terra", "chatgpt"),
                       ("anthropic/claude-sonnet-5-5", "claude-code"))
    assert out.model == "anthropic/claude-sonnet-5-5" and out.family == "anthropic"


# When the rule does not hold the role is not asked, and the rule is recorded with why
# and the files it judged.
def test_when_the_rule_does_not_hold_nothing_is_asked_and_the_rule_is_recorded(tmp_path):
    w = _repo(tmp_path, lambda wt: (wt / "src" / "paginate.py").write_text(
        "def total_pages(items, per_page):\n    return -(-len(items) // per_page)\n"))
    traced, calls = _stand_in(lambda *a: None)
    audit = _Audit()
    assert _build(w, traced, audit) is None and calls == []
    [rule] = audit.of("documentation_rule")
    assert not rule["applies"] and "private code" in rule["detail"]
    assert rule["files"] == ["src/paginate.py"] and audit.of("documentation_update") == []


# A documentation call that also changes code contributes nothing: README and code stay
# as the build left them and the update is recorded as refused.
def test_a_documentation_call_that_changes_code_contributes_nothing(tmp_path):
    w = _repo(tmp_path, _new_param)

    # Writes README and also changes the code.
    def writes(copy, n, message):
        (copy / "README.md").write_text("# widgets\n\nstrict mode.\n")
        (copy / "src" / "paginate.py").write_text("def total_pages(*a):\n    return 1\n")

    traced, _calls = _stand_in(writes)
    audit = _Audit()
    out = _build(w, traced, audit)
    assert out.outcome == "refused" and out.files == []
    assert (w["wt"] / "README.md").read_text() == BASE["README.md"]
    assert "strict=False" in (w["wt"] / "src" / "paginate.py").read_text()
    [upd] = audit.of("documentation_update")
    assert upd["outcome"] == "refused" and upd["refused_files"] == ["src/paginate.py"]


# A resume whose origin recorded the role's finished work, with the same input digest,
# takes it up: the call answered from its record changes nothing and the update is
# recorded as taken_up, naming the origin run.
def test_a_resume_takes_up_the_finished_documentation_instead_of_asking_again(tmp_path):
    w = _repo(tmp_path, lambda wt: (_new_param(wt), (wt / "README.md").write_text(
        "# widgets\n\nstrict mode: see [code](src/paginate.py).\n")))
    origin = tmp_path / "runs" / "run-origin"
    origin.mkdir(parents=True)
    from harness.agents.schemas import DocumentationOut as _O  # noqa: F401
    from harness.specialists.documentation import inputs_digest

    blobs = _git(w["repo"], "ls-tree", "-r", w["sha"]).splitlines()
    sha = inputs_digest([(ln.split("\t", 1)[1], ln.split()[2]) for ln in blobs])
    (origin / "audit.jsonl").write_text(json.dumps({
        "event": "documentation_update", "ticket_id": "T-1", "inputs_sha": sha,
        "outcome": "updated", "files": ["README.md"]}) + "\n")
    replayed_calls: list = []

    # Stand-in call answered from the origin's record (it marks replayed_sink).
    async def traced(**kw):
        replayed_calls.append(kw)
        kw["replayed_sink"].append(True)          # answered from the origin's record
        return DocumentationOut(files=[{"path": "README.md", "change": "updated",
                                        "reason": "x"}]), None

    audit = _Audit()
    out = _build(w, traced, audit, origin_dir=origin)
    assert out.outcome == "taken_up" and out.files == ["README.md"] and len(replayed_calls) == 1
    [upd] = audit.of("documentation_update")
    assert upd["outcome"] == "taken_up" and "run-origin" in upd["detail"]
    # The same input digest the origin recorded: the same call, by what it was given.
    assert upd["inputs_sha"] == sha


# ------------------------------------------------------------------ the task's file limits

# A task whose AC2 names the only files that may change, stated as the planner states it
# (a records:scope check) or, with `stated` False, only in its words.
def _limited(paths: tuple[str, ...], *, stated: bool = True) -> Ticket:
    from harness.models import CriterionCheck

    ac2 = f"Only {' and '.join(paths)} are changed."
    return Ticket(id="T-1", problem="Add a strict option to total_pages.",
                  definition_of_done="total_pages takes strict. " + ac2,
                  acceptance_criteria=("total_pages takes a keyword-only strict option.", ac2),
                  criteria_checks=((CriterionCheck(id="AC1", verify_by="tests"),
                                    CriterionCheck(id="AC2", verify_by="records:scope",
                                                   paths=paths)) if stated else ()))


_INTERFACE = {"src/paginate.py": ("M", ("def total_pages(items, per_page, *, strict=False):\n"
                                        "    return 0\n"))}


# A task that limits the files to code and tests, stated or in words, keeps the rule from
# applying and says so; the same change without the limit is documented.
@pytest.mark.parametrize("stated", [True, False])
def test_a_task_that_limits_the_files_to_code_is_not_documented(stated):
    r = _rule(_INTERFACE, _limited(("src/paginate.py", "tests/test_paginate.py"), stated=stated))
    assert not r.applies and r.reasons == []
    assert r.detail.startswith("not applied: the task limits changes to src/paginate.py, "
                               "tests/test_paginate.py (AC2)"), r.detail
    assert "a public interface changed" in r.detail
    # The same change on a task without the limit is documented.
    assert _rule(_INTERFACE).applies


# A limit naming a Markdown file or a folder still lets the role run; a Markdown file that
# one limit names but another excludes, or a limit with no paths, may not hold documentation.
def test_a_limit_that_names_a_markdown_file_or_a_folder_still_lets_the_role_run():
    assert _rule(_INTERFACE, _limited(("src/paginate.py", "README.md"))).applies
    assert _rule(_INTERFACE, _limited(("src/paginate.py", "docs/"))).applies
    assert not docs.may_hold_docs([("AC2", ("src/paginate.py",)), ("AC3", ("README.md",))])
    assert not docs.may_hold_docs([("AC2", ())])


# When the task limits the files, the role is not asked, README stays as it was, and the
# rule and the skipped stage are recorded with the same reason.
def test_the_role_is_not_asked_when_the_task_limits_the_files_and_readme_stays(tmp_path):
    w = _repo(tmp_path, _new_param)
    traced, calls = _stand_in(lambda copy, n, m: (copy / "README.md").write_text("# changed\n"))
    audit = _Audit()
    ticket = _limited(("src/paginate.py", "tests/test_paginate.py"))
    assert _build(w, traced, audit, ticket=ticket) is None and calls == []
    assert (w["wt"] / "README.md").read_text() == BASE["README.md"]
    [rule] = audit.of("documentation_rule")
    assert not rule["applies"] and rule["detail"].startswith(
        "not applied: the task limits changes to src/paginate.py")
    [skip] = audit.of("stage_skipped")
    assert skip["condition"] == rule["detail"]
    assert audit.of("documentation_update") == []


# Within a task's file limits only the Markdown files they name are taken, and the update
# records which were not taken.
def test_only_markdown_within_the_tasks_limits_is_taken(tmp_path):
    w = _repo(tmp_path, _new_param)

    # Checks the message names the limit, then writes README and GUIDE.
    def writes(copy, n, message):
        assert "THE TASK LIMITS WHICH FILES MAY CHANGE: the task limits changes to " \
               "src/paginate.py, README.md (AC2)" in message
        (copy / "README.md").write_text("# widgets\n\nstrict mode.\n")
        (copy / "GUIDE.md").write_text("# guide\n")

    traced, _calls = _stand_in(writes)
    audit = _Audit()
    out = _build(w, traced, audit, ticket=_limited(("src/paginate.py", "README.md")))
    assert out.outcome == "updated" and out.files == ["README.md"], out
    assert not (w["wt"] / "GUIDE.md").exists()
    [upd] = audit.of("documentation_update")
    assert upd["files"] == ["README.md"]
    assert "not taken, as the task limits changes to src/paginate.py, README.md (AC2): " \
           "GUIDE.md" in upd["detail"], upd["detail"]
