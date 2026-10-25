# tests/github/test_git_drafts.py
# Purpose: Checks the drafted commit message and pull request text of a selected candidate:
#   grounded in the run's records, accounted like any model call, editable, and bound to the
#   approved text.
# Used by: pytest (scripts/run_tests.py collects it).
# The run is a demo-shaped synthetic one (a slugify utility in src/strutil.py, its tests in
# tests/test_strutil.py and a README line; AC4 supported only by a reviewer), written by the
# harness's own writers on a disposable repository. The model is the Anthropic API stand-in
# (tests/support/provider_standin.py) behind the real egress proxy, dispatch decision, ledger
# and request ledger (harness.github.drafts.run_drafting, called in this process); nothing
# reaches a real provider. The UI routes run against the real server, with the drafting
# child's process stood in at UIState.spawn.

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from harness.github import drafts
from harness.github import publish as pub
from harness.record import events
from harness.runtime import run_control, sandbox
from harness.runtime.git_ops import commit_all, create_worktree
from harness.workflow import definition as workflow_def
from tests.support import audit_fixture as af
from tests.support import chain_world as cw
from tests.support import provider_standin
from tests.support.github_world import _ident, git
from tests.support.probes import capture_diff

SONNET = "anthropic/claude-sonnet-5"
ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/pipeline.yaml"
CAN, WHY = sandbox.available()

# What the stand-in model answers: grounded, but with three sentences the records do not
# support (every criterion verified, an issue the task never names, no regressions).
ANSWER = {"message": "drafted",
          "commit_subject": "feat: add slugify utility and regression tests",
          "commit_body": "",
          "pr_title": "Add slugify utility",
          "overview": ("Adds slugify() to src/strutil.py so titles become URL slugs. All "
                       "acceptance criteria are verified. Fixes #12."),
          "changes": ["`src/strutil.py`: new slugify function",
                      "`tests/test_strutil.py`: regression tests for the examples",
                      "`README.md`: usage line, with no regressions"]}


# Writes the demo-shaped run on a disposable repository: a candidate commit adding
# src/strutil.py, tests/test_strutil.py and a README line, its build, two passing reviews, a
# gate that passed its required checks and waits for approval, its completeness record (AC4
# reviewer-supported only), the team's saved definition and its validated integrity.
# Inputs: agents is the definition's parameters.agents; allowance and run_usd its spending
#   approval and budget; spent the run's recorded API spend.
# Returns: {run_dir, copy, where, tip}.
def demo_run(tmp_path: Path, agents: dict, *, allowance=True, run_usd: float = 3.0,
             spent: float = 0.0) -> dict:
    origin = tmp_path / "origin"
    subprocess.run(["git", "init", "-q", "-b", "main", str(origin)], check=True)
    _ident(origin)
    (origin / "src").mkdir()
    (origin / "src" / "strutil.py").write_text("def strip(s):\n    return s.strip()\n")
    (origin / "README.md").write_text("# demo\n")
    git(origin, "add", "-A")
    git(origin, "commit", "-qm", "base")
    base = git(origin, "rev-parse", "HEAD")
    copy = tmp_path / "copies" / "demo"
    subprocess.run(["git", "clone", "-q", str(origin), str(copy)], check=True, capture_output=True)
    _ident(copy)
    wt = create_worktree(repo=copy, root=copy / ".haskap-worktrees",
                         branch="harness/run-1/abc1234567", base_ref=base)
    _ident(wt.path)
    (wt.path / "src" / "strutil.py").write_text(
        "def strip(s):\n    return s.strip()\n\n\ndef slugify(text):\n"
        "    return '-'.join(text.lower().split())\n")
    (wt.path / "tests").mkdir()
    (wt.path / "tests" / "test_strutil.py").write_text(
        "from src.strutil import slugify\n\n\ndef test_examples():\n"
        "    assert slugify('Hello World') == 'hello-world'\n")
    (wt.path / "README.md").write_text("# demo\n\n`slugify(text)` makes a URL slug.\n")
    diff = capture_diff(worktree=wt)
    commit_all(worktree=wt, message="candidate")
    run_dir = tmp_path / "runs" / "run-1"
    run_dir.mkdir(parents=True)
    workflow_def.save(run_dir, {"version": workflow_def.CURRENT, "parameters": {
        "stack": ["implement"], "agents": agents, "run_usd": run_usd,
        "allowance_approved": allowance}})
    criteria = [{"id": "AC1", "text": "slugify lowercases the text", "status": "covered",
                 "basis": "test", "evidence": "", "notes": ""},
                {"id": "AC2", "text": "slugify joins words with hyphens", "status": "covered",
                 "basis": "test", "evidence": "", "notes": ""},
                {"id": "AC3", "text": "README documents slugify", "status": "covered",
                 "basis": "execution", "evidence": "", "notes": ""},
                {"id": "AC4", "text": "tests in tests/test_strutil.py cover the examples",
                 "status": "review_only", "basis": "review", "evidence": "", "notes": ""}]
    af.write(run_dir, af.run_start(objective="add slugify"),
             events.WorkingCopy(path=str(copy), origin=str(origin), base_sha=base, reused=False),
             events.Plan(tickets=[{"id": "T-1", "title": "Add slugify utility",
                                   "problem": "Add slugify(text) to src/strutil.py: lower case, "
                                              "words joined by hyphens, with tests.",
                                   "definition_of_done": "slugify('Hello World') == "
                                                         "'hello-world'"}], ticket_path=""),
             af.build(branch=wt.branch, diff_sha256=diff.sha256, files=list(diff.files)),
             af.verdict(branch=wt.branch, role="security_reviewer"),
             af.verdict(branch=wt.branch, role="architecture_reviewer"),
             events.Completeness(ticket_id="T-1", round=1, branch=wt.branch,
                                 candidate_id="candidate-a", criteria_source="listed",
                                 criteria=criteria, covered=3, total=4, incomplete=["AC4"],
                                 complete=False, tests_ran=True),
             events.Gate(ticket_id="T-1", round=1, branch=wt.branch, passed=False,
                         failures=["human_approval"],
                         findings=[{"check": "required_check:tests", "passed": True,
                                    "detail": "tests: passed"},
                                   {"check": "required_check:secrets_scan", "passed": True,
                                    "detail": "secrets_scan: passed"},
                                   {"check": "human_approval", "passed": False,
                                    "detail": "human approval required and not recorded"}]),
             af.outcome("awaiting_approval"), af.run_end(usd=spent))
    af.validated(run_dir)
    where = pub.Locations(copy_roots=(tmp_path / "copies",),
                          agent_writable=(tmp_path / "runs", tmp_path / "copies"))
    return {"run_dir": run_dir, "copy": copy, "where": where,
            "tip": git(copy, "rev-parse", wt.branch)}


# Returns the drafting facts of the demo run's gated candidate.
def facts(w: dict) -> dict:
    c = pub.gated_candidate(w["run_dir"], w["where"])
    return drafts.facts_of(c, pub.candidate_diff(c))


# The run's team: a Coordinator on the Anthropic API.
def api_team() -> dict:
    return {"coordinator": cw.agent("coordinator", cw.entry("anthropic", SONNET))}


# The Anthropic API stand-in behind the egress proxy, its key saved as a person saves it,
# every model spec failing fast; closed after the test.
@pytest.fixture
def apis(monkeypatch):
    from harness.runtime import provider_keys

    srv = cw.Apis(monkeypatch)
    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    cw.ChainWorld._patch_specs(monkeypatch, 0)
    srv.default["anthropic"] = {"tool": "finish", "args": ANSWER}
    yield srv
    srv.close()


# A drafter that runs the drafting call in this process, as the git-draft child does inside
# its sandbox: run_drafting on the request, in a record directory of its own.
# Returns: (the drafter, the list of requests it was given, the record roots it used).
def in_process(tmp_path: Path, config):
    seen: list[dict] = []
    roots: list[Path] = []

    # Runs run_drafting on request in a fresh record directory.
    def drafter(request: dict) -> dict:
        seen.append(request)
        root = tmp_path / "drafting" / f"d{len(seen)}"
        root.mkdir(parents=True)
        roots.append(root)
        return asyncio.run(drafts.run_drafting(request, record_root=root, config=config,
                                               config_path=CONFIG, drafting_run_id=root.name))

    return drafter, seen, roots


# A drafter that must not be called: drafting was to be refused before any request.
def never(_request: dict) -> dict:
    raise AssertionError("a drafting call was made")


# ------------------------------------------------------------------ the model's draft

# A draft from the stand-in model is used once checked against the records: the sentences
# claiming every criterion verified, an issue and no regressions are removed and listed, the
# subject is the model's, Verification lists only what passed and Limitations names AC4. The
# one request went through the proxy with no tool but finish (no web search), and the
# drafting record's durable request ledger counts it.
def test_a_model_draft_is_used_with_its_unsupported_claims_removed(tmp_path, config, apis):
    w = demo_run(tmp_path, api_team())
    drafter, _seen, roots = in_process(tmp_path, config)
    first = drafts.get(w["run_dir"], facts(w), drafter=drafter)
    assert first["status"] == "drafting" and first["source"] == "fallback"
    d = drafts.wait("run-1", first["candidate_id"], 60)
    assert d["status"] == "ready"

    assert d["source"] == f"model:{SONNET}" and d["fallback_reason"] == "", json.dumps(
        {k: d[k] for k in ("fallback_reason", "drafting")})
    assert d["commit_message"] == "feat: add slugify utility and regression tests"
    assert d["pr_title"] == "Add slugify utility"
    gone = {(s["text"], s["why"]) for s in d["stripped"]}
    assert ("All acceptance criteria are verified.", "criteria") in gone
    assert ("Fixes #12.", "issue") in gone
    assert any(s["why"] == "assurance" for s in d["stripped"])
    body = d["pr_body"]
    assert "All acceptance criteria are verified" not in body and "#12" not in body
    assert "Adds slugify() to src/strutil.py so titles become URL slugs." in body
    verification = body.split("## Verification")[1].split("## Limitations")[0]
    # The demo run's suite record names no command: said so, never made up.
    assert drafts.NO_COMMAND in verification
    assert "AC1, AC2" in verification and "AC4" not in verification
    limitations = body.split("## Limitations")[1]
    assert "AC4 is supported only by a reviewer's account" in limitations

    posts = apis.posts("anthropic")
    assert len(posts) == 1
    tools = [t.get("name") for t in posts[0]["body"].get("tools") or []]
    assert tools == ["finish"]
    from harness.subscription import request_ledger

    assert request_ledger.consumed(roots[0] / "record")["requests"] == 1
    assert d["drafting"]["requests"] == 1
    head = json.loads((roots[0] / "record" / "audit.jsonl").read_text().splitlines()[0])
    assert head["event"] == "git_draft_start" and head["drafted_run_id"] == "run-1"


# A model draft that names a file the diff does not change is dropped whole: the draft is the
# records' own, said as such.
def test_a_draft_naming_a_file_outside_the_diff_falls_back(tmp_path, config, apis):
    apis.default["anthropic"] = {"tool": "finish", "args": {
        **ANSWER, "changes": ["`src/slug.py`: new module"]}}
    w = demo_run(tmp_path, api_team())
    drafter, _seen, _roots = in_process(tmp_path, config)
    d = drafts.get(w["run_dir"], facts(w), drafter=drafter)
    d = drafts.wait("run-1", d["candidate_id"], 60)

    assert d["source"] == "fallback" and d["fallback_reason"] == "ungrounded"
    assert "src/slug.py" not in d["pr_body"] + d["commit_message"]
    assert d["commit_message"].startswith("feat: add slugify utility")
    assert "src/slug.py" in d["drafting"]["rejected"]


# A model that writes "null" or "None" for an empty commit body (or another text field) gives
# no body: the commit message is the subject alone, never "null" under it.
@pytest.mark.parametrize("empty", ["null", "None", " NULL ", '"null"'])
def test_a_literal_null_from_the_model_is_no_text(tmp_path, empty):
    w = demo_run(tmp_path, api_team())
    got = drafts.ground({**ANSWER, "commit_body": empty}, facts(w))
    assert got["draft"]["commit_message"] == "feat: add slugify utility and regression tests"
    got = drafts.ground({**ANSWER, "pr_title": empty}, facts(w))
    assert got["draft"]["pr_title"] == "feat: add slugify utility and regression tests"
    kept = drafts.ground({**ANSWER, "commit_body": "Handles null input."}, facts(w))
    assert kept["draft"]["commit_message"].endswith("\n\nHandles null input")


# A model's commit body line about verification or criteria is removed (listed in stripped):
# the pull request says what is verified, from the records; the other lines are kept.
def test_a_model_body_line_about_verification_is_left_out_of_the_commit(tmp_path):
    w = demo_run(tmp_path, api_team())
    got = drafts.ground({**ANSWER, "commit_body": "Titles become URL slugs.\n"
                                                  "Not verified by an objective check: AC4.\n"
                                                  "AC1 and AC2 pass."}, facts(w))
    assert got["draft"]["commit_message"] == ("feat: add slugify utility and regression tests"
                                              "\n\nTitles become URL slugs")
    gone = {x["text"] for x in got["stripped"] if x["field"] == "commit_body"}
    assert gone == {"Not verified by an objective check: AC4.", "AC1 and AC2 pass."}, gone
    # A line the claims check lets through is still left out of the commit.
    assert {"field": "commit_body", "text": "AC1 and AC2 pass.",
            "why": "verification"} in got["stripped"], got["stripped"]
    assert "AC4 is supported only by a reviewer's account" in got["draft"]["pr_body"]


# Stores rec as the recorded draft of facts' candidate, as an earlier version of the drafting
# rules wrote it (no "rules" field), with the given changes.
def _store_older(f: dict, rec: dict, **kw) -> None:
    rec = {k: v for k, v in {**rec, **kw}.items() if k != "rules"}
    with drafts._locked("run-1") as d:
        doc = drafts._read("run-1")
        drafts._put(d, doc, str(f["candidate"]["id"]), {**rec, "status": "ready"})


# A draft recorded under earlier cleaning rules, unedited and unapproved, is made again from the
# same records when read: the model's "null" body and the fallback's verification line leave
# the commit message; a draft the person edited (or approved) keeps its text exactly.
def test_a_draft_cleaned_by_older_rules_is_made_again_on_read_unless_edited(tmp_path):
    w = demo_run(tmp_path, api_team())
    f = facts(w)
    model = drafts._record(f, {"commit_message": "feat: add slugify utility and regression "
                                                 "tests\n\nnull", "pr_title": "Add slugify utility",
                               "pr_body": "old"}, source=f"model:{SONNET}",
                           model_out={**ANSWER, "commit_body": "null"})
    _store_older(f, model)
    d = drafts.get(w["run_dir"], f, drafter=None)
    assert d["commit_message"] == "feat: add slugify utility and regression tests", d
    assert d["source"] == f"model:{SONNET}" and d["status"] == "ready"
    _store_older(f, drafts._record(f, {"commit_message": "feat: add slugify utility\n\n"
                                       "Not verified by an objective check: AC4.",
                                       "pr_title": "t", "pr_body": "b"}, source="fallback"))
    assert drafts.get(w["run_dir"], f, drafter=None)["commit_message"] == \
        "feat: add slugify utility"
    # The person's text is never changed, whatever the rules.
    mine = "feat: mine\n\nnull"
    _store_older(f, model, commit_message=mine, edited_by_user=True)
    assert drafts.get(w["run_dir"], f, drafter=None)["commit_message"] == mine
    _store_older(f, model, approved_text_sha256="a" * 64)
    assert drafts.get(w["run_dir"], f, drafter=None)["commit_message"].endswith("null")
    # Made again once: a draft of the current rules and records is returned as recorded.
    _store_older(f, model)
    first = drafts.get(w["run_dir"], f, drafter=None)
    assert drafts.get(w["run_dir"], f, drafter=None)["revision"] == first["revision"]


# The records' own draft, used without a model: a Conventional Commits subject from the task,
# a body naming the criterion not verified, and Summary, Changes, Verification and
# Limitations from the records; nowhere does it say every criterion was met.
def test_the_fallback_reflects_incomplete_acceptance(tmp_path):
    w = demo_run(tmp_path, api_team())
    f = facts(w)
    d = drafts.fallback(f)

    # The commit message is the subject alone: what is not verified is said in the pull
    # request's Limitations, never in the commit.
    assert d["commit_message"] == "feat: add slugify utility"
    assert "verif" not in d["commit_message"].lower() and "AC4" not in d["commit_message"]
    assert len(d["commit_message"].splitlines()[0]) <= 72
    body = d["pr_body"]
    for head in ("## Summary", "## Changes", "## Verification", "## Limitations"):
        assert head in body
    assert "`src/strutil.py`" in body and "`tests/test_strutil.py`" in body
    limitations = body.split("## Limitations")[1]
    assert "AC4 is supported only by a reviewer's account" in limitations
    assert "all" not in body.lower().split("## verification")[1].split("##")[0].split()


# The stand-in planner's ticket (tests/support/standin.py): no title of its own, so publish
# gives it the problem's first 72 characters as its title.
PROBLEM = ("src/paginate.py:total_pages floors: total_pages([1,2,3], 2) returns 1 where it must "
           "return 2. Use ceiling division and add a regression test.")
VERIFIED = {"check": "required_check:efficacy", "passed": True,
            "detail": "efficacy: passed \u2014 the candidate's own test caught the reverted bug"}
NEW_CODE = {"check": "required_check:efficacy", "passed": True,
            "detail": ("efficacy: passed \u2014 the tested code is new, so there is no earlier "
                       "version for the regression check; its tests passed")}


# Returns drafting facts for a ticket (title, problem, done), the changed paths (those in new
# added by the diff) and the gate's findings, as facts_of() gives them.
def _subject_facts(title, problem, paths, *, new=(), findings=(), done=""):
    digest = "\n".join(f"diff --git a/{p} b/{p}\n" + ("new file mode 100644\n" if p in new else "")
                       + "--- a\n+++ b\n@@ -0,0 +1 @@\n+x" for p in paths)
    return {"run_id": "run-1", "ticket": {"title": title, "problem": problem, "done": done},
            "files": [{"path": p, "added": "1", "removed": "0"} for p in paths],
            "digest": digest, "checks": drafts._passed_checks(list(findings))}


# The records' own subject is a Conventional Commits summary of what the task asks for: its
# type from the change (docs only, tests only, a new source file, a fix said in the title or
# shown by the regression check, else feat), its words the task's goal (its title, or the
# instruction in its problem statement or definition of done) with code said in words, cut
# at a word boundary to 72 characters, never on a dangling word or inside brackets, and the
# same every time.
@pytest.mark.parametrize("title,problem,paths,kw,want", [
    # The walkthrough's run: a problem statement for a title, a regression check that caught
    # the reverted bug. The instruction is the goal; the change is a fix.
    (PROBLEM[:72], PROBLEM, ["src/paginate.py", "test_paginate.py"], {"findings": [VERIFIED]},
     "fix: use ceiling division and add a regression test"),
    # The planner's own title is the goal; a new source file makes it a feature.
    ("Add slugify utility", "Users want slugs.", ["src/strutil.py", "tests/test_strutil.py"],
     {"new": ["src/strutil.py", "tests/test_strutil.py"], "findings": [NEW_CODE]},
     "feat: add slugify utility"),
    # New code passes the regression check without a revert: not a fix.
    ("", "There is no CSV export. Add export_csv(rows, path) to src/export.py.",
     ["src/export.py"], {"findings": [NEW_CODE]}, "feat: add export_csv() to src/export.py"),
    # Fix words in the title.
    ("Correct the rounding of total_pages", "x", ["src/paginate.py"], {},
     "fix: correct the rounding of total_pages"),
    # Documentation only; the instruction is a clause after a semicolon.
    ("", ("The README does not say how to install it; document `pip install widgets` with the "
          "supported Python versions and the optional extras list."), ["README.md", "docs/use.md"],
     {}, "docs: document pip install widgets with the supported Python versions"),
    # Tests only, the instruction in the definition of done.
    ("", "parse_args has no tests.", ["tests/test_cli.py"],
     {"done": "Write tests for parse_args([\"--help\"]) and for unknown flags."},
     "test: write tests for parse_args() and for unknown flags"),
    # No instruction anywhere: the problem's first sentence, its code said in words.
    ("", "src/paginate.py:total_pages floors: total_pages([1,2,3], 2) returns 1.",
     ["src/paginate.py"], {}, "feat: total_pages floors: total_pages() returns 1"),
])
def test_the_fallback_subject_summarises_the_tasks_goal(title, problem, paths, kw, want):
    f = _subject_facts(title, problem, paths, **kw)
    assert drafts.fallback_subject(f) == want
    assert drafts.fallback_subject(dict(f)) == want, "the same records give the same subject"
    assert drafts.fallback(f)["pr_title"] == want


# A goal longer than a subject is cut at a word boundary to at most 72 characters, never
# ending on a word that leaves it dangling, in an open bracket or on punctuation; a title with
# its own Conventional Commits type is kept as written.
def test_a_long_goal_is_cut_to_a_clean_subject():
    long = ("Add an export_csv function in src/export.py that writes a header row and then one "
            "line per row of the data, quoting fields that hold commas")
    s = drafts.fallback_subject(_subject_facts("", long, ["src/export.py"]))
    assert len(s) <= 72 and s.startswith("feat: add an export_csv function in src/export.py"), s
    assert s.split()[-1].lower() not in drafts._DANGLING and s[-1].isalnum(), s
    assert long.lower().startswith(s.removeprefix("feat: ").lower()), s
    bracket = drafts.fallback_subject(_subject_facts(
        "", "Make the pager handle an empty list (return one page for zero items so the "
            "footer always reads page 1 of 1)", ["src/pager.py"]))
    assert len(bracket) <= 72 and bracket.count("(") == bracket.count(")"), bracket
    assert drafts.fallback_subject(_subject_facts("refactor(pager): split render", "x",
                                                  ["src/pager.py"])) \
        == "refactor(pager): split render"


# On the demo run's real diff: the file git adds is read from the diff's digest (a new test
# file, so no new source file), and the regression check's words say what it showed: a test
# that fails without the change, or a pass without a revert for new code.
def test_the_type_reads_the_real_diff_and_the_regression_check(tmp_path):
    w = demo_run(tmp_path, api_team())
    f = facts(w)
    assert drafts._NEW_FILE.findall(f["digest"]) == ["tests/test_strutil.py"]
    assert drafts.commit_type(f) == "feat"
    assert drafts.commit_type({**f, "checks": drafts._passed_checks([VERIFIED])}) == "fix"
    [exempt] = drafts._passed_checks([NEW_CODE])
    assert exempt["check"] == "efficacy_exempt" and "the tested code is new" in exempt["words"]
    assert "fails without the change" not in exempt["words"]
    assert drafts.commit_type({**f, "checks": [exempt]}) == "feat"


# --------------------------------------------------------------- refusals before a call

# A run whose only model is on a connection that cannot take the call gets the records'
# draft, and no drafting call is made.
def test_no_eligible_model_gives_the_fallback_without_a_call(tmp_path):
    w = demo_run(tmp_path, {"coordinator": cw.agent("coordinator",
                                                    cw.entry("claude-code", SONNET))},
                 allowance=None)
    req = drafts.request_for(w["run_dir"], facts(w))
    assert req["refusal"] == "no_eligible_model" and req["tried"]

    d = drafts.get(w["run_dir"], facts(w), drafter=never)
    assert d["source"] == "fallback" and d["fallback_reason"] in ("no_eligible_model",
                                                                    "paid_not_authorized")


# A run whose request limit is used up gets the records' draft, and no call is made.
def test_a_used_request_limit_gives_the_fallback_without_a_call(tmp_path, apis):
    from harness.subscription import request_limit

    w = demo_run(tmp_path, api_team())
    request_limit.configure(limit=1, run_dir=w["run_dir"])
    request_limit.take_one()
    request_limit.reset()

    d = drafts.get(w["run_dir"], facts(w), drafter=never)
    assert d["source"] == "fallback" and d["fallback_reason"] == "request_limit"
    assert apis.posts() == []


# A paid API model in a run with no API allowance approved is not used: the records' draft
# is given and no call is made. Should a call be attempted all the same, it is refused where
# it would be sent (the ledger's admission: nothing left in the run's allowance) and the
# dispatch decision refuses such a backup request too, before anything reaches the provider.
def test_a_paid_model_without_an_approved_allowance_is_refused(tmp_path, config, apis):
    from harness.runtime import dispatch_gate

    team = {"coordinator": cw.agent("coordinator", cw.entry("anthropic", SONNET)),
            "planner": cw.agent("planner", cw.entry("claude-code", "anthropic/claude-opus-5"))}
    w = demo_run(tmp_path, team, allowance=None)
    f = facts(w)
    req = drafts.request_for(w["run_dir"], f)
    assert req["refusal"] in ("paid_not_authorized", "no_eligible_model")
    assert any(t["route"] == "anthropic" and "allowance" in t["reason"] for t in req["tried"])
    d = drafts.get(w["run_dir"], f, drafter=never)
    assert d["source"] == "fallback"

    decided = dispatch_gate.decide("anthropic", auth=dispatch_gate.Authorization(
        position=1, approved_usd=0.0, where="run"), state="on")
    assert not decided.ok and decided.code == dispatch_gate.NOT_APPROVED

    forced = {**req, "refusal": None, "message": drafts.prompt(f), "allowance_usd": 0.0,
              "request_limit": 2, "entries": [{"route": "anthropic", "model": SONNET, "index": 0}]}
    root = tmp_path / "forced"
    root.mkdir()
    answer = asyncio.run(drafts.run_drafting(forced, record_root=root, config=config,
                                             config_path=CONFIG))
    assert not answer["ok"] and answer["kind"] == "paid_not_authorized"
    assert "left for it in the run allowance" in answer["error"] and answer["requests"] == 0
    assert apis.posts() == []


# ------------------------------------------------------------------ the person's text

# Saved edits are kept exactly; a regeneration without the person's explicit request is
# refused and changes nothing; with it, the draft is made again.
def test_an_edit_is_kept_over_a_regeneration(tmp_path):
    w = demo_run(tmp_path, api_team())
    f = facts(w)
    first = drafts.get(w["run_dir"], f, drafter=None)
    mine = "fix: my own subject\n\nWritten by me."
    saved = drafts.save("run-1", first["candidate_id"], commit_message=mine,
                        pr_title="Mine", pr_body="My body")
    assert saved["edited_by_user"] is True and saved["commit_message"] == mine

    with pytest.raises(drafts.DraftLocked) as got:
        drafts.regenerate(w["run_dir"], f, drafter=never)
    assert got.value.kind == "edited"
    assert drafts.peek("run-1", first["candidate_id"])["commit_message"] == mine
    again = drafts.get(w["run_dir"], f, drafter=never)
    assert again["commit_message"] == mine and again["pr_body"] == "My body"

    forced = drafts.regenerate(w["run_dir"], f, force=True, drafter=None)
    assert forced["edited_by_user"] is False and forced["commit_message"] != mine


# The approval binds the exact text: a digest of another text is refused, the recorded text
# still hashes to the approval, a later edit voids it, and an approved draft is not
# regenerated without the person's explicit request.
def test_the_approved_text_is_bound_by_its_hash(tmp_path):
    w = demo_run(tmp_path, api_team())
    f = facts(w)
    d = drafts.get(w["run_dir"], f, drafter=None)
    cid = d["candidate_id"]
    sha = drafts.text_sha256(d["commit_message"], d["pr_title"], d["pr_body"])
    assert sha == d["text_sha256"]

    with pytest.raises(drafts.DraftMismatch):
        drafts.approve("run-1", cid, drafts.text_sha256("x", "y", "z"))
    approved = drafts.approve("run-1", cid, sha)
    assert approved["approved_text_sha256"] == sha
    kept = drafts.peek("run-1", cid)
    assert kept["approved_text_sha256"] == kept["text_sha256"] == sha and (
        kept["commit_message"], kept["pr_title"], kept["pr_body"]) == (
        d["commit_message"], d["pr_title"], d["pr_body"])
    with pytest.raises(drafts.DraftLocked) as got:
        drafts.regenerate(w["run_dir"], f, drafter=never)
    assert got.value.kind == "approved"

    drafts.save("run-1", cid, commit_message="feat: changed", pr_title=d["pr_title"],
                pr_body=d["pr_body"])
    assert drafts.peek("run-1", cid)["approved_text_sha256"] is None


# ------------------------------------------------------------------ the routes

# The UI's routes: GET drafts runs one git-draft child for the gated candidate (its staged
# request names the run's model) and keeps its answer; a second GET reads the record; the
# person's edit is saved; regenerate is refused (409 "edited") without force; an edit for
# another candidate is refused (409 "candidate_changed").
def test_the_routes_draft_once_and_keep_the_persons_text(tmp_path, monkeypatch):
    from harness.config import load_config
    from harness.ui import server
    from tests.support import signin
    from tests.support.github_world import get, post

    w = demo_run(tmp_path, api_team())
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    config = load_config(CONFIG).model_copy(update={
        "runs_root": w["run_dir"].parent, "archive_root": tmp_path / "archive",
        "copy_root": tmp_path / "copies"})
    srv = server.serve(config=config, config_path=CONFIG, tickets_root=tmp_path / "tickets",
                       port=0)
    state = srv.RequestHandlerClass.state
    spawned: list[list[str]] = []

    # A git-draft child that answers at once: it reads the staged request and writes the
    # model's answer into its own run directory, as the real child does.
    class _Child:
        returncode = 0

        # Records argv and writes the model's answer for the staged request at once.
        def __init__(self, argv, **_kw):
            spawned.append(argv)
            own = argv[argv.index("--drafting-id") + 1]
            req = json.loads(drafts.staged_request("run-1", own).read_text())
            assert req["entries"][0]["model"] == SONNET
            drafts.write_answer(config.runs_root / own, {
                "ok": True, "out": {k: v for k, v in ANSWER.items() if k != "message"},
                "model": SONNET, "route": "anthropic", "requests": 1})

        # The child has already answered: no output.
        def communicate(self, timeout=None):
            return "", ""

    state.spawn = _Child
    import threading

    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ui = {"base": f"http://127.0.0.1:{srv.server_address[1]}"}
    ui["session"] = signin.owner_session(ui["base"])
    try:
        first = get(ui, "/api/run/run-1/drafts")
        assert first["status"] == "drafting" and first["source"] == "fallback"
        drafts.wait("run-1", first["candidate_id"], 30)
        d = get(ui, "/api/run/run-1/drafts")
        assert d["source"] == f"model:{SONNET}" and len(spawned) == 1
        assert "git-draft" in spawned[0] and "--drafted-run" in spawned[0]
        assert not (config.runs_root / spawned[0][spawned[0].index("--drafting-id") + 1]).exists()
        assert get(ui, "/api/run/run-1/drafts")["text_sha256"] == d["text_sha256"]
        assert len(spawned) == 1

        code, saved = post(ui, "/api/run/run-1/drafts", {
            "candidate": d["candidate_id"], "commit_message": "feat: mine",
            "pr_title": "Mine", "pr_body": "Body"})
        assert code == 200 and saved["edited_by_user"] is True
        code, refused = post(ui, "/api/run/run-1/drafts/regenerate", {"candidate": d["candidate_id"]})
        assert code == 409 and refused["kind"] == "edited" and len(spawned) == 1
        code, stale = post(ui, "/api/run/run-1/drafts", {"candidate": "another",
                                                         "commit_message": "x"})
        assert code == 409 and stale["kind"] == "candidate_changed"
    finally:
        srv.shutdown()
        srv.server_close()


# The drafting call runs only in the sandboxed git-draft child: the command is among the
# sandboxed ones, and the UI server, which holds the GitHub token, never makes the call in
# its own process.
def test_the_drafting_call_runs_only_in_a_sandboxed_child():
    import ast

    from harness import cli

    assert cli.cmd_git_draft in cli.SANDBOXED_COMMANDS
    tree = ast.parse((ROOT / "harness" / "ui" / "server.py").read_text(encoding="utf-8"))
    calls = {ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert "drafts.run_drafting" not in calls and "drafts._call" not in calls
    assert "drafts.get" in calls and "drafts.regenerate" in calls


# The whole path, with the real sandboxed `harness git-draft` child the UI starts (local-only
# mode): one request to the stand-in, the model's draft kept, and the call's record (its
# request ledger and proxy log) moved out of the runs folder into the run's publication
# directory.
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
def test_the_git_draft_child_drafts_in_its_sandbox(tmp_path, monkeypatch):
    import threading

    from harness.config import load_config
    from harness.github.record import record_dir
    from harness.runtime import provider_keys
    from harness.ui import server
    from tests.support import signin
    from tests.support.github_world import get
    from tests.support.standin import write_config

    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    stand = provider_standin.start()
    stand.script = lambda _provider, _body, _n: {"tool": "finish", "args": ANSWER}
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setenv(provider_keys.ENDPOINTS_ENV, provider_standin.endpoints(stand))
    provider_keys.save("anthropic", provider_standin.GOOD["anthropic"])
    work = tmp_path / "work"
    work.mkdir()
    config_path = write_config(work)
    demo_run(work, api_team())
    srv = server.serve(config=load_config(config_path), config_path=config_path,
                       tickets_root=work / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ui = {"base": f"http://127.0.0.1:{srv.server_address[1]}"}
    ui["session"] = signin.owner_session(ui["base"])
    try:
        first = get(ui, "/api/run/run-1/drafts")
        assert first["status"] == "drafting"
        d = drafts.wait("run-1", first["candidate_id"], 240)
    finally:
        srv.shutdown()
        srv.server_close()
        stand.shutdown()
    assert d["source"] == f"model:{SONNET}", json.dumps(d.get("drafting"))
    assert d["drafting"]["requests"] == 1
    assert len([p for p in stand.posts if p["path"] == "/v1/messages"]) == 1
    kept = record_dir("run-1") / "drafting" / d["drafting"]["drafting_run_id"]
    assert (kept / "record" / "request_ledger.jsonl").is_file()
    assert (kept / "record" / "proxy.jsonl").is_file()
    assert sorted(p.name for p in (work / "runs").iterdir()) == ["claims", "run-1"]


# Starts the real UI server over the demo run with the drafting child stood in at
# UIState.spawn: each child waits for `release` before it answers with ANSWER, as a slow
# model would.
# Returns: (ui dict for get/post, the server, the argv list of every child spawned).
def slow_ui(tmp_path: Path, monkeypatch, release):
    import threading

    from harness.config import load_config
    from harness.ui import server
    from tests.support import signin

    w = demo_run(tmp_path, api_team())
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    config = load_config(CONFIG).model_copy(update={
        "runs_root": w["run_dir"].parent, "archive_root": tmp_path / "archive",
        "copy_root": tmp_path / "copies"})
    srv = server.serve(config=config, config_path=CONFIG, tickets_root=tmp_path / "tickets",
                       port=0)
    spawned: list[list[str]] = []

    # A git-draft child that answers once released.
    class _Child:
        returncode = 0

        # Records argv and the child's own drafting id.
        def __init__(self, argv, **_kw):
            spawned.append(argv)
            self.own = argv[argv.index("--drafting-id") + 1]

        # Waits for release, then writes the model's answer into the child's run directory.
        def communicate(self, timeout=None):
            release.wait(timeout)
            drafts.write_answer(config.runs_root / self.own, {
                "ok": True, "out": {k: v for k, v in ANSWER.items() if k != "message"},
                "model": SONNET, "route": "anthropic", "requests": 1})
            return "", ""

    srv.RequestHandlerClass.state.spawn = _Child
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ui = {"base": f"http://127.0.0.1:{srv.server_address[1]}"}
    ui["session"] = signin.owner_session(ui["base"])
    return ui, srv, spawned


# Drafting never blocks: while the model is slow, GET answers within a second with the
# records' text marked "drafting", a second GET starts no second child, approving the text
# shown binds that text, and the model's late answer is discarded, never applied.
def test_drafting_never_blocks_and_a_late_answer_never_replaces_the_approved_text(
        tmp_path, monkeypatch):
    import threading
    import time

    from tests.support.github_world import get

    release = threading.Event()
    ui, srv, spawned = slow_ui(tmp_path, monkeypatch, release)
    try:
        t0 = time.monotonic()
        shown = get(ui, "/api/run/run-1/drafts")
        assert time.monotonic() - t0 < 1.0
        assert shown["status"] == "drafting" and shown["source"] == "fallback"
        assert get(ui, "/api/run/run-1/drafts")["text_sha256"] == shown["text_sha256"]
        t0 = time.monotonic()
        approved = drafts.approve("run-1", shown["candidate_id"], shown["text_sha256"])
        assert time.monotonic() - t0 < 1.0
        assert approved["approved_text_sha256"] == shown["text_sha256"]
        release.set()
        after = drafts.wait("run-1", shown["candidate_id"], 30)
        assert len(spawned) == 1
    finally:
        release.set()
        srv.shutdown()
        srv.server_close()
    assert after["status"] == "ready" and after["late_result_discarded"]["source"] == f"model:{SONNET}"
    assert after["source"] == "fallback" and after["text_sha256"] == shown["text_sha256"]
    assert after["approved_text_sha256"] == shown["text_sha256"]
    assert after["commit_message"] == shown["commit_message"]


# A regeneration asked for while a draft is being made starts nothing (409 "drafting"); an
# edit saved meanwhile is kept when the model answers.
def test_an_edit_saved_while_drafting_is_kept_and_no_second_child_starts(tmp_path, monkeypatch):
    import threading

    from tests.support.github_world import get, post

    release = threading.Event()
    ui, srv, spawned = slow_ui(tmp_path, monkeypatch, release)
    try:
        shown = get(ui, "/api/run/run-1/drafts")
        code, busy = post(ui, "/api/run/run-1/drafts/regenerate",
                          {"candidate": shown["candidate_id"], "force": True})
        assert code == 409 and busy["kind"] == "drafting"
        code, mine = post(ui, "/api/run/run-1/drafts", {
            "candidate": shown["candidate_id"], "commit_message": "feat: mine",
            "pr_title": "Mine", "pr_body": "Body"})
        assert code == 200 and mine["edited_by_user"] is True
        release.set()
        after = drafts.wait("run-1", shown["candidate_id"], 30)
    finally:
        release.set()
        srv.shutdown()
        srv.server_close()
    assert len(spawned) == 1
    assert after["commit_message"] == "feat: mine" and after["late_result_discarded"]


# Writes a heartbeat.json in d as a process writes it: alive now, or marked ended.
def _beat(d: Path, *, ended: bool) -> None:
    from datetime import UTC, datetime

    d.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC).isoformat()
    (d / "heartbeat.json").write_text(json.dumps(
        {"run_id": d.name, "pid": 1, "started": now, "ts": now, "ended": ended}))


# What an interrupted UI left is removed at the next start, only where its process is gone:
# an ended drafting call's folder (its record kept with the run, so its requests count), its
# empty claims folder and a finished Task Planner turn's empty claims folder; a drafting call
# still alive, and a claims folder that is not empty, stay.
def test_leftovers_of_interrupted_drafting_are_removed_only_when_their_process_is_gone(tmp_path):
    from harness.github.record import record_dir

    runs = tmp_path / "runs"
    dead, live = runs / "git-draft-aaaaaaaaaaaa", runs / "git-draft-bbbbbbbbbbbb"
    for d in (dead, live):
        d.mkdir(parents=True)
        (d / drafts.REQUEST).write_text(json.dumps({"run_id": "run-1"}))
    _beat(dead / "record", ended=True)
    (dead / "record" / "request_ledger.jsonl").write_text("")
    _beat(live / "record", ended=False)
    spec = runs / "spec-run"
    af.write(spec, events.SpecStart(objective="o", config="c", session_id="s"))
    _beat(spec, ended=True)
    claims = runs / "claims" / "delegation"
    for name in (dead.name, live.name, spec.name, "run-1"):
        (claims / name).mkdir(parents=True)
    (claims / "kept").mkdir()
    (claims / "kept" / "x.lock").write_text("")

    gone = drafts.remove_leftovers(runs)

    assert not dead.exists() and live.is_dir()
    assert (record_dir("run-1") / "drafting" / dead.name / "record" / "request_ledger.jsonl").is_file()
    assert not (claims / dead.name).exists() and not (claims / spec.name).exists()
    assert (claims / live.name).is_dir() and (claims / "run-1").is_dir()
    assert (claims / "kept" / "x.lock").is_file()
    assert str(dead) in gone


# Tells whether the process pid is running (not gone, not a zombie).
def _running(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state not in ("Z", "X")


# The UI stopping ends its drafting child and everything under it, by verified identity, and
# leaves no drafting thread behind: the child here is a real process tree (a child that
# starts a grandchild, both sleeping, standing in for a slow model) run as the UI runs every
# draft child. The thread is a daemon one, so it never keeps a process alive.
def test_stopping_the_ui_ends_its_drafting_child_with_no_orphan(tmp_path, monkeypatch):
    import sys
    import threading
    import time

    from harness.config import load_config
    from harness.ui import server
    from tests.support import signin
    from tests.support.github_world import get

    w = demo_run(tmp_path, api_team())
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    config = load_config(CONFIG).model_copy(update={
        "runs_root": w["run_dir"].parent, "archive_root": tmp_path / "archive",
        "copy_root": tmp_path / "copies"})
    srv = server.serve(config=config, config_path=CONFIG, tickets_root=tmp_path / "tickets",
                       port=0)
    state = srv.RequestHandlerClass.state
    pids = tmp_path / "pids"
    sleeper = ("import os, subprocess, sys, time\n"
               "kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
               f"open({str(pids)!r}, 'w').write(f'{{os.getpid()}} {{kid.pid}}')\n"
               "time.sleep(300)\n")
    monkeypatch.setattr(state, "cli_argv", lambda *_a, **_k: [sys.executable, "-c", sleeper])
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ui = {"base": f"http://127.0.0.1:{srv.server_address[1]}"}
    ui["session"] = signin.owner_session(ui["base"])
    stopped = False
    idents: list = []
    try:
        shown = get(ui, "/api/run/run-1/drafts")
        assert shown["status"] == "drafting"
        end = time.monotonic() + 20
        while not (pids.is_file() and pids.read_text().strip()) and time.monotonic() < end:
            time.sleep(0.05)
        child, grandchild = (int(x) for x in pids.read_text().split())
        idents = [run_control.identify(p) for p in (child, grandchild)]
        assert _running(child) and _running(grandchild)
        thread = drafts._RUNNING[("run-1", shown["candidate_id"])]
        assert thread.daemon is True

        srv.shutdown()
        srv.server_close()
        stopped = True
        assert not _running(child) and not _running(grandchild)
        assert not thread.is_alive()
        assert drafts.peek("run-1", shown["candidate_id"])["status"] == "ready"
        assert not any(p.name.startswith("git-draft-") for p in config.runs_root.iterdir())
    finally:
        if not stopped:
            srv.shutdown()
            srv.server_close()
        import signal

        for ident in idents:
            if ident is not None:
                run_control.send(ident, signal.SIGKILL)


# ------------------------------------------------------------------ on a ChatGPT plan

CHATGPT_MODEL = "openai/gpt-5.6-terra"


# A run whose only model is on the ChatGPT plan may draft: the call's turn is still bounded
# at MAX_REQUESTS, and the requests Codex may send before Haskap's stop lands are reserved
# with it (request_enforcement.overshoot), so the request limit can grant the turn at all.
# Never an allowance: a plan entry is not paid.
def test_a_chatgpt_plan_only_run_reserves_codex_margin(tmp_path):
    from harness.subscription import request_enforcement

    w = demo_run(tmp_path, {"coordinator": cw.agent("coordinator",
                                                    cw.entry("chatgpt", CHATGPT_MODEL))},
                 allowance=False)
    from tests.execution.test_backup_layers import table

    req = drafts.request_for(w["run_dir"], facts(w), routes=table({}))
    assert [e["route"] for e in req["entries"]] == ["chatgpt"]
    margin = request_enforcement.overshoot("openai")
    assert margin == 2 and drafts.MAX_REQUESTS == 2
    assert req["request_limit"] == drafts.MAX_REQUESTS + margin
    assert req["allowance_usd"] == 0.0


# The whole path on the ChatGPT plan: the UI's sandboxed git-draft child runs the call on the
# pinned Codex against the plan stand-in; the draft is the model's, made with one request
# that its own request ledger counts, and no API key or allowance is involved.
@pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}")
def test_the_git_draft_child_drafts_on_a_chatgpt_plan(tmp_path, monkeypatch):
    import threading

    from harness.config import load_config
    from harness.github.record import record_dir
    from harness.subscription import request_ledger
    from harness.ui import server
    from tests.support import signin
    from tests.support.claude_fixture import toolchains_root
    from tests.support.github_world import get
    from tests.support.plan_standin import fill, needs_codex
    from tests.support.planner_world import ChatGPT
    from tests.support.standin import switches_dir, write_config
    from tests.support.standin_responses import text

    if needs_codex().args[0]:
        pytest.skip("the pinned Codex runtime is not installed")
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
    for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    plan = ChatGPT(switches_dir("git-draft", tmp_path.name))
    seen: list[dict] = []

    # The plan's model: the draft, in the request's own schema.
    def answer(body, n):
        schema = ((body.get("text") or {}).get("format") or {}).get("schema") or {}
        if "commit_subject" not in (schema.get("properties") or {}):
            return {"status": 400, "error": {"code": "unscripted", "message": "not a draft"}}
        seen.append(body)
        return text(json.dumps(fill({k: v for k, v in ANSWER.items() if k != "message"},
                                    schema)))

    plan.api.script = answer
    for k, v in plan.env().items():
        monkeypatch.setenv(k, v)
    plan.connect()
    work = tmp_path / "work"
    work.mkdir()
    config_path = write_config(work)
    demo_run(work, {"coordinator": cw.agent("coordinator", cw.entry("chatgpt", CHATGPT_MODEL))},
             allowance=False)
    srv = server.serve(config=load_config(config_path), config_path=config_path,
                       tickets_root=work / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ui = {"base": f"http://127.0.0.1:{srv.server_address[1]}"}
    ui["session"] = signin.owner_session(ui["base"])
    try:
        first = get(ui, "/api/run/run-1/drafts")
        d = drafts.wait("run-1", first["candidate_id"], 240)
    finally:
        srv.shutdown()
        srv.server_close()
        plan.close()
    assert d["source"] == f"model:{CHATGPT_MODEL}", json.dumps(d.get("drafting"))
    assert d["drafting"]["requests"] == 1 and len(seen) == 1
    kept = record_dir("run-1") / "drafting" / d["drafting"]["drafting_run_id"]
    assert request_ledger.consumed(kept / "record")["requests"] == 1


# The provider stand-in other tests run (tests/support/model_recorder.py) answers the commit
# message drafting call, which is made in the Coordinator's role and names no branch, with a
# clean "no draft" in prose (the draft then falls back to Haskap's own), never with an error
# that leaves a traceback in the test logs.
def test_the_recorder_stand_in_answers_the_drafting_call_without_a_draft(tmp_path):
    from harness.agents.prompts import system_prompt
    from harness.models import Role
    from tests.support import model_recorder as mr

    ask = drafts.prompt(facts(demo_run(tmp_path, api_team())))
    for user in ([ask], [ask, "Call the finish tool with your answer."]):
        req = mr.Request("anthropic", "/v1/messages", {}, system_prompt(Role.SYNTHESIZER), user, 0,
                         {}, role=Role.SYNTHESIZER)
        reply = mr.Script()(req)
        assert reply.tool == "" and "no draft" in reply.text.lower(), reply
