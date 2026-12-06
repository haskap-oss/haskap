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
import contextlib
import json
import os
import sys
from pathlib import Path
from typing import NoReturn

from harness.checks import repo_target
from harness.config import load_config
from harness.decide import ticket_doc
from harness.lifecycle import (
    rounds_started,
    stage_of,
)
from harness.pipeline import (
    TicketOutcome,
    conclude,
)
from harness.record import events, reclaim
from harness.record.audit import AuditLog
from harness.record.budget import find_budget_error
from harness.record.statuses import AGENT_RUN_FAILURES
from harness.runtime import (
    greenfield,
    repo_copy,
)
from harness.runtime.credentials import (
    apply_saved_provider_keys,
    credential_env_names,
    credential_names,
    harden_environment,
    moved_note,
)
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


MAX_REQUEST_LIMIT = 10000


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


# Decides what to work on: --repo, --self, or neither (a new project created
# under the project root and treated as any other target). The default
# repo_path "." is never used as a target by accident.
# Inputs: create False (preflight) names the project root without creating
#   anything.
# Returns: The project's path, or None when the operator named a target.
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


# Returns: The credential names (best effort) of the provider routes a run's
#   version 4 team (or a resumed run's saved definition) names, plus paid web
#   search's key when paid search is allowed for it now; for a conversation
#   turn, its Haskap chain's routes (or only its API
#   entries' when a plan is among them). A subscription route served by the
#   plan path keeps its key with the broker and is left out.
def _definition_key_names(args: argparse.Namespace, config) -> list[str]:
    from harness import providers

    names: set[str] = set()
    with contextlib.suppress(Exception):
        refs: list[str] = []
        for m in refs:
            a = providers.adapter_of(m)
            # A subscription route the plan path runs keeps its key with the
            # run's broker, outside the sandbox: the run is not given it.
            if a is not None and a.env and not (
                    a.route == providers.SUBSCRIPTION and not a.protocols):
                names.add(a.env)
    return sorted(names)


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

    en = sub.add_parser("entries", help="the catalog's entries: list them with where they "
                                        "work, check their pinned sources, install one")
    en.add_argument("action", choices=("list", "check", "install", "leftovers", "remove"))
    en.add_argument("entry", nargs="?", default="",
                    help="install: the entry to install; remove: the leftover installation "
                         "of an entry the catalog no longer has")
    en.set_defaults(func=cmd_entries)
    # `harness host`: workflows on the LangGraph host (harness.host.cli).
    from harness.host import cli as host_cli

    host_cli.add_parser(sub)
    # `harness machines`: this PC and the machines steps can run on (harness.machines.cli).
    from harness.machines import cli as machines_cli

    machines_cli.add_parser(sub)
    return parser


# `harness entries`: list prints each listed entry with its pinned upstream (repository,
# version, licence), its area (main, contrib or non-free: harness.entries.areas), whether it
# is installed as pinned, and each connection on this
# computer as supported or why not; check verifies every entry's upstream copy is the pinned
# commit unchanged (and each fetched system_upstream/ copy too); install installs one exactly
# as pinned; leftovers lists what is left installed of entries the catalog no longer has, and
# remove removes one of those (harness.entries.leftovers).
# Returns: 0, or 1 when a check fails or an install is refused; 2 for an unknown entry.
def cmd_entries(args: argparse.Namespace) -> int:
    from harness.entries import areas, install, registry, support, upstream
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
                  f"({areas.licence_line(m)})")
            # Its area, by Debian's model (harness.entries.areas): main, contrib or non-free.
            print(f"  area: {areas.area(m)}")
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
    if args.action in ("leftovers", "remove"):
        # What is left installed of entries the catalog no longer has (harness.entries.leftovers).
        from harness.entries import leftovers

        if args.action == "leftovers":
            for x in leftovers.found():
                print(f"{x['id']}: {x['name']}, {x['bytes'] / 1e6:.0f} MB at {x['path']}")
                print(f"  {x['why']} Remove it: harness entries remove {x['id']}")
            return 0
        try:
            print(f"removed {leftovers.remove(args.entry)}")
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"it could not be removed: {exc}", file=sys.stderr)
            return 1
        return 0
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


# Loads this process's keys saved from Settings, Models; exported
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
SANDBOXED_COMMANDS = frozenset({cmd_sandbox_check})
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
    func = getattr(args, "func", None)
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
#   (record_scope.build()): its runs and their lineage, no ticket.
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
    keys = ({} if args.func in _KEYLESS else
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
    from harness.runtime import request_limit as _req_limit
    from harness.runtime import token_settings as _tok_settings

    keys = {**keys, _tok_settings.ENV: _tok_settings.handoff(),
            # The model requests one run of an entry may make, as the person chose
            # (harness.runtime.request_limit).
            _req_limit.ENV: _req_limit.handoff(),
            _ctx_settings.ENV: _ctx_settings.handoff(),
            _agent_profiles.SPREAD_REVIEWERS_ENV: _agent_profiles.spread_reviewers_handoff()}
    if run_id:
        keys = {**keys, sandbox.RUN_ID_ENV: run_id, **resume_copy_env}
    services = None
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
    # allow-list, and the supervisor's half of its view of the tickets folder.
    services = record_scope.with_service(records, services)
    code = sandbox.run_supervised([sys.executable, *invoked], binds, env_extra=keys,
                                  services=services)
    return code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
