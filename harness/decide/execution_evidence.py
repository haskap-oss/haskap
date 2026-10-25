# harness/decide/execution_evidence.py
# Purpose: Builds evidence rows for acceptance criteria about how the work was done, from the run's own records.
# Used by: harness.decide.completeness (evaluate), harness.ui.completeness_view.
# Some criteria are not about the product ("implementation is delegated through a lead
# builder that assigns page work to a nested lead builder"): no repository test can show
# them, and a reviewer's reading of a log is an account, not evidence. Haskap records the
# delegation itself (delegation_* events, the delegation tree, and a blueprint_condition per
# lead whose workflow requires delegation, harness.workflow.blueprint_run). Delegation
# records are linked to a criterion only when both hold
# (harness.decide.completeness.EXECUTION_RULE): the approved plan requires delegation
# (workflow.json's plan delegation_required; without that file, any recorded
# blueprint_condition) and the criterion states a delegation requirement. They pass when
# every delegation condition recorded for the selected candidate's work was met (its lead's
# and every nested lead's, in its own round and the rounds its revision descends from), fail
# when one was not, and say nothing (None) when none was recorded. `evaluate` also builds
# rows for criteria whose recorded kind names another aspect: reviews, protected inputs left
# unchanged, the files the change touches, dependency changes, and replication
# measurements. Each row's `passed` is True, False, or None when the records cannot say.
# No model call; reads the run's records (and those of the runs it continues) and runs
# read-only git through harness.runtime.host_git on the candidate's worktree and the run's
# working copy.

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path

NAME = "The run's delegation records"

# A criterion that states a delegation requirement: it names delegation, or a
# nested lead. (The first half of the rule; the plan's requirement is the other.)
_STATES = re.compile(r"\bdelegat(?:e|ed|es|ing|ion|ions)\b|\bnested\s+lead", re.IGNORECASE)


# Returns: True when the text names delegation or a nested lead.
def states_delegation(text: str) -> bool:
    return bool(_STATES.search(text or ""))


# Returns: True when the approved plan requires delegation: workflow.json's
#   stack.plan.delegation_required is a non-empty dict; for a run without a readable
#   workflow.json, when any blueprint_condition was recorded.
def plan_requires(run_dir: Path, audit: Sequence[Mapping]) -> bool:
    try:
        wf = json.loads((Path(run_dir) / "workflow.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        wf = None
    if isinstance(wf, dict):
        plan = (wf.get("stack") or {}).get("plan") if isinstance(wf.get("stack"), dict) else None
        req = plan.get("delegation_required") if isinstance(plan, dict) else None
        return isinstance(req, dict) and bool(req)
    return any(e.get("event") == "blueprint_condition" for e in audit)


# Returns: The run's audit records, or [] when they cannot be read.
def _read(run_dir: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return [e for e in read_jsonl(Path(run_dir) / "audit.jsonl") if isinstance(e, dict)]
    except (OSError, ValueError):
        return []


# Returns: [(round, builder id)] of the selected candidate's work: its own round, then each
#   earlier round whose candidate's recorded revision it was built on (through parent_ref),
#   stopping at a loop or a round not earlier than the last.
def lineage(audit: Sequence[Mapping], ticket_id: str, *, round_no: int, candidate_id: str,
            builder_id: str, parent_ref: str) -> list[tuple[int, str]]:
    commits: dict[str, tuple[int, str]] = {}
    builders: dict[tuple[int, str], str] = {}
    parents: dict[tuple[int, str], str] = {}
    for e in audit:
        if e.get("ticket_id") not in (None, "", ticket_id):
            continue
        r, cid = int(e.get("round") or 0), str(e.get("candidate_id") or "")
        name = e.get("event")
        if name == "build" and cid:
            builders[(r, cid)] = str(e.get("builder_id") or "")
            parents[(r, cid)] = str(e.get("parent_ref") or "")
        sha = str(e.get("commit") if name == "repair_baseline" else e.get("revision") or "")
        if name in ("repair_baseline", "acceptance_tests_run", "specialist_checked",
                    "app_launch") and cid and sha:
            commits.setdefault(sha, (r, cid))
    out = [(round_no, builder_id)]
    seen = {(round_no, candidate_id)}
    parent = parent_ref or parents.get((round_no, candidate_id), "")
    while parent and parent in commits:
        r, cid = commits[parent]
        if (r, cid) in seen or r >= out[-1][0]:
            break
        seen.add((r, cid))
        out.append((r, builders.get((r, cid), "")))
        parent = parents.get((r, cid), "")
    return out


# Returns: True when `builder` is the lead or one of its nested helpers ("<lead>.<node>").
def _belongs(builder: str, lead: str) -> bool:
    return bool(lead) and (builder == lead or builder.startswith(lead + "."))


# Builds the execution evidence rows for completeness.assess.
# Inputs: audit defaults to the run's audit.jsonl; kinds maps criterion ids to their recorded
#   kind (aspects, paths, scope_paths, dependencies, each); protected are the ticket's
#   protected inputs. Without kinds, delegation is linked by the criterion's wording and no
#   other row is built.
# Returns: Rows {name, criteria, aspect, passed, detail, facts}: delegation first, then
#   reviews (per `each` setting), protected inputs, scope, dependencies, replication and the
#   CAD Reviewer's statements.
def evaluate(criteria: Sequence, *, run_dir: Path, ticket_id: str, build,
             round_no: int, audit: Sequence[Mapping] | None = None,
             kinds: Mapping[str, Mapping] | None = None,
             protected: Sequence[str] = ()) -> list[dict]:
    audit = list(audit) if audit is not None else _read(run_dir)
    kinds = kinds or {}
    # A resumed run reads its origin's working copy and records as its own.
    whole = lineage_audits(run_dir, audit)
    rows = _delegation(criteria, run_dir=run_dir, ticket_id=ticket_id, build=build,
                       round_no=round_no, audit=audit, kinds=kinds)
    reviewed = [c.id for c in criteria if "review" in (kinds.get(c.id) or {}).get("aspects", ())]
    for each in (False, True):
        ids = [i for i in reviewed if bool((kinds.get(i) or {}).get("each")) is each]
        if ids:
            rows.append({**review_row(audit, ticket_id=ticket_id, build=build, round_no=round_no,
                                      each=each), "criteria": ids})
    for c in criteria:
        k = kinds.get(c.id) or {}
        if "protected" in (k.get("aspects") or ()) and k.get("paths"):
            rows.append({**protected_row(k.get("paths") or [], audit=whole, build=build,
                                         protected=protected, run_dir=run_dir),
                         "criteria": [c.id]})
        if "scope" in (k.get("aspects") or ()) and k.get("scope_paths"):
            rows.append({**scope_row(k["scope_paths"], build=build, audit=whole),
                         "criteria": [c.id]})
        if "dependencies" in (k.get("aspects") or ()):
            rows.append({**dependency_row(whole, ticket_id=ticket_id, build=build,
                                          scope=k.get("dependencies") or k.get("scope") or "none"),
                         "criteria": [c.id]})
        if "replication" in (k.get("aspects") or ()):
            rows.append({**replication_row(audit, ticket_id=ticket_id, build=build),
                         "criteria": [c.id]})
        if "cad_review" in (k.get("aspects") or ()):
            rows.append({**cad_review_row(run_dir, build, c.id), "criteria": [c.id]})
    return rows


CAD_REVIEW_NAME = "The CAD Reviewer's 3D review"


# Reports whether the CAD Reviewer's 3D review of this candidate states criterion cid met (its
# criteria_met, kept with the review in the loop's state, harness.loop.steps.took_review).
# The candidate is its commit (build.commit_sha): a loop's build result keeps the build's own
# candidate id, not the loop's, so the id finds the loop's row only when no commit is given.
# Returns: A row: passed True when a review of the candidate's commit names it met, else None
#   (no CAD review of it recorded, or one that did not state it: not shown either way).
def cad_review_row(run_dir: Path, build, cid: str) -> dict:
    from harness.loop import state as loop_state

    try:
        doc = loop_state.latest(Path(run_dir)) or {}
    except Exception:  # noqa: BLE001 - unreadable state: nothing recorded
        doc = {}
    cand = str(getattr(build, "candidate_id", "") or "")
    commit = str(getattr(build, "commit_sha", "") or "") or next(
        (str(c.get("commit") or "") for c in doc.get("candidates") or ()
         if c.get("candidate_id") == cand), "")
    recs = [r for r in ((doc.get("artifacts") or {}).get("steps") or {}).values()
            if isinstance(r, dict) and "criteria_met" in r and r.get("verdict")
            and commit and r.get("commit") == commit]
    if not recs:
        return {"name": CAD_REVIEW_NAME, "aspect": "cad_review", "passed": None,
                "detail": "no CAD review of this candidate is recorded", "facts": []}
    met = [r for r in recs if cid in (r.get("criteria_met") or ())]
    who = str((met or recs)[-1].get("label") or "the CAD Reviewer")
    return {"name": CAD_REVIEW_NAME, "aspect": "cad_review", "passed": True if met else None,
            "detail": (f"{who} stated it met in its 3D review of {commit[:12]} (reviewer-judged)"
                       if met else f"{who} reviewed {commit[:12]} in 3D and did not state it met"),
            "facts": [f"{r.get('label')}: {r.get('verdict')}" for r in recs]}


# Returns: [the delegation row] for the linked criteria when the plan requires delegation
#   (passed None with no recorded condition for this candidate's work), or [].
def _delegation(criteria: Sequence, *, run_dir: Path, ticket_id: str, build, round_no: int,
                audit: Sequence[Mapping], kinds: Mapping[str, Mapping]) -> list[dict]:
    linked = [c.id for c in criteria
              if ("delegation" in (kinds.get(c.id) or {}).get("aspects", ()) if kinds
                  else states_delegation(c.text))]
    if not linked or not plan_requires(run_dir, audit):
        return []
    work = lineage(audit, ticket_id, round_no=round_no,
                   candidate_id=str(getattr(build, "candidate_id", "") or ""),
                   builder_id=str(getattr(build, "builder_id", "") or ""),
                   parent_ref=str(getattr(build, "parent_ref", "") or ""))
    rows = [e for e in audit if e.get("event") == "blueprint_condition"
            and e.get("ticket_id") in (None, "", ticket_id)
            and any(int(e.get("round") or 0) == r and _belongs(str(e.get("builder_id") or ""), b)
                    for r, b in work)]
    if not rows:
        return [{"name": NAME, "criteria": linked, "passed": None, "aspect": "delegation",
                 "detail": "no delegation condition was recorded for this candidate's work",
                 "facts": []}]
    facts = []
    for e in rows:
        who = str(e.get("builder_id") or e.get("role") or "")
        helpers = [h for h in e.get("helpers") or [] if isinstance(h, dict)]
        given = "; ".join(f"{h.get('node')} ({h.get('profile') or h.get('agent')}"
                          + (", integrated" if h.get("integrated") else "")
                          + f"): {str(h.get('task') or '')[:120]}" for h in helpers)
        facts.append(f"round {e.get('round')}, {who}: {'met' if e.get('met') else 'NOT met'}"
                     f" ({e.get('detail') or ''})" + (f"; gave {given}" if given else ""))
    met = all(bool(e.get("met")) for e in rows)
    nested = sorted({str(h.get("agent") or "") for e in rows for h in e.get("helpers") or []
                     if isinstance(h, dict) and str(h.get("profile") or "").startswith("lead-")})
    detail = (f"{sum(1 for e in rows if e.get('met'))} of {len(rows)} recorded delegation "
              "condition(s) met" + (f"; nested lead(s): {', '.join(nested)}" if nested else ""))
    return [{"name": NAME, "criteria": linked, "passed": met, "detail": detail, "facts": facts,
             "aspect": "delegation"}]


REVIEW_NAME = "The reviews recorded for the candidate"
_REF = re.compile(r"rec:completeness/(?P<cid>.+)-r(?P<round>\d+)(?:-\w+)?(?:#|$)")


# Returns: The last consensus record for a candidate in a round of this ticket, or None.
def _consensus(audit: Sequence[Mapping], ticket_id: str, cid: str, round_no: int) -> Mapping | None:
    found = [e for e in audit if e.get("event") == "consensus"
             and e.get("ticket_id") in (None, "", ticket_id)
             and int(e.get("round") or 0) == int(round_no) and str(e.get("candidate_id") or "") == cid]
    return found[-1] if found else None


# Returns: True when a consensus record approved with at least one expected reviewer and none
#   missing; False otherwise; None when there is no record.
def _held(e: Mapping | None) -> bool | None:
    if e is None:
        return None
    return bool(e.get("approved")) and int(e.get("expected") or 0) >= 1 and not e.get("missing")


# Reports whether independent reviews were recorded and approved the candidate: its
#   reviewers' consensus for this round; with `each`, also for the candidate each verified
#   milestone was verified on (the latest ledger_verified record per milestone).
# Returns: A row: passed only when every consensus is recorded and approved; False when one
#   was recorded and did not approve; None when one is missing.
def review_row(audit: Sequence[Mapping], *, ticket_id: str, build, round_no: int,
               each: bool) -> dict:
    cid = str(getattr(build, "candidate_id", "") or "")
    wanted: list[tuple[str, str, int]] = []
    if each:
        latest: dict[str, Mapping] = {}
        for e in audit:
            if (e.get("event") == "ledger_verified" and str(e.get("requirement_id", "")).startswith("M")
                    and e.get("ticket_id") in (None, "", ticket_id)):
                latest[str(e["requirement_id"])] = e
        for mid, e in sorted(latest.items()):
            if e.get("status") != "verified":
                continue
            m = next((_REF.match(str(r)) for r in e.get("evidence") or () if _REF.match(str(r))), None)
            if m:
                wanted.append((mid, m.group("cid"), int(m.group("round"))))
    wanted.append(("the selected candidate", cid, int(round_no)))
    facts, results = [], []
    reviews = approving = 0
    for what, c, r in wanted:
        e = _consensus(audit, ticket_id, c, r)
        ok = _held(e)
        results.append(ok)
        # The reviews themselves, counted from their verdicts: a consensus
        # record's ``expected`` can be lower than the number of reviewers
        # that passed.
        mine = {str(v.get("role") or ""): v.get("verdict") for v in audit
                if v.get("event") == "verdict" and int(v.get("round") or 0) == r
                and str(v.get("candidate_id") or "") == c
                and v.get("ticket_id") in (None, "", ticket_id)}
        reviews += max(int((e or {}).get("expected") or 0), len(mine))
        approving += sum(1 for x in mine.values() if x == "pass") if e is not None else 0
        facts.append(f"{what} ({c}, round {r}): " + (
            "no review recorded" if e is None else
            f"{int(e.get('expected') or 0)} reviewer{'' if int(e.get('expected') or 0) == 1 else 's'}, "
            + ("approved" if ok else "not approved")))
    passed = (False if any(x is False for x in results) else
              None if any(x is None for x in results) else True)
    detail = ((f"{approving} of {reviews} review{'' if reviews == 1 else 's'} recorded and approved"
               if reviews else "no review recorded")
              + ("; each verified milestone's candidate and the selected one" if each else ""))
    return {"name": REVIEW_NAME, "aspect": "review", "passed": passed, "detail": detail,
            "facts": facts}


PROTECTED_NAME = "Haskap's protected-input check"


# Returns: This run's records followed by those of each run it continues, nearest first
#   (harness.record.lineage.before); unreadable runs add nothing.
def lineage_audits(run_dir: Path | None, audit: Sequence[Mapping]) -> list[dict]:
    out = [dict(e) for e in audit]
    if run_dir is None:
        return out
    from harness.record import lineage as runs

    for d in runs.before(Path(run_dir)):
        out += _read(d)
    return out


# Returns: The git repositories a candidate's commits are in: its worktree and the run's
#   recorded working copies, skipping paths in another installation's data, missing paths and
#   non-repositories. Checked with harness.runtime.host_git (agent-written repositories).
def _git_repos(audit: Sequence[Mapping], build) -> list[str]:
    import subprocess

    from harness.runtime import host_git, own_data

    out = []
    for cand in (str(getattr(build, "worktree_path", "") or ""),
                 *(str(e.get("path") or "") for e in audit if e.get("event") == "working_copy")):
        # Never a copy in another installation's data (an origin's records
        # copied from elsewhere name it): harness.runtime.own_data.
        if not cand or cand in out or own_data.refusal(cand) or not Path(cand).exists():
            continue
        try:
            # Agents write these repositories: git with nothing in them able
            # to name a command (harness.runtime.host_git), never plain git.
            ok = host_git.run(cand, "rev-parse", "--git-dir", timeout=30).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        if ok:
            out.append(cand)
    return out


# Returns: The task base: the latest recorded working copy's base_sha, else the build's base_ref.
def _base(audit: Sequence[Mapping], build) -> str:
    return next((str(e.get("base_sha") or "") for e in reversed(list(audit))
                 if e.get("event") == "working_copy" and e.get("base_sha")), "") \
        or str(getattr(build, "base_ref", "") or "")


# Returns: The first non-None result of fn(repo, rev, path) over the repositories, or None.
def _first(repos: Sequence[str], fn, rev: str, path: str) -> str | None:
    for r in repos:
        got = fn(r, rev, path)
        if got is not None:
            return got
    return None


# Returns: The SHA-256 of `path` in the candidate's committed tree, "absent" when it does not
#   exist there, or None (no worktree, or not a regular file).
def _from_tree(build, path: str) -> str | None:
    import hashlib

    from harness.runtime.git_ops import candidate_tree

    where = str(getattr(build, "worktree_path", "") or "")
    if not where or not Path(where).is_dir():
        return None
    f = candidate_tree(where) / path
    if f.is_file() and not f.is_symlink():
        return hashlib.sha256(f.read_bytes()).hexdigest()
    return "absent" if not f.exists() else None


# Returns: (changed files, patch) of the candidate's whole change from the task base, read
#   with git (DIFF_FLAGS, so no configured diff or text conversion command runs) from its
#   worktree or the run's working copy, else as the build recorded it; (None, None) when
#   neither is known; a patch of None when only the files are known (never an empty patch in
#   its place).
def candidate_change(audit: Sequence[Mapping], build) -> tuple[list[str] | None, str | None]:
    import subprocess

    from harness.runtime import host_git

    base, commit = _base(audit, build), str(getattr(build, "commit_sha", "") or "")
    for r in _git_repos(audit, build) if base and commit else ():
        # An agent-written repository's config can name a diff command or a
        # text conversion: neither runs (DIFF_FLAGS, host_git's pinned config).
        try:
            names = host_git.run(r, "diff", *host_git.DIFF_FLAGS, "--name-only", base, commit,
                                 timeout=60)
            patch = host_git.run(r, "diff", *host_git.DIFF_FLAGS, base, commit, timeout=60)
        except (OSError, subprocess.SubprocessError):
            continue
        if names.returncode == 0 and patch.returncode == 0:
            return [x for x in names.stdout.splitlines() if x.strip()], patch.stdout
    diff = getattr(build, "gate_diff", None) or getattr(build, "diff", None)
    files = list(getattr(diff, "files", ()) or ()) if diff is not None else []
    patch = str(getattr(diff, "patch", "") or "") if diff is not None else ""
    if patch:
        return files, patch
    return (files or None), None


# Returns: The SHA-256 of `path`'s content at `rev`, "absent" when the revision has no such
#   file, or None when the revision or file cannot be read.
def _content(repo: str, rev: str, path: str) -> str | None:
    import hashlib
    import subprocess

    from harness.runtime import host_git

    if not repo or not rev or not Path(repo).exists():
        return None
    try:
        known = host_git.run(repo, "rev-parse", "--verify", "-q", f"{rev}^{{commit}}",
                             timeout=30)
        if known.returncode != 0:
            return None
        got = host_git.run(repo, "show", f"{rev}:{path}", timeout=30, binary=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return hashlib.sha256(got.stdout).hexdigest() if got.returncode == 0 else "absent"


# Returns: A loop's protected inputs as frozen at its start (path -> SHA-256 of the frozen
#   copy, from harness.loop.state), or {} for a run that is not a loop or has no state.
def _frozen(run_dir: Path | None) -> dict[str, str]:
    if run_dir is None:
        return {}
    try:
        from harness.loop import state

        doc = state.latest(run_dir) or {}
    except Exception:  # noqa: BLE001 - not a loop run, or no state yet
        return {}
    return dict(((doc.get("protected") or {}).get("files")) or {})


# Returns: Git's object id of `path` at `rev` (a file's or folder's content hash), "absent"
#   when the revision has none, or None when unreadable.
def _object(repo: str, rev: str, path: str) -> str | None:
    import subprocess

    from harness.runtime import host_git

    if not repo or not rev or not Path(repo).exists():
        return None
    try:
        known = host_git.run(repo, "rev-parse", "--verify", "-q", f"{rev}^{{commit}}",
                             timeout=30)
        if known.returncode != 0:
            return None
        got = host_git.run(repo, "rev-parse", "--verify", "-q", f"{rev}:{path}", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return got.stdout.strip() if got.returncode == 0 else "absent"


# Returns: The SHA-256 of a loop's protected manifest as frozen at its start, or "".
def _manifest(run_dir: Path | None) -> str:
    if run_dir is None:
        return ""
    try:
        from harness.loop import state

        return str(((state.latest(run_dir) or {}).get("protected") or {}).get("manifest_sha256")
                   or "")
    except Exception:  # noqa: BLE001 - not a loop run
        return ""


# Reports Haskap's own record that each named protected input (a file or folder) is unchanged
#   on the candidate: not in the candidate's diff (the gate's protected_files rule,
#   harness.decide.gate.protected_hits), and its content on the candidate's commit equal to
#   the copy a loop froze at its start (SHA-256) or to its git content hash at the task base;
#   in a loop, every measurement having run under the protected manifest frozen at its start
#   also shows it when the content cannot be read.
# Returns: A row: passed False when any path is in the diff or changed, None when any could
#   not be read (or no path was given), else True.
# Side effects: Runs read-only git in the candidate's repositories.
def protected_row(paths: Sequence[str], *, audit: Sequence[Mapping], build,
                  protected: Sequence[str], run_dir: Path | None = None) -> dict:
    from harness.decide.gate import protected_hits

    frozen = _frozen(run_dir)
    manifest = _manifest(run_dir)
    measured = [str(e.get("protected_sha256") or "") for e in audit
                if e.get("event") == "measurement"]
    base = _base(audit, build)
    commit = str(getattr(build, "commit_sha", "") or "")
    repos = _git_repos(audit, build)
    changed, _patch = candidate_change(audit, build)
    files = tuple(changed or ())
    facts, results = [], []
    for p in paths:
        under = {k: v for k, v in frozen.items() if k == p or k.startswith(p + "/")}
        hits = protected_hits(files, [p, *[x for x in protected if p.startswith(x.rstrip("/") + "/")]])
        if hits:
            results.append(False)
            facts.append(f"{p}: in the candidate's diff (the final checks' protected_files rule)")
            continue
        ok: bool | None = None
        if under:
            now = {k: _first(repos, _content, commit, k) or _from_tree(build, k) for k in under}
            if all(v is not None for v in now.values()):
                ok = all(now[k] == under[k] for k in under)
                if len(under) == 1 and p in under:
                    facts.append(f"{p}: {'unchanged' if ok else 'CHANGED'} (sha256 "
                                 f"{under[p][:12]} frozen at the loop's start, {now[p][:12]} at "
                                 f"{commit[:12]}); not in the candidate's diff")
                else:
                    facts.append(f"{p}: {len(under)} file(s) under it, "
                                 + ("each with the sha256 frozen at the loop's start"
                                    if ok else "CHANGED: " + ", ".join(
                                        k for k in under if now[k] != under[k])[:200])
                                 + f" at {commit[:12]}; not in the candidate's diff")
        else:
            before, after = _first(repos, _object, base, p), _first(repos, _object, commit, p)
            if before is not None and after is not None:
                ok = before == after
                facts.append(f"{p}: {'unchanged' if ok else 'CHANGED'} (git content hash "
                             f"{before[:12]} at the task base {base[:12]}, {after[:12]} at "
                             f"{commit[:12]}); not in the candidate's diff")
        if manifest and measured and (under or ok is None):
            same = all(m == manifest for m in measured)
            facts.append(f"{p}: {'every' if same else 'NOT every'} one of the run's "
                         f"{len(measured)} measurement(s) ran under the protected manifest "
                         f"frozen at its start ({manifest[:12]})")
            if under and (ok is None or not same):
                ok = same if ok is None else (ok and same)
        if ok is None:
            facts.append(f"{p}: its content at the task base or the candidate could not be read")
        results.append(ok)
    passed = (False if any(x is False for x in results) else
              None if any(x is None for x in results) or not results else True)
    return {"name": PROTECTED_NAME, "aspect": "protected", "passed": passed,
            "detail": ("unchanged on the candidate" if passed else
                       "changed on the candidate" if passed is False else
                       "could not be read"), "facts": facts}


SCOPE_NAME = "The files the candidate's change touches"


# Returns: A row on what the candidate's whole change touches: passed only when every
#   changed file is one of `paths` or under one; None when the change cannot be read.
def scope_row(paths: Sequence[str], *, build, audit: Sequence[Mapping] = ()) -> dict:
    changed, _patch = candidate_change(audit, build)
    if changed is None:
        return {"name": SCOPE_NAME, "aspect": "scope", "passed": None,
                "detail": "the candidate's change could not be read", "facts": []}
    files = [str(f) for f in changed]
    allowed = [str(p).strip().strip("/") for p in paths if str(p).strip()]
    outside = [f for f in files if not any(f == a or f.startswith(a + "/") for a in allowed)]
    return {"name": SCOPE_NAME, "aspect": "scope", "passed": not outside,
            "detail": (f"it touches only {', '.join(allowed)}" if not outside else
                       f"it also touches {', '.join(outside[:8])}"),
            "facts": [f"changed: {', '.join(files[:20]) or 'nothing'}"]}


DEPENDENCY_NAME = "The dependency changes and the dependency check"


# Reports the candidate's dependencies from its whole diff, read as the final checks read it
#   (harness.decide.checks.deps.dependency_view).
# Inputs: scope "none" passes only with no dependency added; "approved" also requires the
#   dependency check's last answer on this candidate to approve.
# Returns: A row: None when the change cannot be read or (with scope approved) no dependency
#   check was recorded; False for a dependency-file problem the change caused (None for a
#   format not read), for an added dependency under scope none, or for a refusal.
def dependency_row(audit: Sequence[Mapping], *, ticket_id: str, build, scope: str) -> dict:
    changed, patch = candidate_change(audit, build)
    if patch is None and changed:
        # Files known, their patch not: never read as "no dependency added".
        return {"name": DEPENDENCY_NAME, "aspect": "dependencies", "passed": None,
                "detail": "the candidate's change could not be read", "facts": []}
    if changed is None:
        return {"name": DEPENDENCY_NAME, "aspect": "dependencies", "passed": None,
                "detail": "the candidate's change could not be read", "facts": []}
    from harness.decide.checks.deps import dependency_view, reader_of

    view = dependency_view(patch or "", reader_of(build))
    changes = list(view.changes)
    if view.problems:
        # Its dependency files cannot be read or contradict each other.
        from harness.decide.checks import dependency_status

        failed = any(getattr(p, "status", "") == "failed" for p in view.problems)
        return {"name": DEPENDENCY_NAME, "aspect": "dependencies",
                "passed": False if failed else None,
                "detail": "its dependency files cannot be read or rebuilt from: "
                + "; ".join(dependency_status._problem_words(p) for p in view.problems[:3]),
                "facts": [dependency_status._problem_words(p) for p in view.problems[:8]]}
    said = [f"{'added' if d.added else 'removed'} {d.name}{(' ' + d.spec) if d.spec else ''} "
            f"({d.manifest})" for d in changes]
    added = [d for d in changes if d.added]
    if not added:
        return {"name": DEPENDENCY_NAME, "aspect": "dependencies", "passed": True,
                "detail": "no dependency added in the candidate's change",
                "facts": said or ["no dependency manifest changed"]}
    if scope != "approved":
        return {"name": DEPENDENCY_NAME, "aspect": "dependencies", "passed": False,
                "detail": f"{len(added)} dependency(ies) added", "facts": said}
    branch = str(getattr(build, "branch", "") or "")
    cid = str(getattr(build, "candidate_id", "") or "")
    checks = [e for e in audit if e.get("event") == "dependency_check"
              and e.get("ticket_id") in (None, "", ticket_id)
              and (e.get("branch") == branch or (cid and e.get("candidate_id") == cid))]
    if not checks:
        return {"name": DEPENDENCY_NAME, "aspect": "dependencies", "passed": None,
                "detail": "dependencies added and no dependency check recorded on this candidate",
                "facts": said}
    ok = bool(checks[-1].get("approved"))
    return {"name": DEPENDENCY_NAME, "aspect": "dependencies", "passed": ok,
            "detail": ("the dependency check approved " if ok else
                       "the dependency check refused ") + ", ".join(d.name for d in added),
            "facts": said}


REPLICATION_NAME = "The run's replication measurements"


# Returns: A row on the replication measurements recorded for the candidate: passed when at
#   least one exists and every one exited 0; None when none was recorded.
def replication_row(audit: Sequence[Mapping], *, ticket_id: str, build) -> dict:
    cid = str(getattr(build, "candidate_id", "") or "")
    commit = str(getattr(build, "commit_sha", "") or "")
    reps = [e for e in audit if e.get("event") == "measurement" and e.get("purpose") == "replication"
            and e.get("ticket_id") in (None, "", ticket_id)
            and (not cid or e.get("candidate_id") in ("", cid) or e.get("commit") == commit)]
    if not reps:
        return {"name": REPLICATION_NAME, "aspect": "replication", "passed": None,
                "detail": "no replication measurement recorded for the candidate", "facts": []}
    bad = [e for e in reps if int(e.get("exit_code") or 0) != 0]
    return {"name": REPLICATION_NAME, "aspect": "replication", "passed": not bad,
            "detail": f"{len(reps) - len(bad)} of {len(reps)} replication measurement(s) completed",
            "facts": [f"{e.get('measurement_id')}: seed {e.get('seed')}, exit {e.get('exit_code')}"
                      for e in reps[:8]]}
