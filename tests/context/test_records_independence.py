# tests/context/test_records_independence.py
# Purpose: Checks that the run_records tool never gives a builder or any other writer the
#   research rows, answers, delegation records or review events of reviewers, their
#   helpers and the Evaluator; a blind reviewer reads only its own of them, never the
#   other review's; the Evaluator reads all.
# Used by: pytest (scripts/run_tests.py collects it).
# The records scope is registered as a loop role call registers it (loop.calls.SdkAgents
#   ._records) and read through the tool's own executor, as an agent calls it. The run
#   directory is synthetic: research.jsonl holds a research search, a security reviewer's
#   search and finding (marked independent, as harness.research.records writes
#   them), a damaged line, and the same rows in the run it continues; a state file links
#   to research.jsonl. A second fixture adds a delegation tree (each reviewer's helper, a
#   nested helper and a research helper), their records, calls' plan.json files and audit
#   events (each reviewer's verdict, delegation requests and ends).

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.context import records_tool as rt
from harness.loop.calls import SdkAgents
from harness.models import Role
from harness.record import events
from harness.research.records import ResearchLog
from harness.research.search import Hit, SearchResult
from tests.support import audit_fixture

PUBLIC_Q = "acme-slugs latest release"
REVIEWER_Q = "REVIEWER-ONLY advisory for acme-slugs"
REVIEWER_FINDING = "REVIEWER-FINDING the slug helper is unsafe"


# Writes research rows into run_dir: a research search, then a security reviewer's
#   search and finding (marked independent), then a damaged line.
def _research(run_dir: Path) -> None:
    ResearchLog(run_dir, "research", role="rnd_compare").add_search(SearchResult(
        query=PUBLIC_Q, backend="stand-in", cost_usd=0.0, hits=(
            Hit(title="acme-slugs 4.2.0", url="https://pypi.org/project/acme-slugs/"),)))
    rev = ResearchLog(run_dir, "security_reviewer of c1", role="security_reviewer",
                      independent=True)
    rev.add_search(SearchResult(query=REVIEWER_Q, backend="stand-in", cost_usd=0.0, hits=(
        Hit(title="CVE note", url="https://example.org/advisory"),)))
    rev._write("finding", {"question": "safe?", "finding": REVIEWER_FINDING, "sources": []})
    with open(run_dir / "research.jsonl", "a", encoding="utf-8") as f:
        f.write('{"kind": "search", "independent": true, "query": "' + REVIEWER_Q + '\n')


# Per test: run-now (resumed from run-origin), each with research rows; run-now's
#   state/link.json is a symbolic link to its research.jsonl.
@pytest.fixture
def runs(tmp_path) -> Path:
    root = tmp_path / "runs"
    origin, now = root / "run-origin", root / "run-now"
    for d, resumed in ((origin, ""), (now, "run-origin")):
        d.mkdir(parents=True)
        (d / "audit.jsonl").write_text(json.dumps(
            {"ts": "2026-10-18T08:00:00Z", "run_id": d.name, "event": "run_start",
             "resumed_from": resumed}) + "\n")
        _research(d)
    (now / "state").mkdir()
    (now / "state" / "link.json").symlink_to(now / "research.jsonl")
    return now


# Returns: The records handle a loop call of role registers for run_dir.
def _handle(run_dir: Path, role: Role) -> str:
    return SdkAgents._records(SimpleNamespace(audit=SimpleNamespace(dir=str(run_dir))),
                              role)["records"]


# Returns: (text, is_error) of one run_records command through the tool's executor.
def _tool(handle: str, **action) -> tuple[str, bool]:
    obs = rt.RecordsExecutor(handle)(rt.HaskapRunRecordsAction(**action))
    return obs.text if hasattr(obs, "text") else str(obs), bool(obs.is_error)


# A builder's run_records (and any writer's: documentation, research, the coordinator)
# reads research.jsonl with the reviewer's rows, in this run and the one it continues,
# shown only as the placeholder at their own line numbers; find, a link and a damaged line
# give them away neither.
@pytest.mark.parametrize("role", [Role.BUILDER, Role.DOCUMENTATION, Role.RND_COMPARE,
                                  Role.SYNTHESIZER])
def test_a_writer_never_reads_a_reviewers_research_rows(runs, role):
    h = _handle(runs, role)
    for ref in ("rec:research.jsonl", "rec:run-origin/research.jsonl", "rec:state/link.json"):
        text, err = _tool(h, command="read", ref=ref)
        assert not err, text
        assert PUBLIC_Q in text or ref.endswith("link.json"), text
        assert REVIEWER_Q not in text and REVIEWER_FINDING not in text, (ref, text)
        assert "CVE note" not in text and "example.org/advisory" not in text
    lines = _tool(h, command="read", ref="rec:research.jsonl")[0].splitlines()[1:]
    assert lines[0].startswith("1: ") and PUBLIC_Q in lines[0]
    assert all(x.endswith(rt.HIDDEN) for x in lines[1:]), lines
    text, _err = _tool(h, command="read", ref="rec:research.jsonl#L2")
    assert REVIEWER_Q not in text and rt.HIDDEN in text
    for needle in ("REVIEWER-ONLY", "REVIEWER-FINDING", "advisory"):
        found, _err = _tool(h, command="find", text=needle)
        assert "does not occur" in found, found


# The security reviewer's own run_records read its research rows, in this run and the one
# it continues, and so does the Evaluator's; the architecture reviewer's do not (a blind review
# never reads what the other review found).
@pytest.mark.parametrize("role,sees", [(Role.SECURITY_REVIEWER, True),
                                       (Role.ARCHITECTURE_REVIEWER, False),
                                       (Role.EVALUATOR, True)])
def test_a_reviewer_reads_its_own_research_rows_and_not_the_other_reviews(runs, role, sees):
    h = _handle(runs, role)
    text, err = _tool(h, command="read", ref="rec:research.jsonl")
    assert not err and PUBLIC_Q in text
    assert (REVIEWER_Q in text and REVIEWER_FINDING in text) is sees, text
    found, _err = _tool(h, command="find", text="REVIEWER-FINDING")
    if sees:
        assert "rec:research.jsonl#L3" in found and "rec:run-origin/research.jsonl#L3" in found
    else:
        assert "does not occur" in found, found
    if role is Role.EVALUATOR:
        assert rt.HIDDEN not in text


# A scope registered without saying it is independent (any other caller) hides them too.
def test_a_scope_is_not_independent_unless_registered_so(runs):
    text, _err = _tool(rt.register(runs, runs.parent), command="read", ref="rec:research.jsonl")
    assert REVIEWER_Q not in text and rt.HIDDEN in text


# ------------------------------------------------------------------ the other records

# Words in the fixture's records, by whose they are: the security review's, the design
# review's, the Evaluator's, an independent call of unknown owner, and anyone's.
SEC = ("SEC-TASK check the token", "SEC-RESULT unsafe", "SEC-NESTED-RESULT", "SEC-NESTED-TASK",
       "SEC-ANSWER blocked", "SEC-HELP-ANSWER", "SEC-REASONING", "SEC-FINDING")
DES = ("DES-TASK check the layering", "DES-RESULT tangled", "DES-ANSWER", "DES-HELP-ANSWER",
       "DES-REASONING", "DES-FINDING")
EVAL = ("EVAL-ANSWER scores 3 of 5",)
UNKNOWN_OWNER = ("OLD-HELP-ANSWER",)
ANYONE = ("RES-TASK find the release", "RES-RESULT 4.2.0", "RES-HELP-ANSWER", "BUILD-ANSWER")
# The calls' plan.json: key -> (role, independent, independent_role, answer).
ANSWERS = {"k-sec": ("security_reviewer", None, None, SEC[4]),
           "k-sechelp": ("helper", True, "security_reviewer", SEC[5]),
           "k-des": ("architecture_reviewer", None, None, DES[2]),
           "k-deshelp": ("helper", True, "architecture_reviewer", DES[3]),
           "k-eval": ("evaluator", None, None, EVAL[0]),
           "k-oldhelp": ("helper", None, None, UNKNOWN_OWNER[0]),
           "k-reshelp": ("helper", False, None, ANYONE[2]),
           "k-build": ("builder", None, None, ANYONE[3])}


# Writes path as JSON (key-sorted, one line, as the delegation records are written).
def _json(path: Path, body) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(body, sort_keys=True))


# Per test: run-x with a delegation tree (n-sec serves the security reviewer, n-nest is
# asked for by n-sec, n-des serves the architecture reviewer, n-res serves research), each
# helper's record, plan.json for the calls in ANSWERS, and an audit log with a block
# verdict of each reviewer and the helpers' requests and ends.
@pytest.fixture
def run(tmp_path) -> Path:
    d = tmp_path / "runs" / "run-x"
    nodes = [{"id": "n-sec", "parent": "security_reviewer of c1",
              "parent_role": "security_reviewer", "billing_role": "security_reviewer",
              "serves": "reviewer", "task": SEC[0], "summary": SEC[1]},
             # Known only through the helper that asked for it (parent_node).
             {"id": "n-nest", "parent": "n-sec", "parent_role": "helper",
              "parent_node": "n-sec", "task": SEC[3], "summary": SEC[2]},
             {"id": "n-des", "parent": "architecture_reviewer of c1",
              "parent_role": "architecture_reviewer", "serves": "reviewer", "task": DES[0],
              "summary": DES[1]},
             {"id": "n-res", "parent": "research", "parent_role": "rnd_compare",
              "serves": "builder", "task": ANYONE[0], "summary": ANYONE[1]}]
    _json(d / "delegations" / "tree.json", {"format": "haskap-delegation-tree/1",
                                            "nodes": nodes})
    for n in nodes:
        _json(d / "delegations" / f"{n['id']}.json", {**n, "result": {"report": n["summary"]}})
    for key, (role, indep, owner, answer) in ANSWERS.items():
        rec = {"role": role, "model": "m", "provider": "p", "status": "done",
               "answer": {"message": answer}}
        if indep is not None:
            rec["independent"] = indep
        if owner:
            rec["independent_role"] = owner
        _json(d / "conversations" / key / "plan.json", rec)
    rows = [{"ts": "2026-10-18T08:00:00Z", "run_id": "run-x", "event": "run_start"},
            audit_fixture.verdict(verdict="block", reasoning=SEC[6],
                                  findings=[SEC[7]]).to_record("run-x"),
            audit_fixture.verdict(verdict="block", role="architecture_reviewer",
                                  reasoning=DES[4], findings=[DES[5]]).to_record("run-x")]
    for n in nodes:
        rows.append(events.DelegationRequested(
            node_id=n["id"], parent=n["parent"], parent_role=n["parent_role"], depth=1,
            task=n["task"], parent_node=n.get("parent_node", "")).to_record("run-x"))
        rows.append(events.DelegationFinished(node_id=n["id"], outcome="done",
                                              summary=n["summary"]).to_record("run-x"))
    (d / "audit.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return d


# Returns: The text of every record of run's reading as role: each delegation record,
#   each plan.json and the audit log, joined.
def _everything(run: Path, role: Role) -> str:
    h = _handle(run, role)
    refs = ["rec:delegations/tree.json", "rec:audit.jsonl",
            *(f"rec:delegations/{n}.json" for n in ("n-sec", "n-nest", "n-des", "n-res")),
            *(f"rec:conversations/{k}/plan.json" for k in ANSWERS)]
    out = []
    for ref in refs:
        text, err = _tool(h, command="read", ref=ref)
        assert not err, (ref, text)
        out.append(text)
    return "\n".join(out)


# Who reads what: a writer only anyone's; each blind reviewer its own (its verdict, its
# helpers' tasks, results and answers, nested ones included) and anyone's, never the
# other review's, the Evaluator's or an independent record of unknown owner; the Evaluator
# all of them. find gives nothing withheld away, and the tree keeps its shape.
@pytest.mark.parametrize("role,mine", [
    (Role.BUILDER, ()), (Role.DOCUMENTATION, ()), (Role.SYNTHESIZER, ()),
    (Role.SECURITY_REVIEWER, SEC), (Role.ARCHITECTURE_REVIEWER, DES),
    (Role.EVALUATOR, SEC + DES + EVAL + UNKNOWN_OWNER)])
def test_each_agent_reads_only_the_independent_records_it_may(run, role, mine):
    text = _everything(run, role)
    for word in (*SEC, *DES, *EVAL, *UNKNOWN_OWNER, *ANYONE):
        assert (word in text) is (word in mine or word in ANYONE), (role, word)
    assert (rt.HIDDEN in text) is (role is not Role.EVALUATOR)
    h = _handle(run, role)
    tree = _tool(h, command="read", ref="rec:delegations/tree.json")[0]
    assert all(f'"id": "{n}"' in tree for n in ("n-sec", "n-nest", "n-des", "n-res"))
    for word in ("SEC-FINDING", "DES-FINDING", "SEC-NESTED-TASK", "EVAL-ANSWER"):
        found, _err = _tool(h, command="find", text=word)
        assert ("does not occur" in found) is (word not in " ".join(mine)), (role, word, found)


# A plan route call's record says whether it is independent and whose, as the records tool
# reads it: a reviewer's, the Evaluator's and a helper serving a reviewer are (the helper
# its lead's); a builder's and a research helper's are not.
def test_a_calls_record_says_whether_it_is_independent(monkeypatch):
    from harness import delegation as dlg
    from harness.subscription import plan_role

    assert plan_role._independent_call(Role.SECURITY_REVIEWER) == {
        "independent": True, "independent_role": "security_reviewer"}
    assert plan_role._independent_call(Role.EVALUATOR)["independent_role"] == "evaluator"
    assert plan_role._independent_call(Role.BUILDER) == {"independent": False,
                                                         "independent_role": ""}
    monkeypatch.setattr(dlg, "helper_node", lambda: SimpleNamespace(
        serves="reviewer", role="helper", billing_role="architecture_reviewer"))
    assert plan_role._independent_call(Role.HELPER) == {
        "independent": True, "independent_role": "architecture_reviewer"}
    monkeypatch.setattr(dlg, "helper_node", lambda: SimpleNamespace(
        serves="builder", role="rnd_compare", billing_role="rnd_compare"))
    assert plan_role._independent_call(Role.HELPER)["independent"] is False


# A reviewer helper's research row (role "helper", labelled under its lead's label) is
# its lead's: the security reviewer reads its helper's row, the architecture reviewer does not;
# a row of an independent agent that names no role is no blind reviewer's; the Evaluator's
# scope reads everything.
def test_a_reviewer_helpers_research_row_is_its_leads(tmp_path):
    row = json.dumps({"kind": "search", "agent": "security_reviewer of c1.n-sec",
                      "role": "helper", "independent": True, "query": "HELPER-Q"})
    nobody = json.dumps({"kind": "search", "agent": "x", "independent": True, "query": "Q"})
    sec = rt.Scope(run_dir=tmp_path, runs_root=tmp_path, independent=True,
                   role="security_reviewer")
    des = rt.Scope(run_dir=tmp_path, runs_root=tmp_path, independent=True,
                   role="architecture_reviewer")
    ev = rt.Scope(run_dir=tmp_path, runs_root=tmp_path, independent=True, role="evaluator")
    assert rt._research_line(row, sec) == row and rt._research_line(row, des) == rt.HIDDEN
    assert rt._research_line(nobody, sec) == rt.HIDDEN and ev.full
