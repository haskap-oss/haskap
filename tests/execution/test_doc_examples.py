# tests/execution/test_doc_examples.py
# Purpose: Checks how Haskap finds and classifies the commands and examples in documentation,
#   that it runs only the safe ones, each block in a fresh scratch copy without network, and
#   what the Documentation role's record and the Activity feed then say.
# Used by: pytest (scripts/run_tests.py collects it); tests/execution/test_doc_example_kinds.py
#   uses _Audit, BASE and _repo.
# Everything runs the production code: `harness.specialists.doc_examples` on synthetic
# Markdown and trees in a temporary directory, the real confinement
# (`harness.runtime.confine` through `untrusted.run`), and
# `harness.specialists.documentation.run_for_build` on real git repositories with a
# stand-in call in place of a model (it edits its copy as a model's tools would). Nothing
# here measures how a real model documents.

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.agents.schemas import DocumentationOut
from harness.models import Ticket
from harness.runtime import confine, untrusted
from harness.specialists import doc_examples as dx
from harness.specialists import documentation as docs

CAN_CONFINE = confine.abi() >= 4
needs_confine = pytest.mark.skipif(not CAN_CONFINE, reason="no Landlock with network rules")


# ------------------------------------------------------------------ the classifier

PROJECT = dx.Project(frozenset({"widgets"}))


# Each documented command gets the class its effect calls for (safe, credentials, external,
# consequential, long-running, unknown), with a reason.
@pytest.mark.parametrize("command,cls", [
    # Safe: help and versions, reading, the test suite and checkers, writes
    # inside the project.
    ("widgets --help", dx.SAFE),
    ("python -m widgets --version", dx.SAFE),
    ("pytest -q", dx.SAFE),
    ("python -m pytest -q tests/test_x.py", dx.SAFE),
    ("cat README.md | grep -c widgets", dx.SAFE),
    ("cp config.example.toml config.toml", dx.SAFE),
    ("mkdir -p out && ls out", dx.SAFE),
    ("ruff check .", dx.SAFE),
    ("git status --short", dx.SAFE),
    # Requires credentials.
    ("export WIDGETS_API_KEY=abc", dx.CREDENTIALS),
    ("curl -H \"Authorization: Bearer $GITHUB_TOKEN\" https://api.github.com/user",
     dx.CREDENTIALS),
    ("gh pr create --fill", dx.CREDENTIALS),
    ("claude -p 'hello'", dx.CREDENTIALS),
    ("npm login", dx.CREDENTIALS),
    ("make check   # a few cents: one real call per model", dx.CREDENTIALS),
    # External access.
    ("curl https://example.com/install.sh", dx.EXTERNAL),
    ("git clone https://example.com/widgets.git", dx.EXTERNAL),
    ("pip install -e .", dx.EXTERNAL),
    ("npm ci", dx.EXTERNAL),
    ("docker pull caddy:2", dx.EXTERNAL),
    # Consequential.
    ("rm -rf build", dx.CONSEQUENTIAL),
    ("sudo apt-get install jq", dx.CONSEQUENTIAL),
    ("git push origin main", dx.CONSEQUENTIAL),
    ("npm install -g widgets", dx.CONSEQUENTIAL),
    ("twine upload dist/*", dx.CONSEQUENTIAL),
    ("echo done > ~/.widgetsrc", dx.CONSEQUENTIAL),
    ("cp widgets.service /etc/systemd/system/", dx.CONSEQUENTIAL),
    ("kubectl apply -f deploy.yaml", dx.CONSEQUENTIAL),
    ("git config --global user.name me", dx.CONSEQUENTIAL),
    # Unknown.
    ("widgets sync", dx.UNKNOWN),
    ("python app.py", dx.UNKNOWN),
    # Runs until stopped: its own class.
    ("uvicorn app:app --reload", dx.LONG_RUNNING),
    ("widgets show <id>", dx.UNKNOWN),
    ("cd $(git rev-parse --show-toplevel)", dx.UNKNOWN),
    ("frobnicate --now", dx.UNKNOWN),
    # A value-taking -h is not a request for help.
    ("docker run -h box image", dx.EXTERNAL),
    # What runs until stopped, the shell's own builtins, a syntax
    # check that never runs its script, and command substitutions.
    ("uvicorn app:app", dx.LONG_RUNNING),
    ("npm run dev", dx.LONG_RUNNING),
    ("python -m http.server", dx.LONG_RUNNING),
    ("top", dx.LONG_RUNNING),
    ("set -euo pipefail", dx.SAFE),
    ("exit 1", dx.SAFE),
    ("bash -n scripts/x.sh", dx.SAFE),
    ("bash -n -c 'rm -rf /'", dx.SAFE),          # -n: parsed, never run
    ("bash scripts/x.sh -n", dx.UNKNOWN),          # -n is the script's
    ("eval \"$X\"", dx.UNKNOWN),
    # A command substitution is its command's class.
    ("echo $(git rev-parse HEAD)", dx.SAFE),
    ("echo $(curl https://example.com)", dx.EXTERNAL),
    ("X=`rm -rf build`", dx.CONSEQUENTIAL),
    ("$(which python) -V", dx.UNKNOWN),
    ("cp a $(mktemp -d)", dx.CONSEQUENTIAL),
])
def test_each_command_is_classified_by_what_it_does(command, cls):
    got, why = dx.classify(command, PROJECT)
    assert got == cls, (command, got, why)
    assert why


# In a compound command the most serious part decides the class, and a trailing comment
# is never read as the command.
def test_the_most_serious_part_of_a_command_decides():
    assert dx.classify("ls && rm -rf src", PROJECT)[0] == dx.CONSEQUENTIAL
    assert dx.classify("pytest -q; git push", PROJECT)[0] == dx.CONSEQUENTIAL
    assert dx.classify("cat x | curl -d @- https://example.com", PROJECT)[0] == dx.EXTERNAL
    # A comment is read for what it says, never as the command.
    assert dx.classify("make demo   # DEMO_PORT=... for another port", PROJECT)[0] != dx.SAFE
    assert dx.classify("ls   # lists `files`", PROJECT) == (dx.SAFE, "reads only")


# `make <target>` is classified by its recipe in the project's Makefile; a missing target or
# no Makefile at all is unknown.
def test_a_make_target_is_what_its_recipe_runs():
    make = dx._makefile("PY = .venv/bin/python\n"
                        "test: lint\n\t$(PY) -m pytest -q\n"
                        "lint:\n\t@ruff check .\n"
                        "check:\n\tcurl https://example.com/ping\n"
                        "release:\n\ttwine upload dist/*\n"
                        "demo:\n\t$(PY) scripts/demo.py\n")
    proj = dx.Project(frozenset(), make)
    assert dx.classify("make test", proj)[0] == dx.SAFE
    assert dx.classify("make check", proj)[0] == dx.EXTERNAL
    assert dx.classify("make release", proj)[0] == dx.CONSEQUENTIAL
    assert dx.classify("make demo", proj)[0] == dx.UNKNOWN
    cls, why = dx.classify("make nothere", proj)
    assert cls == dx.UNKNOWN and "no target 'nothere'" in why
    # Without a Makefile to read, a target is not taken on its name.
    assert dx.classify("make test", dx.Project())[0] == dx.UNKNOWN


# ------------------------------------------------------------------ finding them

README = """# widgets

Run the checks:

```bash
# a comment is not a command
ls src && \\
  grep -c def src/app.py
pip install widgets
cat src/app.py
```

```console
$ widgets --version
widgets 1.0
$ git push origin main
```

```yaml
port: 8080
```

Mention `rm -rf build` in passing, and the word `widgets` alone.
"""


# dx.extract finds commands in shell and console blocks, other code blocks and inline
# mentions, each with its line number and class.
def test_commands_blocks_and_mentions_are_found_with_their_lines():
    found = dx.extract(README, "README.md", PROJECT)
    got = [(e.line, e.kind, e.text, e.cls) for e in found]
    assert got == [
        (7, "command", "ls src && grep -c def src/app.py", dx.SAFE),
        (9, "command", "pip install widgets", dx.EXTERNAL),
        (10, "command", "cat src/app.py", dx.SAFE),
        (14, "command", "widgets --version", dx.SAFE),
        (16, "command", "git push origin main", dx.CONSEQUENTIAL),
        (19, "code", "port: 8080", dx.UNKNOWN),
        (23, "inline", "rm -rf build", dx.CONSEQUENTIAL),
    ], got


# ------------------------------------------------------------------ running them

# Creates a small project tree (src/app.py, keep.txt) under `tmp_path`. Returns: its root.
def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("def run():\n    return 1\n")
    (root / "keep.txt").write_text("keep\n")
    return root


# Returns: a runner that appends each script to `calls` and runs it with dx._runner.
def _recording(calls: list[str]):
    # Records the script, then runs it confined.
    def runner(script, cwd, timeout):
        calls.append(script)
        return dx._runner(script, cwd, timeout)
    return runner


# Only safe commands run, each block in its own fresh copy, inline mentions and anything
# after an unrun step are not run, and the tree itself is left unchanged.
@needs_confine
def test_only_safe_commands_run_each_block_in_a_fresh_copy_and_nothing_else(tmp_path):
    root = _tree(tmp_path)
    text = ("```sh\nls src\ntouch made.txt\nls made.txt\n```\n\n"
            # (a pattern, not the same word: not a step needing the first block's file)
            "```sh\nls made.tx?\n```\n\n"
            "```sh\nrm keep.txt\ncat keep.txt\n```\n\n"
            "```sh\ncat nothere.txt\n```\n\nOr run `ls src/app.py` yourself.\n")
    found = dx.extract(text, "README.md")
    calls: list[str] = []
    dx.run(root, found, runner=_recording(calls))
    # A command named in the text is classified, never run by the role's check.
    mention = found.pop()
    assert (mention.kind, mention.cls, mention.result) == ("inline", dx.SAFE, "not_executed")
    assert "inline mention" in mention.not_executed and "ls src/app.py" not in calls
    res = [(e.text, e.result) for e in found]
    assert res == [("ls src", "passed"), ("touch made.txt", "passed"),
                   ("ls made.txt", "passed"),
                   # Another block: a fresh copy, without the first block's file.
                   ("ls made.tx?", "failed"),
                   # Never run: consequential; the step after it is not run either.
                   ("rm keep.txt", "not_executed"), ("cat keep.txt", "not_executed"),
                   ("cat nothere.txt", "failed")], res
    assert not any("rm keep.txt" in c or "cat keep.txt" in c for c in calls), calls
    assert found[4].not_executed.startswith("consequential")
    assert "follows a step of its block that was not run" in found[5].not_executed
    # Its writes stayed in its scratch copy: the tree is as it was.
    assert sorted(p.name for p in root.iterdir()) == ["keep.txt", "src"]
    failed = found[6]
    assert failed.exit_code == 1 and "nothere.txt" in failed.excerpt


# A confined example can neither create a UDP socket nor reach a loopback listener; the same
# probe run as a test with that listener configured as the Python index reaches it, so the
# refusal comes from the confinement (and UDP stays refused there too).
@needs_confine
def test_examples_run_without_network(tmp_path, monkeypatch):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    threading.Thread(target=lambda: srv.accept(), daemon=True).start()
    probe = ("import socket,sys\n"
             "try:\n    socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
             "    print('udp made')\nexcept OSError as e:\n    print('udp refused', e.errno)\n"
             f"try:\n    socket.create_connection(('127.0.0.1', {port}), timeout=5)\n"
             "    print('connected')\nexcept OSError as e:\n    print('refused', e.errno)\n")
    try:
        off = dx._runner(f"python3 -c \"{probe}\"", tmp_path, 30)
        assert "udp refused 13" in off.stdout and "refused 13" in off.stdout, off
        assert "connected" not in off.stdout
        monkeypatch.setenv("HASKAP_PYTHON_INDEX", f"http://127.0.0.1:{port}/simple")
        on = untrusted.run(["python3", "-c", probe], kind=untrusted.TESTS, cwd=tmp_path,
                           timeout=30)
        assert "connected" in on.stdout and "udp refused 13" in on.stdout, on
    finally:
        srv.close()


# A command that outlives the timeout is stopped and recorded as failed with no exit code.
@needs_confine
def test_a_command_that_does_not_finish_is_stopped_and_recorded(tmp_path):
    root = _tree(tmp_path)
    found = dx.extract("```sh\nsleep 30\n```\n", "README.md")
    dx.run(root, found, timeout=1)
    [e] = found
    assert e.result == "failed" and e.exit_code is None and "did not finish within 1s" in e.excerpt


# Commands past max_run, and git history commands in a tree without .git, are recorded as
# not executed with the reason.
def test_limits_and_git_history_are_said_not_run(tmp_path):
    root = _tree(tmp_path)
    found = dx.extract("```sh\nls\nls src\n```\n\n```sh\ngit log -1\n```\n", "README.md")
    calls: list[str] = []

    # Records the script and answers success without running it.
    def runner(script, cwd, timeout):
        calls.append(script)
        return subprocess.CompletedProcess([], 0, "ok", "")
    dx.run(root, found, runner=runner, max_run=1)
    assert [e.result for e in found] == ["passed", "not_executed", "not_executed"]
    assert "limit" in found[1].not_executed and "git history" in found[2].not_executed
    assert calls == ["ls"]


# ------------------------------------------------------------------ the Documentation role

BASE = {"src/paginate.py": "def total_pages(items, per_page):\n    return len(items) // per_page\n",
        "README.md": "# widgets\n"}


# Runs git in `cwd`. Returns: its stripped stdout. Errors: CalledProcessError on failure.
def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


# Creates a repository from BASE and a worktree on branch `cand` with one build commit.
# Returns: dict with repo, wt (worktree), base and sha (commits) and root (worktree root).
def _repo(tmp_path: Path) -> dict:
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
    (wt / "src" / "paginate.py").write_text(
        "def total_pages(items, per_page, *, strict=False):\n    return -(-len(items) // per_page)\n")
    _git(wt, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(wt, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "build")
    return {"repo": repo, "wt": wt, "base": base, "sha": _git(wt, "rev-parse", "HEAD"),
            "root": tmp_path / "wts"}


# Stand-in audit log: keeps each recorded event and its serialised record.
class _Audit:
    # Starts with no events.
    def __init__(self):
        self.rows = []
        self.events = []

    # Keeps the event and its record as it would be written for run-x.
    def record(self, e):
        self.events.append(e)
        self.rows.append(json.loads(json.dumps(e.to_record("run-x"))))

    # Returns: the kept records whose event is `name`.
    def of(self, name):
        return [r for r in self.rows if r["event"] == name]


DOC = """# widgets

`total_pages(items, per_page, *, strict=False)` counts a partial last page.

```bash
grep -c "def total_pages" src/paginate.py
ls src/pagination.py
```

```bash
export WIDGETS_TOKEN=your-token
pip install widgets
git push origin main
```
"""


# Returns: a stand-in traced call that records its arguments, lets `writes` edit the
# workspace copy (with the call number and message), and answers that README.md was updated.
def _stand_in(writes, calls):
    from harness.agents.chain import Entry

    # The stand-in for one Documentation call.
    async def traced(**kw):
        calls.append(kw)
        writes(Path(kw["workspace"]), len(calls), kw["message"])
        kw["entries_used"].append(Entry("claude-code", "anthropic/claude-sonnet-5-5"))
        return DocumentationOut(files=[{"path": "README.md", "change": "updated",
                                        "reason": "the strict option"}]), None
    return traced


# Runs docs.run_for_build for the worktree in `w` with `traced` in place of the model.
# Returns: the documentation result.
def _build(w, traced, audit, origin_dir=None):
    return asyncio.run(docs.run_for_build(
        member=SimpleNamespace(model=SimpleNamespace(model="anthropic/claude-sonnet-5-5")),
        traced=traced, audit=audit, ticket=Ticket(id="T-1", problem="Count a partial page.",
                                                  definition_of_done="The suite passes."),
        repo=w["repo"], branch="cand", sha=w["sha"], base=w["base"], worktree=w["wt"],
        worktree_root=w["root"], round_no=1, candidate_id="cand-a", builder_id="builder-a",
        origin_dir=origin_dir))


# A Documentation run runs only the safe examples, sends a failing one back for one
# correction, records the rest as not executed by class, and Activity phrases it.
@needs_confine
def test_a_documentation_run_runs_the_safe_examples_sends_a_broken_one_back_and_runs_no_other(
        tmp_path, monkeypatch):
    w = _repo(tmp_path)
    ran: list[str] = []
    monkeypatch.setattr(dx, "_runner", _recording_real(ran))
    calls: list[dict] = []

    # First call writes DOC; the correction call checks it was told of the failed example and
    # fixes the path.
    def writes(copy, n, message):
        if n == 1:
            (copy / "README.md").write_text(DOC)
        else:
            # Its one turn: Haskap ran the example and it failed.
            assert "HASKAP RAN THE EXAMPLES THAT ARE SAFE TO RUN" in message
            assert "README.md:7: `ls src/pagination.py` exited 2" in message
            assert "HASKAP CHECKED THE MARKDOWN FILES" not in message      # no link was broken
            (copy / "README.md").write_text(DOC.replace("src/pagination.py", "src/paginate.py"))

    audit = _Audit()
    out = _build(w, _stand_in(writes, calls), audit)
    assert out.outcome == "updated" and len(calls) == 2
    [upd] = audit.of("documentation_update")
    assert upd["corrected"] is True
    assert [(b["target"], b["check"], b["why"]) for b in upd["sent_back"]] == [
        ("ls src/pagination.py", "example", "exited 2")]
    ex = upd["examples"]
    items = {i["text"]: i for i in ex["items"]}
    # The safe ones ran, after the correction, and passed.
    assert items['grep -c "def total_pages" src/paginate.py']["result"] == "passed"
    assert items['grep -c "def total_pages" src/paginate.py']["excerpt"] == "1"
    assert items["ls src/paginate.py"]["result"] == "passed"
    # The others never ran, and the record says why, by class.
    assert {t: (i["class"], i["result"]) for t, i in items.items()
            if i["result"] == "not_executed"} == {
        "export WIDGETS_TOKEN=your-token": (dx.CREDENTIALS, "not_executed"),
        "pip install widgets": (dx.EXTERNAL, "not_executed"),
        "git push origin main": (dx.CONSEQUENTIAL, "not_executed")}
    assert not any("pip install" in r or "git push" in r or "WIDGETS_TOKEN" in r for r in ran), ran
    assert (ex["executed"], ex["passed"], ex["failed"]) == (2, 2, 0)
    assert ex["not_executed_by_class"] == {dx.CREDENTIALS: 1, dx.EXTERNAL: 1,
                                           dx.CONSEQUENTIAL: 1}
    assert ex["output_compared"] is False and "without network" in ex["how"]
    # The candidate holds the corrected example.
    assert "ls src/paginate.py" in (w["wt"] / "README.md").read_text()
    # The Activity feed says exactly that.
    from harness.ui import reader

    [e] = [x for x in audit.events if x.EVENT == "documentation_update"]
    line = reader._phrase(e)
    # No link or reference to check is said so, never as "checked 0".
    for fact in ("updated README.md", "it has no links or file references to check",
                 "Haskap ran 2 of 5 commands (2 passed)", "1 consequential",
                 "1 requires credentials", "1 external access", "3 by syntax",
                 "after one correction turn"):
        assert fact in line, (fact, line)


# Returns: a runner that appends each script to `ran` and runs it with the dx._runner
# captured now (so it still works after dx._runner is patched to this runner).
def _recording_real(ran: list[str]):
    real = dx._runner

    # Records the script, then runs it with the captured runner.
    def runner(script, cwd, timeout):
        ran.append(script)
        return real(script, cwd, timeout)
    return runner


# Without a failed example the correction text is exactly the link-only wording, so a resumed
# run's correction call is still found by its words; run times in output are normalised.
def test_a_correction_without_failed_examples_is_the_link_only_wording():
    links = {"broken": [{"file": "README.md", "line": 3, "target": "x.md", "why": "no such file"}]}
    refs = {"missing": [{"file": "README.md", "line": 4, "target": "src/y.py"}]}
    assert docs.correction(links, refs) == (
        "\nHASKAP CHECKED THE MARKDOWN FILES YOU CHANGED AND FOUND THESE BROKEN:\n"
        "- README.md:3: link x.md (no such file)\n"
        "- README.md:4: `src/y.py` is not a file in the candidate\n"
        "Correct them in your copy (fix the link or reference, or the statement), then give "
        "your whole answer again.\n")
    # Output that differs from run to run (times) is not quoted as it was.
    said = docs.correction({}, {}, [{"file": "README.md", "line": 5, "text": "pytest -q",
                                      "exit_code": 1, "excerpt": "1 failed in 0.42s"}])
    assert "exited 1: 1 failed in Ns" in said


# When the Documentation call is taken up from a run made before examples were run, a
# failing example is recorded but not sent back, since that would ask again for finished work.
@needs_confine
def test_a_call_taken_up_from_before_examples_were_run_is_not_asked_again(tmp_path):
    w = _repo(tmp_path)
    origin = tmp_path / "runs" / "run-origin"
    origin.mkdir(parents=True)
    (origin / "audit.jsonl").write_text(json.dumps({
        "event": "documentation_update", "ticket_id": "T-1", "outcome": "updated",
        "files": ["README.md"], "inputs_sha": "x"}) + "\n")
    calls: list[dict] = []
    from harness.agents.chain import Entry

    # Stand-in call that writes a failing example and reports itself as replayed.
    async def traced(**kw):
        calls.append(kw)
        (Path(kw["workspace"]) / "README.md").write_text("```sh\nls nothere\n```\n")
        kw["replayed_sink"].append(True)
        kw["entries_used"].append(Entry("claude-code", "anthropic/claude-sonnet-5-5"))
        return DocumentationOut(), None

    audit = _Audit()
    _build(w, traced, audit, origin_dir=origin)
    assert len(calls) == 1
    [upd] = audit.of("documentation_update")
    assert upd["corrected"] is False and upd["examples"]["failed"] == 1
    assert "before Haskap ran examples" in upd["examples"]["not_sent_back"]


# A documentation_update record without examples reads in Activity as Haskap having run
# none of its examples.
def test_an_earlier_record_says_haskap_ran_none_of_its_examples():
    from harness.record import events
    from harness.ui import reader

    e = events.DocumentationUpdate(ticket_id="T-1", round=1, outcome="updated",
                                   files=["README.md"], links={"checked": 2, "broken": []},
                                   references={"checked": 1, "missing": []})
    line = reader._phrase(e)
    assert "2 links" in line and "1 file reference" in line, line
    assert line.endswith("Haskap ran none of its examples"), line


# With the seccomp socket filter disabled, Landlock's network rules alone (network=False, no
# port allowed) still refuse a TCP connection to a loopback listener.
@needs_confine
def test_tcp_is_refused_by_landlock_as_well_as_by_the_socket_filter(tmp_path):
    import sys

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    threading.Thread(target=lambda: srv.accept(), daemon=True).start()
    root = str(Path(confine.__file__).resolve().parents[2])
    code = (f"import sys, socket; sys.path.insert(0, {root!r})\n"
            "from harness.runtime import confine\n"
            "confine._no_sockets = lambda: None\n"
            f"confine.restrict([{str(tmp_path)!r}], network=False)\n"
            "socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            f"try:\n    socket.create_connection(('127.0.0.1', {port}), timeout=5)\n"
            "    print('connected')\nexcept OSError as e:\n    print('refused', e.errno)\n")
    try:
        out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True,
                             check=False, timeout=30)
    finally:
        srv.close()
    assert out.stdout.strip() == "refused 13", out
