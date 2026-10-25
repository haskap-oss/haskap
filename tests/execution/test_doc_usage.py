# tests/execution/test_doc_usage.py
# Purpose: Checks the Documentation role's usage: its focused brief (diff, documents that name
#   the change, Markdown index), its request bound, the early answer when nothing needs
#   changing, the path guard's cap on file views, and that a resumed run composes the same
#   message.
# Used by: pytest (scripts/run_tests.py collects it); tests/execution/test_doc_usage_profile.py
#   imports BASE, README, _Audit, _add_sentence, _build, _repo and _stand_in.
# Production functions run on real git repositories in a temporary directory, with a
# stand-in call in place of a model. The project is synthetic: a small notes web app with
# a dependency pin and a page change. Nothing here measures how a real model documents.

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
from harness.models import Role, Ticket
from harness.specialists import doc_brief
from harness.specialists import documentation as docs
from harness.subscription import request_bounds

ROOT = Path(__file__).resolve().parents[2]

README = """# Notes

A small notes page with a JSON API.

## Install

```sh
pip install -r requirements.txt
# Not a heading: a comment in a code block
```

## Slugs

Each note has a slug made by python-slugify (pinned in requirements.txt).
`POST /api/notes` returns it.

## Tests

Run `pytest -q`.
"""
DEPLOY = "# Deploying\n\n## The web process\n\nThe Procfile starts `python -m notes_app`.\n"
CHANGELOG = "# Changes\n\n## 0.1\n\nFirst version.\n"
BASE = {
    "README.md": README,
    "docs/deploy.md": DEPLOY,
    "CHANGELOG.md": CHANGELOG,
    "vendor/lib/README.md": "# vendored python-slugify notes\n",
    "requirements.txt": "flask==3.0.3\npython-slugify==8.0.4\n",
    "notes_app/__init__.py": "def create_app():\n    return None\n",
    "notes_app/static/app.js": "function render(note) {\n  return note.text;\n}\n",
    "tests/test_api.py": "def test_x():\n    assert True\n",
    "Procfile": "web: python -m notes_app\n",
}


# Runs git in `cwd`, raising on failure.
# Returns: its stripped stdout.
def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


# Stages everything in `cwd` and commits it with message `msg`.
# Returns: the new HEAD sha.
def _commit(cwd: Path, msg: str) -> str:
    _git(cwd, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _git(cwd, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", msg)
    return _git(cwd, "rev-parse", "HEAD")


# The default candidate change: bumps the python-slugify pin, makes the page show the
# slug, adds a test, and has the builder touch the README too.
def _pin_and_page(wt: Path) -> None:
    (wt / "requirements.txt").write_text("flask==3.0.3\npython-slugify==9.1.3\n")
    (wt / "notes_app/static/app.js").write_text(
        "function render(note) {\n  return note.text + ' ' + note.slug;\n}\n")
    (wt / "tests/test_api.py").write_text("def test_x():\n    assert True\n\n"
                                          "def test_slug():\n    assert True\n")
    (wt / "README.md").write_text(README.replace("Run `pytest -q`.", "Run `pytest -q` (8 tests)."))


# Creates a repository from `base` (default BASE) on main, adds a worktree on branch
# `cand`, applies `change` there and commits it.
# Returns: dict with repo, wt (worktree), base (base sha), sha (candidate commit) and root
#   (the worktree root).
def _repo(tmp_path: Path, change=_pin_and_page, base=None) -> dict:
    repo = tmp_path / "repo"
    for p, t in (base or BASE).items():
        (repo / p).parent.mkdir(parents=True, exist_ok=True)
        (repo / p).write_text(t)
    _git(repo, "init", "-q", "-b", "main")
    base_sha = _commit(repo, "base")
    wt = tmp_path / "wts" / "cand"
    _git(repo, "worktree", "add", "-q", "-b", "cand", str(wt), base_sha)
    change(wt)
    return {"repo": repo, "wt": wt, "base": base_sha, "sha": _commit(wt, "build"),
            "root": tmp_path / "wts"}


# In-memory stand-in for the run's audit log: keeps each recorded event as its JSON
# record.
class _Audit:
    # Starts with no rows.
    def __init__(self):
        self.rows = []

    # Stores the event's record for run "run-x", round-tripped through JSON.
    def record(self, e):
        self.rows.append(json.loads(json.dumps(e.to_record("run-x"))))

    # Returns: the stored records whose event is `name`.
    def of(self, name):
        return [r for r in self.rows if r["event"] == name]


# Returns: ticket T-1 with the given problem text.
def _ticket(problem="Pin python-slugify to 9.1.3 and show each note's slug on the page."):
    return Ticket(id="T-1", problem=problem, definition_of_done="The suite passes.")


# Runs documentation.run_for_build on the repository dict `w` (from _repo) with the
# stand-in call `traced`, recording into `audit`.
# Returns: the role's result.
def _build(w, traced, audit, *, config=None, origin_dir=None):
    return asyncio.run(docs.run_for_build(
        member=SimpleNamespace(model=SimpleNamespace(model="kimi-code/kimi-for-coding")),
        traced=traced, audit=audit, ticket=_ticket(), repo=w["repo"], branch="cand",
        sha=w["sha"], base=w["base"], worktree=w["wt"], worktree_root=w["root"], round_no=1,
        candidate_id="cand-a", builder_id="builder-a", origin_dir=origin_dir, config=config))


# Makes a stand-in for the Documentation role's traced call.
# Inputs: `writes(workspace, call_number, message)` edits the copy; `account` overrides the
#   DocumentationOut fields (default: README.md updated); `raises` is raised instead.
# Returns: (the async stand-in, the list of keyword-argument dicts it was called with,
#   each with the request bound it ran under added as `bound_seen`).
def _stand_in(writes=None, *, account=None, raises=None):
    from harness.agents.chain import Entry

    calls: list[dict] = []

    # The stand-in call: records its arguments, optionally raises or edits, and answers.
    async def traced(**kw):
        # What the call runs under, as plan_role and the SDK path read it.
        kw["bound_seen"] = request_bounds.for_role(kw.get("config"), Role.DOCUMENTATION)
        calls.append(kw)
        if raises is not None:
            raise raises
        if writes is not None:
            writes(Path(kw["workspace"]), len(calls), kw["message"])
        kw["entries_used"].append(Entry("kimi-code", "kimi-code/kimi-for-coding"))
        return DocumentationOut(**(account or {"files": [
            {"path": "README.md", "change": "updated", "reason": "slug on the page"}]})), None
    return traced, calls


# A `writes` callback for _stand_in: adds a sentence about slugs on the page to the copy's
# README.md.
def _add_sentence(copy, n, message):
    text = (copy / "README.md").read_text()
    (copy / "README.md").write_text(text.replace(
        "`POST /api/notes` returns it.", "`POST /api/notes` returns it.\n"
        "The page shows each slug next to its note."))


# ------------------------------------------------------------------ the brief

# The brief holds the code and configuration diff (tests last, no Markdown), the project
# documents that name what changed, and an index of headings with no document text, and
# states the request bound the call runs under.
def test_the_brief_gives_the_diff_the_documents_that_name_the_change_and_an_index(tmp_path):
    w = _repo(tmp_path)
    traced, calls = _stand_in(_add_sentence)
    audit = _Audit()
    out = _build(w, traced, audit, config=SimpleNamespace(max_iterations_per_agent=40))
    assert out.outcome == "updated" and len(calls) == 1
    msg = calls[0]["message"]
    head, brief_end = msg.index(doc_brief.HEAD), msg.index(doc_brief.END)
    brief = msg[head:brief_end]
    # Before the rule's reasons, after the file list.
    assert msg.index("THE CHANGE (code and configuration") < head < brief_end \
        < msg.index("WHY THE DOCUMENTATION RULE APPLIES")
    # The diff of the code and configuration files, tests last; no Markdown diff.
    assert "+python-slugify==9.1.3" in brief and "-python-slugify==8.0.4" in brief
    assert "+  return note.text + ' ' + note.slug;" in brief
    assert brief.index("requirements.txt") < brief.index("diff --git a/tests/test_api.py")
    assert "diff --git a/README.md" not in brief and "(8 tests)" not in brief
    # The documents that name what changed: README by the pin and the file.
    named = brief[brief.index("DOCUMENTS THAT NAME"):brief.index("PROJECT DOCUMENTS")]
    readme = next(ln for ln in named.splitlines() if ln.startswith("- README.md:"))
    assert "requirements.txt (lines 8, 14)" in readme and "python-slugify (line 14)" in readme
    # The deployment guide names the changed package; the changelog names nothing changed.
    assert "- docs/deploy.md: notes_app (line 5)" in named and "CHANGELOG.md" not in named
    # Vendored Markdown is not the project's.
    assert "vendor/lib/README.md" not in brief
    # An index of every project document: lines and headings, never their text.
    index = brief[brief.index("PROJECT DOCUMENTS"):brief.index("HOW TO WORK")]
    assert "- README.md (19 lines): Notes | Install | Slugs | Tests" in index
    assert "- docs/deploy.md (5 lines): Deploying | The web process" in index
    assert "- CHANGELOG.md (5 lines)" in index and "Not a heading" not in index
    assert "A small notes page" not in msg and "First version" not in msg
    assert "The Procfile starts" not in msg
    # How to work, the early answer, and the bound (12 + 2 x 3 files + 2 x 2 documents).
    assert "no git history" in brief and "view_range" in brief
    assert "change nothing: give your answer at once" in brief
    assert "at most 22 model requests" in brief
    assert calls[0]["bound_seen"] == 22
    # Only inside the call.
    assert request_bounds.own(None, Role.DOCUMENTATION) is None


# A large diff is capped per file and in total, and the files left out are named; new
# public names still become search terms, and the bound grows with the number of files.
def test_the_diff_is_capped_per_file_and_in_all_and_what_is_left_out_is_named(tmp_path):
    big = "".join(f"line_{i} = {i}\n" for i in range(800))

    # Candidate change: five new 800-line modules, each defining a public function.
    def change(wt):
        for n in ("alpha", "beta", "gamma", "delta", "epsilon"):
            (wt / "notes_app" / f"{n}.py").write_text(f"def {n}_api():\n    pass\n" + big)
    w = _repo(tmp_path, change)
    traced, calls = _stand_in()
    _build(w, traced, _Audit())
    msg = calls[0]["message"]
    brief = msg[msg.index(doc_brief.HEAD):msg.index(doc_brief.END)]
    diff = brief[:brief.index("DOCUMENTS THAT NAME")]
    assert len(diff) < doc_brief.DIFF_TOTAL_CHARS + 2000
    assert "more characters of this file's diff not shown" in diff
    # Each file's own share: the first is cut before the second begins.
    assert diff.index("more characters") < diff.index("diff --git a/notes_app/beta.py")
    assert "- notes_app/gamma.py: not shown (" in diff and "read it in your copy" in diff
    # Every new public name is still a search term, and the bound grows with the change.
    found = doc_brief.terms([("A", f"notes_app/{n}.py") for n in ("alpha", "beta")],
                            lambda p, s: (f"def {p.split('/')[-1][:-3]}_api():\n    pass\n"
                                          if s == "head" else None), {},
                            is_docs=docs.is_docs, is_test=docs.is_test)
    assert "alpha_api" in found and "beta_api" in found and "notes_app" in found
    # 12 + 2 x 5 files + 2 x 1 document (the deployment guide names notes_app).
    assert "at most 24 model requests" in brief


# request_bound stays within 16..32 and under the run's own ceiling; inside a call,
# request_bounds and plan_role read the call's bound for the Documentation role only, plus
# any requests a person added.
def test_the_request_bound_is_proportionate_and_never_above_the_runs_own():
    assert doc_brief.request_bound(1, 0) == 16                 # never under 16
    assert doc_brief.request_bound(3, 1) == 20
    assert doc_brief.request_bound(10, 6) == 32                # never over 32
    assert doc_brief.request_bound(10, 6, ceiling=24) == 24    # nor the run's own
    # As the plan runtimes and the API path read it, with what a person added.
    from harness.subscription import plan_role

    cfg = SimpleNamespace(max_iterations_per_agent=40)
    tok = request_bounds.CALL_BOUND.set(("documentation", 18))
    try:
        assert request_bounds.for_role(cfg, Role.DOCUMENTATION) == 18
        assert request_bounds.for_role(cfg, Role.BUILDER) == 40
        old = os.environ.pop("HASKAP_PLAN_MAX_REQUESTS", None)
        try:
            assert plan_role.request_bound(cfg, Role.DOCUMENTATION)[:2] == (18, 1)
        finally:
            if old is not None:
                os.environ["HASKAP_PLAN_MAX_REQUESTS"] = old
        request_bounds.set_added(5)
        assert request_bounds.for_role(cfg, Role.DOCUMENTATION) == 23
    finally:
        request_bounds.set_added(0)
        request_bounds.CALL_BOUND.reset(tok)
    assert request_bounds.for_role(cfg, Role.DOCUMENTATION) == 40


# ------------------------------------------------------------------ resume

# A resumed run composes the same message although the commit it takes up already holds
# the role's Markdown (a changed README and a new document): the brief reads only the code
# and the base's Markdown.
def test_a_resumed_run_composes_the_same_message(tmp_path):
    w = _repo(tmp_path)
    first, calls = _stand_in(_add_sentence)
    _build(w, first, _Audit())
    # The taken-up commit: the builder's commit with the role's Markdown in it.
    _add_sentence(w["wt"], 1, "")
    (w["wt"] / "docs" / "slugs.md").write_text("# Slugs\n\nrequirements.txt pins python-slugify.\n")
    w2 = {**w, "sha": _commit(w["wt"], "build with docs")}
    again, calls2 = _stand_in()
    _build(w2, again, _Audit())
    norm = [c["message"].replace(str(c["workspace"]), "<copy>") for c in (calls[0], calls2[0])]
    assert norm[0] == norm[1]


# ------------------------------------------------------------------ outcomes

# An "unchanged" answer ends after one call: no correction turn, Haskap's example check
# gets no file, the audit records the reason, and README.md stays as committed.
def test_when_nothing_needs_changing_the_call_ends_at_once_with_no_correction_or_examples(
        tmp_path, monkeypatch):
    from harness.specialists import doc_examples

    ran: list = []
    monkeypatch.setattr(doc_examples, "check", lambda *a, **k: ran.append(a) or {})
    w = _repo(tmp_path)
    traced, calls = _stand_in(account={
        "files": [], "unchanged_because": "README.md names the pin file; the version is not "
        "written anywhere in the documentation.", "checks": []})
    audit = _Audit()
    out = _build(w, traced, audit)
    # One call; Haskap's example check is given no file (nothing changed).
    assert out.outcome == "unchanged" and out.files == [] and len(calls) == 1
    assert [list(a[1]) for a in ran] in ([], [[]])
    [upd] = audit.of("documentation_update")
    assert upd["outcome"] == "unchanged" and not upd["corrected"] and upd["sent_back"] == []
    assert upd["detail"].startswith("README.md names the pin file")
    assert (w["wt"] / "README.md").read_text().rstrip("\n") == _git(
        w["repo"], "show", f"{w['sha']}:README.md")


# Reaching its own request bound fails the Documentation call (its work is not taken)
# without pausing the run; in the correction turn it keeps the first answer. Another role's
# bound and a usage-limit pause still propagate.
def test_its_own_request_bound_ends_its_call_without_pausing_the_run(tmp_path):
    from harness.subscription import classify
    from harness.subscription.plan_role import PlanPaused, RequestBoundReached

    w = _repo(tmp_path)
    stop = RequestBoundReached(classify.Failure(classify.BOUND, "stopped at the request bound"),
                               role="documentation", model_ref="kimi-code/kimi-for-coding",
                               requests=20, bound=20)
    traced, calls = _stand_in(raises=stop)
    audit = _Audit()
    out = _build(w, traced, audit)
    assert out.outcome == "failed" and len(calls) == 1
    [upd] = audit.of("documentation_update")
    assert upd["outcome"] == "failed" and "used all 22 model requests" in upd["detail"]
    assert "none of its work was taken" in upd["detail"]
    # Its correction turn stopped there too: the first answer stands.
    # A `writes` callback that adds a README link to a file that does not exist, so a
    # correction turn follows.
    def broken_link(copy, n, message):
        (copy / "README.md").write_text(README + "\nSee [the page](notes_app/page.js).\n")

    calls3: list = []
    first, _ = _stand_in(broken_link)

    # Answers the first call through `first`, and raises the request bound on the second
    # (the correction turn).
    async def traced3(**kw):
        calls3.append(kw)
        if len(calls3) == 2:
            raise stop
        return await first(**kw)
    audit3 = _Audit()
    out3 = _build(_repo(tmp_path / "c"), traced3, audit3)
    assert out3.outcome == "updated" and len(calls3) == 2
    # Another role's request bound is not the Documentation call's to end.
    other = RequestBoundReached(classify.Failure(classify.BOUND, "stopped"), role="builder",
                                model_ref="kimi-code/kimi-for-coding", requests=40, bound=40)
    traced4, _ = _stand_in(raises=other)
    with pytest.raises(RequestBoundReached):
        _build(_repo(tmp_path / "d"), traced4, _Audit())
    # A usage-limit pause still stops the run.
    paused = PlanPaused(classify.Failure(classify.BOUND, "limit"), provider="kimi-code",
                        model="kimi-for-coding", role="documentation")
    traced2, _ = _stand_in(raises=paused)
    with pytest.raises(PlanPaused):
        _build(_repo(tmp_path / "b"), traced2, _Audit())


# ------------------------------------------------------------------ the path guard

# Runs harness/runtime/pathguard.py as a subprocess on a file_editor tool event for the
# documentation role (HARNESS_DOCS_ONLY set unless `docs_only` is False), with the
# checkout's config/pipeline.yaml and a hook log in `tmp`.
# Returns: (the guard's exit code, its stdout).
def _guard(tool_input: dict, workspace: Path, tmp: Path, *, docs_only=True) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("HARNESS_")}
    env.update(HARNESS_CONFIG=str(ROOT / "config" / "pipeline.yaml"),
               HARNESS_HOOK_LOG=str(tmp / "hooks.jsonl"), HARNESS_RUN_ID="run-x",
               HARNESS_ROLE="documentation")
    if docs_only:
        env["HARNESS_DOCS_ONLY"] = "1"
    event = {"tool_name": "file_editor", "tool_input": tool_input, "working_dir": str(workspace)}
    proc = subprocess.run([sys.executable, str(ROOT / "harness/runtime/pathguard.py")],
                          input=json.dumps(event), capture_output=True, text=True, env=env,
                          check=False)
    return proc.returncode, proc.stdout


# The path guard refuses (exit 2) a Documentation view of more than VIEW_LINES (250) lines
# of a file, whole or by range, and allows smaller views and directories; a builder's same
# view is allowed.
@pytest.mark.parametrize("args,denied", [
    ({"command": "view", "path": "big.py"}, True),
    ({"command": "view", "path": "{ws}/big.py"}, True),
    ({"command": "view", "path": "big.py", "view_range": [1, -1]}, True),
    ({"command": "view", "path": "big.py", "view_range": [1, 400]}, True),
    ({"command": "view", "path": "big.py", "view_range": [1, 250]}, False),
    ({"command": "view", "path": "big.py", "view_range": [201, -1]}, False),
    ({"command": "view", "path": "big.py", "view_range": [200, -1]}, True),
    ({"command": "view", "path": "small.py"}, False),
    ({"command": "view", "path": "."}, False),
])
def test_the_documentation_roles_file_views_are_capped(tmp_path, args, denied):
    ws = tmp_path / "copy"
    ws.mkdir()
    (ws / "big.py").write_text("x = 1\n" * 450)
    (ws / "small.py").write_text("x = 1\n" * 250)
    raw = {k: (v.replace("{ws}", str(ws)) if isinstance(v, str) else v) for k, v in args.items()}
    code, out = _guard(raw, ws, tmp_path)
    assert code == (2 if denied else 0), (raw, out)
    if denied:
        assert "has 450 lines: view it in parts" in out
        # A builder's view of the same file is not judged so.
        assert _guard(raw, ws, tmp_path, docs_only=False)[0] == 0
    assert doc_brief.VIEW_LINES == 250
