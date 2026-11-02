# tests/support/loop_world.py
# Purpose: Stand-in agents for loop-engine tests (harness.loop): SIMULATED, with real git builds.
# Used by: tests/loops/test_loop_engine.py, tests/loops/test_loop_compose.py, tests/loops/test_loop_carry.py,
#   tests/execution/test_dep_handoff.py, tests/loops/test_diagnose_repair.py and 35 other test modules.
# No model is called. Each agent's answers are scripted per state; a build writes files in a real
# git worktree cut from the base it is given and commits them, so the engine's judge runs the
# candidate's real tests and its measurements run real commands on real commits. Every call and
# build is counted (`requests`), so a test can show what was asked again and what was taken up; and
# each that answers sends `requests_each` model requests through the run's request ledger as the
# egress proxy does (request_limit.take_one; a scripted edit may count its own), so the engine's
# count is the ledger's, as in a real run. The request bound a call reserves is the real one
# (harness.loop.calls.request_bound, from the config's max_iterations_per_agent): the stand-in has
# none of its own. Synthetic repositories and tickets only.

from __future__ import annotations

import subprocess
import textwrap
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml

from harness.loop import engine as loop_engine
from harness.loop.calls import BuildOutcome, BuildRequest, CallRequest, CallResult
from harness.loop.schemas import SCHEMAS
from harness.models import Ticket
from harness.record import events
from harness.record.audit import AuditLog


# Runs git in `repo` with a fixed identity and a minimal environment.
# Returns: its stripped stdout.
# Errors: subprocess.CalledProcessError on failure.
def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, errors="replace", env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x",
                                          "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x",
                                          "PATH": "/usr/bin:/bin", "HOME": str(repo)}).stdout.strip()


# Makes <root>/repo, a git repository with `files` (dedented) committed as "base" on main.
# Returns: the repository path.
def make_repo(root: Path, files: Mapping[str, str]) -> Path:
    repo = root / "repo"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(text))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    return repo


Edit = Callable[[Path, BuildRequest], Mapping[str, Any] | None]


# Scripted agents for the loop engine. `calls[state]` and `builds[state]` are lists consumed in
# order (the last one repeats): a dict (the answer), a callable taking the request, or an exception
# to raise; a build entry may be a dict by builder index (parallel builders).
# State: requests (every call and build), made ((kind, state) of each), seen (every request), the
#   run's base commit and, once run_loop sets it, run_dir.
class Standin:
    # Keeps the scripts and settings and reads the repository's base commit.
    # Inputs: conversation_ids=False makes calls report no conversation id: nothing may depend on one
    #   being there.
    def __init__(self, repo: Path, *, calls: Mapping[str, list] | None = None,
                 builds: Mapping[str, list[Edit]] | None = None,
                 model: str = "standin-model", route: str = "standin", requests_each: int = 1,
                 conversation_ids: bool = True):
        self.repo = repo
        self.calls = {k: list(v) for k, v in (calls or {}).items()}
        self.builds = {k: list(v) for k, v in (builds or {}).items()}
        self.each = requests_each
        self.model, self.route = model, route
        # False: calls report no conversation id (as the plan path once did):
        # nothing may depend on one being there.
        self.conversation_ids = conversation_ids
        self.requests = 0
        self.made: list[tuple[str, str]] = []        # (kind, state)
        self.seen: list[CallRequest | BuildRequest] = []
        self.run_base = git(repo, "rev-parse", "HEAD")
        self._n = 0

    # The next scripted item for `state` (the last one repeats).
    # Errors: AssertionError when there is no script for the state.
    def _next(self, table: dict, state: str):
        items = table.get(state)
        if not items:
            raise AssertionError(f"the stand-in has no script for state {state!r}")
        return items.pop(0) if len(items) > 1 else items[0]

    # The engine's batching hook: a context that yields `n` and does nothing.
    def batch(self, agent: str, n: int):
        import contextlib

        return contextlib.nullcontext(n)

    # Whether `commit` exists in the repository.
    def has_commit(self, commit: str) -> bool:
        return subprocess.run(["git", "-C", str(self.repo), "cat-file", "-e", f"{commit}^{{commit}}"],
                              capture_output=True, check=False).returncode == 0

    # Takes `requests_each` requests from the run's request ledger, as the egress proxy would.
    # Errors: the limited stop (request_limit.limited_stop) when the ledger refuses one.
    def _send(self) -> None:
        from harness.subscription import request_limit

        for _ in range(self.each):
            refusal = request_limit.take_one()
            if refusal:
                raise request_limit.limited_stop(0)

    # Answers one call: the scripted answer validated against its schema, or the scripted exception.
    # Returns: a CallResult (output None with error "no answer" when the script gives None).
    async def call(self, req: CallRequest) -> CallResult:
        self.requests += 1
        self.made.append(("call", req.state))
        self.seen.append(req)
        item = self._next(self.calls, req.state)
        req._repo = self.repo
        if isinstance(item, BaseException):
            raise item
        out = item(req) if callable(item) else item
        self._send()            # counted once it has answered
        if out is None:
            return CallResult(output=None, agent=req.agent, model=self.model, route=self.route,
                              error="no answer")
        return CallResult(output=SCHEMAS[req.schema].model_validate(out), agent=req.agent,
                          model=self.model, route=self.route, family="standin",
                          conversation_id=f"conv-{len(self.made)}" if self.conversation_ids else "")

    # Makes one build: a worktree from the request's base, the scripted edit, a commit (or an
    # abstention), the candidate noted in the run's working-state index when run_dir is set.
    # Returns: a BuildOutcome with the commit, patch, files changed since the run's base and since the
    #   request's base.
    # Errors: the scripted exception; CalledProcessError from git.
    async def build(self, req: BuildRequest) -> BuildOutcome:
        self.requests += 1
        self.made.append(("build", req.state))
        self.seen.append(req)
        edit = self._next(self.builds, req.state)
        if isinstance(edit, dict):         # by builder index (parallel builders)
            edit = edit[req.builder_index]
        if isinstance(edit, BaseException):
            raise edit
        self._n += 1
        cid = f"c{self._n}-{req.state}"
        wt = self.repo.parent / "wt" / cid
        git(self.repo, "worktree", "add", "-q", "--detach", str(wt), req.base_ref or self.run_base)
        said = edit(wt, req) or {}
        self._send()            # a build that raised sent only what its edit counted
        if said.get("abstain"):
            # As a real builder abstains: nothing committed, its reason given.
            git(self.repo, "worktree", "remove", "--force", str(wt))
            return BuildOutcome(candidate_id=cid, commit="", agent=req.agent, model=self.model,
                                route=self.route, family="standin",
                                abstain_reason=str(said["abstain"]))
        git(wt, "add", "-A")
        git(wt, "commit", "-q", "--allow-empty", "-m", cid)
        commit = git(wt, "rev-parse", "HEAD")
        run_dir = getattr(self, "run_dir", None)
        if run_dir is not None:
            # What the run kept of this candidate (as workcopy_state records it).
            import json as _json

            ws = Path(run_dir) / "working-state"
            ws.mkdir(parents=True, exist_ok=True)
            line = _json.dumps({"kind": "candidate", "commit": commit, "candidate_id": cid,
                                "branch": cid}) + "\n"
            index = ws / "index.jsonl"
            index.write_text((index.read_text() if index.exists() else "") + line)
        patch = git(self.repo, "diff", "--no-renames", self.run_base, commit)
        files = tuple(f for f in git(self.repo, "diff", "--no-renames", "--name-only",
                                     self.run_base, commit).splitlines() if f)
        delta = tuple(f for f in git(self.repo, "diff", "--no-renames", "--name-only",
                                     req.base_ref or self.run_base, commit).splitlines() if f)
        return BuildOutcome(candidate_id=cid, commit=commit, branch=cid, worktree=str(wt),
                            patch=patch, files=files, delta_files=delta, tests_passed=True, agent=req.agent,
                            model=self.model, route=self.route, family="standin",
                            completion=dict(said.get("completion") or {}),
                            text=str(said.get("text") or ""))


# Returns an edit that writes `files` (dedented) into the worktree.
def write(files: Mapping[str, str]) -> Edit:
    # Writes the files.
    def edit(wt: Path, req: BuildRequest, files=files):
        for rel, text in files.items():
            p = wt / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(textwrap.dedent(text))
    return edit


# A builder's structured answer about the commit it made, given as a real model gives it: in a call
# of its own on a snapshot of that commit (the request names it), after reading the files it
# describes there.
def described(answer: dict, *must_exist: str):
    # Checks the request names a commit holding every `must_exist` file, then answers.
    # Errors: AssertionError without a commit; CalledProcessError when a file is missing there.
    def call(req):
        assert req.commit, "the answer about a build must be asked on its commit"
        for rel in must_exist:
            subprocess.run(["git", "-C", str(req._repo), "cat-file", "-e", f"{req.commit}:{rel}"],
                           check=True, capture_output=True)
        return answer
    return call


# Returns an edit for a builder that keeps its work outside the working copy and commits nothing
# (as a live builder did): it abstains, saying why.
def abstaining(reason: str) -> Edit:
    # Abstains with the reason.
    def edit(wt: Path, req: BuildRequest):
        return {"abstain": reason}
    return edit


# Wraps an edit so the build also reports `said` (for example completion or text).
def saying(edit: Edit, **said) -> Edit:
    # Runs the edit and returns `said`.
    def wrapped(wt: Path, req: BuildRequest):
        edit(wt, req)
        return said
    return wrapped


# A loop spec parsed from YAML text (dedented).
def spec(text: str) -> dict:
    return yaml.safe_load(textwrap.dedent(text))


# A loop engine Phase for the spec text, with its blueprint, roles (default: one builder), bounds,
# index and delegation flag.
def phase(text: str, *, blueprint: str = "test-loop", roles=None, bounds=None, index: int = 0,
          delegated: bool = False) -> loop_engine.Phase:
    roles = roles or [{"key": "builder", "profile": "builder", "role": "builder"}]
    return loop_engine.phase_from(index, {"blueprint": blueprint, "loop": spec(text),
                                          "roles": roles, "bounds": bounds or {},
                                          "delegated": delegated})


# A synthetic task. A loop that changes the repository passes the task check only with the files it
# modifies (`files`) or creates (`new`).
def ticket(*, criteria=(), protected=(), constraints=(), evaluator=None, rubric="",
           tid="T-1", files=(), new=()) -> Ticket:
    return Ticket(id=tid, problem="A synthetic loop task.", definition_of_done="As the criteria say.",
                  acceptance_criteria=tuple(criteria), protected_files=tuple(protected),
                  constraints=tuple(constraints), evaluator=evaluator, rubric=rubric,
                  expected_files=tuple(files), new_files=tuple(new))


# A run's audit log with its run_start recorded.
def audit_for(runs: Path, run_id: str, *, resumed_from: str = "") -> AuditLog:
    log = AuditLog(runs, run_id)
    log.record(events.RunStart(objective="loop test", ticket_path="t.md", config="c.yaml",
                               resumed_from=resumed_from))
    return log


# The audit log's events, optionally only those named `name`.
def lines(log: AuditLog, name: str | None = None) -> list[dict]:
    import json

    out = [json.loads(x) for x in log.path.read_text().splitlines() if x.strip()]
    return [x for x in out if name is None or x["event"] == name]


# Just what the engine reads of a pipeline config.
class Config:
    # The repository path and the per-agent step bound (a call's request bound is this plus its
    # answer-only nudge).
    def __init__(self, repo: Path, steps: int = 1):
        self.repo_path = str(repo)
        # A call's request bound is this plus its answer-only nudge.
        self.max_iterations_per_agent = steps
        self.gate = None
        self.roles = {}
        self.builders = ()


# Runs the loop engine on one phase with the stand-in agents, the run's request ledger configured
# as harness.cli configures it.
# Returns: (the engine's outcome, the audit log).
async def run_loop(*, tmp: Path, repo: Path, agents: Standin, phase_: loop_engine.Phase,
                   ticket_: Ticket, run_id: str = "run-loop1", resumed_from: str = "",
                   raised_bounds=None, stages=None, steps: int = 1):
    from harness.subscription import request_limit

    runs = tmp / "runs"
    log = audit_for(runs, run_id, resumed_from=resumed_from)
    agents.run_dir = runs / run_id
    # The run's request ledger, as harness.cli configures it for a run.
    request_limit.configure(limit=None, run_dir=runs / run_id)
    out = await loop_engine.run(ticket=ticket_, config=Config(repo, steps), config_path=tmp / "c.yaml",
                                stages=stages, audit=log, run_id=run_id, resumed_from=resumed_from,
                                agents=agents, phases=[phase_], raised_bounds=raised_bounds)
    return out, log
