# harness/host/cli.py
# Purpose: `harness host`: runs a host workflow on this computer through the LangGraph host
#   (harness.host.graph) with the services a run's supervisor gives its entries (Haskap's
#   model proxy with the run's budget ledger, the entry broker that starts each entry in
#   its own jail), and pauses, resumes, checks, imports and exports workflows.
# Used by: harness.cli (the `host` subcommand), tests/host.
#
#   harness host run <workflow> --repo PATH --model ROUTE/MODEL [--second-model ROUTE/MODEL]
#       [--max-usd N] [--machine NAME]
#       [--test-command CMD] [--fail-to-pass ID]... [--protected PATH]... [--reviewer R/M]...
#   harness host resume <run id> [--decision approve|revise|reject --note TEXT] [--max-usd N]
#       [--machine NAME|local]
#   harness host back <run id> --step ID [--visit N] [--note TEXT] [--model ROUTE/MODEL]
#                     [--take try1|try2]
#       [--run-id ID]
#   harness host estimate <workflow> --model ROUTE/MODEL [--basis runs|tests]
#   harness host explain <run id> [--level short|detailed|beginner]
#   harness host pause <run id>          harness host status <run id>
#   harness host list                    harness host machines
#   harness host check <workflow>
#   harness host import <spec> [-o out]  harness host export <workflow> [-o out] [--json]
#   harness host publish <run id> status|push|open_pr|mark_ready|merge [--branch B] [--ready]
#       [--title T --body-file F] [--method M] [--accept-stale-base SHA]
#       [--acknowledge-unknown WHAT]... [--delete-branch]
#
# <workflow> is a host workflow (JSON) or an Agent Spec document (YAML or JSON, converted
# first by harness.host.agentspec). A run is
# kept in its own folder under the host runs folder (beside the runs folder): audit.jsonl,
# proxy.jsonl and host/ (the workflow as run, the checkpoint, the journal, the working copy,
# each node's folders, status.json; harness.host.runs lists them). The person's repository
# is read (cloned) and written only by an approved change's branch (harness.host.apply);
# publishing that branch to GitHub is each step the person's own (harness.host.publish).
# A run whose steps use a subscription plan is refused before anything starts when that
# plan cannot run now (plan_refusals: the checks a plan session makes when it opens); its
# plan sessions then run in this process (the credentials never leave it), with the switch,
# policy and disconnection checks every plan session makes
# (harness.subscription.broker.Session). A machine a run names (--machine,
# a node's "machine", or --machine on resume, which moves the steps still to run) must be one
# that can take entries now (machine_refusal), or nothing starts.

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from harness.host import workflow as hw
from harness.host.run_files import RUN_FILE
from harness.platform import native
from harness.runtime import file_lock

# What a host run records as its in-run behaviours (run_start's features): its own marker.
HOST_FEATURES = ("host/1",)


# Adds the `host` subcommand to the harness parser's subparsers.
def add_parser(sub) -> None:
    h = sub.add_parser("host", help="run a workflow on the LangGraph host, or import and "
                                    "export host workflows")
    a = h.add_subparsers(dest="host_action", required=True)
    r = a.add_parser("run", help="run a host workflow on this computer")
    r.add_argument("workflow", help="a host workflow or an Agent Spec")
    r.add_argument("--repo", default="", help="the repository the run works on (cloned; "
                                              "never written)")
    r.add_argument("--model", required=True, help="route/model the entries' requests use")
    r.add_argument("--max-usd", type=float, default=5.0,
                   help="the run's budget ceiling in USD (default 5)")
    r.add_argument("--max-searches", type=int, default=0, metavar="N",
                   help="the most web searches its entries may make in all (default: no "
                        "limit; every search is recorded)")
    r.add_argument("--max-fetches", type=int, default=0, metavar="N",
                   help="the most web pages its entries may have Haskap open in all "
                        "(default: no limit; every page is recorded)")
    r.add_argument("--no-search", action="store_true",
                   help="its entries get no web search and no web pages from Haskap (a host "
                        "agent is then offered neither tool; an entry that needs search "
                        "is refused)")
    r.add_argument("--max-pages", type=int, default=0, metavar="N",
                   help="the most pages its entries' browsers may visit in all (default 20); "
                        "the run stops at the next one")
    r.add_argument("--max-web", type=int, default=0, metavar="N",
                   help="the most public-web connections each entry that reads web pages "
                        "itself may make (default 100, or what the entry says its runs "
                        "need); the run stops at the next one")
    r.add_argument("--goal", default="", help="what the run is for, for its records")
    r.add_argument("--second-model", default="", metavar="ROUTE/MODEL",
                   help="a second connection's route/model, for the entry steps that take "
                        "two (Ralph Orchestrator: its second reviewer runs on it, so the "
                        "reviewers come from two model families); its requests count on the "
                        "same budget")
    r.add_argument("--machine", default="",
                   help="a machine (Settings, Machines) to run its entry steps on; default "
                        "this computer")
    r.add_argument("--run-id", default="")
    r.add_argument("--runs-root", default="", help="where host runs are kept")
    r.add_argument("--host-agent", default=hw.DEFAULT_HOST_AGENT,
                   help="the host agent an Agent Spec's agent steps run as")
    r.add_argument("--test-command", default="",
                   help="the test command Haskap's checks run on a code change")
    r.add_argument("--fail-to-pass", action="append", default=[], metavar="TEST_ID",
                   help="a test that must fail on the base and pass on the change")
    r.add_argument("--protected", action="append", default=[], metavar="PATH",
                   help="a file, a folder or a pattern (tests/**, *.lock) the change must not touch")
    r.add_argument("--reviewer", action="append", default=[], metavar="ROUTE/MODEL",
                   help="an independent reviewer of the run's results (a code change or "
                        "any other); only one of another family than their authors reviews "
                        "them")
    r.add_argument("--modifiers", default="", metavar="JSON|@FILE",
                   help="how this run goes, never stored in the workflow: a JSON list of "
                        "{kind, step, settings} (harness.host.modifiers), or @file holding one")
    r.add_argument("--run-keys", default="", metavar="NAME,...",
                   help="the names of the keys for runs (Settings, Machines & keys) given to this "
                        "run: in its working folder's .env while it runs, their services' "
                        "addresses reachable by its steps (harness.runtime.run_keys)")
    r.add_argument("--live", action="store_true",
                   help="Haskap's window looks at what came of each step before the next one "
                        "starts, and may change the plan")
    r.add_argument("--modifiers-by", choices=("haskap", "person"), default="haskap",
                   help="who attached the modifiers (Haskap, from your answers, or you)")
    r.add_argument("--may-change-nothing", action="store_true",
                   help="the run may find nothing to change (a scheduled check): with no change "
                        "made, its last decision is about its results")
    r.add_argument("--kept-for", default="", metavar="NAME",
                   help="the project whose kept things its entries are given, for a run with no "
                        "--repo (a scheduled job: harness.entries.project_names)")
    r.add_argument("--asked", default=None, metavar="FILE",
                   help="a JSON file {step: its task} of the tasks that are the person's own words "
                        "(harness.host.asked; default: every step's, as the workflow given here is yours)")
    r.add_argument("--start-ref", default="", metavar="SHA",
                   help="the commit of --repo the working copy starts from (default its "
                        "checked-out commit): a follow-up round starts from the change it fixes")
    r.add_argument("--follow-up", default="", metavar="JSON",
                   help="the pull request a follow-up round fixes ({run_id, repo, branch, "
                        "number, url, head_sha, base_branch}; harness.host.publish)")
    sr = a.add_parser("steer", help="write a note into a running step's next model request")
    sr.add_argument("run_id")
    sr.add_argument("--text", required=True)
    sr.add_argument("--step", default="", help="the step it is for (default: the one running)")
    sr.add_argument("--by", choices=("person", "haskap"), default="person")
    sr.add_argument("--runs-root", default="")
    hd = a.add_parser("hold", help="hold one step of a running host run, or let it go on")
    hd.add_argument("run_id")
    hd.add_argument("--step", required=True)
    hd.add_argument("--off", action="store_true", help="let it go on")
    hd.add_argument("--runs-root", default="")
    s = a.add_parser("resume", help="resume a paused or waiting host run")
    s.add_argument("run_id")
    s.add_argument("--machine", default=None,
                   help="the machine (Settings, Machines) its steps still to run go to, or "
                        "'local' for this computer; default where it ran")
    s.add_argument("--decision", choices=("approve", "revise", "reject"), default=None)
    s.add_argument("--note", default="")
    s.add_argument("--max-usd", type=float, default=None,
                   help="the run's new allowance in USD (to resume a run paused at it)")
    s.add_argument("--runs-root", default="")
    bk = a.add_parser("back", help="go back to a step of a run that is not working, and try "
                                   "another way from there, in a new run")
    bk.add_argument("run_id")
    bk.add_argument("--step", required=True, help="the step, by its id")
    bk.add_argument("--visit", type=int, default=0,
                    help="which time, for a step that ran more than once; default the last")
    bk.add_argument("--note", default="", help="what it is to do another way")
    bk.add_argument("--model", default="", metavar="ROUTE/MODEL",
                    help="another model for that step")
    bk.add_argument("--take", default="", choices=("", "try1", "try2"),
                    help="for a step two agents tried: go on with this attempt's work instead")
    bk.add_argument("--run-id", dest="new_id", default="", help="the new run's id")
    bk.add_argument("--runs-root", default="")
    li = a.add_parser("list", help="list the host runs and their states")
    li.add_argument("--runs-root", default="")
    a.add_parser("machines", help="list the machines and whether entries can run there")
    p = a.add_parser("pause", help="ask a running host run to pause before its next node")
    p.add_argument("run_id")
    p.add_argument("--runs-root", default="")
    st = a.add_parser("status", help="print a host run's status")
    st.add_argument("run_id")
    st.add_argument("--runs-root", default="")
    ap = a.add_parser("approve-action", help="answer a running host run's browser, stopped "
                                             "before a login, a payment or a purchase")
    ap.add_argument("run_id", help="a host run's id, or the folder of another run waiting")
    ap.add_argument("--decision", choices=("approve", "decline"), required=True)
    ap.add_argument("--id", default="", help="the approval asked for (default: the one waiting)")
    ap.add_argument("--runs-root", default="")
    aq = a.add_parser("answer", help="answer a question a running host run's entry asked you "
                                     "(the run is held until you do)")
    aq.add_argument("run_id", help="a host run's id, or the folder of another run waiting")
    aq.add_argument("--id", default="", help="the question (default: the one waiting, when "
                                             "only one does)")
    aq.add_argument("--choice", type=int, default=None,
                    help="the number of the choice you take, counting from 1")
    aq.add_argument("--text", default="", help="your answer in your own words (with --choice, "
                                               "a note sent with it)")
    aq.add_argument("--runs-root", default="")
    pb = a.add_parser("publish", help="publish a host run's approved change to GitHub, one "
                                      "step at a time (each only when you ask for it)")
    pb.add_argument("run_id")
    pb.add_argument("step", choices=("status", "push", "open_pr", "mark_ready", "merge"),
                    help="status (what can be done), push the approved branch, open a pull "
                         "request, mark it ready for review, or merge it")
    pb.add_argument("--branch", default="", help="the head branch (default haskap/<run id>)")
    pb.add_argument("--ready", action="store_true",
                    help="open the pull request ready for review, not as a draft")
    pb.add_argument("--title", default="", help="the pull request's title (default: drafted "
                                                "from the run's records)")
    pb.add_argument("--body-file", default="", help="a file holding the pull request's "
                                                    "description (default: drafted)")
    pb.add_argument("--method", choices=("merge", "squash", "rebase"), default="",
                    help="the merge method")
    pb.add_argument("--accept-stale-base", default="", metavar="SHA",
                    help="publish against this head of the base branch, which moved past the "
                         "base Haskap's checks ran on")
    pb.add_argument("--acknowledge-unknown", action="append", default=[],
                    choices=("required_checks", "required_reviews", "protection"),
                    help="a merge precondition GitHub does not show, accepted as unknown")
    pb.add_argument("--delete-branch", action="store_true",
                    help="delete the head branch after the merge")
    pb.add_argument("--runs-root", default="")
    es = a.add_parser("estimate", help="estimate a workflow's model requests (and cost) from "
                                       "your past runs, else Haskap's tests")
    es.add_argument("workflow")
    es.add_argument("--model", required=True, help="route/model its steps would use")
    es.add_argument("--basis", choices=("runs", "tests"), default=None,
                    help="your runs first (then Haskap's tests), or Haskap's tests only; "
                         "default: Settings")
    es.add_argument("--runs-root", default="")
    es.add_argument("--host-agent", default=hw.DEFAULT_HOST_AGENT)
    ex = a.add_parser("explain", help="explain why a stopped host run needs you, on a small "
                                      "model of its connection and on its budget")
    ex.add_argument("run_id")
    ex.add_argument("--level", choices=("short", "detailed", "beginner"), default=None,
                    help="default: Settings")
    ex.add_argument("--runs-root", default="")
    c = a.add_parser("check", help="check a workflow; print it as a host workflow")
    c.add_argument("workflow")
    c.add_argument("--host-agent", default=hw.DEFAULT_HOST_AGENT)
    i = a.add_parser("import", help="import an Open Agent Spec document")
    i.add_argument("spec")
    i.add_argument("--host-agent", default=hw.DEFAULT_HOST_AGENT)
    i.add_argument("-o", "--output", default="")
    e = a.add_parser("export", help="export a host workflow as Open Agent Spec")
    e.add_argument("workflow")
    e.add_argument("--json", action="store_true", help="JSON instead of YAML")
    e.add_argument("-o", "--output", default="")
    h.set_defaults(func=cmd_host)


# Returns: The host workflow in the file at path, whatever it is (see the header), and the
#   notes of its conversion.
# Errors: hw.HostWorkflowError when it cannot be read, converted or checked.
def load_any(path: Path, host_agent: str = hw.DEFAULT_HOST_AGENT
             ) -> tuple[hw.HostWorkflow, list[str]]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise hw.HostWorkflowError([f"{path} cannot be read: {exc}"]) from exc
    try:
        doc = native.yaml(text)
    except native.yaml_error() as exc:
        raise hw.HostWorkflowError([f"{path} is not JSON or YAML: {exc}"]) from exc
    if not isinstance(doc, dict):
        raise hw.HostWorkflowError([f"{path} does not hold a workflow"])
    if doc.get("component_type"):
        # (Loaded for such a file alone: it brings 100 modules, 12 MB a run would hold.)
        from harness.host import agentspec

        data, notes = agentspec.import_text(text, host_agent=host_agent)
    elif doc.get("format") == hw.FORMAT:
        data, notes = doc, []
    else:
        raise hw.HostWorkflowError([(f"{path} is not a host workflow or an Agent Spec document: "
                                     "make one with New workflow, or export a saved workflow "
                                     "with `harness host export`")])
    return hw.parse(data), notes


# Returns: The folder host runs are kept in: runs_root when given, else "host-runs" beside
#   this data folder's runs folder.
def runs_root(given: str = "") -> Path:
    if given:
        return Path(given).expanduser().resolve()
    from harness.paths import resolve

    return Path(resolve("runs")).parent / "host-runs"


# Makes the run's working copy of repo at dest: a clone of a Git repository (its
# committed state), else a copy of the folder without what every step of the run could
# otherwise read of a person's secrets: the files that look like secrets (the gate's
# secret_paths: dotenv files, keys, certificates, credentials, .ssh and .aws), the credential
# paths Haskap keeps out of every jail (sandbox.secret_paths: the GitHub token, saved keys and
# sign-ins, SSH, gh, keyrings), and Haskap's own data, settings, state and cache folders when
# they sit inside the folder. The repository itself is only read.
# Returns: The relative paths left out of a folder's copy, sorted ([] for a clone).
def working_copy(repo: Path, dest: Path) -> list[str]:
    repo = Path(repo).resolve()
    if not repo.is_dir():
        raise ValueError(f"{repo} is not a folder")
    if (repo / ".git").exists():
        from harness.runtime.run_env import subprocess_env

        subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "clone", "--quiet",
                        "--no-hardlinks", "--", str(repo), str(dest)],
                       check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=subprocess_env(harness_tools=False))
        borrowed = dest / ".git" / "objects" / "info" / "alternates"
        if borrowed.exists():
            # (The repository borrows objects from another: the copy gets them all, since its steps and Haskap's
            # git there read nothing outside it.)
            subprocess.run(["git", "-C", str(dest), "-c", "core.hooksPath=/dev/null", "repack", "-a", "-d", "-q"],
                           check=True, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           env=subprocess_env(harness_tools=False))
            borrowed.unlink()
        return []
    from harness import paths
    from harness.checks.gate import denylisted_paths
    from harness.host.checks import gate_config
    from harness.runtime import sandbox

    patterns = gate_config().secret_paths
    places = [paths.data_dir(), paths.config_dir(), paths.state_dir(), paths.cache_dir(),
              *([paths.default_home()] if paths.default_home() is not None else []),
              *sandbox.secret_paths()]
    kept_out = {os.path.realpath(p) for p in places} | {os.path.abspath(p) for p in places}
    left: list[str] = []

    # Names in folder that are one of Haskap's places or a credential path (a folder left out
    # whole), or a file or link whose path matches a secret pattern (a link is judged by its
    # own name; what is beneath a folder is judged file by file).
    def secret_like(folder: str, names: list[str]) -> set[str]:
        rel = Path(folder).relative_to(repo)
        out = set()
        for n in names:
            full = os.path.join(folder, n)
            own = full in kept_out or (not os.path.islink(full)
                                       and os.path.realpath(full) in kept_out)
            if own or ((os.path.islink(full) or not os.path.isdir(full))
                       and denylisted_paths([(rel / n).as_posix()], patterns)):
                out.add(n)
                left.append((rel / n).as_posix())
        return out

    shutil.copytree(repo, dest, symlinks=True, ignore=secret_like)
    return sorted(left)


# Returns: Why each subscription plan the workflow's steps, its reviewers or the run's
#   model use cannot run now, as a plan session would find it
#   (harness.subscription.broker._route_refusal: a provider rule, the plan's runtime not
#   installed, its sign-in) and as the connections stand (not connected, turned off,
#   restricted); [] when every one can.
def plan_refusals(wf: hw.HostWorkflow, settings: dict) -> list[str]:
    from harness.providers import chain
    from harness.subscription import broker as plan_broker

    models = {settings["model"], *(settings.get("reviewers") or ()),
              *([settings["second_model"]] if settings.get("second_model") else [])}
    for n in wf.nodes:
        if n.type in ("entry", "agent", "extracted") and n.model:
            models.add(n.model)
        if n.type == "check":
            models.update(n.reviewers)
    routes = sorted({m.split("/", 1)[0] for m in models
                     if chain.kind_of(m.split("/", 1)[0]) == "subscription"})
    if not routes:
        return []
    snap = chain.snapshot(routes)
    out = []
    for r in routes:
        why = plan_broker._route_refusal(r)
        row = snap.get(r) or {}
        if not why and row.get("state") not in ("ready", "limited"):
            why = str(row.get("reason") or f"{r} is {row.get('state') or 'not connected'}")
        if why:
            out.append(f"{r}: {why}")
    return out


# Returns: The machines (Settings, Machines): [{"id", "label", "ready", "why"}]: this PC's own
#   Incus when it has one, then each machine added, ready when its last check found its Incus
#   answering (harness.machines.placement.problem); [] when none can be read.
def machines() -> list[dict]:
    try:
        from harness.machines import incus, placement, registry

        added = registry.load()
    except Exception:  # noqa: BLE001 - unreadable settings: no machine is offered
        return []
    out = []
    if incus.local_socket() is not None:
        out.append({"id": registry.LOCAL_ID, "label": "This PC (Incus)", "ready": True,
                    "why": ""})
    for m in added:
        why = placement.problem(str(m.get("id") or ""))
        out.append({"id": str(m.get("id") or ""), "label": str(m.get("label") or ""),
                    "ready": not why, "why": why})
    return out


# Returns: Why machine ``name`` (its id or label) cannot take a run's entries now, or "".
def machine_refusal(name: str) -> str:
    found = [m for m in machines() if m["id"] == name] or [
        m for m in machines() if m["label"].casefold() == str(name).casefold()]
    if not found:
        return f"no machine is named {name!r} (Settings, Machines)"
    if len(found) > 1:
        return f"more than one machine is named {name!r}: name it by its id"
    return f"{name}: {found[0]['why']}" if found[0]["why"] else ""


# Returns: Modifier ``x`` (as a run keeps it) moved to machine ``target`` ("" for this computer)
#   when it places a step on a machine, else ``x``.
def _moved(x: dict, target: str) -> dict:
    if x.get("kind") != "machine" or not x.get("step"):
        return x
    from harness.host import modifiers

    s = {**(x.get("settings") or {}), "machine": target or "local"}
    if not target:
        s["needs"] = None
    return {**x, "settings": s, "words": modifiers.KINDS["machine"].words(s)}


# Returns: Why the machines a run would use cannot take its entries now: ``machine`` (the run's,
#   "" for this computer) and every node's own; [] when every one can.
def machine_refusals(wf: hw.HostWorkflow, machine: str) -> list[str]:
    named = {machine} if machine else set()
    named |= {n.machine for n in wf.nodes
              if getattr(n, "machine", None) not in (None, "", "local")}
    return [w for w in (machine_refusal(m) for m in sorted(named)) if w]


# Returns: The subscription accounts the run starts with, by plan route (non-secret
#   identifiers, recorded for the run's checks).
def plan_accounts(wf: hw.HostWorkflow, settings: dict) -> dict:
    out = {}
    models = {settings["model"], *(settings.get("reviewers") or ()),
              str(settings.get("second_model") or "")} | {
        getattr(n, "model", "") for n in wf.nodes} | {
        m for n in wf.nodes if n.type == "check" for m in n.reviewers}
    if any(m.startswith("claude-code/") for m in models):
        from harness.subscription import claude_signin

        with contextlib.suppress(Exception):
            out["claude-code"] = str((claude_signin.account() or {}).get("org") or "")
    return out


# The services a host run's entries need, for as long as it drives: the model proxy with a
# budget ledger (carrying what earlier sessions of the run spent) installed for the run, and
# the entry broker, its socket named in the environment.
# Yields: The started proxy.
@contextlib.contextmanager
def services(run_dir: Path, run_id: str, root: Path, max_usd: float, max_searches: int = 0,
             max_fetches: int = 0, max_pages: int = 0, max_web: int = 0, search: bool = True):
    from harness.entries import broker
    from harness.host import run_files
    from harness.record.budget import Ledger
    from harness.runtime import proxy

    ledger = Ledger(run_usd_ceiling=float(max_usd))
    prior = run_files.read_json(run_dir / run_files.HOST_DIR / "ledger.json")
    if isinstance(prior, dict):
        ledger.carry(prior)
    from harness.runtime import socket_path

    sock_dir = Path(tempfile.mkdtemp(prefix="hxh-", dir=socket_path.SHORT_DIR))
    # The run's folder: each entry's folders are under host/, and the kernel-level exec
    # check's record (harness.runtime.execve_guard) is beside the run's risk-check record.
    writable = [run_dir]
    with proxy.egress(runs_root=root, run_id=run_id, ledger=ledger) as p:
        # The run's searches have no limit unless it was started with one (--max-searches);
        # every search its entries make (Haskap's search service and a provider's own) is
        # recorded. Its page-fetch limit, for every page they have Haskap open
        # (harness.entries.search_service), less what earlier sessions of the run used.
        from harness.entries import search_service

        limit = search_service.run_limit(max_searches or None)
        if limit is not None:
            done = sum(int(r.get("searches") or (1 if r.get("status") == "searched" else 0))
                       for r in search_service.searches(run_dir))
            p.state.search_limit = max(0, limit - done)
        fetched = sum(1 for r in search_service.searches(run_dir)
                      if r.get("kind") == "fetch" and r.get("status") in ("fetched", "failed"))
        limit = search_service.run_limit(max_fetches or None)
        if limit is not None:
            p.state.fetch_limit = max(0, limit - fetched)
        # Search turned off for the run (--no-search): no entry is given a grant for
        # Haskap's search or fetch (harness.entries.run).
        p.state.search_off = not search
        # The run's page-visit limit for its entries' browsers (harness.runtime.browser_relay):
        # each entry run is given what is left of it, counted from the run's browser record.
        from harness.runtime import browser_relay

        p.state.page_limit = max(0, min(max_pages or browser_relay.PAGE_LIMIT,
                                        browser_relay.MAX_PAGE_LIMIT))
        # The public-web connections each entry that reads web pages itself may make
        # (0: not set, so each entry's own number, harness.entries.run.run_entry).
        from harness.entries import run as entry_run

        p.state.web_limit = max(0, min(max_web, entry_run.MAX_WEB_LIMIT))
        b = broker.Broker(sock_dir / broker.SOCKET_NAME, private_tmp=Path(socket_path.SHORT_DIR),
                          writable=writable).start()
        old = os.environ.get(broker.SOCKET_ENV)
        os.environ[broker.SOCKET_ENV] = str(b.path)
        try:
            yield p
        finally:
            b.stop()
            if old is None:
                os.environ.pop(broker.SOCKET_ENV, None)
            else:
                os.environ[broker.SOCKET_ENV] = old
            file_lock.rmtree(sock_dir, ignore_errors=True)


# Returns: The Host of a run folder's saved settings (host/run.json) with proxy and the
#   run's audit log.
def _host(run_dir: Path, settings: dict, wf: hw.HostWorkflow, proxy, audit):
    from harness.entries import project_names
    from harness.host import graph

    ws = settings.get("workspace")
    repo = settings.get("repo")
    # (Whose commits its entries' own git makes, for those that push: the person's in that project.)
    from harness.github import person

    person.work_on(repo)
    run = graph.HostRun(run_dir=run_dir, run_id=settings["run_id"], workflow=wf,
                        route=settings["model"].split("/", 1)[0], model=settings["model"],
                        record=audit.record, disk=getattr(audit, "disk", None), proxy=proxy,
                        workspace=Path(ws) if ws else None, goal=settings.get("goal", ""),
                        repo=Path(repo) if repo else None,
                        project=str(settings.get("project") or project_names.of(repo)), base=str(settings.get("base") or ""),
                        asked=settings.get("asked") or {},
                        tests=str(settings.get("test_command") or ""),
                        fail_to_pass=tuple(settings.get("fail_to_pass") or ()),
                        protected=tuple(settings.get("protected") or ()),
                        protected_links=settings.get("protected_links") or {},
                        reviewers=tuple(settings.get("reviewers") or ()),
                        machine=str(settings.get("machine") or ""),
                        second_model=str(settings.get("second_model") or ""),
                        modifiers=tuple(settings.get("modifiers") or ()),
                        run_keys=tuple(settings.get("run_keys") or ()),
                        live=bool(settings.get("live")),
                        may_change_nothing=bool(
                            settings.get("may_change_nothing")
                            or (settings.get("follow_up") or {}).get("may_change_nothing")))
    from harness.host import modifiers

    modifiers.apply_to_run(run)
    return graph.Host(run)


def _print(doc: dict) -> None:
    print(json.dumps(doc, indent=1, sort_keys=True))


# A follow-up round that fixes a merge conflict: lays the pull request's head merged with its
# base's head (``follow["merge_base"]``, kept in the commit store of the run that pushed it, under
# ``root``) into the working copy, the conflicts marked in the files, with HEAD still the head:
# the round's steps resolve them, and its final commit has both as parents (harness.host.publish).
# Returns: Whether it was done.
def _merge_base_in(workspace, root: Path, follow: dict) -> bool:
    from harness.runtime import host_git

    # Git in the working copy, confined to it and that commit store. Returns: its finished process.
    def git(*args: str):
        return host_git.run_confined(workspace, *args, writable=[workspace], readable=[store])

    merge, old = str(follow.get("merge_base") or ""), str(follow.get("run_id") or "")
    store = Path(root) / old / "host" / "publish" / "commits.git"
    if workspace is None or not re.fullmatch(r"[0-9a-f]{40}", merge) or not old \
            or "/" in old or old in (".", "..") or not (store / "HEAD").is_file():
        return False
    fetch = ("fetch", "-q", "--no-tags", "--end-of-options", str(store.resolve()), f"refs/haskap/base/{merge}")
    # (On Windows Git starts upload-pack by its sh, which cannot start in Windows' sandbox. No step has run in
    # the copy yet.)
    if (host_git.run(workspace, *fetch) if sys.platform == "win32" else git(*fetch)).returncode:
        return False
    tree = git("merge-tree", "--write-tree", "HEAD", merge)
    oid = (tree.stdout.split() or [""])[0] if tree.returncode in (0, 1) else ""
    return bool(re.fullmatch(r"[0-9a-f]{40}", oid)) and git(
        "read-tree", "-u", "--reset", oid).returncode == 0


# Counts what run ``run_dir``, which has ended, says of the models that worked in it (harness.providers.model_evidence):
#   numbers alone, kept on this computer. Nothing of it can fail the run.
def _count(run_dir: Path, status: dict) -> None:
    if status.get("status") == "ended":
        with contextlib.suppress(Exception):
            from harness.providers import model_evidence

            model_evidence.record_run(run_dir)


# `harness host run`: makes the run folder, its working copy and records, then drives the
# workflow until it ends, waits for a person, or is paused.
# Returns: 0 when it ended completed or waits/paused; 1 for another outcome; 2 refused.
def _run(args) -> int:
    from harness.entries import project_names
    from harness.host import asked, run_files
    from harness.record import events
    from harness.record.audit import AuditLog

    if "/" not in args.model:
        print("--model must be route/model", file=sys.stderr)
        return 2
    second = str(getattr(args, "second_model", "") or "")
    if second and ("/" not in second or second.split("/", 1)[0] == args.model.split("/", 1)[0]):
        print("--second-model must be route/model on another connection than --model",
              file=sys.stderr)
        return 2
    try:
        wf, notes = load_any(Path(args.workflow), args.host_agent)
    except hw.HostWorkflowError as exc:
        print(f"not running: {exc}", file=sys.stderr)
        return 2
    for n in notes:
        print(f"note: {n}", file=sys.stderr)
    bad = hw.check_setting_problems(args.fail_to_pass, args.protected, args.reviewer)
    if bad:
        print(f"not running: {'; '.join(bad)}", file=sys.stderr)
        return 2
    refused = plan_refusals(wf, {"model": args.model, "reviewers": args.reviewer,
                                 "second_model": second})
    if refused:
        print(f"not running: a plan it uses cannot run now: {'; '.join(refused)}",
              file=sys.stderr)
        return 2
    away = machine_refusals(wf, str(getattr(args, "machine", "") or ""))
    if away:
        print(f"not running: a machine it names cannot take it now: {'; '.join(away)}",
              file=sys.stderr)
        return 2
    from harness.host import modifiers

    try:
        given = str(getattr(args, "modifiers", "") or "")
        if given.startswith("@"):
            given = Path(given[1:]).read_text(encoding="utf-8")
        mods = modifiers.check(json.loads(given) if given.strip() else [], wf, args.model)
    except (OSError, ValueError) as exc:
        print(f"not running: its modifiers: {exc}", file=sys.stderr)
        return 2
    try:
        # (A scheduled job a run on a project set, on no folder itself, is given what is kept for that one.)
        project = (str(getattr(args, "kept_for", "") or "") if not args.repo else "") or project_names.begins(args.repo)
    except project_names.NoteUnread as exc:
        print(f"not running: {exc}", file=sys.stderr)
        return 2
    root = runs_root(args.runs_root)
    run_id = args.run_id or time.strftime("host-%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    run_dir = root / run_id
    if run_dir.exists():
        print(f"not running: {run_dir} exists; resume it", file=sys.stderr)
        return 2
    audit = AuditLog(root, run_id)
    host_dir = run_dir / run_files.HOST_DIR
    workspace = None
    if args.repo:
        from harness.github import person

        person.drop_old(args.repo)
        workspace = host_dir / "workspace"
        try:
            left = working_copy(Path(args.repo), workspace)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            print(f"not running: the working copy cannot be made: {exc}", file=sys.stderr)
            return 2
        if left:
            print(f"note: left out of the run's copy, as files that look like secrets: "
                  f"{', '.join(left[:20])}{f' and {len(left) - 20} more' if len(left) > 20 else ''}",
                  file=sys.stderr)
    base, links = "", {}
    start_ref = str(getattr(args, "start_ref", "") or "")
    if start_ref:
        from harness.runtime import host_git

        if workspace is None or not (workspace / ".git").is_dir() \
                or not re.fullmatch(r"[0-9a-f]{40}", start_ref) \
                or host_git.run_confined(workspace, "checkout", "-q", "--detach", start_ref,
                                         writable=[workspace]).returncode:
            print(f"not running: the working copy cannot start from {start_ref[:12]}",
                  file=sys.stderr)
            return 2
    follow = None
    if getattr(args, "follow_up", ""):
        try:
            follow = json.loads(args.follow_up)
        except ValueError:
            follow = None
        if not isinstance(follow, dict) or not start_ref:
            print("not running: --follow-up is a JSON object, with --start-ref",
                  file=sys.stderr)
            return 2
        if follow.get("merge_base") and not _merge_base_in(workspace, root, follow):
            print("not running: the pull request's base could not be brought into the working "
                  "copy", file=sys.stderr)
            return 2
    # The keys for runs given to it (names only): each must be saved, and the run needs a
    # working folder to hold them; a run on a machine is never given them.
    run_key_names = [k for k in (x.strip() for x in str(getattr(args, "run_keys", "") or "")
                                 .split(",")) if k]
    if run_key_names:
        from harness.runtime import run_keys

        saved = {k["name"] for k in run_keys.listing()}
        unknown = [k for k in run_key_names if k not in saved]
        if unknown:
            print(f"not running: no key for runs is saved as {', '.join(unknown)}",
                  file=sys.stderr)
            return 2
        if workspace is None:
            print("not running: keys for runs need a working folder (--repo)", file=sys.stderr)
            return 2
        if str(getattr(args, "machine", "") or ""):
            print("not running: keys for runs are given only to runs on this computer",
                  file=sys.stderr)
            return 2
    if workspace is not None and (workspace / ".git").is_dir():
        from harness.checks import gate
        from harness.host import protected_links
        from harness.runtime import git_ops

        # Read before any step runs in the copy: the commit every change is judged against.
        base = git_ops.head(workspace)
        protected = list(dict.fromkeys([*args.protected, *(
            p for n in wf.nodes for p in getattr(n, "protected", ()))]))
        # (One with a slip of the pen would protect nothing, and nobody would hear of it.)
        there = git_ops.files_at(workspace, base, confined=True) if protected and base else []
        if there and (idle := gate.unmatched(there, protected)):
            print(f"note: {idle}", file=sys.stderr)
        links = protected_links.links_of(workspace, there, protected)
    settings = {"run_id": run_id, "model": args.model, "max_usd": args.max_usd,
                "max_searches": int(getattr(args, "max_searches", 0) or 0),
                "max_fetches": int(getattr(args, "max_fetches", 0) or 0),
                "search": not getattr(args, "no_search", False),
                "max_pages": int(getattr(args, "max_pages", 0) or 0),
                "max_web": int(getattr(args, "max_web", 0) or 0),
                "machine": str(getattr(args, "machine", "") or ""),
                "second_model": second,
                "goal": args.goal, "repo": str(Path(args.repo).resolve()) if args.repo else "",
                # What its entries keep between runs is this project's (harness.entries.project_names):
                # named here, before any step runs, by the person's own folder.
                "project": project, project_names.RECORDED: project_names.FORM,
                # (That folder itself: known again by it where the person has moved it to.)
                "repo_ident": project_names.ident(args.repo),
                "workspace": str(workspace) if workspace else "", "base": base,
                "asked": asked.of(wf.dump()) if getattr(args, "asked", None) is None else asked.read(args.asked),
                "started": run_files._now(), "test_command": args.test_command,
                "fail_to_pass": list(args.fail_to_pass), "protected": list(args.protected),
                # What the protected ones among the project's links lead to, which is protected with them.
                "protected_links": links,
                "reviewers": list(args.reviewer),
                "plan_accounts": plan_accounts(wf, {"model": args.model,
                                                    "reviewers": args.reviewer,
                                                    "second_model": second}),
                "allowance": [{"usd": args.max_usd, "at": run_files._now()}],
                # How this run goes (never part of its workflow).
                "modifiers": mods,
                "modifiers_by": str(getattr(args, "modifiers_by", "") or "haskap"),
                # The keys for runs given to it, by name only (never a value).
                "run_keys": run_key_names,
                # Haskap looks at what came of each step (harness.host.live_driving).
                "live": bool(getattr(args, "live", False)),
                "may_change_nothing": bool(getattr(args, "may_change_nothing", False))}
    if follow is not None:
        # The pull request this round fixes (harness.host.publish pushes to it).
        settings["follow_up"] = {k: follow.get(k) for k in (
            "run_id", "repo", "branch", "number", "url", "head_sha", "base_branch",
            "merge_base", "may_change_nothing")}
    run_files.write_json(host_dir / RUN_FILE, settings)
    audit.record(events.RunStart(objective=args.goal or wf.name, ticket_path="", config="",
                                 resumed_from="", workflow_sha256=hw.sha256(wf),
                                 features=list(HOST_FEATURES)))
    if mods:
        audit.record(events.HostModifiers(modifiers=modifiers.recorded(mods),
                                          by=settings["modifiers_by"]))
    print(f"run folder: {run_dir}", file=sys.stderr)
    with contextlib.suppress(Exception):   # an estimate is words only; it never stops a run
        from harness.host import estimate

        print("estimate: " + estimate.workflow(wf.dump(), args.model, roots=[root],
                                               skip=run_id)["words"], file=sys.stderr)
    with services(run_dir, run_id, root, args.max_usd,
                  int(getattr(args, "max_searches", 0) or 0),
                  int(getattr(args, "max_fetches", 0) or 0),
                  int(getattr(args, "max_pages", 0) or 0),
                  int(getattr(args, "max_web", 0) or 0),
                  search=not getattr(args, "no_search", False)) as p:
        if base:
            from harness.host import own_view
            from harness.runtime import git_ops

            git_ops.settle_index(workspace)
            own_view.begin(host_dir, workspace)
        status = _host(run_dir, settings, wf, p, audit).start()
    _print(status)
    _count(run_dir, status)
    return 0 if status.get("outcome", "completed") == "completed" else 1


# `harness host estimate`: prints a workflow's estimate (harness.host.estimate) as JSON.
def _estimate(args) -> int:
    from harness.host import estimate
    from harness.runtime import run_help_settings

    try:
        wf, _notes = load_any(Path(args.workflow), args.host_agent)
    except hw.HostWorkflowError as exc:
        print(f"no estimate: {exc}", file=sys.stderr)
        return 2
    basis = args.basis or run_help_settings.current()["estimates"]["basis"]
    _print(estimate.workflow(wf.dump(), args.model, roots=[runs_root(args.runs_root)],
                             basis=basis))
    return 0


# `harness host explain`: explains why a stopped run needs the person
# (harness.host.needs_you.explain), with the run's proxy and budget (its ledger carried, and
# written back with what the explanation cost). Refused while a process drives the run.
def _explain(args) -> int:
    from harness.host import needs_you, run_files
    from harness.record.audit import AuditLog
    from harness.runtime import run_help_settings

    root = runs_root(args.runs_root)
    run_dir = root / args.run_id
    settings = run_files.read_json(run_dir / run_files.HOST_DIR / RUN_FILE)
    if not isinstance(settings, dict):
        print(f"no host run {args.run_id} in {root}", file=sys.stderr)
        return 2
    if (run_dir / run_files.HOST_DIR / run_files.LIVE).exists():
        print(f"{args.run_id} is running; explain it once it stops", file=sys.stderr)
        return 2
    chosen = run_help_settings.current()["explain"]
    if not chosen["enabled"]:
        print("Explain this is off in Settings", file=sys.stderr)
        return 2
    level = args.level or chosen["level"]
    model = str(settings.get("model") or "")
    if plan := plan_refusals(hw.parse(run_files.read_json(run_dir / run_files.HOST_DIR / run_files.WORKFLOW)),
                             {"model": model}):
        print(f"not explained: its plan cannot run now: {'; '.join(plan)}", file=sys.stderr)
        return 2
    audit = AuditLog(root, args.run_id)
    with services(run_dir, args.run_id, root, float(settings.get("max_usd") or 0),
                  int(settings.get("max_searches") or 0),
                  int(settings.get("max_fetches") or 0),
                  int(settings.get("max_pages") or 0),
                  int(settings.get("max_web") or 0),
                  search=settings.get("search", True) is not False) as p:
        got = needs_you.explain(run_dir, level, proxy=p, model=model, record=audit.record,
                                run_id=args.run_id)
        ledger = getattr(getattr(p, "state", None), "ledger", None)
        if ledger is not None:
            run_files.write_json(run_dir / run_files.HOST_DIR / "ledger.json", ledger.summary())
    _print(got)
    return 0 if got.get("status") == "explained" else 1


# `harness host approve-action`: the person's answer to what a running run's browser asked
# (harness.entries.browser_approval): a login, a payment or a purchase it was stopped before.
# Returns: 0 when answered, 2 for no such run or nothing waiting.
def _approve_action(args) -> int:
    from harness.entries import browser_approval
    from harness.host import run_files

    run_dir = runs_root(args.runs_root) / args.run_id
    given = Path(args.run_id)
    if not (run_dir / run_files.HOST_DIR / RUN_FILE).is_file() and given.is_absolute() \
            and browser_approval.pending(given) is not None:
        # The folder of a run that is not a host run (`harness entries run`), named whole.
        run_dir = given
    elif not (run_dir / run_files.HOST_DIR / RUN_FILE).is_file():
        print(f"no host run {args.run_id}", file=sys.stderr)
        return 2
    try:
        got = browser_approval.answer(run_dir, args.id, args.decision, by="owner")
    except ValueError as exc:
        print(f"not answered: {exc}", file=sys.stderr)
        return 2
    _print(got)
    return 0


# `harness host answer`: the person's answer to a question a running run's entry asked them
# (harness.entries.ask_person), which the run is held for. With no --id, the one question
# waiting, when only one does; --choice counts from 1.
# Returns: 0 when answered, 2 for no such run, nothing waiting, or an answer it cannot take.
def _answer(args) -> int:
    from harness.entries import ask_person
    from harness.host import run_files

    run_dir = runs_root(args.runs_root) / args.run_id
    given = Path(args.run_id)
    if not (run_dir / run_files.HOST_DIR / RUN_FILE).is_file() and given.is_absolute() \
            and ask_person.pending(given):
        # The folder of a run that is not a host run (`harness entries run`), named whole.
        run_dir = given
    elif not (run_dir / run_files.HOST_DIR / RUN_FILE).is_file():
        print(f"no host run {args.run_id}", file=sys.stderr)
        return 2
    waiting = ask_person.pending(run_dir)
    qid = args.id or (waiting[0]["id"] if len(waiting) == 1 else "")
    if not qid:
        print("not answered: " + ("nothing waits for an answer" if not waiting else
                                  "more than one question waits; name one with --id ("
                                  + ", ".join(q["id"] for q in waiting) + ")"), file=sys.stderr)
        return 2
    choice = None if args.choice is None else args.choice - 1
    try:
        got = ask_person.answer(run_dir, qid, args.text, choice, by="owner")
    except ValueError as exc:
        print(f"not answered: {exc}", file=sys.stderr)
        return 2
    _print(got)
    return 0


# `harness host resume`: drives a run on from its checkpoint, with the person's decision
# when it waits for one.
def _resume(args) -> int:
    from harness.host import graph
    from harness.record.audit import AuditLog

    root = runs_root(args.runs_root)
    run_dir = root / args.run_id
    settings = graph.read_json(run_dir / graph.HOST_DIR / RUN_FILE)
    saved = graph.read_json(run_dir / graph.HOST_DIR / graph.WORKFLOW)
    if not isinstance(settings, dict) or saved is None:
        print(f"no host run {args.run_id} in {root}", file=sys.stderr)
        return 2
    try:
        wf = hw.parse(saved)
    except hw.HostWorkflowError as exc:
        print(f"the run's workflow cannot be read: {exc}", file=sys.stderr)
        return 2
    from harness.host import runs as host_runs
    from harness.runtime import pause_request

    live = host_runs.describe(run_dir) or {}
    if live.get("state") == "running":
        # A run whose process is alive and holding its entry for a pause: the pause is
        # withdrawn, and the entry goes on in that same process.
        if pause_request.pause_requested(run_dir) is None:
            print(f"{args.run_id} is running; nothing to resume", file=sys.stderr)
            return 2
        (run_dir / pause_request.PAUSE_FILE).unlink(missing_ok=True)
        print(f"{args.run_id}: the pause is withdrawn; the run goes on")
        return 0
    audit = AuditLog(root, args.run_id)
    if args.max_usd is not None:
        # The person's new allowance for the run (a run paused at its allowance resumes on
        # it); kept with when it was given.
        settings["max_usd"] = float(args.max_usd)
        settings["allowance"] = [*(settings.get("allowance") or ()),
                                 {"usd": float(args.max_usd), "at": graph._now()}]
        graph.write_json(run_dir / graph.HOST_DIR / RUN_FILE, settings)
    moving = getattr(args, "machine", None)
    if moving is not None:
        # Where the steps still to run go: a machine, or this computer ("local"); kept
        # with when it was chosen. Finished steps are never run again.
        target = "" if moving in ("", "local") else str(moving)
        if target and (why := machine_refusal(target)):
            print(f"not resumed: {why}", file=sys.stderr)
            return 2
        placed = [x for x in settings.get("modifiers") or ()
                  if x.get("kind") == "machine" and x.get("step")]
        if target != str(settings.get("machine") or "") or placed:
            settings["machine"] = target
            settings["machines"] = [*(settings.get("machines") or ()),
                                    {"machine": target, "at": graph._now()}]
            # A step the plan placed on a machine moves too (a step that stopped because its
            # machine no longer fits it runs where the person now chooses).
            settings["modifiers"] = [_moved(x, target) for x in settings.get("modifiers") or ()]
            graph.write_json(run_dir / graph.HOST_DIR / RUN_FILE, settings)
    away = machine_refusals(wf, str(settings.get("machine") or ""))
    if away:
        print(f"not resumed: a machine it names cannot take it now: {'; '.join(away)}",
              file=sys.stderr)
        return 2
    if plan := plan_refusals(wf, settings):
        print(f"not resumed: a plan it uses cannot run now: {'; '.join(plan)}",
              file=sys.stderr)
        return 2
    decision = ({"decision": args.decision, "note": args.note, "by": "owner"}
                if args.decision else None)
    with services(run_dir, args.run_id, root, float(settings.get("max_usd") or 0),
                  int(settings.get("max_searches") or 0),
                  int(settings.get("max_fetches") or 0),
                  int(settings.get("max_pages") or 0),
                  int(settings.get("max_web") or 0),
                  search=settings.get("search", True) is not False) as p:
        try:
            status = _host(run_dir, settings, wf, p, audit).resume(decision)
        except graph.HostError as exc:
            print(f"not resumed: {exc}", file=sys.stderr)
            return 2
    _print(status)
    _count(run_dir, status)
    return 0 if status.get("outcome", "completed") == "completed" else 1


# `harness host back`: goes back to a step of a run and does the run again from there, as a run of
#   its own (harness.host.go_back).
# Returns: 2 when it cannot be gone back to (why, on stderr), else as _resume does.
def _back(args) -> int:
    from harness.host import go_back

    root = runs_root(args.runs_root)
    if not (root / args.run_id / "host" / RUN_FILE).is_file():
        print(f"no host run {args.run_id} in {root}", file=sys.stderr)
        return 2
    new = args.new_id or time.strftime("host-%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    try:
        _dir, _settings, left = go_back.prepare(root / args.run_id, new, args.step, args.visit,
                                                note=args.note.strip(), model=args.model,
                                                take=args.take)
    except go_back.GoBackError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(f"{new}: {args.run_id} from step {args.step} again", file=sys.stderr)
    for folder in left:
        print(f"note: {folder} starts empty: what it held then is not kept", file=sys.stderr)
    return _resume(argparse.Namespace(run_id=new, runs_root=args.runs_root, decision=None, note="",
                                      machine=None, max_usd=None))


# `harness host publish`: one publishing step of a host run's approved change, asked for by
# the person (harness.host.publish), on the connected GitHub account; "status" prints what can
# be done, with the pull request as GitHub reports it.
# Returns: 0 when done, 2 for no such run, 3 when the step was refused (its reason printed).
def _publish(args: argparse.Namespace) -> int:
    from harness.github.auth import TokenPlacementError, load_token
    from harness.github.client import GitHubClient, GitHubError
    from harness.host import publish

    run_dir = runs_root(args.runs_root) / args.run_id
    if not (run_dir / "host" / RUN_FILE).is_file() and not (run_dir / "host").is_dir():
        print(f"no host run {args.run_id}", file=sys.stderr)
        return 2
    try:
        token, _source = load_token()
    except TokenPlacementError as exc:
        print(f"not published: {exc}", file=sys.stderr)
        return 3
    client = GitHubClient(token, live=True) if token else None
    v = publish.view(run_dir)
    if args.step == "status":
        out = dict(v)
        if client is not None and v.get("pr"):
            try:
                out["live"] = publish.live(run_dir, client, method=args.method)
            except GitHubError as exc:
                out["live_error"] = str(exc)
        _print(out)
        return 0
    req = {"action": args.step, "confirm": True, "commit": v.get("commit") or "",
           "request_id": f"cli-{args.step}-{secrets.token_hex(4)}"}
    if args.branch:
        req["branch"] = args.branch
    if args.accept_stale_base:
        req["accept_stale_base"] = args.accept_stale_base
    if args.step == "open_pr":
        d = v.get("draft") or {}
        req.update(title=args.title or d.get("title") or "", draft=not args.ready,
                   body=(Path(args.body_file).read_text(encoding="utf-8") if args.body_file
                         else d.get("body") or ""))
    if args.step == "merge":
        req.update(method=args.method, acknowledge_unknown=list(args.acknowledge_unknown),
                   delete_branch=bool(args.delete_branch))
    try:
        res = publish.act(run_dir, req, client=client, token=token, by="the person (CLI)")
    except GitHubError as exc:
        print(f"not done: {exc}", file=sys.stderr)
        if exc.recovery:
            print(f"  next: {exc.recovery}", file=sys.stderr)
        return 3
    _print({k: res[k] for k in ("action", "repeated", "record")})
    return 0


# `harness host`: dispatches the action.
# Returns: The exit status.
def cmd_host(args: argparse.Namespace) -> int:
    from harness.host import run_files

    act = args.host_action
    if act in ("run", "resume", "back"):
        from harness.runtime import own_group

        # (Started by the window, it is in that one's.)
        own_group.own()()
    if act == "run":
        return _run(args)
    if act == "resume":
        return _resume(args)
    if act == "back":
        return _back(args)
    if act == "list":
        from harness.host import runs

        _print({"runs": runs.list_runs(runs_root(args.runs_root))})
        return 0
    if act == "machines":
        _print({"machines": machines()})
        return 0
    if act == "publish":
        return _publish(args)
    if act == "estimate":
        return _estimate(args)
    if act == "explain":
        return _explain(args)
    if act == "approve-action":
        return _approve_action(args)
    if act == "answer":
        return _answer(args)
    if act in ("steer", "hold"):
        from harness.entries import steering

        run_dir = runs_root(args.runs_root) / args.run_id
        if not (run_dir / run_files.HOST_DIR / RUN_FILE).is_file():
            print(f"no host run {args.run_id}", file=sys.stderr)
            return 2
        try:
            if act == "steer":
                _print(steering.post(run_dir, args.text, by=args.by, step=args.step))
            else:
                steering.hold(run_dir, args.step, not args.off, by="person")
                _print({"step": args.step, "held": not args.off})
        except ValueError as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
        return 0
    if act in ("pause", "status"):
        run_dir = runs_root(args.runs_root) / args.run_id
        if not (run_dir / run_files.HOST_DIR / RUN_FILE).is_file():
            print(f"no host run {args.run_id}", file=sys.stderr)
            return 2
        if act == "pause":
            from harness.runtime import pause_request

            print(pause_request.request_pause(run_dir))
            return 0
        from harness.host import runs

        listed = runs.describe(run_dir) or {}
        _print({**(listed.get("status") or {}), "state": listed.get("state", "interrupted")})
        return 0
    from harness.host import agentspec

    try:
        if act == "import":
            data, notes = agentspec.import_text(Path(args.spec).read_text(encoding="utf-8"),
                                                host_agent=args.host_agent)
            out = json.dumps(data, indent=1)
        elif act == "export":
            wf, notes = load_any(Path(args.workflow))
            out = agentspec.export(wf, "json" if args.json else "yaml")
        else:
            wf, notes = load_any(Path(args.workflow), args.host_agent)
            out = json.dumps(wf.dump(), indent=1)
    except (OSError, hw.HostWorkflowError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    for n in notes:
        print(f"note: {n}", file=sys.stderr)
    if getattr(args, "output", ""):
        Path(args.output).write_text(out + "\n", encoding="utf-8")
    else:
        print(out)
    return 0
