# harness/cli.py
# Purpose: The ``harness`` command: parses its subcommands and runs each one.
# Used by: the ``harness`` command (pyproject.toml [project.scripts]); ``python -m harness.cli`` from setup.sh, the Makefile,
#   harness.install and harness.ui.server; harness.specialists.doc_haskap, scripts.dev_ui.
#
# `harness preflight` is worth running before every real run: it checks the
# reviewer-separation rule, the gate configuration and the API keys without a
# model call, so a misconfiguration fails in a second rather than after the
# builders have spent tokens. main() builds the parser (build_parser()) and
# dispatches to the cmd_* handlers.

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
from pathlib import Path
from typing import NamedTuple, NoReturn

from harness.config import load_config
from harness.decide import (
    archive,
    postrun,
    repo_target,
    spec_session,
    ticket_doc,
)
from harness.lifecycle import (
    Metered,
    interrupted_exit_code,
    rounds_started,
    stage_of,
)
from harness.pipeline import (
    BudgetStop,
    Escalation,
    TicketOutcome,
    conclude,
    run_investigation,
    run_ticket,
)
from harness.record import events, reclaim
from harness.record import rounds as round_numbers
from harness.record.audit import AuditLog
from harness.record.budget import BudgetExceeded, Ledger, find_budget_error
from harness.record.deadline import Deadline
from harness.record.jsonl import read_jsonl
from harness.record.statuses import AGENT_RUN_FAILURES
from harness.runtime import (
    confine,
    confine_check,
    git_ops,
    greenfield,
    host_view,
    repo_copy,
)
from harness.runtime import proxy as proxy_mod
from harness.runtime.claims import TicketClaimed, claim_ticket, identity_of
from harness.runtime.credentials import (
    _SECRETS,
    apply_saved_provider_keys,
    credential_env_names,
    credential_names,
    harden_environment,
    moved_note,
)
from harness.runtime.faults import find_context_overflow
from harness.workflow import definition as workflow_def


# harness.agents.roles.env_is_ready, imported when called: roles loads the agent SDK
# (openhands, litellm, mcp; about 230 MB resident), which `harness ui` never needs.
def env_is_ready(config, billing=None) -> list[str]:
    from harness.agents.roles import env_is_ready as ready

    return ready(config, billing)


# harness.agents.roles.unsupported_params, imported when called (as env_is_ready).
def unsupported_params(spec) -> list[str]:
    from harness.agents.roles import unsupported_params as unsupported

    return unsupported(spec)


# Returns: The task's notes with the person's answer to a legacy step's question
#   (args.step_answer); a tool question's answer goes only to its own conversation.
def _with_answer(args, notes: str) -> str:
    a = getattr(args, "step_answer", None)
    if not a or (a.get("request_id") and not a.get("legacy")):
        return notes
    line = (f"Answer to {a['label']}'s question ({a['question']}), from the person: "
            f"{a['answer']}")
    return (notes.rstrip() + "\n\n" + line) if notes.strip() else line


# Records a generic step answer in the new run, never in the sealed origin. The exact request
# travels with it so replay finds the decision and its one-time application in this run's journal.
def _record_step_answer(args, origin_dir: Path, new_dir: Path) -> None:
    answer = getattr(args, "step_answer", None)
    if not answer or not answer.get("request_id"):
        return
    from harness.record import interruptions, jsonl

    made = interruptions.request_for(origin_dir, answer["request_id"])
    if made is None:
        raise interruptions.InterruptionError("the person request is no longer on record")
    jsonl.append(Path(new_dir) / interruptions.FILE, made)
    interruptions.decide(Path(new_dir), request_id=answer["request_id"],
                         request_sha256=answer.get("request_sha256") or made["request_sha256"],
                         action="answered",
                         key=f"cli-answer-{answer['request_id']}", answer=answer["answer"], by="person")


MAX_REQUEST_LIMIT = 10000


# For a new run from a conversation's ticket, puts what that conversation's
# Task Planner used on the run's ledger as a reference
# (planning_requests.associate()), never counted as the run's. Errors are
# ignored.
def _record_planning(args, audit, run_id: str, resumed_from: str, config) -> None:
    if not getattr(args, "ticket", None) or resumed_from:
        return
    from harness.subscription import planning_requests

    with contextlib.suppress(Exception):
        planning_requests.associate(getattr(audit, "dir", None) or
                                    Path(config.runs_root) / run_id,
                                    Path(args.tickets_root), args.ticket)


# For a resume, notes on this run's ledger the input tokens the runs it
# continues carried (request_ledger.lineage_tokens()), so its token allowance
# is what is left of its task's and kill-and-resume cannot multiply it.
def _record_token_lineage(audit, run_id: str, resumed_from: str, config) -> None:
    if not resumed_from:
        return
    from harness.runtime import own_data
    from harness.subscription import request_ledger, request_limit

    prev = own_data.run_named(
        Path(getattr(audit, "dir", None) or Path(config.runs_root) / run_id).parent, resumed_from)
    if prev is not None:
        request_limit.note_lineage_tokens(request_ledger.lineage_tokens(prev))


# Sets the run's model-request limit (and, for a resume, its work plan scope)
# for harness.subscription.request_limit: a call outside the plan or a request
# past the limit pauses the run before it is sent. The limit is --request-limit,
# else a new run's definition limit, else the default
# (request_budget.for_new_run() or for_resume()). A limit above the ceiling is
# refused; above approve_above it needs --approve-larger-budget (approving a
# paused run's larger resume counts). --approve-larger adds the call a paused
# run stopped before, or doubles the limit it paused at. A resume of a run paused
# at its request limit gets no more than its default (what is left of the task)
# without an approval, not even a limit within approve_above; there
# --approve-larger approves the limit given with it too. When a resume's work
# plan cannot be computed, the resume is refused if a plan was approved
# (--approved-plan) or --approve-larger was given; otherwise the default limit
# applies without a plan scope.
# Returns: Why the run cannot start, or "" when it can.
# Side effects: Records request_limit_set; sets args.request_limit_set and
#   args.resume_plan; prints the resume plan.
def _request_limit_setup(args, config, audit, definition, resumed_from: str) -> str:
    from harness.subscription import request_budget, request_limit

    params = (definition or {}).get("parameters") or {}
    given = int(getattr(args, "request_limit", 0) or 0)
    # A limit given for this resume itself; the task's own limit (its
    # definition's) is what "Approve the larger resume" raises.
    asked = given
    # A resume continues within what the task was authorized: its
    # definition's limit was the first run's, not a new one for each resume.
    if not given and not resumed_from and isinstance(params.get("request_limit"), int) \
            and not isinstance(params.get("request_limit"), bool):
        given = int(params["request_limit"])
    if given and not 1 <= given <= MAX_REQUEST_LIMIT:
        return f"the request limit must be between 1 and {MAX_REQUEST_LIMIT}"
    larger_ok = bool(getattr(args, "approve_larger_budget", False))
    run_dir = getattr(audit, "dir", None)
    # Paused at its request limit: more is that pause's decision ("Approve the
    # larger budget"), which covers the limit the person sets with it.
    at_limit = bool(resumed_from) and _paused_at_limit(Path(config.runs_root) / resumed_from)
    if at_limit and getattr(args, "approve_larger", False):
        larger_ok = True

    # Checks limit against the default's ceiling and approval threshold and, when
    # it passes, configures request_limit and records it.
    # Returns: Why it is refused, or "".
    def configure(limit, default: dict, by: str, scope=None) -> str:
        # A limit the person gives for this run (--request-limit, the page's
        # field) is their authorization, above the default too: recorded as
        # approved. A new run's definition limit above the default was not
        # typed for this run: it needs --approve-larger-budget. A resume's
        # task limit was approved with the task; its scope is still held to
        # the plan.
        larger = default.get("limit") is not None and limit > int(default["limit"])
        top, ask = default.get("ceiling"), default.get("approve_above")
        if larger and at_limit and not larger_ok:
            return (f"the request limit {limit} is more than is left under the current limit "
                    f"({default['limit']}: {default.get('basis')}); the run paused at its "
                    "request limit, so more needs your approval (Approve the larger budget, "
                    "--approve-larger)")
        if isinstance(top, int) and limit > top:
            return (f"the request limit {limit} is above the most a run can be given ({top}, "
                    "Settings → Execution → Model requests per run); raise that first or give "
                    "a smaller limit")
        # Up to ``ask`` a limit the person gives is their own choice; above it
        # (substantially more than the default) it needs their explicit
        # approval. Approving a paused run's larger resume is that approval.
        if larger and isinstance(ask, int) and limit > ask and not larger_ok \
                and by in ("you", "the task's own limit"):
            return (f"the request limit {limit} is more than this run is given without "
                    f"approval ({ask}; its default is {default['limit']}: "
                    f"{default.get('basis')}); approve the larger budget "
                    "(--approve-larger-budget) to use it")
        if not limit:
            return (f"this task has no model requests left ({default.get('basis')}); give it a "
                    "larger budget (--request-limit N --approve-larger-budget)")
        if larger and larger_ok and by in ("you", "the task's own limit"):
            by = "you (Approve the larger budget)"
        record = {"by": by, "kind": default.get("kind") or "new", "default": default.get("limit"),
                  "derived": default.get("derived"), "ceiling": default.get("ceiling"),
                  "lineage_used": int(default.get("lineage_used") or 0),
                  "basis": str(default.get("basis") or ""),
                  "expected": default.get("expected"), "worst_case": default.get("worst_case"),
                  "approved_larger": by.startswith("you (Approve the larger")}
        request_limit.configure(limit=limit, scope=scope, audit=audit, run_dir=run_dir,
                                record=record)
        if audit is not None:
            from harness.record import events

            audit.record(events.RequestLimitSet(limit=int(limit), **record))
        args.request_limit_set = {"limit": int(limit), **record}
        return ""

    who = "you" if asked else "the task's own limit"
    rev_info = getattr(args, "revision_info", None) or {}
    if rev_info and not (rev_info.get("continued") and getattr(args, "approve_larger", False)):
        # A revision after Request changes, or a resume of one: what is left of the task's
        # authorization (every run of the lineage counted), never a new default budget,
        # with no work plan scope (a revision's calls are not the workflow's plan). Less
        # than a revision needs is refused here, and more is the person's "Approve the
        # larger budget" (--request-limit N --approve-larger-budget).
        from harness.record import revision as rev

        default = request_budget.for_resume(None, Path(config.runs_root) / resumed_from,
                                            definition, config)
        need = rev.needed_requests(definition)
        if not given and default["limit"] < need:
            return (f"this task has {default['limit']} model requests left "
                    f"({default.get('basis')}) and a revision needs about {need}; approve a "
                    "larger budget (--request-limit N --approve-larger-budget)")
        return configure(given or default["limit"], default, who if given else "default")
    if not resumed_from:
        default = request_budget.for_new_run(definition, config)
        return configure(given or default["limit"], default, who if given else "default")
    from harness.record import work_plan

    origin = Path(config.runs_root) / resumed_from
    shown = str(getattr(args, "approved_plan", "") or "")
    try:
        plan = work_plan.compute(origin, config_path=Path(args.config).resolve())
    except Exception as exc:  # noqa: BLE001 - said; refused or the task's default budget
        if shown or getattr(args, "approve_larger", False):
            # The person approved a plan (or a resume larger than one): with none to
            # hold the run to, it would not be what they approved.
            return (f"the resume's work plan could not be computed ({str(exc)[:200]}), so it "
                    "cannot be checked against the plan you approved; nothing was started. "
                    "Look at the resume preview again before resuming")
        print(f"the resume's work plan could not be computed ({exc}); the request limit "
              "applies", file=sys.stderr)
        default = request_budget.for_resume(None, origin, definition, config)
        why = configure(given or default["limit"], default, who if given else "default")
        args.resume_plan = {"origin_run_id": resumed_from, "plan_sha256": "",
                            "request_limit": given or default["limit"],
                            "limit_by": "you" if given else "default",
                            "approved_by": f"not computed: {str(exc)[:200]}"}
        return why
    if shown and shown != plan["sha256"]:
        return (f"the work plan changed since it was shown (shown {shown[:12]}, now "
                f"{plan['sha256'][:12]}); look at the resume preview again before resuming")
    extra: list[dict] = []
    approved_by = str(getattr(args, "approved_by", "") or "") or "the resume preview"
    default = request_budget.for_resume(plan, origin, definition, config)
    limit = given or default["limit"]
    limit_by = who if given else ("the plan's upper estimate" if default["kind"] == "plan"
                                  else "default")
    if getattr(args, "approve_larger", False):
        # "Approve the larger resume": the call the paused run stopped before,
        # and the requests it may make, added to what the plan allows.
        from harness.record import checkpoints

        latest = checkpoints.latest(origin) or {}
        content = latest.get("content") or {}
        if content.get("kind") != request_limit.KIND:
            return (f"run {resumed_from} did not pause for approval of a larger resume; "
                    "resume it without --approve-larger")
        if (checkpoints.state_of(origin, latest.get("checkpoint_id") or "") or {}).get(
                "state") == "ended":
            # "Keep it stopped": the person rejected the larger resume there.
            return (f"run {resumed_from} was ended at this pause (Keep it stopped); "
                    "nothing more is approved for it")
        call = content.get("call") or {}
        if content.get("reason") == "outside" and call.get("role"):
            extra.append({"role": call.get("role"), "round": call.get("round"), "calls": 1,
                          "why": content.get("detail") or ""})
            est = {r["role"]: r for r in (plan.get("estimate") or {}).get("per_role") or []}
            per = ((est.get(call["role"]) or {}).get("requests_per_call") or [1, None])[1]
            if limit and not asked:
                limit = min(limit + (int(per or 0) or 0), int(default.get("ceiling") or limit))
                limit_by = "you (Approve the larger resume: the plan and the call it paused before)"
        # Each pause's own permission: more model requests at the limit
        # ("Approve the larger budget"), the call outside the plan otherwise.
        approved_by = ("you (Approve the larger budget)" if content.get("reason") == "limit"
                       else "you (Approve the larger resume)")
        if not asked and content.get("reason") == "limit" and content.get("limit"):
            # What the person approves is said on the page: twice the limit
            # the run paused at, not the default, which may differ.
            limit = min(int(content["limit"]) * 2,
                        int(default.get("ceiling") or int(content["limit"]) * 2))
            limit_by = "you (Approve the larger budget: twice the limit it paused at)"
    scope = request_limit.Scope.of_plan(plan, extra=extra, approved_by=approved_by)
    why = configure(limit, default, limit_by, scope=scope)
    if why:
        return why
    args.resume_plan = {"origin_run_id": resumed_from, "plan_sha256": plan["sha256"],
                        "shown_sha256": shown, "items": plan["items"],
                        "estimate": plan.get("estimate") or {},
                        "rest_open": bool(plan.get("rest_open")), "request_limit": limit,
                        "limit_by": limit_by, "approved_by": approved_by, "extra": extra}
    print(f"resume plan {plan['sha256'][:12]}: "
          + "; ".join(work_plan.render(plan, limit)[1:3]), file=sys.stderr)
    return ""


# Whether the run at ``origin`` last paused at its request limit: its latest checkpoint is
# a request-limit pause (``request_limit.KIND``, reason "limit"). An unreadable
# checkpoint counts as one (more then needs the approval).
def _paused_at_limit(origin: Path) -> bool:
    from harness.record import checkpoints
    from harness.subscription import request_limit

    try:
        content = (checkpoints.latest(origin) or {}).get("content") or {}
    except Exception:  # noqa: BLE001 - not known: held to what is left
        return True
    return content.get("kind") == request_limit.KIND and content.get("reason") == "limit"


# Returns: config with the request bound the person raised for this resumed
#   run (args.request_bound): max_iterations_per_agent set to it; a browser
#   role's bound and HASKAP_PLAN_MAX_REQUESTS (when the environment sets one)
#   raised too; config unchanged without one.
# Side effects: Sets the browser bound's added requests and may set
#   HASKAP_PLAN_MAX_REQUESTS in os.environ.
def _with_request_bound(args, config):
    rb = getattr(args, "request_bound", None)
    if not rb:
        return config
    from harness.paths import env
    from harness.subscription import request_bounds

    # A browser role's own bound gets the same requests added on top
    # (harness.subscription.request_bounds).
    request_bounds.set_added(int(rb.get("extra") or 0))
    if env("PLAN_MAX_REQUESTS", ""):
        os.environ["HASKAP_PLAN_MAX_REQUESTS"] = str(rb["bound"])
    return config.model_copy(update={"max_iterations_per_agent": int(rb["bound"])})


# Returns (the target repository resolved, the copy root) as the host spells them
# (sandbox.host_spelling): inside the sandbox a link on the way that it does not show is
# plain folders, which would give the copy another name and put it where the supervisor
# did not bind it (_own_places binds it under the resolved spelling).
def _copy_inputs(config) -> tuple[Path, Path]:
    from harness.runtime import sandbox

    return (sandbox.host_spelling(Path(config.repo_path).expanduser()).resolve(),
            sandbox.host_spelling(config.resolved_copy_root))


# Finds the working copy a resume of resumed_from continues in
# (workcopy_state.status()).
# Returns: The author of an empty base commit for the original repository
#   (repo_copy.prepare's base_identity), asked only when it has no commits or a resumed run
#   started from an empty base: given ("Name <email>", --empty-base-author: the connected
#   GitHub account, which the UI names when it starts a run on a GitHub repository with no
#   commits); else None (the base is then by repo_copy.LOCAL_AUTHOR). No git config, local
#   or global, is read. The run's base is never published as it is: publishing makes the
#   repository's first commit by the authorized account (harness.github.stages). Never
#   raises; writes no config.
def _empty_base_identity(original: Path, kept: dict, given: str) -> dict | None:
    import re

    m = re.fullmatch(r"([^<>\r\n]+?) <([^<>\s]+@[^<>\s]+)>", given.strip())
    try:
        if not m or not (kept.get("empty_base") or repo_copy.is_unborn(original)):
            return None
        return {"name": m.group(1).strip(), "email": m.group(2)}
    except Exception:  # noqa: BLE001 - no identity: the base is by LOCAL_AUTHOR
        return None


# Returns: (refusal, path): ("", path) for the copy holding its work; ("", None)
#   when the run holds no work in a copy; a refusal when the copy cannot be
#   verified, is missing (working_copy_refusal()), or the run was made from
#   another repository than original.
def _resume_copy(config, resumed_from: str, original: Path) -> tuple[str, Path | None]:
    from harness.runtime import sandbox, workcopy_state

    run_dir = Path(config.runs_root) / resumed_from
    prefer = os.environ.get(workcopy_state.RESUME_COPY_ENV) or None
    try:
        st = workcopy_state.status(
            run_dir, prefer=Path(prefer) if prefer else None,
            default_path=(sandbox.host_spelling(config.resolved_copy_root)
                          / repo_copy.key_for(original)))
    except Exception as exc:  # noqa: BLE001 - unverifiable is not verified
        return f"the working copy of run {resumed_from} could not be verified: {exc}", None
    if st["state"] == "not_needed":
        # No work in a copy yet, but the task is about the repository it was
        # made from: a resume against another one would continue its task on
        # the wrong code (a target the page changed since, say).
        made_from = (workcopy_state.recorded(run_dir)["copy"] or {}).get("origin") or ""
        if made_from and Path(made_from).exists() and Path(made_from).resolve() != Path(original).resolve():
            return (f"run {resumed_from} was made from {made_from}; resume it with that "
                    "repository as the target"), None
        return "", None
    if st["state"] == "present":
        recorded = workcopy_state.recorded(run_dir)["copy"].get("origin") or ""
        default = sandbox.host_spelling(config.resolved_copy_root) / repo_copy.key_for(original)
        if recorded and Path(st["path"]) != default and Path(recorded).resolve() != original:
            # The copy is reset to the target's commit before it is used: a
            # resume against another repository would move it off its work.
            return (f"run {resumed_from} was made from {recorded}; resume it with that "
                    "repository as the target"), None
        return "", Path(st["path"])
    return working_copy_refusal(resumed_from, st), None


# Returns: How this process was invoked (sys.orig_argv's interpreter flags and
#   script or -m module) followed by argv in place of its arguments.
def _invoked_with(called: list[str], argv: list[str]) -> list[str]:
    lead = len(sys.orig_argv) - len(called)
    return [*sys.orig_argv[1:lead], *argv]


# Returns: Why a resume did not start because its working copy is not where it
#   was, and the two ways on (locate it, or restore its snapshot when it can
#   be), in one sentence.
def working_copy_refusal(run_id: str, st: dict) -> str:
    restore = ("restore its verified snapshot into a new folder "
               f"(harness resume --restore-copy {run_id})" if st.get("can_restore")
               else f"its snapshot cannot be restored ({st.get('restore_reason')})")
    return (f"run {run_id}'s working copy, which holds its unfinished work, is not where it was "
            f"({st.get('recorded_path') or 'unrecorded'}): {st.get('reason')}. Nothing was started "
            "and nothing was replaced with a clean checkout. Locate the moved folder "
            f"(harness resume --locate-copy PATH {run_id}), or {restore}.")


# One line of the readiness summary preflight ends with. `status` is "ok",
# "missing" or "warn"; `action` is what to do about it, so the summary says
# why a person is not ready, not only that they are not.
class _Check(NamedTuple):
    status: str
    name: str
    detail: str
    action: str = ""


# Resolves the run's workflow definition: the --workflow-json one validated,
# else the default from the configuration (approved to spend up to
# --api-spending-limit when given); compiled too, so a team the
# reviewers cannot cover is refused inside the session; and it must match the
# digest reviewed before Start when one was given.
# Returns: (definition, "") or (None, why it cannot run).
def _resolve_workflow(args, config, config_path):
    refusal = getattr(args, "workflow_refusal", "")
    if refusal:
        return None, refusal
    text = getattr(args, "workflow_json", None)
    try:
        definition = (workflow_def.validate(json.loads(text), config, config_path,
                                            prices_sha256=getattr(args, "origin_prices_sha", ""))
                      if text else workflow_def.default_definition(
                          config, config_path, from_config=True,
                          approved_usd=getattr(args, "api_spending_limit", None)))

        # Compiled here too, so a team the reviewers cannot cover is refused
        # like any other invalid definition: inside the session, recorded.
        workflow_def.compile_config(definition, config, config_path)
        # This process runs the definition's own custom agents (its snapshot),
        # never what is saved now: the store is hidden from the run anyway.
        from harness.catalog import custom as _custom

        _custom.install(definition)
        # The plan the person reviewed before Start (the setup page's digest):
        # any other resolved definition is not the one approved to run.
        reviewed = getattr(args, "reviewed_workflow_sha256", None) or ""
        if reviewed and workflow_def.sha256(definition) != reviewed:
            return None, (f"the workflow definition resolves to sha256 "
                          f"{workflow_def.sha256(definition)}, not the {reviewed} reviewed "
                          "before Start; review the team again")
        return definition, ""
    except json.JSONDecodeError as exc:
        return None, f"the workflow definition is not JSON: {exc}"
    except workflow_def.WorkflowError as exc:
        return None, f"the workflow definition cannot run: {exc}"


# Why a run's --api-spending-limit cannot be taken: it is the approval of a team made from
# the configuration (a --workflow-json team carries the setup page's own), above $0 and at
# most budget.run_usd.
# Returns: The refusal, or "" when there is none or no limit was given.
def _api_limit_refusal(args, config) -> str:
    usd = getattr(args, "api_spending_limit", None)
    if usd is None:
        return ""
    if getattr(args, "workflow_json", None):
        return ("--api-spending-limit is for a run without --workflow-json; that team carries "
                "its own approval (allowance_approved)")
    top = config.budget.run_usd
    if not 0 < usd <= top:
        return f"--api-spending-limit must be above 0 and at most {top:g} (budget.run_usd)"
    return ""


# Returns: The web searches the runs a resumed run continues already used
#   (search_usage.before()), or 0 when their records cannot be read.
def _searched_before(runs_root: Path, resumed_from: str) -> int:
    try:
        from harness.research import search_usage

        return search_usage.before(runs_root, resumed_from)
    except Exception:  # noqa: BLE001 - unreadable records: counted from here
        return 0


# Returns: The ticket digest of the file at path, or "" when there is none or
#   it cannot be read.
def _file_sha256(path) -> str:
    from harness.decide.requirement_changes import ticket_sha256
    try:
        return ticket_sha256(Path(path).read_bytes()) if path else ""
    except OSError:
        return ""


# Reads the ticket file once and keeps only its approved requirement changes
# (per test id, given on the command line, bound to the file's sha256:
# harness.decide.requirement_changes).
# Returns: The approved Ticket, or a string saying why the run must refuse (the
#   file is not the one the resumed run or the approved restart named, does
#   not parse, or the approval does not fit).
# Side effects: Prints refusals; records requirement_changes when any are
#   declared or approved.
def _approved_ticket(args, audit):
    from harness.decide.requirement_changes import approve, ticket_sha256

    data = Path(args.ticket).read_bytes()
    expected = getattr(args, "expect_ticket_sha256", "") or ""
    if expected and ticket_sha256(data) != expected:
        why = (f"the ticket file is not the one the run being resumed started from: its "
               f"sha256 is {ticket_sha256(data)}, the run recorded {expected}")
        print(f"refusing to start: {why}", file=sys.stderr)
        return why
    # Started again from the newer commit: the task file the plan showed
    # (harness.runtime.newer_base), whether or not it declares changes.
    shown = getattr(args, "rebase_ticket_sha256", "") or ""
    if getattr(args, "rebase_from", "") and ticket_sha256(data) != shown:
        why = (f"the ticket file is not the one shown when starting again was approved: its "
               f"sha256 is {ticket_sha256(data)}, the approval names {shown or 'none'}")
        print(f"refusing to start: {why}", file=sys.stderr)
        return why
    try:
        parsed, _notes = ticket_doc.parse(data.decode("utf-8"))
    except (ticket_doc.TicketDocError, UnicodeDecodeError) as exc:
        return f"the ticket file does not read: {exc}"
    approved, why = approve(parsed, data=data,
                            approved_ids=getattr(args, "requirement_change", None) or (),
                            approved_sha256=getattr(args, "ticket_sha256", None) or "")
    if why:
        print(f"refusing to start: {why}", file=sys.stderr)
        return why
    if parsed.requirement_changes or approved.requirement_changes:
        audit.record(events.RequirementChanges(
            ticket_path=str(args.ticket), ticket_sha256=ticket_sha256(data),
            declared=[c.model_dump() for c in parsed.requirement_changes],
            approved=[c.model_dump() for c in approved.requirement_changes]))
    if getattr(args, "step_answer", None):
        # The person's answer to a step's question: in this run's task notes only (data for
        # every step's brief, harness.context.brief); the task file and its digest unchanged.
        approved = approved.model_copy(update={"notes": _with_answer(args, approved.notes or "")})
        a = args.step_answer
        # The loop goes back to the step that asked (harness.loop.steps.take_answer).
        from harness.loop import steps as loop_steps

        loop_steps.ANSWER = dict(a)
        print(f"answered {a['label']}'s question: the answer is in the task's notes for this run",
              file=sys.stderr)
    return approved


# Returns: The target's problems (repo_target.check()) as one sentence, after
#   printing them; None when it is usable.
def _unusable_target(config, *, allow_self: bool = False,
                     where: str = "the target repository") -> str | None:
    problems = repo_target.check(
        repo_path=Path(config.repo_path).resolve(),
        snapshot_root=config.resolved_snapshot_root,
        archive_root=config.resolved_archive_root,
        test_command=config.test_command,
        allow_self=allow_self,
    )
    if not problems:
        return None
    print(f"{where.upper()} NOT USABLE: nothing was run", file=sys.stderr)
    print(repo_target.format_problems(
        problems, repo_path=Path(config.repo_path).resolve()), file=sys.stderr)
    return f"{where} is not usable: " + "; ".join(p.detail for p in problems)


# Prints where the run's work is and, when a candidate was accepted, checks the
# working copy out on it (otherwise the copy stays detached at the base and
# nothing points at the work); prints the branch to inspect in every other
# case.
def _show_result(copy, outcome, run_id: str = "<run-id>") -> None:
    branches = list(outcome.selected_branches or ())
    if not branches:
        print(f"working copy: {copy.path}  (no candidate was selected)")
        return

    accepted = outcome.status in ("ready_for_pr", "no_change_needed")
    if accepted:
        done, detail = repo_copy.present_result(copy.path, branches[0])
        if done:
            # Accepted locally is not published: said apart.
            print(f"\naccepted locally: the work is checked out in {copy.path}")
            print(f"  branch {branches[0]}")
            if outcome.status == "ready_for_pr":
                print("  not published: nothing was pushed and no pull request was opened; "
                      "approve it on the run's Approve tab in the UI to open a draft PR")
            # Not `git -C <copy>`: the agents wrote that repository, and git
            # run there can run what they planted. This reads it safely.
            print(f"  read it with: harness diff {run_id}")
            return
        print(f"could not check out {branches[0]}: {detail}", file=sys.stderr)

    if outcome.status == "awaiting_approval":
        print("\nevery check passed except your approval. Read the change:")
        print(f"  harness diff {run_id}")
        print("then approve it on the run's Approve tab in the UI (harness ui), which opens "
              "the draft PR")
        return

    # Not accepted, or the checkout failed. Named rather than adopted: HEAD
    # staying at the base is what says nothing cleared the gate.
    print(f"\nthe candidate is on a branch in {copy.path}, not checked out:")
    for b in branches:
        print(f"  harness diff {run_id} --branch {b}")


# Records a fault that escaped the ticket loop (any exception, an
# ExceptionGroup from every builder failing included). The stage is the one it
# came from: stamped on it as it passed through a role, plan for a planner
# failure, build for a group.
# Returns: The exit code: 2 for a pause before sending or at the request bound
#   (recorded as such, resumable), 3 for a budget stop, 7 otherwise.
# Side effects: Prints; records run_failed with its outcome.
def _record_run_failure(audit: AuditLog, exc: BaseException) -> int:
    from harness.agents.sdk_stages import PlannerFailed
    from harness.pipeline import request_bound_stop

    stage = ("plan" if isinstance(exc, PlannerFailed)
             else stage_of(exc) or ("build" if isinstance(exc, ExceptionGroup) else None))
    budget = find_budget_error(exc)
    from harness.pipeline import scope_stop

    if budget is not None and scope_stop(budget):
        # Paused before sending outside any ticket (harness.subscription.request_limit).
        print(f"\nPAUSED BEFORE SENDING at {stage or 'run'}: {budget}", file=sys.stderr)
        audit.record(events.RunFailed(stage=budget.stage or stage, outcome="request_limit",
                                      detail=str(budget)[:500]))
        return 2
    if budget is not None and request_bound_stop(budget):
        # An agent used its whole request bound outside any ticket (the
        # planner): not a fault, and resumable like the ticket's own.
        print(f"\nPAUSED AT THE REQUEST BOUND at {stage or 'run'}: {budget}", file=sys.stderr)
        audit.record(events.RunFailed(stage=budget.stage or stage, outcome="request_bound",
                                      detail=str(budget)[:500]))
        return 2
    outcome = "budget" if budget is not None else run_failure_outcome(exc)
    print(f"\nRUN FAILED at {stage or 'run'}: {exc}", file=sys.stderr)
    audit.record(events.RunFailed(stage=stage, outcome=outcome, detail=str(exc)[:500]))
    return 3 if budget is not None else 7


# Returns: What stopped a run outside any ticket, as its run_failed record says
#   it: an agent's or connection's outcome (statuses.AGENT_RUN_FAILURES:
#   agent_failed, stuck, chain_exhausted, role_timeout, provider_refused, or
#   the exception's own outcome), else "error" for a harness fault. A group is
#   an agent outcome only when each of its failures is one.
def run_failure_outcome(exc: BaseException) -> str:
    from harness.agents.chain import ChainExhaustedError
    from harness.agents.sdk_stages import PlannerFailed, RoleTimeout

    if isinstance(exc, BaseExceptionGroup):
        inner = {run_failure_outcome(e) for e in exc.exceptions}
        return "agent_failed" if inner and inner <= AGENT_RUN_FAILURES else "error"
    if isinstance(exc, PlannerFailed):
        return "stuck" if exc.outcome == "stuck" else "agent_failed"
    if isinstance(exc, ChainExhaustedError):
        return "chain_exhausted"
    if isinstance(exc, RoleTimeout):
        return "role_timeout"
    try:
        from harness.subscription import plan_role

        if isinstance(exc, plan_role.PlanRefused):
            # The provider refused the call (a model the plan does not include,
            # a request it would not take), or the role could not finish.
            kind = getattr(exc.failure, "kind", "")
            return "provider_refused" if kind in ("model_unsupported", "permission_refused") \
                else "agent_failed"
    except ImportError:
        pass
    return getattr(exc, "outcome", "") or "error"


# Records "interrupted" for each in-flight ticket without an outcome (with the
# rounds it started), then the run_interrupted event.
def _record_interruption(audit: AuditLog, in_flight: list) -> None:
    entries = audit.entries()
    for ticket in in_flight:
        if any(e.get("event") == "ticket_outcome" and e.get("ticket_id") == ticket.id
               for e in entries):
            continue
        conclude(audit, TicketOutcome(ticket_id=ticket.id, status="interrupted",
                                      rounds_used=rounds_started(entries, ticket.id)))
    audit.record(events.RunInterrupted())


# Returns: RunStart's network and network_hosts: each kind of process's network
#   permission and the registries the registry-only ones reach, read now.
def _network_record() -> dict:
    from harness.runtime import terminal_net, untrusted

    return {"network": untrusted.permissions(), "network_hosts": terminal_net.hosts()}


# The run from its definition on: resolves and compiles the workflow
# definition, builds the ledger (carrying a resume's spend), pins the price
# table, sets billing routes and accounts, opens the metered session, saves the
# definition once, sets up the deadline, delegation tree, steering and
# research, prepares the working copy and checks (prepare()), runs the tickets
# (work()), then stops helpers, restores record permissions, prints the
# summary, runs the post-run invariants, the integrity validation and the
# archive.
# Inputs: started is set once the session exists; copies collects the working
#   copy so the caller releases it however this ends.
# Returns: The run's exit code.
def _run_prepared_in(args, config, run_id: str, started: list[bool], copies: list) -> int:
    from harness.agents.sdk_stages import (
        compare,
        conversations_dir,
        make_stages,
        plan,
    )

    config_path = Path(args.config).resolve()
    copy = None
    file_ticket = None
    # Why the run's one task could not be claimed, when nothing had run
    # before: a refusal to start, recorded as one (see `work`).
    start_refusal: list[str] = []
    # Where this run may restore access to what it wrote (harness.record.reclaim).
    reclaim.register_config(config)
    original, copy_root = _copy_inputs(config)
    # What this run executes: the submitted coding/pipeline definition, checked
    # here (the authoritative check), or the default definition. Its
    # parameters become the settings the engine already enforces, before the
    # ledger and the deadline are made from them. A definition that cannot run
    # is refused inside the session, so the refusal is recorded.
    definition, workflow_refusal = _resolve_workflow(args, config, config_path)
    if definition is not None and not getattr(args, "resumed_from", ""):
        # Who may search the web (harness.research.search_policy): a fresh run
        # started without the reviewed record keeps the one worked out now, so
        # its resumes read it and never the settings of their day.
        from harness.research import search_policy

        definition = search_policy.for_new_run(definition, objective=args.objective or "",
                                               ticket=getattr(args, "ticket", "") or "")
    if definition is not None:
        config = workflow_def.compile_config(definition, config, config_path)

    # Harness-owned egress for model calls: agents get a minted grant, never a
    # provider key. Opened with the run's session (harness.lifecycle), which
    # also owns its audit log, trace and ledger and guarantees its `run_end`.
    ledger = Ledger(
        run_usd_ceiling=config.budget.run_usd,
        stage_usd_ceilings=dict(config.budget.stage_usd),
    )
    prior = getattr(args, "prior_spend", None)
    if prior:
        # A resume starts where its origin's spending left off: what it
        # recorded, the calls it left unresolved, and what its calls cost,
        # which admission estimates from.
        ledger.carry(prior)
    # The price table this run charges at, for admission, holds and every
    # calculated cost: the one its origin pinned when it continues one, so a
    # table changed or downloaded since never reprices a run under way.
    from harness.record import prices as prices_mod

    origin_prices = getattr(args, "origin_prices", None)
    # The models the definition's own price digest covers, joined with the
    # compiled configuration's own role models (wf4.priced_models), so a role
    # the definition's own parameters leave unset still has its configured
    # model priced for admission.
    if (definition or {}).get("version") == workflow_def.CURRENT:
        from harness.workflow import v4 as wf4

        priced = wf4.priced_models(definition["parameters"], config, config_path)
    else:
        # No definition (the run is refused): the configuration's own models.
        priced = sorted({m for spec in config.all_specs() for m in spec.chain()})
    snapshot = origin_prices or prices_mod.snapshot_for(priced)
    ledger.prices = snapshot
    # What happens at the spending threshold (harness.record.checkpoints): the
    # definition says, and checkpoint is its default. An approved addition, applied by
    # the supervisor before this process started, raises the envelope; the
    # working allowance and every stage threshold rise in proportion.
    from harness.record import checkpoints as budget_checkpoints

    wf_budget = (definition or {}).get("budget") or {}
    on_threshold = (wf_budget.get("on_threshold", "stop")
                    if (definition or {}).get("version") == workflow_def.CURRENT else "stop")
    base_usd = float(((definition or {}).get("parameters") or {}).get("run_usd")
                     or config.budget.run_usd)
    applied = getattr(args, "budget_applied", None)
    envelope = float(applied["envelope_after"]) if applied else base_usd
    if applied:
        factor = envelope / base_usd
        reserve_share = float(wf_budget.get("reserve_usd") or 0.0) / base_usd
        ledger.run_usd_ceiling = round(envelope * (1 - reserve_share), 2)
        ledger.stage_usd_ceilings = {k: round(v * factor, 2)
                                     for k, v in ledger.stage_usd_ceilings.items()}
    # The envelope the proxy guards before each request: the allowance with
    # its reserve and approved additions; a run that stops at its threshold
    # has no reserve, so its envelope is the allowance itself.
    ledger.envelope_usd = envelope if on_threshold == "checkpoint" else ledger.run_usd_ceiling
    # Where each call is billed: its agent's chain entry (harness.agents.chain,
    # the one routing a run has), with the allowance the person approved for
    # its paid entries behind a primary (harness.subscription.policy).
    from harness.subscription import broker as plan_broker
    from harness.subscription import policy as plan_policy

    billing = plan_policy.RunBilling.from_definition(definition, Path(config.runs_root) / run_id)
    routes = billing.routes()
    # How Kimi Code entries reach the model: decided by the supervisor, where
    # the accounts are, or here outside a sandbox.
    from harness.subscription import kimi_signin

    if "kimi-code" in routes:
        billing.kimi_via = (os.environ.get(kimi_signin.VIA_ENV) if kimi_signin.VIA_ENV in os.environ
                            else kimi_signin.via())
    if routes & {"claude-code", "glm-coding"}:
        # The Claude and GLM Coding Plan accounts the run starts with: named by
        # the supervisor, where the account records are, or read here outside a
        # sandbox.
        raw = os.environ.get(plan_broker.ACCOUNTS_ENV)
        if raw:
            with contextlib.suppress(ValueError, TypeError):
                billing.accounts = {str(k): str(v) for k, v in json.loads(raw).items()}
        else:
            from harness.subscription import claude_signin, glm_coding

            if "claude-code" in routes:
                billing.accounts["claude-code"] = str((claude_signin.account() or {}).get("org")
                                                      or "")
            if "glm-coding" in routes:
                billing.accounts["glm-coding"] = glm_coding.fingerprint()
    # More allowance approved for the paid entries of this run's chains (at its
    # spending threshold, or when a chain ran out): the run's one allowance is the
    # envelope as raised, and the ledger's ceilings above are scaled to it, so what
    # the chains may spend is never clamped back to what the run started with.
    billing.apply_approval(applied)
    plan_policy.BILLING.set(billing)
    metered = Metered(runs_root=Path(config.runs_root), run_id=run_id, ledger=ledger)
    audit, tracer = metered.audit, metered.tracer
    billing.audit = audit
    from harness.record import lineage

    resumed_from = str(getattr(args, "resumed_from", "") or "")
    origin_dir = lineage.find(resumed_from, Path(config.runs_root)) if resumed_from else None
    _record_step_answer(args, origin_dir or Path(config.runs_root) / resumed_from, audit.dir)
    prices_sha = prices_mod.pin(Path(config.runs_root) / run_id, snapshot)
    today = prices_mod.digest(list(snapshot.models) + list(snapshot.unpriced))
    # Saved once (exclusive create, never overwritten), before anything runs:
    # the record of what executed.
    workflow_sha = (workflow_def.save(Path(config.runs_root) / run_id, definition)
                    if definition is not None else "")
    budget_checkpoints.MODE.set(on_threshold)
    budget_checkpoints.RUN_DIR.set(Path(config.runs_root) / run_id)
    budget_checkpoints.ENVELOPE.set(envelope)
    budget_checkpoints.WORKFLOW_SHA.set(workflow_sha)
    # Started here rather than inside `run_ticket`, so a multi-ticket run
    # shares one ceiling. Per ticket it would multiply by `--max-tickets` and
    # stop being the bound on the thing left running overnight.
    time_prior = getattr(args, "prior_time", None) or {}
    deadline = Deadline(float(time_prior.get("seconds") or config.run_timeout_seconds),
                        used=float(time_prior.get("used") or 0.0))
    budget_checkpoints.DEADLINE.set(deadline)
    resumed_from = getattr(args, "resumed_from", "") or ""
    # A revision after Request changes, or a resume of one (harness.record.revision):
    # what its stages read to start from the reviewed candidate and never take up its
    # reviews.
    rev_info = getattr(args, "revision_info", None) or None
    from harness.record import revision as revision_mod

    if rev_info:
        revision_mod.CURRENT.set(rev_info)
    # Delegation (harness.delegation): one tree for the run, under the limits
    # its version 4 definition sets, sharing this ledger and deadline. A
    # resumed run takes the finished helpers of the run it continues.
    from harness import delegation as dlg
    from harness.delegation.runner import run_helper

    limits = (dlg.Limits.of((definition or {}).get("parameters"))
              if (definition or {}).get("version") == workflow_def.CURRENT else dlg.Limits())
    tree = dlg.DelegationTree(
        limits, run_dir=Path(config.runs_root) / run_id, audit=audit, runner=run_helper,
        deadline=deadline,
        replay_from=(Path(config.runs_root) / resumed_from) if resumed_from else None)
    tree.accepted = _accepted_task(args)
    tree.test_command = str(getattr(config, "test_command", "") or "")
    dlg.TREE.set(tree)
    # A person's instructions while the run works (harness.delegation.steering).
    from harness.delegation import steering as steering_mod

    steering_mod.STEERING.set(steering_mod.Steering(Path(config.runs_root) / run_id,
                                                    tree=tree, audit=audit))
    # Research (harness.research.run): the web tools the team's profiles
    # declare, searching through Kimi Platform when its key reached this
    # process, which the supervisor allows only for a permitted route.
    from harness.research import run as research_run
    from harness.runtime.credentials import secret_for as _secret_for
    from harness.runtime.proxy import UPSTREAM as _UPSTREAM

    _kimi_key = _secret_for("KIMI_API_KEY") or ""
    # Where each call's search runs: its own subscription runtime, the
    # selected search connection, or the paid search when selected
    # (harness.research.routes). Always set, and closed (no web tool, the
    # terminals registry-only, the reason recorded) when the run's
    # permissions cannot be read.
    research_run.RESEARCH.set(research_run.for_run_start(
        definition, run_dir=Path(config.runs_root) / run_id,
        keys={"KIMI_API_KEY": _kimi_key}, permitted={"kimi"} if _kimi_key else set(),
        base_url=_UPSTREAM.get("kimi"), audit=audit,
        prior=_searched_before(Path(config.runs_root), resumed_from)))
    # The in-run behaviours this build's runs have (harness.record.run_build):
    # a resumed run is one this build made.
    from harness.record import lineage, run_build
    start_event = events.RunStart(
        objective=args.objective or "", ticket_path=args.ticket or "",
        config=str(config_path), mode=config.mode,
        # Empty on a fresh run. A reader does not have to know the resume
        # feature exists to see that this run continues another.
        resumed_from=resumed_from,
        # Its tree's first run, kept so it never changes (harness.record.lineage).
        root_run=lineage.tree_root(config.runs_root, run_id, resumed_from),
        # What the agents' tools are confined with; the sandbox check has
        # already refused to start without enough of it.
        tool_confinement=confine.abi(),
        # What of the host the sandbox showed, as its supervisor said.
        host_view=os.environ.get(host_view.VIEW_ENV, ""),
        # The agents' confinement as its probe found it at the start, and the
        # PATH entries the sandbox dropped (harness.runtime.confine_check).
        confinement=confine_check.LAST_PROBE, path_dropped=confine_check.path_notes(),
        workflow_sha256=workflow_sha,
        ticket_sha256=_file_sha256(args.ticket),
        role_instructions=events.ROLE_INSTRUCTIONS,
        deadline_seconds=deadline.seconds,
        deadline_used_seconds=round(deadline.used_before, 1),
        features=sorted(run_build.FEATURES),
        agent_settings=dict((definition or {}).get("parameters", {}).get(
            "effective_agent_settings") or {}),
        review_warnings=list((definition or {}).get("parameters", {}).get(
            "review_warnings") or []),
        plan_options=list((definition or {}).get("parameters", {}).get("plan_options") or []),
        chosen_plan_option=int((definition or {}).get("parameters", {}).get(
            "chosen_plan_option", -1)),
        # What each kind of check may reach, as now (a resume's too).
        **_network_record(),
    )

    # Records what the run starts on inside the session: resolved routes, billing
    # routes, the pinned prices, a deadline extension, a search switch, a raised
    # request bound, an applied budget approval, the resume and its approved plan,
    # the working copy, the linked spec session and the ticket's source.
    def record_beginning() -> None:
        raw_routes = os.environ.get("HASKAP_RESOLVED_ROUTES", "")
        if raw_routes and (definition or {}).get("version") == workflow_def.CURRENT:
            with contextlib.suppress(ValueError, TypeError):
                audit.record(events.ResolvedRoutes(routes=json.loads(raw_routes)))
        audit.record(events.BillingRoutes(
            policy=plan_policy.CHAINS,
            plan_roles=[list(r) for r in sorted(billing.plan_roles)], kimi_via=billing.kimi_via,
            accounts=dict(billing.accounts),
            # Per-agent chains: every model on every connection some entry names,
            # which the post-run checks hold each call to.
            chain_routes=billing.chain_route_rows(),
            allowance_approved_usd=billing.allowance_usd))
        audit.record(events.PricesPinned(
            version=snapshot.version, checked=snapshot.checked, sha256=prices_sha,
            path=prices_mod.FILE_NAME,
            taken_from=(f"the table {resumed_from} pinned" if origin_prices is not None
                        else "config/prices.yaml today"),
            models=sorted(snapshot.models), unpriced=sorted(snapshot.unpriced),
            current_sha256=today, differs=today != prices_sha))
        extension = time_prior.get("extension")
        if extension:
            audit.record(events.DeadlineExtended(
                origin_run_id=resumed_from, extra_seconds=extension["seconds"],
                total_seconds=deadline.seconds, used_seconds=round(deadline.used_before, 1),
                by=extension["by"]))
        switch = getattr(args, "search_switch", None)
        if switch:
            # The person's change of search connection for this resume
            # (harness.research.search_switch), before any work.
            from harness.research import search_switch

            audit.record(search_switch.event(switch))
        raised = getattr(args, "request_bound", None)
        if raised:
            audit.record(events.RequestBoundRaised(
                origin_run_id=resumed_from, previous=raised["was"], extra=raised["extra"],
                bound=raised["bound"], by=raised["by"]))
        if applied:
            # The approval this run continues under, applied once by its
            # supervisor before this process began (harness.record.checkpoints).
            audit.record(events.BudgetAuthorisationApplied(
                approval_id=applied["approval_id"], origin_run_id=applied["run_id"],
                checkpoint_id=applied["checkpoint_id"], amount_usd=applied["amount_usd"],
                envelope_usd=envelope, working_usd=ledger.run_usd_ceiling))
        if resumed_from:
            audit.record(events.RunResumed(
                resumed_from=resumed_from,
                conversations=str(conversations_dir(config, resumed_from)),
                detail=("calls that are the same call as one finished in "
                        f"{resumed_from} are replayed from its conversation store, "
                        "which is only read; each replayed conversation is copied "
                        "into this run's own store, and its span carries "
                        "outcome='replayed' and costs nothing"),
            ))
            # The approved work plan, before anything is sent (work_plan).
            approved = getattr(args, "resume_plan", None)
            if approved is not None:
                audit.record(events.ResumePlanApproved(**approved))
        # What the copy was reset to, and what it actually landed on. A reused copy
        # is only as good as the reset in front of it, and a stale tree reviewed as
        # current is a confident wrong answer. `prepare` refuses a mismatch; this
        # is the record that says which tree the verdicts were about.
        audit.record(events.WorkingCopy(
            path=str(copy.path), origin=str(original),
            base_sha=copy.base_sha, reused=copy.reused,
            origin_head=getattr(copy, "origin_head", "") or copy.base_sha,
        ))

        # Copy the conversation that produced this ticket into the run, so the
        # request and the work are one object rather than two directories joined by
        # a filename. Into the run directory rather than referenced by path,
        # because a reference is only as durable as the file it points at: a ticket
        # can be edited or deleted, and archived history that says "see
        # tickets/sessions/x.jsonl" is history that decays.
        #
        # Nothing new bypasses the secret scan: archive_run copies and scans every
        # file it finds in the run directory, so this is picked up by both.
        spec_copy = spec_session.copy_into_run(
            tickets_root=Path(args.tickets_root),
            ticket_path=args.ticket,
            run_dir=Path(config.runs_root) / run_id,
        )
        if spec_copy is not None:
            audit.record(events.SpecSessionLinked(
                ticket_path=args.ticket or "",
                # The source session's id, not the copy's stem: the copy is always
                # named `spec_session.jsonl`, so its stem would not name the
                # session. The session id is the field a reader joins on, and
                # what `harness spec --session-id` takes.
                session_id=spec_session.session_id_for_ticket(
                    Path(args.tickets_root), args.ticket),
                file=spec_copy.name,
            ))
        audit.record(events.TicketSource(
            origin="file" if args.ticket else "planner",
            ticket_path=str(args.ticket or ""),
            session_id=(spec_session.session_id_for_ticket(
                Path(args.tickets_root), args.ticket) if args.ticket else ""),
            detail=(
                f"the ticket at {args.ticket} was handed in; a spec session had "
                f"already produced it and its transcript is copied in as "
                f"{spec_copy.name if spec_copy else 'no session was found'}"
                if args.ticket else
                "an objective was decomposed by the planner, with no person in "
                "the loop. `harness spec` is the conversation that produces a "
                "ticket with one."),
        ))
        print(f"run id: {run_id}")

    # Runs the start checks and prepares the working copy inside the run's
    # session, so a refusal is recorded like any other ending: the definition, the
    # request limit, the ticket and its criteria plan, the target, the keys, a
    # resume's verified copy, the copy itself (newer-base restart applied), the
    # reloaded configuration (any drift refused), the run's Python environment, and
    # the target again where it will run.
    # Returns: Why the run cannot start, or None.
    def prepare() -> str | None:
        nonlocal config, copy, file_ticket
        if rev_info:
            # Which revision this run is, of which candidate, after which request, and
            # the plan it follows: first, so a refusal below is a revision's too.
            audit.record(events.RevisionStarted(
                parent_run_id=rev_info["parent_run_id"], revision=rev_info["revision"],
                request_id=rev_info["request_id"], feedback=rev_info["feedback"],
                baseline={**rev_info["baseline"], "findings": rev_info.get("findings", "")},
                plan_sha256=rev_info.get("plan_sha256", ""),
                session_id=rev_info.get("session_id", "")))
            audit.record(events.RevisionPlanned(
                revision=rev_info["revision"], plan=rev_info.get("plan") or {},
                plan_sha256=rev_info.get("plan_sha256", ""),
                ticket_path=str(args.ticket or ""),
                ticket_sha256=getattr(args, "expect_ticket_sha256", "") or ""))
        if workflow_refusal:
            print(f"refusing to start: {workflow_refusal}", file=sys.stderr)
            return workflow_refusal
        if rev_info and definition is not None:
            team = workflow_def.team_of(definition, config, config_path)
            # A workflow made agent by agent revises on the loop engine (its first work step
            # builds on the reviewed candidate); other loops cannot yet.
            steps = (definition.get("parameters") or {}).get("steps") \
                if isinstance(definition, dict) else None
            if team is not None and team.workflow != "build" and not steps:
                return (f"a {team.workflow} workflow's candidate cannot be revised this way; "
                        "approve it as it is, or start a new task")
        # The run's model-request limit and, for a resume, its approved work
        # plan (harness.record.work_plan, harness.subscription.request_limit).
        why = _request_limit_setup(args, config, audit, definition, resumed_from)
        if why:
            print(f"refusing to start: {why}", file=sys.stderr)
            return why
        _record_planning(args, audit, run_id, resumed_from, config)
        _record_token_lineage(audit, run_id, resumed_from, config)
        # How much context the task's work needs, for each agent's Auto
        # context management (harness.runtime.context_strategy).
        from harness.runtime import context_strategy as _ctx

        _ctx.set_task(_ctx.complexity_of((definition or {}).get("parameters")))
        if args.ticket:
            why = _approved_ticket(args, audit)
            if isinstance(why, str):
                return why
            file_ticket = why
            if not getattr(args, "resumed_from", "") and definition is not None:
                # The authoritative check: every acceptance criterion's evidence
                # is something this plan produces (harness.decide.criteria_plan),
                # or nothing runs. A resume keeps the plan it was started on.
                from harness.decide import criteria_plan

                infeasible = [*criteria_plan.stated_problems(file_ticket),
                              *criteria_plan.problems(file_ticket,
                                                      criteria_plan.of_definition(definition))]
                if infeasible:
                    print("refusing to start: " + "; ".join(infeasible), file=sys.stderr)
                    return ("this plan cannot show every acceptance criterion met: "
                            + "; ".join(infeasible))
            if definition is not None:
                # What this plan cannot show by its own checks or reviews is the person's
                # on Approve (criteria_plan.for_plan); the same on a resume.
                from harness.decide import criteria_plan

                file_ticket = criteria_plan.for_plan(file_ticket,
                                                     criteria_plan.of_definition(definition))
        elif getattr(args, "requirement_change", None):
            return "a requirement change can only be approved for a ticket file (--ticket)"
        allow_self = getattr(args, "self_target", False)
        why = _unusable_target(config, allow_self=allow_self)
        if why:
            return why
        # The keys this run's billing routes need: a role on the plan needs
        # none unless the run may continue it on API keys.
        missing = env_is_ready(config, billing)
        if missing:
            print(f"refusing to start: missing API keys {', '.join(missing)}. {KEY_HELP}",
                  file=sys.stderr)
            return f"missing API keys: {', '.join(missing)}"
        # A resume continues in the working copy holding its origin's work:
        # found and verified (harness.runtime.workcopy_state), or refused
        # here, before any model call. Never a clean checkout in its place.
        resume_copy = None
        if resumed_from:
            refusal, resume_copy = _resume_copy(config, resumed_from, original)
            if refusal:
                print(f"NOT RESUMING: {refusal}", file=sys.stderr)
                return refusal
        # Work in a copy, not in the operator's repository. The original is
        # read once, for its HEAD, and never written to (its branches
        # included). A resume continues on the commit its run started from,
        # whatever the original holds now (harness.runtime.newer_base).
        from harness.runtime import newer_base, workcopy_state

        kept = newer_base.base_to_keep(Path(config.runs_root) / resumed_from) if resumed_from else {}
        try:
            who = kept.pop("base_identity", None) or _empty_base_identity(
                original, kept, getattr(args, "empty_base_author", "") or "")
            # A new copy goes where the supervisor bound it (_copy_place).
            placed = os.environ.get(repo_copy.PLACE_ENV) or ""
            # The copies' tests never load Haskap's own pytest files above them.
            from harness.runtime import sandbox as _sandbox

            for shared in _sandbox.shared_roots(config):
                repo_copy.pytest_boundary(shared)
            copy = repo_copy.prepare(origin=original, copy_root=copy_root,
                                     run_id=run_id, fresh=args.fresh_copy and not resume_copy,
                                     **({"path": resume_copy} if resume_copy else
                                        {"place": Path(placed)} if placed else {}), **kept,
                                     base_identity=who)
        except repo_copy.CopyError as exc:
            print(f"COULD NOT PREPARE A WORKING COPY: {exc}", file=sys.stderr)
            return f"could not prepare a working copy: {exc}"
        copies.append(copy)
        moved_to = getattr(copy, "origin_head", "") or ""
        if moved_to and moved_to != copy.base_sha:
            print(f"the original repository has moved to {moved_to[:12]} since run "
                  f"{resumed_from} paused; this run continues on its own base "
                  f"{copy.base_sha[:12]}, with its work as it was")
        workcopy_state.record_copy(Path(config.runs_root) / run_id, path=copy.path,
                                   origin=original, base_sha=copy.base_sha,
                                   empty_base=getattr(copy, "empty_base", False),
                                   base_identity=getattr(copy, "base_identity", None))
        if rev_info:
            # The revision's first round starts from the reviewed candidate: its commit,
            # with the tree the reviews examined, on the base the run revised was on.
            b = rev_info["baseline"]
            ok, detail = revision_mod.verify_baseline(copy.path, b.get("commit", ""),
                                                      b.get("tree", ""))
            if ok and b.get("base") and b["base"] != copy.base_sha:
                ok, detail = False, (f"the working copy is on {copy.base_sha[:12]}, not the "
                                     f"candidate's base {b['base'][:12]}")
            audit.record(events.RevisionBaseline(
                revision=rev_info["revision"], candidate_id=b.get("candidate_id", ""),
                branch=b.get("branch", ""), commit=b.get("commit", ""), tree=b.get("tree", ""),
                base=b.get("base", ""), verified=ok, detail=detail))
            if not ok:
                return f"the reviewed candidate cannot be the revision's baseline: {detail}"
        if getattr(args, "rebase_from", ""):
            # Started again from the newer commit, by a person's choice: on the
            # commit they approved, with the earlier candidates re-applied.
            why = newer_base.adopt(args, config=config, run_id=run_id, copy=copy,
                                   definition=definition, audit=audit)
            if why:
                print(f"refusing to start: {why}", file=sys.stderr)
                return why
        # Pictures attached to the conversation: kept with the run, also on a
        # resume.
        from harness.decide import image_inspection

        with contextlib.suppress(Exception):
            image_inspection.link_into_run(
                tickets_root=Path(args.tickets_root), ticket_path=args.ticket,
                run_dir=Path(config.runs_root) / run_id)
        # Re-loaded rather than mutated, so every rule that reasons about the
        # repository (snapshot root outside it, archive root outside it, the
        # pathguard's sandbox, ticket_gate's expected_files) reasons about the
        # copy, all of them re-validated. The same config files are
        # read (never the copy's), but a second time: an edit since the
        # definition was checked would otherwise run unseen. Anything but the
        # relocated paths differing is refused, before any model call.
        try:
            reloaded = load_config(
                args.config, repo_path=copy.path, worktree_root=copy.worktree_root,
                test_command=getattr(args, "test_command", None),
                mode=getattr(args, "mode", None))
            final = workflow_def.compile_config(definition, reloaded, config_path)
        except workflow_def.WorkflowError as exc:
            return f"the workflow definition cannot run on the reloaded configuration: {exc}"
        # First by name, so the refusal says which settings moved ...
        drift = workflow_def.settings_drift(config, final)
        if drift:
            print(f"refusing to start: the configuration changed after the workflow was "
                  f"checked ({', '.join(drift)})", file=sys.stderr)
            return ("the configuration changed after the workflow definition was checked, in "
                    f"{', '.join(drift)}; not running settings other than the ones checked")
        # ... then whole: a mode bound tightened since, which the compiled
        # settings do not show, and the settings digest the definition records.
        try:
            workflow_def.validate(definition, reloaded, config_path,
                                  prices_sha256=getattr(args, "origin_prices_sha", ""))
        except workflow_def.WorkflowError as exc:
            return f"the workflow definition cannot run on the reloaded configuration: {exc}"
        config = _with_request_bound(args, final)
        print(f"working copy: {copy.path}"
              f"  ({'reused' if copy.reused else 'fresh'}, at {copy.base_sha[:12]})")
        # The run's own Python environment (harness.runtime.run_python): made,
        # or continued on a resume, with what the working copy declares
        # installed in it, before the first agent and before the probe below
        # (whose runner then is the environment's).
        from harness.runtime import run_python

        if run_python.ensure(audit) is not None:
            run_python.install_declared(
                copy.path, audit, tree_kind="working_copy",
                approval=run_python.approval_for(config, config.builders[0].id,
                                                 Path(config.runs_root) / run_id))
        # Probed again where it will run: a copy is a clone, so a gitignored
        # venv does not come with it. Still before any model call.
        return _unusable_target(config, allow_self=allow_self, where="the working copy")

    # Plans and runs the tickets (the ticket file's one, or the planner's), each
    # claimed, budget- and deadline-checked before its first call, through the
    # loop engine, an investigation or run_ticket(); records each outcome and
    # stop, removes builder worktrees, and shows the result.
    # Inputs: in_flight holds the ticket being worked on, so an interrupt knows
    #   which ticket it stopped.
    # Returns: The exit code of the tickets' outcomes.
    async def work(in_flight: list) -> int:
        if args.ticket:
            # A ticket written by the spec agent. The planner is not run: a
            # human already agreed this is the work, and re-deriving it from
            # the objective would discard exactly the thing they approved.
            # It still passes ticket_gate inside run_ticket: being written by
            # the spec agent buys it no exemption.
            # Parsed and approved once, in prepare(), from the bytes whose
            # sha was checked: not read again, so what runs is what was approved.
            tickets = [file_ticket]
            audit.record(events.Plan(
                tickets=[t.model_dump() for t in tickets],
                ticket_path=str(args.ticket),
            ))
            print(f"ticket loaded: {file_ticket.id} ({args.ticket})")
        else:
            tickets = await plan(
                objective=args.objective, config=config, config_path=config_path,
                tracer=tracer, ledger=ledger, run_id=run_id,
                resumed_from=resumed_from, audit=audit,
            )
            audit.record(events.Plan(
                tickets=[t.model_dump() for t in tickets], ticket_path="",
            ))
            print(f"planner produced {len(tickets)} ticket(s)")

        claims_root = Path(config.runs_root) / "claims"
        exit_code = 0
        taken = tickets[: args.max_tickets]
        claim_refusals: list[str] = []
        for ticket in taken:
            try:
                # The task, not its id: every task a conversation writes is
                # T-1. A ticket file is the one whose sha256 run_start bound.
                claim = claim_ticket(
                    root=claims_root, ticket_id=ticket.id, run_id=run_id,
                    identity=identity_of(ticket, file_sha256=(
                        start_event.ticket_sha256 if args.ticket else "")),
                )
            except TicketClaimed as exc:
                print(f"skipping {ticket.id}: {exc}")
                audit.record(events.ClaimRefused(ticket_id=ticket.id, detail=str(exc)))
                claim_refusals.append(str(exc))
                if len(claim_refusals) == len(taken):
                    # Another run holds every task this one was given, so it
                    # worked on none: refused, as a run its checks refuse is,
                    # not ended as if it had worked.
                    audit.record(events.RunFailed(
                        stage=None, outcome="refused",
                        detail=f"another run is already working on this task: {exc}"[:500]))
                    exit_code = 1
                    if args.ticket:
                        # Nothing ran before the claim (no planner): refused at
                        # its start, with no stage to judge.
                        start_refusal.append(str(exc))
                continue

            # Set on the success path only, and read in the finally below:
            # presenting a result requires there to be one.
            result = None
            in_flight[:] = [ticket]

            try:
                # Before the ticket's first call, not only after it: the
                # ledger checks once a call has returned, so a ticket started
                # after the previous one spent the run's ceiling (or ran out
                # its clock) would pay for a compare before anything
                # refused it. Refused here, each such ticket is still recorded.
                ledger.check(stage="compare")
                if deadline.expired():
                    print(f"{ticket.id}: not started, the run's wall-clock ceiling is spent")
                    conclude(audit, TicketOutcome(
                        ticket_id=ticket.id, status="escalated_deadline", rounds_used=0,
                        escalation=deadline.detail(),
                        escalated=Escalation(reason="deadline", detail=deadline.detail())))
                    exit_code = 2
                    in_flight.clear()
                    continue
                # The team the definition names: its specialists, and whether
                # this is a build or an investigation (harness.catalog).
                team = (workflow_def.team_of(definition, config, config_path)
                        if definition is not None else None)
                if team is not None and team.workflow == "loop":
                    # A loop workflow (harness.loop): the state machine the
                    # approved plan's blueprints declare, run by Haskap from
                    # records. Resumed runs take up its run state and journal.
                    from harness.loop import calls as loop_calls
                    from harness.loop import engine as loop_engine

                    stages = make_stages(
                        resumed_from=resumed_from,
                        config=config, config_path=config_path, run_id=run_id,
                        audit=audit, approaches=loop_calls.loop_approaches(config),
                        ticket_id=ticket.id, tracer=tracer, ledger=ledger, team=team,
                    )
                    # Returns: The composed plan's research call (compare()) before its loops.
                    def loop_research(ticket=ticket):
                        # A composed plan's Plan a change, before its
                        # loops (harness.loop.handoff): the build workflow's
                        # research call; its plan is handed to the first loop.
                        return compare(ticket=ticket, config=config, config_path=config_path,
                                       tracer=tracer, ledger=ledger, run_id=run_id,
                                       resumed_from=resumed_from, audit=audit)

                    outcome = await loop_engine.run(
                        ticket=ticket, config=config, config_path=config_path, stages=stages,
                        audit=audit, ledger_budget=ledger, deadline=deadline, team=team,
                        definition=definition, run_id=run_id, resumed_from=resumed_from,
                        human_approved=args.human_approved, tracer=tracer,
                        raised_bounds=getattr(args, "loop_bounds", None) or None,
                        research=(loop_research if loop_engine.research_of(team, definition)
                                  else None))
                elif team is not None and team.workflow == "investigate":
                    stages = make_stages(
                        resumed_from=resumed_from,
                        config=config, config_path=config_path, run_id=run_id,
                        audit=audit, approaches=[], ticket_id=ticket.id,
                        tracer=tracer, ledger=ledger, team=team,
                    )
                    researched = any(sl.get("role") == "rnd_compare"
                                     for sl in (definition or {}).get("slots") or [])

                    # Returns: The investigation's research call, accepted only as a finished
                    #   report.
                    def research(ticket=ticket):
                        # Its answer is the report: accepted only as a finished
                        # one (harness.decide.research_acceptance).
                        from harness.decide.research_acceptance import ReportCheck

                        return compare(ticket=ticket, config=config, config_path=config_path,
                                       tracer=tracer, ledger=ledger, run_id=run_id,
                                       resumed_from=resumed_from, audit=audit,
                                       report_check=ReportCheck.for_ticket(ticket, audit))

                    outcome = await run_investigation(
                        ticket=ticket, config=config, stages=stages, audit=audit,
                        research=research if researched else None)
                else:
                    from harness.workflow import blueprint_run

                    blueprint_run.reset(ticket.id)
                    if rev_info:
                        # A revision: the research and the approach of the candidate it
                        # revises stay valid; one builder works from that candidate.
                        approaches = [revision_mod.approach_of(
                            Path(config.runs_root) / rev_info["parent_run_id"], rev_info)]
                        audit.record(events.StageSkipped(
                            ticket_id=ticket.id, stage="compare", role="rnd_compare",
                            condition=(f"revision {rev_info['revision']}: the research of "
                                       f"{rev_info['parent_run_id']} stays valid; the builder "
                                       "works from the reviewed candidate")))
                    elif blueprint_run.researched(definition):
                        approaches = await compare(
                            ticket=ticket, config=config, config_path=config_path,
                            tracer=tracer, ledger=ledger, run_id=run_id,
                            resumed_from=resumed_from, audit=audit,
                        )
                        # Compare produces as many as it is asked for; the round gets
                        # one per builder. Both halves are recorded, so the log says
                        # which approaches were produced and which were in play.
                        offered = approaches[: len(config.builders)]
                        audit.record(events.Approaches(
                            ticket_id=ticket.id,
                            approaches=[a.model_dump() for a in approaches],
                            offered=[a.id for a in offered],
                        ))
                        approaches = offered
                    else:
                        # A plan without Plan a change: no research
                        # call; the builder works from the task as written.
                        approaches = blueprint_run.task_as_written(ticket, audit)
                    stages = make_stages(
                        resumed_from=resumed_from,
                        config=config, config_path=config_path, run_id=run_id,
                        audit=audit, approaches=approaches, ticket_id=ticket.id,
                        tracer=tracer, ledger=ledger, team=team,
                    )
                    outcome = await run_ticket(
                        ticket=ticket, approaches=approaches, config=config,
                        stages=stages, audit=audit,
                        human_approved=args.human_approved, ledger=ledger,
                        deadline=deadline,
                        **(revision_mod.start_of(rev_info) if rev_info else {}),
                    )
                print(
                    f"{ticket.id}: {outcome.status} after "
                    f"{outcome.rounds_used} round(s)"
                )
                if outcome.escalation:
                    print(outcome.escalation)
                result = outcome
                if outcome.status == "ticket_invalid":
                    # Distinct from escalation: nothing was built or reviewed,
                    # so there is no candidate a human could act on, only a
                    # ticket to rewrite.
                    exit_code = 5
                elif outcome.status not in ("ready_for_pr", "no_change_needed",
                                            "awaiting_approval", "awaiting_review", "report_ready"):
                    # Waiting for approval is not an escalation: the work is
                    # finished and every automated check passed.
                    exit_code = 2
            except BudgetExceeded as exc:
                # Killed, not throttled: a run that has blown its ceiling has
                # stopped converging and escalates to a human. The pipeline
                # records the stop where it happens; this covers a ceiling
                # that tripped somewhere it does not watch, such as `compare`.
                from harness.pipeline import (
                    record_request_bound,
                    record_scope_pause,
                    request_bound_stop,
                    scope_stop,
                )

                if getattr(exc, "scope", "") == "person":
                    print(f"{ticket.id}: PAUSED FOR YOUR ANSWER: {exc}")
                    if not getattr(exc, "recorded", False):
                        conclude(audit, TicketOutcome(
                            ticket_id=ticket.id, status="blocked_external",
                            rounds_used=round_numbers.of_stop(
                                exc, rounds_started(audit.entries(), ticket.id)),
                            escalation=str(exc)))
                    exit_code = 2
                elif scope_stop(exc):
                    # Paused before sending: the run's request limit, or a call
                    # outside the resume's approved plan (request_limit).
                    print(f"{ticket.id}: PAUSED BEFORE SENDING: {exc}")
                    if not getattr(exc, "recorded", False):
                        began = rounds_started(audit.entries(), ticket.id)
                        # The round it paused in: a loop records no round_start,
                        # its paused call names its build's round.
                        at = began or int((getattr(exc, "call", None) or {}).get("round") or 0)
                        record_scope_pause(audit, ticket.id, exc, round_no=at,
                                           stage=exc.stage, ledger=ledger,
                                           rounds_used=round_numbers.of_stop(exc, began))
                    exit_code = 2
                elif request_bound_stop(exc):
                    # An agent used its whole request bound: paused with its
                    # work saved, resumable; neither a spending stop nor a fault.
                    print(f"{ticket.id}: PAUSED AT THE REQUEST BOUND: {exc}")
                    if not getattr(exc, "recorded", False):
                        record_request_bound(audit, ticket.id, exc,
                                             round_no=rounds_started(audit.entries(), ticket.id),
                                             stage=exc.stage, ledger=ledger,
                                             rounds_used=round_numbers.of_stop(
                                                 exc, rounds_started(audit.entries(), ticket.id)))
                    exit_code = 2
                else:
                    print(f"{ticket.id}: BUDGET EXCEEDED: {exc}")
                    if not getattr(exc, "recorded", False):
                        plan_limit = hasattr(exc, "checkpoint_extra")
                        paused = plan_limit or budget_checkpoints.MODE.get() == "checkpoint"
                        began = rounds_started(audit.entries(), ticket.id)
                        used = round_numbers.of_stop(exc, began) if paused else began
                        if paused:
                            from harness.pipeline import write_checkpoint
                            write_checkpoint(audit, ticket.id, began, exc.stage or "", str(exc),
                                             ledger, extra=exc.checkpoint_extra() if plan_limit
                                             else None)
                        conclude(audit, TicketOutcome(
                            ticket_id=ticket.id,
                            status=("paused_limit" if plan_limit else
                                    "paused_budget" if paused else "budget_exceeded"),
                            rounds_used=used, escalation=str(exc),
                            budget=BudgetStop(stage=exc.stage, detail=str(exc)),
                        ))
                    exit_code = 3
            # Below BudgetExceeded deliberately: a budget stop is a
            # BaseException too, and a broad clause above it would swallow
            # one, find no overflow, and re-raise, which is never offered
            # to a sibling handler.
            except BaseException as exc:
                overflow = find_context_overflow(exc)
                if overflow is None:
                    raise
                # A harness fault, and recorded as one. The size bound in
                # sdk_stages is what should have prevented this, so it gets a
                # reason of its own: sharing `gate` or `undecided` would let a
                # broken size guard read as a run that escalated correctly, and
                # the number nobody can see is the number nobody fixes. Same
                # split as efficacy_could_not_run against unverified.
                print(f"{ticket.id}: CONTEXT OVERFLOW: {overflow}")
                # The stage the overflowing role ran in, stamped as the error
                # passed through it (not always `synthesize`).
                audit.record(events.ContextOverflow(
                    ticket_id=ticket.id, stage=stage_of(overflow) or stage_of(exc),
                    detail=str(overflow),
                ))
                conclude(audit, TicketOutcome(
                    ticket_id=ticket.id, status="escalated_context_overflow",
                    rounds_used=rounds_started(audit.entries(), ticket.id),
                    escalation=str(overflow),
                    escalated=Escalation(reason="context_overflow", detail=str(overflow)),
                ))
                exit_code = 6
            finally:
                claim.release()
                # Each builder's checkout is a full copy of the repository, and
                # the builder's tooling then builds a virtualenv inside it
                # (hundreds of MB per run), which this removes. The work is on a
                # branch, which outlives the directory.
                #
                # A `finally` covers a normal end, an exception, and SIGINT or
                # SIGTERM. It cannot cover SIGKILL, so this is not the whole
                # answer: `harness prune --worktrees` reclaims what a killed
                # run left, and the directory name carries the run id that
                # makes those identifiable.
                try:
                    gone = git_ops.remove_run_worktrees(
                        repo=Path(config.repo_path).resolve(),
                        root=Path(config.worktree_root).resolve(),
                        run_id=run_id,
                    )
                    if gone:
                        audit.record(events.WorktreesRemoved(
                            paths=[str(p) for p in gone]))
                        print(f"removed {len(gone)} worktree(s)")
                except OSError as exc:
                    # Never worth failing a finished run over.
                    print(f"worktree cleanup failed: {exc}", file=sys.stderr)
                # After the worktrees, not before. git refuses to check out a
                # branch that is checked out in a worktree, and the winning
                # branch is checked out in its builder's, so before the cleanup
                # this would fail on every successful run and leave the copy at
                # the base commit, the condition the checkout exists to remove.
                if result is not None:
                    _show_result(copy, result, run_id)
            in_flight.clear()
        return exit_code

    # Runs the session: steering, preparation (in a thread), work, the delegation
    # checkpoint, record restoration, the summary, post-run invariants, integrity
    # and archive. A fault escaping work is recorded and re-raised after run_end
    # and the archive; a stop (SIGTERM or Ctrl+C, a cancellation by now) is
    # handled so the record is completed.
    # Returns: The exit code.
    async def main() -> int:
        in_flight: list = []
        # A fault that escapes `work` (a planner that returned nothing, a
        # stage raising before any ticket existed) is recorded and then
        # re-raised below, after run_end, postrun and the archive, so the log
        # still has its end and the run is archived.
        failed: BaseException | None = None
        started.append(True)
        refused: str | None = None
        # How the run ended, for its delegation checkpoint.
        ended_how = "ended"
        # The task SIGTERM and Ctrl+C cancel: from that moment no helper
        # starts, before the stop has reached every agent.
        tree.run_task = asyncio.current_task()
        async with metered.session(start_event) as session:
            print(f"egress proxy: {session.proxy.base_url} (model calls only)")
            # The person's instructions, applied as they arrive.
            watcher = asyncio.create_task(steering_mod.STEERING.get().watch())
            try:
                # In a thread: a clone can take a while, and a stop must not
                # wait for it. asyncio.run waits for the thread before the
                # caller releases the copy it may have taken.
                refused = await asyncio.to_thread(prepare)
                if refused is not None:
                    # Nothing ran; the attempt still has its record.
                    audit.record(events.RunFailed(stage=None, outcome="refused",
                                                  detail=refused[:500]))
                    exit_code = 1
                else:
                    record_beginning()
                    from harness import providers as _providers
                    from harness.agents.roles import use_prices

                    # Membership models (Kimi Code) are registered too, at no
                    # per-token cost: the SDK needs their capabilities.
                    subs = sorted({m for m in (s.model for s in config.all_specs())
                                   if (a := _providers.adapter_of(m)) is not None
                                   and a.route == _providers.SUBSCRIPTION and a.protocols})
                    left = use_prices(snapshot, subscription_models=subs)
                    if left:
                        print("the SDK's per-call cost for " + ", ".join(left) + " uses litellm's "
                              "table; the proxy holds those calls to their admitted amounts",
                              file=sys.stderr)
                    exit_code = await work(in_flight)
                    if start_refusal:
                        refused = start_refusal[-1]
            except Exception as exc:  # noqa: BLE001 - recorded, then re-raised below
                failed, exit_code = exc, _record_run_failure(audit, exc)
            except asyncio.CancelledError:
                # Ctrl+C or SIGTERM, both a cancellation by now (see
                # harness.lifecycle). Every call in flight has been cut, its
                # span written and its spend charged, and the ticket's
                # worktrees are gone. What is left is the record, so the stop
                # is handled rather than re-raised: the session writes
                # `run_end`, then postrun and the archive run. A second signal
                # stops without them. Taken off the task's count, because
                # `roles._raise_if_cancelled` reads it.
                asyncio.current_task().uncancel()
                print("\ninterrupted: writing the run's record "
                      f"({'SIGTERM' if session.terminated else 'Ctrl+C'} again to stop "
                      "without it)", file=sys.stderr)
                _record_interruption(audit, in_flight)
                exit_code = interrupted_exit_code(session.terminated)
                ended_how = "interrupted"
            finally:
                watcher.cancel()
                # The delegation tree's last word, before the run's end is
                # recorded: helpers still going are stopped and waited for,
                # and its checkpoint says what finished, what remains and
                # what can resume (harness.delegation.durable).
                if tree.halted is not None and ended_how == "ended":
                    ended_how = ("paused" if tree.halted["kind"] == "plan_limit"
                                 or budget_checkpoints.MODE.get() == "checkpoint" else "stopped")
                with contextlib.suppress(Exception):
                    await tree.close(reason=ended_how, ledger=ledger)
            # The copy is held for the run, not a ticket; released once the
            # loop is over. The copy itself stays: it is what the operator
            # opens. Only the claim on it goes.
            if copy is not None:
                repo_copy.release(copy.path)
        # Every role has ended, so nothing an agent started is left to change a
        # mode again. Restore the run's records before anything reads them by
        # path (postrun, the archive, the UI, publish, a resume) and say
        # what had been changed (harness.record.reclaim).
        restored = reclaim.restore_tree(Path(config.runs_root) / run_id,
                                        root=Path(config.runs_root))
        if restored:
            audit.record(events.RecordAccessRestored(paths=reclaim.describe(restored)))
            print(f"restored owner access to {len(restored)} record path(s) whose mode "
                  "an agent had changed; their content is unaffected", file=sys.stderr)
        print()
        # An exempted efficacy check is a weaker run, and "the gate passed" is
        # not the place to find that out. Said here, where the result is read.
        exempted = [e for e in audit.entries()
                    if e.get("event") == "efficacy_exempted"]
        if exempted:
            reasons = sorted({str(e.get("reason")) for e in exempted})
            print(f"EFFICACY EXEMPT ({', '.join(reasons)}) on "
                  f"{len(exempted)} candidate(s): revert-and-rerun verified "
                  "nothing, so the reviewers, the secret scan and the diff "
                  "limits are what held this run.")
            print()
        from harness.subscription import request_limit

        # Tokens as the run's request ledger counts them (every route; the
        # one token count), not only the priced API calls'.
        tk = request_limit.tokens_used()
        print(
            f"spend: ${ledger.usd:,.4f} of ${ledger.run_usd_ceiling:,.2f} "
            f"({tk['run_input']:,} input and {tk['run_output']:,} output tokens"
            + (f"; unknown for {tk['unknown']} turn(s) that reported none" if tk["unknown"] else "")
            + ")"
        )
        ok, detail = tracer.log.verify_chain()
        print(f"trace: {detail}" if ok else f"TRACE CHAIN BROKEN: {detail}")

        # Post-run invariants. These read what the run actually produced rather
        # than what a stubbed test asserts, and they fail the run loudly: a
        # configured stage that never charged, a model slot that never ran, or
        # a gate rule that never fired is a wiring defect, not a warning.
        print()
        hook_records = read_jsonl(
            Path(config.runs_root).resolve() / run_id / "hooks.jsonl")
        # Copy the artifacts somewhere durable before asserting anything about
        # them. runs_root is gitignored and gets cleaned; a run whose artifacts
        # were never copied cannot be audited later, and a refusal here means a
        # credential value reached a file rather than that archiving is broken.
        archive_summary = None
        try:
            result = archive.archive_run(
                runs_root=Path(config.runs_root), run_id=run_id,
                destination_root=config.resolved_archive_root,
                secrets=dict(_SECRETS),
            )
            archive_summary = {
                "path": str(result.path), "files": list(result.files),
                "bytes_written": result.bytes_written, "missing": list(result.missing),
            }
            audit.record(events.Archived(**archive_summary))
            print(f"archived {len(result.files)} artifact(s) to {result.path}")
            for note in result.notes:
                print(f"  note: {note}")
        except archive.MissingArtifactError as exc:
            print(f"ARCHIVE REFUSED: {exc}", file=sys.stderr)
            audit.record(events.ArchiveRefused(
                reason="missing_artifact", detail=str(exc)))
        except archive.SecretInArtifactError as exc:
            print(f"ARCHIVE REFUSED: {exc}", file=sys.stderr)
            audit.record(events.ArchiveRefused(reason="secret", detail=str(exc)))
        except (OSError, FileNotFoundError) as exc:
            print(f"ARCHIVE FAILED: {exc}", file=sys.stderr)
            audit.record(events.ArchiveFailed(detail=str(exc)))

        # Copies the artifacts again after something was appended to them (the first
        # archive must run before postrun.verify(), which reads its summary).
        # Failures are printed, not raised: the run is over and the first archive
        # succeeded.
        def _rearchive(why: str) -> None:
            try:
                again = archive.archive_run(
                    runs_root=Path(config.runs_root), run_id=run_id,
                    destination_root=config.resolved_archive_root,
                    secrets=dict(_SECRETS),
                    )
                print(f"  re-archived after {why}: {len(again.files)} artifact(s)")
            except (archive.SecretInArtifactError, archive.MissingArtifactError,
                    OSError) as exc:
                print(f"RE-ARCHIVE FAILED ({why}): {exc}", file=sys.stderr)

        # Whole rows, in the shape proxy.jsonl has: a hand-picked projection
        # could omit a field a check reconciles on or sums, and that check
        # could never fire. The invariants read the file's shape, so they get
        # the file's shape.
        proxy_rows = [proxy_mod.call_line(c, run_id) for c in metered.proxy_calls]
        # A refused run ran nothing: the invariants about what a run does
        # (every stage charged, every model slot used) do not apply to it.
        violations = [] if refused is not None else postrun.verify(
            config=config, spend=ledger.summary(),
            spans=tracer.log.read(), audit=audit.entries(),
            hook_records=hook_records, archive=archive_summary,
            proxy_calls=proxy_rows,
            research=read_jsonl(Path(config.runs_root) / run_id / "research.jsonl"),
        )
        _entries = audit.entries()
        print(postrun.format_report(
            violations, postrun.skipped_stages(_entries),
            postrun.not_applicable(_entries),
            postrun.uncharged_report(tracer.log.read(), _entries, proxy_rows, hook_records)))
        from harness.decide import integrity

        required = [v for v in violations if v.invariant not in integrity.INFORMATIONAL]
        if required:
            audit.record(events.PostrunFailed(
                violations=[{"invariant": v.invariant, "detail": v.detail}
                            for v in required],
            ))
            exit_code = exit_code or 4
        if refused is None:
            # The run's last record: its integrity result, bound to the
            # evidence and candidate on disk now. Until it is written the
            # run is pending; a crash before it leaves it never approvable.
            audit.record(events.PostrunResult(**integrity.result_fields(
                Path(config.runs_root) / run_id,
                [{"invariant": v.invariant, "detail": v.detail} for v in violations])))
        # One archive, after the last write, for clean and failing runs
        # alike, so both carry the same complete record. `archive.json` is
        # written by this pass and describes it.
        _rearchive("the run's own record")
        if failed is not None:
            # The record is complete; now the failure is allowed to be loud.
            raise failed
        return exit_code

    return asyncio.run(main())


# Decides what to work on: --repo, --self, or neither (a new project created
# under the project root and treated as any other target). The default
# repo_path "." is never used as a target by accident.
# Inputs: create False (preflight) names the project root without creating
#   anything.
# Returns: The project's path, or None when the operator named a target. A
#   run with a ticket from a conversation lands in the project that
#   conversation recorded.
def _greenfield_target(args: argparse.Namespace, config, *,
                       create: bool = True) -> Path | None:
    if getattr(args, "repo", None) or getattr(args, "self_target", False):
        return None
    if not create:
        # `preflight` says what a run would do; it does not do it. Creating a
        # project from a command documented as validating the wiring would
        # leave a directory behind every time someone checked their setup.
        return config.resolved_project_root
    objective = getattr(args, "objective", "") or ""
    if not objective and getattr(args, "ticket", None):
        # `run --ticket` after `spec`: the conversation that produced the
        # ticket recorded which project it was about, so the two land in the
        # same directory instead of the run starting a second one.
        session = spec_session.find_for_ticket(
            Path(args.tickets_root), args.ticket)
        if session is not None:
            recorded = spec_session.load(
                Path(args.tickets_root), session.stem).repo_path
            if recorded:
                return Path(recorded)
        objective = Path(args.ticket).stem
    return greenfield.ensure(
        objective=objective, root=config.resolved_project_root)


# Loads the configuration with --repo, --test-command and --mode applied and
# validated, in one place for every command; a greenfield project is created
# (when args._greenfield_create) and the configuration re-loaded for it.
# Returns: The PipelineConfig.
# Side effects: Registers the config for record reclaim and lineage lookup.
# Errors: SystemExit(2) with a plain sentence on stderr when the configuration
#   cannot be used (for example started in a folder that holds the temporary folder).
def _config_for(args: argparse.Namespace):
    import pydantic

    try:
        config = load_config(
            args.config,
            repo_path=getattr(args, "repo", None),
            test_command=getattr(args, "test_command", None),
            mode=getattr(args, "mode", None),
        )
    except pydantic.ValidationError as exc:
        _config_refused(args, exc)
    # Resolved after the first load because creating the project needs to know
    # where projects go, which is configuration. Re-loaded afterwards so the
    # containment validators run against the project rather than against
    # whatever `repo_path: "."` happened to mean.
    project = _greenfield_target(
        args, config, create=getattr(args, "_greenfield_create", False))
    if project is not None:
        config = load_config(
            args.config, repo_path=project,
            test_command=getattr(args, "test_command", None),
            mode=getattr(args, "mode", None),
        )
    # Where this process may restore access to what the harness wrote, and
    # where a run's lineage is looked for (harness.record.lineage), once.
    reclaim.register_config(config)
    from harness.record import lineage
    lineage.register_config(config)
    return config


# Says on stderr why the configuration was refused, without a traceback, and exits 2. With the
# default repository (the folder Haskap was started in) the usual cause is that folder: the
# filesystem root, or one that holds the temporary folder where reviewer snapshots go.
# Errors: SystemExit(2), always.
def _config_refused(args: argparse.Namespace, exc: Exception) -> NoReturn:
    import tempfile

    errors = (exc.errors() if hasattr(exc, "errors") else []) or [{"msg": str(exc)}]
    why = str(errors[0].get("msg") or exc).removeprefix("Value error, ")
    here = Path.cwd()
    if not getattr(args, "repo", None) and "inside repo_path" in why:
        print(f"Haskap cannot start in {here}: Haskap works on the folder it is started in, and "
              f"this folder holds the temporary folder ({tempfile.gettempdir()}) where reviewers' "
              "copies go, which must stay outside the repository they review. Start Haskap in "
              "your project's folder, or name it: harness --repo <folder> ui.", file=sys.stderr)
    else:
        print(f"Haskap cannot start in {here}: its settings cannot be used. {why} "
              "Name the repository with harness --repo <folder>, or correct the setting named.",
              file=sys.stderr)
    raise SystemExit(2)


# Returns: The global flags that chose the UI's target (--repo resolved,
#   --self, --test-command), only those given, for the runs it starts.
def ui_target_args(args: argparse.Namespace) -> list[str]:
    out: list[str] = []
    if getattr(args, "repo", None):
        out += ["--repo", str(Path(args.repo).expanduser().resolve())]
    if getattr(args, "self_target", False):
        out.append("--self")
    if getattr(args, "test_command", None):
        out += ["--test-command", args.test_command]
    return out


# `harness ui`: serves the browser UI on 127.0.0.1 (the port given), printing
# how to sign in, or, when no owner exists, a setup link (a new setup grant)
# to a terminal only; --open opens it without putting the token on a command
# line (setup_cli.open_browser). Moves exported provider keys out of the
# environment; --sign-out-browsers
# revokes every session first.
# Returns: 0 after the server stops (Ctrl+C).
def cmd_ui(args: argparse.Namespace) -> int:
    from harness.ui.server import serve

    config = _config_for(args)
    note = moved_note(harden_environment(credential_env_names(config)))
    if note:
        print(note)

    from harness.access import owner as access_owner
    from harness.access import sessions as access_sessions
    if getattr(args, "sign_out_browsers", False):
        n = access_sessions.default_store().revoke_all()
        print(f"signed out {n} browser{'s' if n != 1 else ''}")
    httpd = serve(
        config=config, config_path=Path(args.config).resolve(),
        tickets_root=Path(args.tickets_root), port=args.port,
        target_args=ui_target_args(args),
    )
    port = httpd.server_address[1]
    url = f"http://127.0.0.1:{port}"
    print(f"Haskap UI on {url}  (loopback only)")
    from harness.access import setup as access_setup

    if not access_setup.needed():
        own = access_owner.load()
        print(f"  sign in   open {url} with the owner's email address and password, then the "
              "code emailed to it")
        print("            the same on this computer, through the HTTPS gateway or an SSH tunnel")
        if own is not None and not own.has_password:
            print("  password  the owner has none: run ./setup.sh recover-owner")
    elif sys.stdout.isatty() or args.open:
        # No owner yet: a setup link, which only this terminal sees, opens
        # the owner's setup in a browser on this computer. Printed only to a
        # terminal, never into a log (./setup.sh starts this with its output
        # in ui-<port>.log and makes the link itself).
        grant = access_setup.begin()
        url = f"{url}/#setup={grant.token}"
        if sys.stdout.isatty():
            print("  set up    open this link in a browser on this computer to set up the "
                  "owner (it works for two hours):")
            print(f"            {url}")
    else:
        print("  set up    no owner yet: run ./setup.sh link in a terminal on this computer for "
              "the setup link")
    print(f"  reading   {Path(config.runs_root).resolve()}")
    print(f"  and       {config.resolved_archive_root}")
    print("  ctrl-c to stop; runs you start keep going without it")
    if args.open:
        from harness import setup_cli

        opened = setup_cli.open_browser(url)
        if "#setup=" in url and not sys.stdout.isatty():
            print("  set up    " + ("the owner's setup page was opened in a browser on this "
                                    "computer" if opened else
                                    "no browser could be opened: run ./setup.sh link in a "
                                    "terminal on this computer for the setup link"))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        httpd.server_close()
    return 0


# `harness sandbox-check`: run inside the sandbox, reports what an agent could
# reach there: secret paths, daemon sockets, the GitHub token file, scrubbed
# environment variables, the agents' confinement probe and dropped PATH
# entries.
# Returns: 0 when contained, 7 otherwise.
def cmd_sandbox_check(args: argparse.Namespace) -> int:
    import socket

    from harness.github.auth import token_path
    from harness.runtime import sandbox

    problems = sandbox.verify()
    if sys.platform == "darwin":
        from harness.runtime import confine_check
        summary, refused = confine_check.probe()
        problems += refused
        print("runtime: native macOS; no virtual machine")
        print("outer boundary: " + ("verified" if not sandbox.verify() else "refused"))
        print("agent confinement: " + (summary or "NOT AVAILABLE"))
        print("contained" if not problems else "NOT CONTAINED: " + "; ".join(problems))
        return 0 if not problems else 7
    print(f"sandboxed: {os.environ.get(sandbox.MARKER) == '1'}")
    print(f"PID 1: {os.readlink('/proc/1/exe') if os.path.exists('/proc/1/exe') else '?'}")
    print(f"visible processes: {sum(1 for d in os.listdir('/proc') if d.isdigit())}")
    for p in sandbox.secret_paths():
        # hidden: not there; masked: an empty file or directory put over it.
        state = sandbox.secret_state(p)
        print(f"  {'REACHABLE' if state == 'reachable' else state:9}  {p}")
    for s in sandbox.DAEMON_SOCKETS:
        if os.path.exists(s):
            try:
                c = socket.socket(socket.AF_UNIX)
                c.connect(s)
                c.close()
                print(f"  REACHABLE  {s}")
            except OSError:
                print(f"  inert      {s}")
    try:
        if token_path().read_text():
            print("  REACHABLE  the GitHub token file's contents")
        else:
            print("  masked     the GitHub token file's contents (empty here)")
    except OSError as exc:
        print(f"  hidden     the GitHub token file's contents ({type(exc).__name__})")
    for name in sandbox.SCRUBBED_ENV:
        if os.environ.get(name):
            print(f"  REACHABLE  ${name}")
    # The agents' own confinement, as a run's start checks it, and where
    # this machine stands against the one it was verified on.
    from harness.runtime import confine_check

    summary, refused = confine_check.probe()
    print(f"agent confinement: {summary or 'NOT AVAILABLE'}")
    for p in refused:
        print(f"  REFUSED    {p}")
    problems += [f"agent confinement: {p}" for p in refused]
    for note in confine_check.path_notes():
        print(f"  PATH entry dropped: {note}")
    for line in confine_check.platform_report():
        print(line)
    print("contained" if not problems else "NOT CONTAINED: " + "; ".join(problems))
    return 0 if not problems else 7


# `harness designer-draft`: one call in which Designer drafts a custom agent's text from a
# person's notes (harness.workflow.drafting.run_drafting), on Designer's subscription
# models, in the call's own metered record. Sandboxed like every agent command; the UI
# waits for it and reads the answer. It saves nothing and starts no run.
# Returns: 0 with a draft; 4 without one (the answer says why).
def cmd_designer_draft(args: argparse.Namespace) -> int:
    from harness.runtime.sandbox import RUN_ID_ENV
    from harness.workflow import drafting

    config = getattr(args, "_config", None) or _config_for(args)
    own = os.environ.get(RUN_ID_ENV) or args.drafting_id
    root = Path(config.runs_root) / own
    try:
        request = json.loads((root / drafting.REQUEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"not drafting: no request: {exc}", file=sys.stderr)
        return 4
    try:
        answer = asyncio.run(drafting.run_drafting(
            request, record_root=root, config=config, config_path=Path(args.config).resolve(),
            drafting_run_id=own))
    except Exception as exc:  # noqa: BLE001 - said in the answer; the person writes the text
        answer = {"ok": False, "kind": "error", "error": f"{type(exc).__name__}: {exc}"[:300]}
    drafting.write_answer(root, answer)
    return 0 if answer.get("ok") else 4


# Where a missing provider key is given to Haskap.
KEY_HELP = ("Save each key in Settings > Model providers, or export it in this shell "
            "for a command-line run.")


# Returns: The task a run is for, as its helpers are given it: the ticket's id,
#   sha256 and text, else {"text": objective}, else {}.
def _accepted_task(args: argparse.Namespace) -> dict:
    if getattr(args, "ticket", None):
        with contextlib.suppress(OSError, ValueError):
            from harness.decide import ticket_doc

            text = Path(args.ticket).read_text(encoding="utf-8")
            parsed, _ = ticket_doc.parse(text)
            return {"ticket_id": parsed.id, "sha256": _file_sha256(args.ticket), "text": text}
    objective = getattr(args, "objective", "") or ""
    return {"text": objective} if objective else {}


# Returns: The credential names (best effort) of the provider routes a run's
#   version 4 team (or a resumed run's saved definition) names, plus paid web
#   search's key when paid search is allowed for it now; for a drafting call
#   (git-draft), the staged request's models; for a conversation
#   turn, its Task Planner chain's routes (or only its API
#   entries' when a plan is among them). A subscription route served by the
#   plan path keeps its key with the broker and is left out.
def _definition_key_names(args: argparse.Namespace, config) -> list[str]:
    from harness import providers

    names: set[str] = set()
    with contextlib.suppress(Exception):
        refs: list[str] = []
        if args.func is cmd_designer_draft:
            from harness.workflow import drafting

            staged = drafting.staged_dir(args.drafting_id) / drafting.REQUEST
            refs = [e["model"] for e in json.loads(staged.read_text(encoding="utf-8"))
                    .get("entries") or [] if isinstance(e, dict) and e.get("model")]
        for m in refs:
            a = providers.adapter_of(m)
            # A subscription route the plan path runs keeps its key with the
            # run's broker, outside the sandbox: the run is not given it.
            if a is not None and a.env and not (
                    a.route == providers.SUBSCRIPTION and not a.protocols):
                names.add(a.env)
    return sorted(names)


# Returns: The agents a conversation turn may call, with the chains they may
#   move along, as parameters.agents has them: the Task Planner (spec), or
#   Designer for a Designer conversation; {} for a conversation that recorded
#   none (it runs on the configuration's model).
def _planner_agents(args: argparse.Namespace) -> dict:
    from harness.agents import spec as spec_mod
    from harness.decide import spec_session

    out: dict = {}
    with contextlib.suppress(Exception):
        s = spec_session.load(Path(args.tickets_root), args.session_id)
        planner = spec_mod.planner_chain(s)
        # A Designer conversation's chain is Designer's (harness.workflow.designer).
        who = "designer" if s.designer else "spec"
        if planner:
            out[who] = {"profile": who, "parent": None, "chain": planner}
    return out


# Returns: A definition holding only _planner_agents() (and the Task Planner's
#   search parameters when it may search), for the plan broker's supervisor.
def _planner_definition(args: argparse.Namespace) -> dict:
    agents = _planner_agents(args)
    return {"version": workflow_def.CURRENT,
            "parameters": {"agents": agents,
                           # The Task Planner's web search this turn, when it may
                           # search: what the broker may grant for it.
                           **(_planner_search(args)[0] if "spec" in agents else {})}}


# Decides a conversation turn's web search out here, where the settings and
# earlier turns' records can be read (harness.research.planner_search).
# Returns: (the parameters its definition carries when the Task Planner may
#   search, else {}; the environment the sandboxed turn is handed: the
#   settings and the searches already used).
def _planner_search(args: argparse.Namespace) -> tuple[dict, dict]:
    from harness.research import planner_search
    from harness.runtime import search_settings

    env = {search_settings.ENV: search_settings.handoff()}
    params: dict = {}
    with contextlib.suppress(Exception):
        from harness.decide import spec_session

        s = spec_session.load(Path(args.tickets_root), args.session_id)
        record = planner_search.decide(s)
        if planner_search.allowed(record):
            params = planner_search.parameters(record)
        env[planner_search.SEARCHED_ENV] = str(planner_search.searched_before(
            Path((getattr(args, "_config", None) or _config_for(args)).runs_root), s))
    return params, env


# Returns: The names to strip from os.environ before any command is
#   dispatched: every registered credential name (credential_names()) and,
#   best effort, the configuration's own key names (an unreadable
#   configuration must not stop `harness audit`).
def _credential_names_for(args: argparse.Namespace) -> list[str]:
    names = set(credential_names())
    with contextlib.suppress(Exception):  # any unreadable config, see above
        names |= set(credential_env_names(
            load_config(args.config, mode=getattr(args, "mode", None))))
    return sorted(names)


# Returns: The argparse parser with every command and flag (separate from
#   main() so what the command line accepts can be checked without running
#   anything).
def build_parser() -> argparse.ArgumentParser:
    from harness import VERSION_LABEL, paths

    parser = argparse.ArgumentParser(prog="harness")
    parser.add_argument("--version", action="version", version=f"Haskap {VERSION_LABEL}")
    # Never the working directory's: Haskap started from anywhere reads the
    # checkout's configuration and keeps its tickets under the data root
    # (harness.paths.resolve). A path given here is relative to where the
    # command runs, as any command-line path is.
    parser.add_argument(
        "--config", default=str(paths.harness_root() / "config" / "pipeline.yaml"),
        metavar="PATH", help="the pipeline configuration (default: the checkout's "
                             "config/pipeline.yaml).")
    parser.add_argument(
        "--tickets-root", default=str(paths.resolve("tickets")), metavar="PATH",
        help="where tickets and spec sessions live (default: the data root's tickets/).")
    parser.add_argument(
        "--repo", default=None, metavar="PATH",
        help="repository to work on, overriding repo_path in the config. "
             "Validated at preflight and before any run.")
    parser.add_argument(
        "--test-command", default=None, metavar="CMD",
        help="how to run the target's suite, overriding test_command. "
             "Its runner is executed in the target at preflight.")
    parser.add_argument(
        "--mode", default=None, metavar="NAME",
        help="a budget overlay from config/modes/ (trial): it changes the "
             "allowance ceiling, stage ceilings and rounds, never a model, and "
             "containment, separation, approval and the gate are the same in "
             "every mode.")
    parser.add_argument(
        "--self", dest="self_target", action="store_true",
        help="allow this harness's own repository as the target. Required to "
             "work on the harness with the harness, so that doing so is a "
             "decision rather than a forgotten flag.")
    sub = parser.add_subparsers(dest="command", required=True)

    # The owner's sign-in for the browser UI.
    from harness.access import commands as access_commands

    access_commands.register(sub)

    # Install, start and set up Haskap on this computer (./setup.sh).
    from harness import setup_cli

    setup_cli.register(sub)

    # Each model's status per provider route.
    from harness.providers import check_command

    check_command.register(sub)

    # Agent profiles: apply the recommended setup, restore a backup.
    from harness.runtime import profile_defaults

    profile_defaults.register(sub)

    # Each subscription's plan tier and quota, read through metadata only.
    from harness.providers import usage_command

    usage_command.register(sub)

    from harness import install

    u = sub.add_parser("ui", help="serve the browser UI on 127.0.0.1, in this terminal "
                                  "(./setup.sh starts it in the background); prints a setup "
                                  "link to become the owner while no owner is enrolled",
                       description="Serve the browser UI on 127.0.0.1, in this terminal. While no "
                                   "owner is enrolled it prints a setup link: open it in a "
                                   "browser on this computer (or through an SSH tunnel) to "
                                   "set up the owner: a Gmail address, a Haskap password and "
                                   "a Gmail app password (so Haskap can send sign-in codes from "
                                   "that Gmail account), confirmed by a code emailed to that "
                                   "address. Afterwards every browser, on this "
                                   "computer, through an SSH tunnel or through the HTTPS "
                                   "gateway, signs in with the owner's email address, password "
                                   "and an emailed code. ./setup.sh does this for you.")
    u.add_argument("--port", type=int, default=install.default_port(),
                   help="default: the port ./setup.sh chose, else 8765")
    u.add_argument("--open", action="store_true", help="open a browser")
    u.add_argument("--sign-out-browsers", action="store_true",
                   help="sign out every browser before starting (as `harness access "
                        "sessions revoke --all`)")
    u.set_defaults(func=cmd_ui)

    sc = sub.add_parser("sandbox-check", help="show what agents could reach from inside "
                                               "the sandbox")
    sc.set_defaults(func=cmd_sandbox_check)

    wd = sub.add_parser("designer-draft", help=argparse.SUPPRESS)
    wd.add_argument("--drafting-id", required=True)
    wd.set_defaults(func=cmd_designer_draft, _greenfield_create=False)

    en = sub.add_parser("entries", help="the catalog's entries: list them with where they "
                                        "work, check their pinned sources, install one")
    en.add_argument("action", choices=("list", "check", "install"))
    en.add_argument("entry", nargs="?", default="",
                    help="install: the entry to install")
    en.set_defaults(func=cmd_entries)
    # `harness host`: workflows on the LangGraph host (harness.host.cli).
    from harness.host import cli as host_cli

    host_cli.add_parser(sub)
    return parser


# `harness entries`: list prints each listed entry with its pinned upstream (repository,
# version, licence), whether it is installed as pinned, and each connection on this
# computer as supported or why not; check verifies every entry's upstream copy is the pinned
# commit unchanged (and each fetched system_upstream/ copy too); install installs one exactly
# as pinned.
# Returns: 0, or 1 when a check fails or an install is refused; 2 for an unknown entry.
def cmd_entries(args: argparse.Namespace) -> int:
    from harness.entries import install, registry, support, upstream
    from harness.entries.manifest import CONNECTIONS
    from harness.runtime.toolchain_install import InstallError

    try:
        entries = registry.entries()
    except ValueError as exc:
        print(f"the catalog cannot be read: {exc}", file=sys.stderr)
        return 1
    if args.action == "list":
        for e in entries.values():
            m = e.manifest
            print(f"{m.id}: {m.name} -- {m.outcome}")
            print(f"  from {m.upstream.repo} {m.upstream.tag or m.upstream.commit[:12]} "
                  f"({m.upstream.licence})")
            print(f"  installed: {'yes' if install.installed(e) else 'no'}")
            for c in CONNECTIONS:
                why = support.refusal(m, c, "local")
                print(f"  {c}: {'supported' if not why else why}")
        return 0
    if args.action == "check":
        bad = 0
        for e in entries.values():
            why = e.source_refusal()
            print(f"{e.id}: {'unchanged at ' + e.manifest.upstream.commit[:12] if not why else why}")
            bad += bool(why)
        for line, ok in upstream.system_check(registry.root()):
            print(line)
            bad += not ok
        return 1 if bad else 0
    e = entries.get(args.entry)
    if e is None:
        print(f"no catalog entry {args.entry!r}", file=sys.stderr)
        return 2
    try:
        print(install.install(e))
    except InstallError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


# Loads this process's keys saved from Settings, Model providers; exported
# keys are moved in over them afterwards (harden_environment()).
def load_credentials() -> None:
    apply_saved_provider_keys()


# The harness command: parses argv; unless running `setup`, refuses an empty
# HASKAP_HOME while the checkout's folder holds the data and makes the data
# folder; installs the loopback-only socket guard in a local-only process;
# loads saved credentials; moves exported credentials out of os.environ;
# runs a SANDBOXED_COMMANDS command inside the sandbox (_enter_sandbox());
# otherwise dispatches to args.func.
# Returns: The exit status.
def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not getattr(args, "setup_command", ""):
        # Never on an empty folder named by HASKAP_HOME while this checkout's
        # holds the data (harness.runtime.root_move). Then the folder made
        # (0700) and found again if the checkout moved.
        from harness.runtime import root_move

        problem = root_move.startup_problem()
        if problem:
            print(problem, file=sys.stderr)
            return 1
        root_move.ensure_home()
    from harness.paths import local_only

    if local_only():
        # A demo, isolated development state or a stand-in: nothing in this
        # process may connect beyond loopback, whichever client tries.
        from harness.runtime import egress_guard

        egress_guard.install_socket_guard()
    # Before any command runs, and so before preflight's key check. Hardening
    # below moves exported keys in over the saved ones
    # (harness.runtime.provider_keys).
    load_credentials()
    note = moved_note(harden_environment(_credential_names_for(args)))
    if note:
        print(note)
    if args.func in SANDBOXED_COMMANDS:
        contained = _enter_sandbox(args, sys.argv[1:] if argv is None else list(argv))
        if contained is not None:
            return contained
    return args.func(args)


# Every command that runs a model agent or the target repository's code.
# They run only inside `harness.runtime.sandbox`; see its header comment for what
# that boundary is and is not. `ui` and `publish` are deliberately absent: they
# are the two processes that hold the GitHub token, and they run neither.
SANDBOXED_COMMANDS = frozenset({cmd_sandbox_check, cmd_designer_draft})
# Sandboxed commands that make no model call, and so get no provider key.
_KEYLESS = frozenset({cmd_sandbox_check})


# Runs a sandboxed command inside the sandbox, or lets an already-contained
# process go on. Inside: refuses (exit 7) when the agents' confinement probe
# fails or the sandbox leaks. Outside: refuses (7) when no sandbox can be made;
# otherwise fixes the run id, locates a resume's working copy (or checks a
# criterion check's staged directory), establishes the
# records the command may see (record_scope), makes the run's Python
# environment folder and builds the binds (only this run's record
# directories writable, its lineage read-only).
# Returns: None when this process is contained and should go on; else the exit
#   code of the command run in the sandbox (_supervise_in_sandbox()), or 2 or
#   7 for a refusal (recorded when the run id is known, except a resume whose
#   working copy is not found and a criterion check whose directory is refused).
def _enter_sandbox(args: argparse.Namespace, argv: list[str]) -> int | None:
    from harness.runtime import sandbox

    # A run's id is fixed before its sandbox exists: the sandbox mounts only
    # that run's record directories writable (sandbox.binds_for), and a refusal
    # below is recorded under it.
    run_id = None
    given = os.environ.get(sandbox.RUN_ID_ENV)      # set when this is the inside
    func = getattr(args, "func", None)
    if func is cmd_designer_draft:
        # A drafting call's own record, named by the UI that staged its request.
        run_id = given or args.drafting_id
    problems = sandbox.verify()
    if not problems:
        # Contained. Then the confinement every agent process gets, started
        # and checked from its own side (harness.runtime.confine_check.probe):
        # a run that cannot have it is refused here, before any agent.
        if func is cmd_sandbox_check:
            return None             # it reports the probe itself
        from harness.runtime import confine_check

        summary, refused = confine_check.probe()
        if refused:
            print("AGENT CONFINEMENT NOT AVAILABLE: refusing to run agents:", file=sys.stderr)
            for p in refused:
                print(f"  {p}", file=sys.stderr)
            return 7
        confine_check.LAST_PROBE = summary
        return None
    if os.environ.get(sandbox.MARKER) == "1":
        print("SANDBOX NOT CONTAINED: refusing to run agents:", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        return 7
    ok, why = sandbox.available()
    if not ok:
        print(f"cannot run agents without the sandbox: {why}", file=sys.stderr)
        print("  agents and the target's code would be able to read your GitHub token, "
              "SSH keys and keyring; see harness/runtime/sandbox.py", file=sys.stderr)
        if func is cmd_sandbox_check:
            from harness.runtime import confine_check

            for line in confine_check.platform_report():
                print(line)
        return 7
    # A greenfield project is made out here, for the command that would make
    # it (run, spec): the sandbox mounts that project and no other.
    config = _config_for(args)
    # A resume's working copy, found and verified out here where every place
    # it could be is readable (a moved folder, an earlier copy_root): the
    # sandbox binds that folder, and a resume whose copy is not found starts
    # nothing, before an approval is applied, so it is still there to use.
    resume_copy_env: dict[str, str] = {}
    extra_rw: list[Path] = []
    extra_ro: list[Path] = []
    # The config's own directory, read-only: the command inside loads it again
    # (pipeline.yaml, its agents file and modes/), which may lie outside the
    # working directory.
    # The runs a run continues, read-only: a resume's, or the run it starts
    # again from on a newer commit.
    from harness.record import lineage as runs

    lineage = sandbox.lineage(Path(config.runs_root),
                              str(getattr(args, "rebase_from", "") or ""))
    # A resume continues its tree, named by its first run.
    tree = runs.tree_root(config.runs_root, run_id or "",
                          "")
    # The saved records this command is for, decided out here where every one
    # can be read: its own ticket, conversation and attachments
    # (harness.runtime.record_scope). The tickets folder inside is a view of
    # those alone.
    from harness.runtime import record_scope

    try:
        scope = _record_scope_for(args, config, run_id, [d.name for d in lineage])
    except Exception as exc:  # noqa: BLE001 - nothing starts on records it cannot establish
        reason = f"the records this command is for could not be established: {exc}"
        print(f"not starting: {reason}", file=sys.stderr)
        return 2
    records = record_scope.View(scope)
    from harness.sources import library as source_library

    resume_copy_env = {**resume_copy_env, source_library.MOUNTS_ENV: source_library.handoff()}
    binds = sandbox.binds_for(config, harness_root=sandbox.HARNESS_ROOT,
                              tickets_root=Path(args.tickets_root), run_id=run_id,
                              extra_ro=[Path(args.config).resolve().parent, *extra_ro],
                              extra_rw=extra_rw,
                              read_runs=lineage, records=records,
                              own=[], delegation_root=tree)
    try:
        return _supervise_in_sandbox(args, config, func, run_id, binds, records, argv,
                                     resume_copy_env)
    finally:
        records.close()


# Returns: The allow-list of saved records for the command
#   (record_scope.build()): a run's ticket, a resume's recorded ticket where it
#   is now, a conversation's session (writable), or nothing else.
def _record_scope_for(args: argparse.Namespace, config, run_id: str | None,
                      lineage: list[str]):
    from harness.runtime import record_scope

    func = getattr(args, "func", None)
    tickets_root = Path(args.tickets_root)
    common = {"tickets_root": tickets_root, "runs_root": Path(config.runs_root),
              "run_id": run_id or "", "lineage": lineage}
    return record_scope.build(getattr(func, "__name__", "command").removeprefix("cmd_")
                              .replace("_", "-"), **common)


# The supervisor's part of _enter_sandbox(): for a resume, restores the old
# run's record permissions, prepares the runtimes' records of unanswered calls,
# applies --continue-on-plan or a budget approval once (compare-and-set on the
# paused run's record); refuses an --api-spending-limit that cannot be taken
# (_api_limit_refusal()); resolves the default team out here; hands in the run's
# own provider keys (never a publishing credential) and the settings the
# sandbox hides; starts browser sessions and the plan broker (refusing a team
# that cannot run on the accounts as they are now); then runs the same
# invocation inside the sandbox.
# Returns: The sandboxed command's exit code, or 2 for a refusal.
def _supervise_in_sandbox(args, config, func, run_id, binds, records, argv,
                          resume_copy_env) -> int:
    from harness.runtime import record_scope, sandbox

    # The command as it was invoked, before anything below adds to it (an
    # approval decided here, --continue-on-plan): what runs inside is that
    # same invocation with the additions, never a different program.
    called = list(argv)
    # Re-run exactly what was invoked when this process *is* the CLI call:
    # a wrapper script that sets things up before calling main() must run
    # again inside. A program calling main() with its own argv gets the CLI.
    # (An option added here, such as the approval --continue-on-plan decided,
    # goes into that same invocation: falling back to `-m harness.cli` would
    # lose the wrapper, and a resume continued from the terminal would run a
    # different program than the page's.)
    invoked = (_invoked_with(called, argv) if sys.argv[1:] == called
               else ["-m", "harness.cli", *argv])
    # The run's own provider keys, which hardening moved out of os.environ;
    # never a publishing credential (the sandbox unsets those regardless).
    from harness.runtime.credentials import secret_for
    # A drafting call is given the keys of the request's own API entries alone
    # (_definition_key_names), never the configuration's.
    keys = ({} if args.func in _KEYLESS or args.func is cmd_designer_draft else
            {n: v for n in credential_env_names(config) if (v := secret_for(n))})
    if args.func not in _KEYLESS:
        # A version 4 team, or a conversation's chosen model, can name a
        # provider route the base configuration does not: its key too.
        keys = {**keys, **{n: v for n in _definition_key_names(args, config)
                           if (v := secret_for(n))}}
    if keys:
        # The connection generation each key was read under, which the sandboxed
        # command cannot read: its requests carry it, so a key from before a
        # Disconnect is refused even once the connection is made again
        # (harness.runtime.switchgate). A resume is a new process: it read the
        # keys, and their generation, as they are now.
        from harness.runtime import credentials as _creds

        gens = _creds.generations_for(keys)
        if gens:
            keys = {**keys, _creds.GENERATIONS_ENV: json.dumps(gens, sort_keys=True)}
        # The region and account identifiers saved with each key (not secret),
        # which the sandboxed command cannot read: each applies to its own key
        # only, by fingerprint (harness.runtime.provider_keys.SETTINGS_ENV).
        from harness.runtime import provider_keys as _pk

        handed = _pk.handoff(keys)
        if handed:
            keys = {**keys, _pk.SETTINGS_ENV: handed}
    # The task token usage limit (Settings → Execution,
    # harness.runtime.token_settings) and each agent's Context management
    # (harness.runtime.context_strategy), which the sandbox hides: handed to
    # every sandboxed command that may make a model request.
    from harness.runtime import agent_profiles as _agent_profiles
    from harness.runtime import context_strategy as _ctx_settings
    from harness.runtime import token_settings as _tok_settings

    keys = {**keys, _tok_settings.ENV: _tok_settings.handoff(),
            _ctx_settings.ENV: _ctx_settings.handoff(),
            _agent_profiles.SPREAD_REVIEWERS_ENV: _agent_profiles.spread_reviewers_handoff()}
    if run_id:
        keys = {**keys, sandbox.RUN_ID_ENV: run_id, **resume_copy_env}
    services = None
    if func is cmd_designer_draft:
        # A Designer drafting call: as a git-draft call, its request staged by the UI in
        # the data folder's designer-drafting directory (harness.workflow.drafting) and
        # handed into its own run directory; its subscription entries served by a broker.
        from harness.subscription import broker as plan_broker
        from harness.workflow import drafting

        own = Path(config.runs_root) / str(run_id)
        why, request = drafting.hand_in(str(run_id), own)
        if why:
            print(f"not drafting: {why}", file=sys.stderr)
            return 2
        plan_env, refusal, plan_start = plan_broker.supervise(
            drafting.definition_for(request), config, Path(args.config).resolve())
        if refusal:
            drafting.write_answer(own, {"ok": False, "kind": "no_model",
                                        "error": refusal[:300]})
            print(f"not drafting: {refusal}", file=sys.stderr)
            return 2
        keys = {**keys, **plan_env}

        # Starts the Designer drafting call's broker in private_tmp.
        # Returns: ({} (no extra environment), the broker's stop function).
        def services(private_tmp: Path):
            started = plan_start(private_tmp, [*binds.writable, *records.readable_roots()])
            return {}, started.stop
    if args.func not in _KEYLESS:
        # Every provider request the sandboxed command makes is sent under a
        # lease on its connection's switch, read by this supervisor for it
        # (harness.runtime.switchgate): never a copy older than the switch.
        from harness.runtime import switchgate

        services = switchgate.with_service(services)
    # Where Haskap's folder is now when it was moved since a record named it: the
    # sandbox cannot read its root marker (harness.runtime.storage.current_path).
    from harness.runtime import storage

    keys = {**keys, **storage.moves_env()}
    # The record service (harness.runtime.record_scope): the command's
    # allow-list, and the supervisor's half of its view of the tickets folder
    # (and, for a conversation turn, its project context from these run folders).
    services = record_scope.with_service(records, services, roots=[
        ("live", Path(config.runs_root)), ("archive", Path(config.resolved_archive_root))])
    code = sandbox.run_supervised([sys.executable, *invoked], binds, env_extra=keys,
                                  services=services)
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
