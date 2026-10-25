# harness/specialists/runners.py
# Purpose: What each specialist does in a run, and what counts as its result (what Haskap measured).
# Used by: harness.specialists.engine, harness.specialists.baseline, harness.specialists.selector_fix,
#   harness.record.reassess, scripts.plan_check, scripts.live_check.

# Every runner returns a SpecialistResult whose outcome comes from what Haskap measured, never
# from the model's account alone:
# Browser acceptance: the assertions the browser worker executed in the browser sandbox
# (harness.specialists.browser). Its recorded steps are replayed without the model in a fresh
# session whether they held or failed. A pass needs the replay to hold them too, and a replay
# at the session's pace that fails what held makes it a failure (replay_agreement). A failure
# of the session blocks only when it reproduces in the replay, is not left to the
# checker (selector_fix, anchoring), is shown to be the change's (no request refused by the
# sandbox, or the base revision passes the same steps under the same refusals), and the
# profile's authority is blocking. Otherwise the result is inconclusive or incomplete.
# Visual inspection: screenshots Haskap took at each viewport; the model's findings stay
# advisory, and a finding that names no screenshot it was shown is dropped and kept apart.
# Test engineer: check_test_commit lets its commit add test files only; its tests run through
# test_report (run_selected_report).
# Every result names the revision it was checked on.

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from harness.specialists import browser

# New files a test engineer may add. Anything else in its commit, or any
# change to a file that exists, rejects the commit.
TEST_PATTERNS = ("tests/**", "test/**", "**/tests/**", "**/test/**", "test_*.py", "**/test_*.py",
                 "*_test.py", "**/*_test.py", "**/__tests__/**", "**/*.test.js", "**/*.test.ts",
                 "**/*.spec.js", "**/*.spec.ts", "*_test.go", "**/*_test.go")


# One specialist's result on one revision (a candidate's, or the base with candidate_id None or
# "base"), from what Haskap measured. Runners, replay_agreement.apply and reassess.settle change
# it in place; engine.Hooks._record writes it as specialist_checked; record() gives it as a dict.
@dataclass
class SpecialistResult:
    stage: str
    role: str
    profile: str
    candidate_id: str | None
    revision: str
    # passed | failed | incomplete (could not be checked as asked) |
    # inconclusive (a failure that did not reproduce) | reported | not_run
    outcome: str
    authority: str                # blocking | advisory
    summary: str
    blocking: bool = False
    reproduced: bool | None = None
    assertions: list[dict] = field(default_factory=list)
    findings: list[dict] = field(default_factory=list)
    screenshots: list[dict] = field(default_factory=list)
    console_errors: list[str] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    artifacts: str = ""
    answer: dict | None = None
    label: str = ""
    dropped: list[dict] = field(default_factory=list)
    # The visual inspector's coverage: each viewport's page size, the tiles
    # and overview shown, the page parts not shown, the closer views it asked
    # for and the limits that applied (harness.specialists.inspection).
    inspected: dict = field(default_factory=dict)
    # What a failure or an incomplete check is attributed to, with the evidence, so
    # nobody has to take the label on trust (_launch_failure,
    # _browser_acceptance):
    #   application        the change broke something that works on the base
    #   change_dependency  the change needs a dependency or resource this
    #                      environment does not provide; not shown to be a
    #                      defect, and not checked
    #   environment        the base revision cannot be checked here either
    #   undetermined       the evidence does not establish which
    #   launch             the candidate's application did not become ready
    # Other values come from replay_agreement, selector_fix, anchoring and
    # baseline. ``uncertainty`` says what the evidence leaves open.
    classification: str = ""
    evidence: list[str] = field(default_factory=list)
    uncertainty: str = ""
    # Browser acceptance: each selector its author corrected after it matched
    # nothing on the page, with the old and new selector, the reason and
    # Haskap's replayed result (harness.specialists.selector_fix).
    corrections: list[dict] = field(default_factory=list)
    # Browser acceptance: its failed assertions tied to a criterion replayed
    # on the original code too, kept apart from its own evidence and never
    # read as its result (harness.specialists.baseline).
    baseline: dict = field(default_factory=dict)

    # Whether the check must pass for its candidate to be approved (profile authority "blocking"): a
    # result that is not a pass then keeps the candidate from approval, whether or not it blocks.
    @property
    def required(self) -> bool:
        return self.authority == "blocking"

    # Returns the result as a dict for the record (dataclasses.asdict).
    def record(self) -> dict:
        return asdict(self)

    # Returns one paragraph for another role's request: the outcome line with the revision and
    # summary, then the withdrawn, failed and not-counted assertions, the comparisons with the
    # original code that were performed, up to 12 findings (the agent's judgement) and up to six page
    # or console errors.
    def brief(self) -> str:
        lines = [(f"{self.label or self.stage.title()} on revision {self.revision[:12]}: "
                  f"{self.outcome.upper()}. {self.summary}")]
        for a in self.assertions:
            if a.get("withdrawn"):
                # Tied to no criterion, and withdrawn by its author: not counted.
                lines.append(f"- assertion {a['id']} withdrawn by its author (tied to no "
                             f"criterion): {str(a['withdrawn'].get('reason') or '')[:200]}")
            elif not a.get("passed"):
                lines.append(f"- assertion {a['id']} failed: {a.get('kind')} "
                             f"{a.get('selector') or ''} expected {a.get('expected')!r}, found "
                             f"{str(a.get('actual'))[:200]!r}"
                             + (" (reproduced without the model)" if self.reproduced else "")
                             + (f". {a['note']}" if a.get("note") else "")
                             + ((". " + _anchor_words(a) + ": the checker's to settle, not a "
                                 "change to make") if a.get("route") == "checker"
                                and (a.get("unlinked") or a.get("contradiction"))
                                and a.get("matches") != 0 else
                                ". Its selector matched nothing on the page and it is tied to no "
                                "criterion: the checker's to correct, not a change to make"
                                if a.get("route") == "checker" else ""))
            elif a.get("not_evidence"):
                # Held, but on a field's HTML attribute where typed text was meant
                # (harness.specialists.browser_worker): said, and not counted.
                lines.append(f"- assertion {a['id']} passed but shows nothing: {a.get('kind')} "
                             f"{a.get('selector') or ''}. {a.get('note') or ''}".rstrip())
        for it in (self.baseline or {}).get("items") or []:
            # Information, never a pass: the candidate still fails what it fails.
            if it.get("classification") != "not_performed":
                lines.append(f"- compared with the original code: {it.get('words')}")
        for f in self.findings[:12]:
            lines.append(f"- [{f.get('severity', '')}] {f.get('finding', '')} "
                         f"(screenshot {f.get('screenshot', '')})")
        for e in (self.page_errors + self.console_errors)[:6]:
            lines.append(f"- page reported: {e[:200]}")
        return "\n".join(lines)


# Returns why the anchoring rules route a failed assertion to the checker: the contradiction it
# carries, else that it is tied to no criterion.
def _anchor_words(a: dict) -> str:
    c = a.get("contradiction")
    return (f"It contradicts {c.get('with')} ({c.get('why')})" if isinstance(c, dict)
            else "It is tied to no criterion")


# Returns path relative to run_dir, or the path itself when it is not under run_dir.
def _rel(path: Path, run_dir: Path) -> str:
    try:
        return str(Path(path).relative_to(run_dir))
    except ValueError:
        return str(path)


# Returns the task as a specialist is told it: id, problem, definition of done and, when there are
# any, the acceptance criteria with CRITERIA_HOWTO (how to cite them). With a role (a specialist
# that works on the task as a builder does: the test engineer), also the task's notes and the
# project context for that role, unless config withholds it (sdk_stages._fmt_project_context).
def _ticket_text(ticket, role: str = "", config=None) -> str:
    from harness.decide.completeness import CRITERIA_HOWTO, criteria_of

    criteria, _source = criteria_of(ticket)
    listed = "".join(f"- {c.id}: {c.text}\n" for c in criteria)
    extra = ""
    if role:
        from harness.agents.sdk_stages import _fmt_project_context

        notes = str(getattr(ticket, "notes", "") or "").strip()
        context = (_fmt_project_context(ticket, role, config)
                   if getattr(ticket, "project_context", None) else "")
        extra = (f"\nNotes:\n{notes}\n" if notes else "") + (f"\n{context}" if context else "")
    return (f"TASK {ticket.id}\nProblem:\n{ticket.problem}\n\n"
            f"Definition of done:\n{ticket.definition_of_done}\n"
            + (f"\nAcceptance criteria:\n{listed}{CRITERIA_HOWTO}\n" if listed else "")
            + extra)


# Returns the browser session's session.json in artifacts; {} when it is missing or unreadable.
def _session_record(artifacts: Path) -> dict:
    try:
        return json.loads((artifacts / "session.json").read_text())
    except (OSError, ValueError):
        return {}


# Runs recorded steps again, without the model, in a fresh browser session (browser.session: the
# application and a browser in the network-isolated sandbox).
# Inputs: steps are a session's recorded steps (bookkeeping keys are stripped before sending);
#   each waits the pause the session recorded (replay_agreement.pace, capped); seconds plus the
#   waits bound the session; stop (a threading.Event), once set, sends no further step.
# Returns: the session's close record (assertions, screenshots, blocked requests, ...), with
#   "pacing" when there were steps; {"assertions": [], "start_failure": ...} when the session did
#   not start (BrowserError).
# Errors: through browser.session (for example OSError when the broker socket cannot be reached)
#   and the session's requests.
# Side effects: starts and closes the session; writes its artifacts and pacing.json.
def replay(app_dir: Path, artifacts: Path, app: dict | None, steps: list[dict],
           seconds: int = 300, stop=None) -> dict:
    from harness.specialists import replay_agreement

    waits, pacing = replay_agreement.pace(steps)
    try:
        s = browser.session(app_dir, artifacts, app, seconds=seconds + int(sum(waits)) + 1)
    except browser.BrowserError as exc:
        return {"assertions": [], "start_failure": exc.failure or {"phase": "sandbox",
                                                                   "log": str(exc)[:1500]}}
    import time

    try:
        for st, wait in zip(steps, waits, strict=True):
            if stop is not None and (stop.is_set() or (wait and stop.wait(wait))):
                break
            if wait and stop is None:
                time.sleep(wait)
            s.request({k: v for k, v in st.items() if k not in ("n", "ok", "assertion",
                                                                 "screenshot", "url", "gap_ms")})
    finally:
        out = s.close()
    if steps:
        out = {**out, "pacing": pacing}
        with contextlib.suppress(OSError):
            (Path(artifacts) / "pacing.json").write_text(json.dumps(pacing))
    return out


# ------------------------------------------------------- a call that goes on
# A browser role's call that a pause stopped goes on from its conversation in
# the resumed run (harness.subscription.plan_role, harness.agents.roles), but
# in a NEW browser session: the application is started again on the same
# revision and the page is at about:blank. What the earlier session recorded
# on that revision is carried into this call's artifacts and result, marked
# as the earlier session's and replayable from its own steps; a session on
# another revision never is.
EARLIER = "earlier"


# Returns the resumed run's audit records (dicts only); [] when they cannot be read.
def _origin_records(origin: Path) -> list[dict]:
    from harness.record.jsonl import read_jsonl

    try:
        return [e for e in read_jsonl(Path(origin) / "audit.jsonl") if isinstance(e, dict)]
    except (OSError, ValueError):
        return []


# Collects the browser sessions the run being resumed (origin) recorded for this check of this
# candidate in this round, when its call there did not finish.
# Returns: [] without origin or revision, when the origin has no artifacts for this check, when it
#   recorded specialist_checked for this role, round and candidate, or when its last app_launch for
#   them was on another revision. Otherwise one entry per session with assertions or screenshots
#   (the origin's own, and any it carried from an earlier run, under their own names):
#   {"run_id", "dir", "steps", "assertions", "screenshots" (paths of the copies, relative to
#   run_dir), "console_errors", "page_errors", "blocked"}.
# Side effects: copies each session's session.json, steps.json, assertions.json and screenshots
#   into art/<dir> when that folder does not exist yet.
def earlier_sessions(origin: Path | None, art: Path, run_dir: Path, *, stage: str, role: str,
                     candidate_id: str | None, round_no: int, revision: str) -> list[dict]:
    if origin is None or not revision:
        return []
    origin = Path(origin)
    src = origin / "specialists" / stage / art.name
    if not src.is_dir():
        return []
    raw = _origin_records(origin)
    same = (lambda e: int(e.get("round") or 0) == int(round_no or 0)
            and (e.get("candidate_id") or None) == (candidate_id or None))
    if any(e.get("event") == "specialist_checked" and e.get("role") == role and same(e)
           for e in raw):
        return []          # it finished there: that result is the call's own
    launched = [e for e in raw if e.get("event") == "app_launch" and same(e)]
    if not launched or str(launched[-1].get("revision") or "") != revision:
        return []          # another revision (or none recorded): nothing carries over
    import shutil

    out = []
    for d, name in [(src, f"{EARLIER}-{origin.name}"),
                    *[(x, x.name) for x in sorted(src.glob(f"{EARLIER}-*")) if x.is_dir()]]:
        rec = _session_record(d)
        try:
            steps = json.loads((d / "steps.json").read_text())
        except (OSError, ValueError):
            steps = list(rec.get("steps") or []) if isinstance(rec.get("steps"), list) else []
        if not rec.get("assertions"):
            try:
                rec = {**rec, "assertions": json.loads((d / "assertions.json").read_text())}
            except (OSError, ValueError):
                pass
        if not rec.get("assertions") and not rec.get("screenshots"):
            continue
        dest = art / name
        if not dest.exists():
            dest.mkdir(parents=True)
            for f in ("session.json", "steps.json", "assertions.json"):
                if (d / f).is_file():
                    shutil.copy2(d / f, dest / f)
            if (d / "screenshots").is_dir():
                shutil.copytree(d / "screenshots", dest / "screenshots")
        shots = []
        for sh in rec.get("screenshots") or []:
            copied = dest / "screenshots" / Path(str(sh.get("path") or "")).name
            shots.append({k: sh.get(k) for k in ("id", "name", "viewport", "url")}
                         | {"path": _rel(copied, run_dir), "session": name})
        out.append({"run_id": name.removeprefix(EARLIER + "-"), "dir": name,
                    "steps": steps if isinstance(steps, list) else [],
                    "assertions": [dict(a) for a in rec.get("assertions") or []],
                    "screenshots": shots,
                    "console_errors": list(rec.get("console_errors") or []),
                    "page_errors": list(rec.get("page_errors") or []),
                    "blocked": list(rec.get("blocked") or [])})
    return out


# Returns the browser-settings key that carries the continued-call note (roles.CONTINUED_NOTE).
def _continued_key() -> str:
    from harness.agents.roles import CONTINUED_NOTE

    return CONTINUED_NOTE


# Returns an earlier session's assertion id: "earlier:<run_id>:<id>".
def _earlier_id(session: dict, aid: str) -> str:
    return f"{EARLIER}:{session['run_id']}:{aid}"


# Returns what a browser role is told when its call goes on from a pause: its browser session and
# the application were started again on the same revision, the page is at about:blank, and the
# assertions the earlier session recorded (up to 60 listed) count as checked and are not repeated.
def continued_note(earlier: list[dict], app: dict | None, revision: str) -> str:
    lines = [(f"\n\nYOUR BROWSER SESSION IS NEW. The application was started again on the same "
             f"revision ({revision[:12]}) in a new browser session: the page is at about:blank, "
             f"so begin with goto('{_open_path(app)}'). Nothing you typed or selected before is "
             f"still on the page.")]
    done = [(s, a) for s in earlier for a in s["assertions"]]
    if done:
        lines.append("The earlier session already recorded these assertions on this revision. "
                     "They are kept as evidence, with its screenshots, and count as checked: do "
                     "not repeat them. Check only what remains of the acceptance criteria:")
        for s, a in done[:60]:
            lines.append(f"- {a.get('id')} {str(a.get('kind') or '').replace('assert_', '')} "
                         f"{a.get('selector') or ''}: expected {str(a.get('expected'))[:120]!r}, "
                         + ("held" if a.get("passed") else
                            f"FAILED (found {str(a.get('actual'))[:120]!r})"))
        if len(done) > 60:
            lines.append(f"- and {len(done) - 60} more")
    else:
        lines.append("The earlier session recorded no assertion: check the acceptance criteria.")
    return "\n".join(lines) + "\n"


# Appends the earlier sessions' assertions (ids marked by _earlier_id, with their session),
# screenshots, page and console errors and refused requests to base, in place, after this
# session's own.
def _carry(base: SpecialistResult, earlier: list[dict]) -> None:
    for sess in earlier:
        base.assertions += [{**a, "id": _earlier_id(sess, str(a.get("id"))),
                             "session": sess["dir"]} for a in sess["assertions"]]
        base.screenshots += sess["screenshots"]
        base.console_errors += sess["console_errors"]
        base.page_errors += sess["page_errors"]
        base.blocked += [u for u in sess["blocked"] if u not in base.blocked]


# Replays this session's steps and each earlier session's steps, each in a fresh session of its
# own (an earlier one under <art>-<dir>).
# Returns: the combined record: the assertions (earlier ones under marked ids), the refused
#   requests together, pacing that reads as applied only when every replay was paced, and the
#   first start failure; {} when no session has steps.
def _replay_all(app_dir: Path, art: Path, app: dict | None, steps: list[dict],
                earlier: list[dict]) -> dict:
    out = replay(app_dir, art, app, steps) if steps else {}
    for sess in earlier:
        if not sess["steps"]:
            continue
        got = replay(app_dir, art.parent / f"{art.name}-{sess['dir']}", app, sess["steps"])
        out = {**out,
               "assertions": list(out.get("assertions") or []) + [
                   {**a, "id": _earlier_id(sess, str(a.get("id")))}
                   for a in got.get("assertions") or []],
               "blocked": sorted(set(out.get("blocked") or []) | set(got.get("blocked") or [])),
               # Paced only when every session's replay was.
               **({"pacing": got["pacing"]} if got.get("pacing") and (
                   not out.get("pacing") or out["pacing"].get("applied")) else {}),
               **({"start_failure": got["start_failure"]} if got.get("start_failure")
                  and not out.get("start_failure") else {})}
    return out


# Removes a scratch tree: releases its protected files (protected_fs.release_under), then deletes
# it, ignoring errors.
def _remove(tree: Path) -> None:
    import shutil

    from harness.runtime import protected_fs

    protected_fs.release_under(tree)
    shutil.rmtree(tree, ignore_errors=True)


_PHASE_WORD = {"prepare": "dependency preparation", "build": "the build",
               "start": "starting the application", "sandbox": "starting the browser sandbox",
               "ready": "waiting for the application to be ready",
               "launch": "finding how the application starts"}


# Returns what a failed prepare, build or start step needed and could not have, from its failure
# record (a lockfile mismatch, missing dependencies, an unavailable dependency, the network); ""
# when the record shows none.
def _needs(failure: dict) -> str:
    if failure.get("kind") == "lockfile_mismatch":
        return ("dependencies its lockfile does not pin"
                + (": " + ", ".join(failure["missing"][:5]) if failure.get("missing") else "")
                + " (preparation installs only what the lockfile pins)")
    if failure.get("missing"):
        return "dependencies that are not available here: " + ", ".join(failure["missing"][:5])
    if failure.get("kind") == "dependency_unavailable":
        return "a dependency that is not available here"
    if failure.get("needs_network"):
        return "the network, which the sandbox blocks"
    return ""


# Marks base incomplete and not blocking, with the given classification, summary and
# uncertainty; returns base.
def _incomplete(base: SpecialistResult, classification: str, summary: str,
                uncertainty: str) -> SpecialistResult:
    base.outcome, base.blocking = "incomplete", False
    base.classification, base.summary, base.uncertainty = classification, summary, uncertainty
    return base


# Returns text with known secrets and secret-shaped values replaced (rerun_logs.redact, as
# engine.Hooks.app_ready records the launch log): a launch's output goes into summaries and
# evidence a reviewer and the builder read.
def _redact(text: str) -> str:
    from harness.record.rerun_logs import redact

    return redact(text)


# Returns deps.excerpt of log, redacted first so no secret is cut in half and kept.
def _said(log: str, limit: int = 900) -> str:
    from harness.specialists.deps import excerpt

    return excerpt(_redact(log), limit)


# Returns the page the browser starts on: a launch's open path ("/" by default); the same
# rule as harness.agents.browser_tool.open_path.
def _open_path(app: dict | None) -> str:
    opened = app.get("open") if isinstance(app, dict) else None
    return str((opened if isinstance(opened, dict) else {}).get("path") or "/")


# Whether app is a launch (it has services).
def _contract(app: dict | None) -> bool:
    return isinstance(app, dict) and "services" in app


# Returns what stopped the application from becoming ready, in words its builder can act on: for
# a missing or invalid launch its problems and how to state one; otherwise the step, service,
# command and exit code or timeout (or the readiness probe's reason), what it needed, the modules
# it could not import, and an excerpt of its output (_said: redacted, then deps.excerpt).
def launch_words(failure: dict) -> str:
    phase = str(failure.get("phase") or "")
    if phase == "launch":
        problems = [str(p) for p in failure.get("problems") or []] or ["no launch was given"]
        said = "; ".join(problems)
        return (said[:1].upper() + said[1:] + ". State how the finished application starts in "
                "the completion's `launch` (each service's runtime, working directory, "
                "arguments and readiness route).")
    svc = f" of service {failure['service']!r}" if failure.get("service") else ""
    if phase in ("prepare", "build"):
        what = {"prepare": "Dependency preparation", "build": "The build"}[phase] + svc
        code = ("timed out" if failure.get("exit_code") is None
                else f"exited with code {failure.get('exit_code')}")
        head = f"{what} ({failure.get('command', '')}) {code}"
    else:
        head = str(failure.get("reason") or "") or (
            f"Service{svc} did not become ready ({failure.get('command', '')})")
    needs = _needs(failure)
    out = head[:1].upper() + head[1:] + "."
    if needs:
        out += f" It needed {needs}."
    modules = list(dict.fromkeys(re.findall(r"No module named '([A-Za-z0-9_.]+)'",
                                            str(failure.get("log") or ""))))[:5]
    if modules:
        out += (f" It imports {', '.join(modules)}, which is not installed in the run's Python "
                "environment: declare the package in requirements.txt or pyproject.toml, which "
                "Haskap installs there before the checks.")
    if (failure.get("log") or "").strip():
        out += " Its output ended with: " + _said(failure["log"], 700)
    return out


# Records that the candidate's application did not become ready as its launch says, or that its
# launch is missing or invalid: no browser check ran.
# Returns: base, in place: incomplete "environment" when the browser sandbox itself did not start
#   or the same launch failed on the base revision at the same step or earlier
#   (failure["base"]["same"], from engine.Hooks._on_base); otherwise failed "launch", blocking
#   under a blocking profile, with launch_words as the summary.
def _launch_failure(base: SpecialistResult, failure: dict) -> SpecialistResult:
    phase = str(failure.get("phase") or "sandbox")
    if phase == "sandbox":
        base.evidence = ["the browser sandbox did not start: "
                         + _redact(str(failure.get("log") or ""))[:300]]
        return _incomplete(base, "environment", "Not checked: Haskap's browser sandbox did not "
                           "start, so nothing about the change was tried.", "")
    base.evidence = [f"{_PHASE_WORD.get(phase, phase)} failed"
                     + (f" for service {failure['service']}" if failure.get("service") else "")
                     + (f" ({failure.get('command')})" if failure.get("command") else "")]
    if phase == "launch":
        base.evidence += [str(p) for p in failure.get("problems") or []][:8]
    probe = failure.get("probe") or {}
    if probe.get("last"):
        base.evidence.append(f"readiness probe of {failure.get('ready_path') or '/'} on port "
                             f"{failure.get('port')}: {probe['last']}")
    needs = _needs(failure)
    if needs:
        base.evidence.append("its output shows it needed " + needs)
    if (failure.get("log") or "").strip():
        base.evidence.append("its output said: " + _said(failure["log"]))
    compared = failure.get("base") or {}
    if compared.get("same"):
        base.evidence.append(f"on the base revision the same launch failed too, at "
                             f"{_PHASE_WORD.get(compared.get('phase'), compared.get('phase'))}")
        return _incomplete(base, "environment",
                           "Not checked: the application did not become ready, and the base "
                           "revision fails the same way here, so this environment cannot run it "
                           "and it says nothing about the change. " + launch_words(failure),
                           "Whether the change would start where the base does is not known.")
    if compared.get("ready"):
        base.evidence.append("on the base revision the same launch became ready")
    base.classification, base.outcome = "launch", "failed"
    base.blocking = base.required
    base.summary = ("The application did not become ready, so no browser check ran. "
                    + launch_words(failure))
    return base


# ------------------------------------------------------------------ browser roles

# Returns the words for the still-failing assertions routed to the checker (selectors that matched
# nothing, and those the anchoring rules make the checker's), which are not sent to the builder,
# followed by anchoring.summary_words.
def _checker_words(base: SpecialistResult) -> str:
    from harness.specialists import anchoring

    left = [a for a in anchoring.standing_failures(base.assertions) if a.get("route") == "checker"]
    own = [a for a in left if anchoring.checker_own(a) and a.get("matches") != 0]
    unfound = [a["id"] for a in left if a not in own]
    return ((f" (and {len(unfound)} more, {', '.join(unfound[:8])}, whose selectors matched nothing "
             "on the page and are tied to no criterion: the checker's, not sent to the builder)"
             if unfound else "")
            + (f" (and {len(own)} more the checker's to settle, not sent to the builder: "
               f"{anchoring.reasons(own)})" if own else "")
            + anchoring.summary_words(base))


# Settles a browser acceptance result after the correction turn (selector_fix.correct), in place.
# Returns: base as passed when no assertion still fails (withdrawn ones do not count); base as
#   incomplete when every failing assertion is routed to the checker (anchoring.CLASSIFICATION
#   when some are the anchoring rules', else selector_fix.CLASSIFICATION), saying why their author
#   did not settle them as the records show the turn; None when a failure is the candidate's.
# Side effects: appends each correction and withdrawal to base.evidence.
def settle(base: SpecialistResult) -> SpecialistResult | None:
    from harness.specialists import anchoring, selector_fix

    failing = anchoring.standing_failures(base.assertions)
    fixed = selector_fix.summary_words(base) + anchoring.summary_words(base)
    base.evidence = base.evidence + [
        f"assertion {c['assertion']}: selector corrected by its author from "
        f"{c.get('old_selector')!r} to {c.get('new_selector')!r}"
        + (f" and expected value from {c.get('old_expected')!r} to {c.get('new_expected')!r}"
           if "new_expected" in c else "")
        + f" ({c.get('reason')}); Haskap's replay: {c.get('result')}" for c in base.corrections
        if c.get("result") in ("passed", "failed", "not_rerun")] + [
        f"assertion {c['assertion']}: withdrawn by its author, tied to no criterion "
        f"({c.get('reason')})" for c in base.corrections if c.get("result") == "withdrawn"]
    if not failing:
        base.outcome, base.blocking, base.classification = "passed", False, ""
        gone = anchoring.withdrawn(base.assertions)
        base.summary = ((f"All {len(base.assertions)} assertions held." if not gone else
                         f"{len(base.assertions) - len(gone)} of {len(base.assertions)} assertions "
                         f"held, and the other {len(gone)} were withdrawn.") + fixed)
        return base
    own = [a for a in failing if anchoring.checker_own(a) and a.get("matches") != 0]
    if all(a.get("route") == selector_fix.CHECKER for a in failing) and own:
        ids = ", ".join(a["id"] for a in failing[:8])
        turn = anchoring.turn_of(failing)
        why = ("their author neither corrected nor withdrew them" if turn["state"] in ("asked", "taken_up")
               else "the correction call returned no answer" if turn["state"] == "no_answer"
               else f"they were not given to their author ({turn.get('why')})"
               if turn["state"] == "not_given"
               else "the records do not show that their author was asked to settle them")
        return _incomplete(
            base, anchoring.CLASSIFICATION,
            f"{len(failing)} of {len(base.assertions)} assertions failed, and they are the "
            f"checker's to settle, not the candidate's ({ids}): {anchoring.reasons(own)}"
            + (f"; the others' selectors matched nothing ({', '.join(a['id'] for a in failing if a not in own)})"
               if len(own) < len(failing) else "")
            + f"; {why}." + fixed + " Not shown to be the change's, and not a pass.",
            "Whether the page does what those assertions meant to check was not shown.")
    if all(a.get("route") == selector_fix.CHECKER for a in failing):
        ids = ", ".join(a["id"] for a in failing[:8])
        # Said only as the records show the turn (harness.specialists.selector_fix.turn_of).
        turn = selector_fix.turn_of(failing)
        why = ("their author did not correct them" if turn["state"] in ("asked", "taken_up")
               else "the correction call returned no answer" if turn["state"] == "no_answer"
               else f"they were not given to their author ({turn.get('why')})"
               if turn["state"] == "not_given"
               else "the records do not show that their author was asked to correct them")
        return _incomplete(
            base, selector_fix.CLASSIFICATION,
            f"{len(failing)} of {len(base.assertions)} assertions failed only because their "
            f"selectors matched nothing on the page ({ids}); they are tied to no criterion and "
            f"{why}." + fixed + " Not shown to be the change's, and not a pass.",
            "Whether the page does what those assertions meant to check was not shown.")
    return None


# What the browser agent asserts is what the task asks for, each assertion
# tied to its criterion (harness.specialists.anchoring).
ANCHOR_BRIEF = ("Assert only behaviour the task and its acceptance criteria require: do not "
                "guess at routes, pages or formats they do not name. In your answer, tie every "
                "assertion to the criterion it checks.\n")


# Runs browser acceptance (_browser_acceptance), applies the replay disagreements
# (replay_agreement.apply) and the current reading rules (reassess.settle), then compares a failed
# or inconclusive result with the original code (compare_with_base).
# Inputs: base_revision, base_tree and base_copy are taken out of kw for the comparison; the rest
#   goes to _browser_acceptance.
# Returns: the result. A cancellation during the comparison is absorbed by compare_with_base and
#   passed on by the caller (engine._pass_on_a_stop).
async def browser_acceptance(**kw) -> SpecialistResult:
    from harness.record import reassess
    from harness.specialists import replay_agreement

    base = {"base_revision": str(kw.pop("base_revision", "") or ""),
            "base_tree": str(kw.pop("base_tree", "") or ""), "base_copy": kw.pop("base_copy", None)}
    out = replay_agreement.apply(await _browser_acceptance(**kw))
    reassess.settle(out)
    await compare_with_base(out, kw, **base)
    return out


# Replays a failed or inconclusive result's failed assertions tied to a criterion on the original
# code (baseline.compare) and stores the comparison in out.baseline, as information only: the
# outcome, summary and evidence stay as they are.
# Inputs: kw holds run_dir, app_dir, app and control; base_copy, when given, writes a fresh base
#   copy per call (else control); stop cancels the comparison.
# Returns: nothing. Does nothing for another outcome, without artifacts, or without a readable
#   steps.json.
def _compare_with_base(out: SpecialistResult, kw: dict, base_revision: str, *,
                       base_tree: str = "", base_copy=None, stop=None) -> None:
    if out.outcome not in ("failed", "inconclusive") or not out.artifacts:
        return
    from harness.specialists import baseline

    art = Path(kw["run_dir"]) / out.artifacts
    try:
        steps = json.loads((art / "steps.json").read_text())
    except (OSError, ValueError):
        return
    out.baseline = baseline.compare(
        assertions=out.assertions, answer=out.answer, steps=steps if isinstance(steps, list) else [],
        art=art, app_dir=kw["app_dir"], app=kw.get("app"),
        control=base_copy if base_copy is not None else kw.get("control"),
        candidate_revision=out.revision, base_revision=base_revision, run_dir=kw["run_dir"],
        base_tree=base_tree, stop=stop)


# Runs _compare_with_base in a thread, so a stop reaches the run while it replays.
# Returns: False when it finished; True when this task was cancelled. On cancellation it sets the
#   stop event and waits (shielded) until the thread has ended, so the replay session and base
#   copy it started are closed and removed (baseline.compare records the comparison as cancelled);
#   the thread's result or exception is then ignored. The caller records the result and passes
#   the cancellation on (engine._pass_on_a_stop).
# Errors: an exception from _compare_with_base propagates when not cancelled.
async def compare_with_base(out: SpecialistResult, kw: dict, **base) -> bool:
    import threading

    stop = threading.Event()
    work = asyncio.ensure_future(asyncio.to_thread(_compare_with_base, out, kw, stop=stop, **base))
    try:
        await asyncio.shield(work)
        return False
    except asyncio.CancelledError:
        stop.set()
        while not work.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(work)
        with contextlib.suppress(Exception):
            work.result()
        return True


# Makes one browser acceptance call and attributes its result from what Haskap measured.
# Inputs: control writes a base-revision tree on request (engine.Hooks.control); origin is the
#   run being resumed, whose unfinished sessions on this revision are carried in
#   (earlier_sessions); shared is extra brief text.
# Returns: the SpecialistResult:
#   the session did not start: _launch_failure;
#   no assertion recorded: incomplete;
#   every assertion held: replayed without the model; passed only when the replay recorded
#   assertions (else incomplete, NOT_REPLAYED); passes on a typed-into field's value attribute
#   are said and not counted;
#   some failed: replayed; not reproduced: inconclusive (never blocks); reproduced: the author's
#   one correction turn (selector_fix.correct) and settle(). A remaining candidate failure with no
#   request refused by the sandbox is failed "application". With refused requests the base
#   revision is replayed: refusals new to the change make it incomplete "change_dependency"; the
#   base passing the same steps makes it failed "application"; the base failing too makes it
#   incomplete "environment"; no base makes it incomplete "undetermined".
#   "application" blocks only under a blocking profile (base.required).
# Side effects: the model call with its browser session (traced); replays in fresh sessions; a
#   base copy written and removed; artifacts under specialists/acceptance/<candidate>-r<round>.
async def _browser_acceptance(*, traced, ticket, candidate_id: str, revision: str, app_dir: Path,
                              run_dir: Path, specialist, app: dict | None, config, config_path,
                              round_no: int, shared: str = "", control=None,
                              origin: Path | None = None) -> SpecialistResult:
    from harness.agents.schemas import BrowserAcceptanceOut
    from harness.models import Role

    art = run_dir / "specialists" / "acceptance" / f"{candidate_id}-r{round_no}"
    art.mkdir(parents=True, exist_ok=True)
    base = SpecialistResult(stage="acceptance", role="browser_acceptance",
                            profile=specialist.profile.ref, candidate_id=candidate_id,
                            revision=revision, outcome="inconclusive",
                            authority=specialist.profile.authority.kind, summary="",
                            artifacts=_rel(art, run_dir), label="Browser acceptance")
    # A call that goes on from a pause: what its earlier session recorded here.
    earlier = earlier_sessions(origin, art, run_dir, stage="acceptance", role="browser_acceptance",
                               candidate_id=candidate_id, round_no=round_no, revision=revision)
    message = (_ticket_text(ticket)
               + f"\nThe application is running. Open it with goto('{_open_path(app)}')."
               + " Check every acceptance criterion that can be checked in the browser, with "
                 "assertions. Take a screenshot of each state you check.\n"
               + ANCHOR_BRIEF
               + (f"\n{shared}\n" if shared else ""))
    settings = {"app_dir": str(app_dir), "artifacts": str(art), "app": app,
                "seconds": specialist.timeout_seconds, "viewport": [1280, 800]}
    out, _conv = await traced(
        stage="acceptance", role=Role.BROWSER_ACCEPTANCE, spec=specialist.model,
        message=message, response_schema=BrowserAcceptanceOut, config=config,
        # The round and revision are in the identity, not the message: a
        # revision round's request reads the same, and the run's own store
        # would otherwise hand this check the previous round's conversation.
        identity=f"{message}\nROUND {round_no}\nREVISION {revision}",
        config_path=config_path, candidate_id=candidate_id, round=round_no,
        usage_id=f"browser-acceptance-{candidate_id}",
        browser={**settings,
                 **({_continued_key(): continued_note(earlier, app, revision)}
                    if origin is not None else {})})
    rec = _session_record(art)
    failed_start = (art / "start-failed.txt")
    base.answer = out.model_dump() if out is not None else None
    if failed_start.exists():
        try:
            failure = json.loads((art / "start-failed.json").read_text())
        except (OSError, ValueError):
            failure = {"phase": "sandbox", "log": failed_start.read_text()[:1500]}
        return _launch_failure(base, failure)
    base.assertions = list(rec.get("assertions") or [])
    base.screenshots = [{k: s[k] for k in ("id", "name", "viewport", "url")} | {
        "path": _rel(Path(s["path"]), run_dir)} for s in rec.get("screenshots") or []]
    base.console_errors = list(rec.get("console_errors") or [])
    base.page_errors = list(rec.get("page_errors") or [])
    base.blocked = list(rec.get("blocked") or [])
    _carry(base, earlier)
    if earlier:
        base.evidence = [f"{sum(len(x['assertions']) for x in earlier)} assertion(s) and "
                         f"{sum(len(x['screenshots']) for x in earlier)} screenshot(s) are from "
                         "the earlier browser session of this call, on the same revision, before "
                         "the run paused (marked " + EARLIER + "); their steps are replayed in a "
                         "session of their own"]
    if not base.assertions:
        return _incomplete(base, "", "No assertion was recorded, so nothing was checked.",
                           "The agent checked nothing; the application was not tested.")
    failing = [a for a in base.assertions if not a.get("passed")]
    try:
        steps = json.loads((art / "steps.json").read_text())
    except (OSError, ValueError):
        steps = []
    from harness.specialists import replay_agreement

    if not failing:
        # Never "held" on the model's session alone: Haskap replays its steps,
        # without the model, at the session's recorded pace (no model request).
        again = _replay_all(app_dir, art / "replay", app, steps, earlier)
        replay_agreement.note(base.assertions, again, by="replay")
        base.evidence = base.evidence + [replay_agreement.pacing_words(again)]
        if not again.get("assertions"):
            why = (f"it did not start ({(again.get('start_failure') or {}).get('phase')})"
                   if again.get("start_failure") else "the session recorded no steps to replay")
            return _incomplete(base, replay_agreement.NOT_REPLAYED,
                               f"{len(base.assertions)} assertion(s) held in the model's session; "
                               f"Haskap's replay of its steps could not confirm them: {why}. "
                               "Not a pass.",
                               "Whether they hold without the model was not shown.")
        base.outcome = "passed"
        base.summary = ("The one assertion held." if len(base.assertions) == 1
                        else f"All {len(base.assertions)} assertions held.")
        base.summary += (" Haskap's replay of the same steps, without the model, held them too.")
        hollow = [a["id"] for a in base.assertions if a.get("not_evidence")]
        if hollow:
            # A pass on a field's HTML attribute after it was typed into shows
            # nothing about what it holds: said, and not counted as evidence.
            base.summary += (f" {len(hollow)} of them ({', '.join(hollow[:8])}) checked a field's "
                             "value attribute after it was typed into or changed by script, "
                             "which does not show what the field holds: not counted as evidence.")
            base.evidence = base.evidence + [
                f"assertion {a['id']} ({a.get('kind')} {a.get('selector') or ''}) passed but "
                "does not show what the field holds" for a in base.assertions
                if a.get("not_evidence")]
        return base
    base.outcome = "failed"
    again = _replay_all(app_dir, art / "replay", app, steps, earlier)
    replay_agreement.note(base.assertions, again, by="replay")
    base.evidence = base.evidence + [replay_agreement.pacing_words(again)]
    re_failed = {a["id"] for a in again.get("assertions") or [] if not a.get("passed")}
    base.reproduced = (bool(steps) or any(x["steps"] for x in earlier)) and {
        a["id"] for a in failing} <= re_failed
    base.evidence = base.evidence + [f"assertion {a['id']} ({a.get('kind')} {a.get('selector') or ''}): expected "
                     f"{a.get('expected')!r}, found {str(a.get('actual'))[:200]!r}"
                     + (f". {a['note']}" if a.get("note") else "") for a in failing]
    head = f"{len(failing)} of {len(base.assertions)} assertions failed"
    if not base.reproduced:
        base.evidence.append("replaying the recorded steps without the model did not fail the same way")
        base.outcome = "inconclusive"
        base.uncertainty = ("It failed once and not in the replay: it is shown neither to fail nor "
                            "to pass.")
        base.summary = head + "; the replay did not fail the same way, so the failure does not block."
        return base
    base.evidence.append(replay_agreement.same_way_words(base.assertions))
    # An assertion whose selector found nothing goes back to its author once,
    # before anyone is told the change is wrong (harness.specialists.selector_fix).
    from harness.specialists import selector_fix

    await selector_fix.correct(base, traced=traced, ticket=ticket, specialist=specialist,
                               config=config, config_path=config_path, app_dir=app_dir, art=art,
                               app=app, steps=steps, replayed=again.get("assertions") or [],
                               round_no=round_no, browser_settings=settings)
    settled = settle(base)
    if settled is not None:
        return settled
    failing = [a for a in base.assertions if not a.get("passed")
               and a.get("route") != selector_fix.CHECKER]
    head = (f"{len(failing)} of {len(base.assertions)} assertions failed" + _checker_words(base))
    refused = sorted(set(base.blocked) | set(again.get("blocked") or []))
    if not refused:
        base.evidence.append("the application started and became ready, and the page asked for "
                             "nothing outside it")
        base.classification = "application"
        base.blocking = base.required
        base.summary = head + "; " + replay_agreement.same_way_words(base.assertions) + "."
        return base
    # The failure reproduces, and so does what the sandbox refused: that
    # explains it as well as a defect would. Only the base revision passing
    # the same steps, under the same refusals, puts it on the change.
    base.evidence.append(f"{len(refused)} request(s) to other sites were refused by the sandbox, "
                         "the same in the replay: " + ", ".join(refused[:5]))
    ctrl = control() if control is not None else None
    if ctrl is None:
        return _incomplete(base, "undetermined",
                           head + "; they fail the same way without the model, with requests to "
                           "other sites refused, and the base revision could not be checked to "
                           "compare.",
                           "The refused requests may explain the failure as well as a defect "
                           "would; which it is was not established.")
    try:
        on_base = _replay_all(ctrl, art / "replay-base", app, steps, earlier)
    finally:
        _remove(ctrl)
    if on_base.get("start_failure") or not on_base.get("assertions"):
        base.evidence.append("the base revision could not be checked")
        return _incomplete(base, "undetermined",
                           head + "; requests to other sites were refused and the base revision "
                           "could not be checked to compare.",
                           "The refused requests may explain the failure as well as a defect would.")
    base_failed = {a["id"] for a in on_base["assertions"] if not a.get("passed")}
    new = [u for u in refused if u not in set(on_base.get("blocked") or [])]
    passes = not ({a["id"] for a in failing} & base_failed)
    if new:
        # The base page asked for none of these: the change made the page
        # need them. Whether the base passes says nothing here, since the
        # base usually lacks what the task asks for.
        base.evidence.append("on the base revision the page asked for none of these: "
                             + ", ".join(new[:5]) + (" (and it passes the same steps)" if passes
                                                     else " (it fails the same steps)"))
        return _incomplete(base, "change_dependency",
                           head + "; the change makes the page need resources the sandbox "
                           "refuses, so the check could not be completed. It is not shown to be a "
                           "defect and does not block, and it is not a pass.",
                           "Whether the page works where those resources load was not checked.")
    if passes:
        # The base asked for the same refused resources and passed: the
        # refusals do not explain the difference, the change does.
        base.evidence.append("on the base revision the same steps pass, with the same requests refused")
        base.classification = "application"
        base.blocking = base.required
        base.summary = (head + "; they fail the same way without the model, and pass on the base "
                        "revision under the same refusals, so the change is what differs.")
        return base
    base.evidence.append("on the base revision the page asked for the same resources, refused "
                         "the same way, and the same steps fail")
    return _incomplete(base, "environment",
                       head + "; the base revision needs the same refused resources and fails "
                       "too, so this environment cannot complete the check.",
                       "Whether the change does what it should was not shown.")


# On resume, gives the correction turn now to a taken-up browser acceptance result that still owes
# it (selector_fix.needs_turn, anchoring.needs_turn), in place.
# Returns: True when a turn ran; False without recorded steps, when its failure was not reproduced,
#   or when neither selector_fix nor anchoring gave a turn. The page names a record of then lacks
#   come from the session's trace (trace_names.fill) and, when still missing, from a fresh replay;
#   the outcome is then settled as browser acceptance settles it (settle, replay_agreement.apply).
# Side effects: a model call; browser replays; changes base's evidence, summary and outcome.
async def correct_recorded(base: SpecialistResult, *, traced, ticket, specialist, app_dir: Path,
                           run_dir: Path, app: dict | None, config, config_path,
                           round_no: int) -> bool:
    from harness.specialists import replay_agreement, selector_fix

    art = Path(run_dir) / base.artifacts
    try:
        steps = json.loads((art / "steps.json").read_text())
    except (OSError, ValueError):
        steps = []
    if not steps or not base.reproduced:
        return False
    # What the record lacks (the count and the page's names), from the
    # session's own trace; what the trace does not
    # show, from a replay of its recorded steps on the running candidate.
    from harness.specialists import trace_names

    trace_names.fill(base.assertions, art / "trace.zip")
    # The replays its run made, compared on every assertion, not only its failures.
    replay_agreement.mark_from_files(base.assertions, art)
    names = {}
    if any((selector_fix.not_found(a) and not a.get("page_names"))
           or (not a.get("passed") and a.get("kind") in selector_fix.TARGET_KINDS
               and "matches" not in a) for a in base.assertions):
        names = replay(app_dir, art / "replay-names", app, steps)
        replay_agreement.note(base.assertions, names, by="replay-names")
    await selector_fix.correct(base, traced=traced, ticket=ticket, specialist=specialist,
                               config=config, config_path=config_path, app_dir=app_dir, art=art,
                               app=app, steps=steps, replayed=names.get("assertions") or [],
                               round_no=round_no,
                               browser_settings={"app_dir": str(app_dir), "artifacts": str(art),
                                                 "app": app, "seconds": specialist.timeout_seconds,
                                                 "viewport": [1280, 800]})
    from harness.specialists import anchoring

    turn = selector_fix.turn_of(base.assertions)
    mine = anchoring.turn_of(base.assertions)
    if turn["state"] == "none" and mine["state"] == "none":
        return False
    if turn["state"] != "none":
        base.evidence = base.evidence + [
            selector_fix.OWED_WORDS + "for assertions whose selector matched nothing "
            "unanswered; " + selector_fix.turn_words(base.assertions, base.corrections)]
    if mine["state"] != "none":
        base.evidence = base.evidence + [
            selector_fix.OWED_WORDS + "for failed assertions tied to no criterion or "
            "contradicting another unanswered; " + anchoring.turn_words(
                base.assertions, base.corrections)]
    if settle(base) is None:
        failing = [a for a in base.assertions if not a.get("passed")
                   and a.get("route") != selector_fix.CHECKER]
        base.summary = (f"{len(failing)} of {len(base.assertions)} assertions failed"
                        + _checker_words(base) + "; "
                        + replay_agreement.same_way_words(base.assertions) + "."
                        + selector_fix.summary_words(base))
    replay_agreement.apply(base)
    return True


# Runs the visual inspection of one revision. Always advisory.
# Returns: the result: incomplete when the browser session did not start ("launch" for a resolved
#   launch that failed at a step other than the sandbox, else "undetermined"); inconclusive with
#   no screenshot or no answer; else "reported" with the findings that name a screenshot or closer
#   view shown (the others kept in dropped).
# Behaviour: measures each viewport's page first (one image limit is shared), plans tiles and
#   overviews (inspection.plan), sends tiles at one image pixel per page pixel and overviews
#   fitted to OVERVIEW_EDGE, lists what was not shown, and offers up to MAX_CLOSER_VIEWS closer
#   views (haskap_closer_view).
# Side effects: a browser session in the sandbox; screenshots and scaled copies under
#   specialists/inspection/; one model call with the images.
async def visual_inspection(*, traced, ticket, candidate_id: str | None, revision: str,
                            app_dir: Path, run_dir: Path, specialist, app: dict | None,
                            viewports, config, config_path, round_no: int) -> SpecialistResult:
    from harness.agents.schemas import VisualInspectionOut
    from harness.models import Role
    from harness.specialists import inspection

    who = candidate_id or "base"
    art = run_dir / "specialists" / "inspection" / f"{who}-r{round_no}"
    base = SpecialistResult(stage="inspection", role="visual_inspector",
                            profile=specialist.profile.ref, candidate_id=candidate_id,
                            revision=revision, outcome="inconclusive", authority="advisory",
                            summary="", artifacts=_rel(art, run_dir), label="Visual inspection")
    path = _open_path(app)
    try:
        s = browser.session(app_dir, art, app, seconds=specialist.timeout_seconds,
                            scale=inspection.CAPTURE_SCALE)
    except browser.BrowserError as exc:
        base.evidence = [f"start: {str(exc)[:600]}"]
        if _contract(app) and (exc.failure or {}).get("phase") not in (None, "", "sandbox"):
            return _incomplete(base, "launch", "Not inspected: the application did not become "
                               "ready. " + launch_words(exc.failure), "")
        return _incomplete(base, "undetermined", f"Not inspected: the application did not start. "
                           f"{str(exc)[:600]}",
                           "Not compared with the base revision; browser acceptance attributes "
                           "start failures.")
    sizes: list[tuple[int, int, int]] = []
    widths: list[int] = []
    shown: list[dict] = []
    try:
        # Every page measured first: the image limit is shared between them.
        for w, h in viewports:
            s.request({"op": "viewport", "width": int(w), "height": int(h)})
            s.request({"op": "goto", "path": path})
            page = s.request({"op": "page_size"}).get("page") or {}
            sizes.append((int(w), int(h), max(int(page.get("height") or h), 1)))
            widths.append(int(page.get("width") or w))
        plans = inspection.plan(sizes)
        for vp in plans:
            s.request({"op": "viewport", "width": vp.width, "height": vp.height})
            s.request({"op": "goto", "path": path})
            if vp.overview:
                r = s.request({"op": "screenshot", "name": f"overview-{vp.width}x{vp.height}",
                               "full_page": True, "scale": "css"})
                if r.get("screenshot"):
                    shown.append({"kind": "overview", "vp": vp, **r["screenshot"]})
            for t in vp.tiles:
                r = s.request({"op": "screenshot", "name": f"tile-{vp.width}x{vp.height}-y{t.top}",
                               "scale": "device", "clip": {"x": 0, "y": t.top, "width": vp.width,
                                                           "height": t.bottom - t.top}})
                if r.get("screenshot"):
                    shown.append({"kind": "tile", "vp": vp, "tile": t, **r["screenshot"]})
    finally:
        rec = s.close()
    base.console_errors = list(rec.get("console_errors") or [])
    base.page_errors = list(rec.get("page_errors") or [])
    base.blocked = list(rec.get("blocked") or [])
    if not shown:
        base.summary = "No screenshot could be taken."
        return base
    # What is sent: tiles at one image pixel per page pixel, the overview
    # scaled to fit; the captures are kept for closer views.
    images, lines, tiles = [], [], []
    for x in shown:
        cap = Path(x["path"])
        sent = cap.with_name(cap.stem + ".sent.png")
        vp = x["vp"]
        if x["kind"] == "tile":
            t = x["tile"]
            size = inspection.scaled_copy(cap, sent, (vp.width, t.bottom - t.top))
            tiles.append({"id": x["id"], "capture": str(cap), "size": list(size),
                          "scale": inspection.CAPTURE_SCALE, "page_top": t.top,
                          "viewport": [vp.width, vp.height]})
            prev = next((y for y in reversed(shown[:shown.index(x)]) if y["kind"] == "tile"
                         and y["vp"] is vp), None)
            lines.append(f"- {x['id']}: tile at {vp.width}x{vp.height}, page y {t.top}-{t.bottom} of "
                         f"{vp.page_height}, full detail"
                         + (f", overlapping {prev['id']} by {prev['tile'].bottom - t.top} px" if prev else ""))
        else:
            full = inspection.size_of(cap)
            size = inspection.scaled_copy(cap, sent, inspection.fit(full, inspection.OVERVIEW_EDGE))
            lines.append(f"- {x['id']}: overview of the whole page at {vp.width}x{vp.height}, "
                         f"{full[0]} by {full[1]} page pixels shown at {size[0]} by {size[1]} "
                         f"({round(100 * size[0] / max(full[0], 1))}%): layout only, too small to read")
        x["sent"], x["size"] = sent, list(size)
        images.append(sent)
    missing = [f"- {vp.width}x{vp.height}: page y {a}-{b} (below the last tile; at most "
               f"{inspection.MAX_TILES} tiles a viewport and {inspection.MAX_IMAGES} images)"
               for vp in plans for a, b in vp.not_inspected]
    missing += [f"- {vp.width}x{vp.height}: page x {vp.width}-{pw} (wider than the viewport)"
                for vp, pw in zip(plans, widths, strict=True) if pw > vp.width]
    base.screenshots = [{"id": x["id"], "name": x["name"], "viewport": x["viewport"], "url": x["url"],
                         "kind": x["kind"], "path": _rel(x["sent"], run_dir),
                         "capture": _rel(Path(x["path"]), run_dir), "size": x["size"],
                         **({"page": [x["tile"].top, x["tile"].bottom]} if x["kind"] == "tile" else {})}
                        for x in shown]
    facts = "\n".join(f"- {e[:300]}" for e in base.page_errors + base.console_errors) or "- none"
    closer_dir = art / "closer"
    closer_dir.mkdir(parents=True, exist_ok=True)
    message = (_ticket_text(ticket)
               + f"\nScreenshots of revision {revision[:12]}, taken by the harness, in order:\n"
               + "\n".join(lines)
               + ("\n\nNot shown, so not inspected:\n" + "\n".join(missing) if missing else
                  "\n\nEvery part of each page is in a tile.")
               + f"\n\nYou may ask for up to {inspection.MAX_CLOSER_VIEWS} closer views of a tile with "
                 "haskap_closer_view."
               + "\n\nPage errors and console errors the harness recorded (facts, not "
                 "findings):\n" + facts + "\n")
    digests = " ".join(hashlib.sha256(Path(p).read_bytes()).hexdigest()[:16] for p in images)
    out, _conv = await traced(
        stage="inspection", role=Role.VISUAL_INSPECTOR, spec=specialist.model, message=message,
        response_schema=VisualInspectionOut, config=config, config_path=config_path,
        candidate_id=candidate_id, round=round_no, usage_id=f"visual-inspector-{who}",
        images=images,
        views={"tiles": tiles, "artifacts": str(closer_dir), "limit": inspection.MAX_CLOSER_VIEWS},
        identity=f"{message}\nIMAGES {digests}\nROUND {round_no}\nREVISION {revision}")
    try:
        closer = json.loads((closer_dir / "closer_views.json").read_text())
    except (OSError, ValueError):
        closer = []
    base.inspected = {
        "viewports": [{"viewport": [vp.width, vp.height], "page": [pw, vp.page_height],
                       "tiles": len(vp.tiles), "overlap": vp.overlap, "overview": vp.overview,
                       "inspected": vp.inspected, "not_inspected": vp.not_inspected,
                       "not_inspected_x": [[vp.width, pw]] if pw > vp.width else []}
                      for vp, pw in zip(plans, widths, strict=True)],
        "closer_views": [{**c, "path": _rel(Path(c["path"]), run_dir)} for c in closer],
        "limits": {"max_images": inspection.MAX_IMAGES, "max_tiles": inspection.MAX_TILES,
                   "max_closer_views": inspection.MAX_CLOSER_VIEWS,
                   "image_edge": inspection.IMAGE_EDGE, "capture_scale": inspection.CAPTURE_SCALE},
    }
    if out is None:
        base.summary = "The inspection returned no answer; the screenshots are kept."
        return base
    known = {x["id"] for x in shown} | {c["id"] for c in closer}
    base.answer = out.model_dump()
    for f in out.findings:
        (base.findings if f.screenshot in known else base.dropped).append(f.model_dump())
    base.outcome = "reported"
    gaps = sum(len(v["not_inspected"]) + len(v["not_inspected_x"]) for v in base.inspected["viewports"])
    base.summary = (f"{len(base.findings)} finding(s) across {len(shown)} screenshot(s)"
                    + (f" and {len(closer)} closer view(s)" if closer else "") + "."
                    + (f" {gaps} part(s) of the pages were not shown and not inspected." if gaps else "")
                    + (f" {len(base.dropped)} finding(s) named no screenshot shown and were "
                       "dropped." if base.dropped else "") + (f" {out.overall}" if out.overall else ""))
    return base


# ------------------------------------------------------------------ test engineer

# Whether path matches one of TEST_PATTERNS (fnmatch, whose * also matches "/").
def _matches(path: str) -> bool:
    return any(fnmatch.fnmatch(path, pat) for pat in TEST_PATTERNS)


# Returns why a test engineer's commit is rejected: it changes existing files, adds a file that
# matches no TEST_PATTERNS entry, or adds nothing; "" when it adds test files only.
def check_test_commit(added: list[str], changed: list[str]) -> str:
    if changed:
        return "it changes existing files: " + ", ".join(sorted(changed)[:8])
    bad = [p for p in added if not _matches(p)]
    if bad:
        return "it adds files that are not tests: " + ", ".join(sorted(bad)[:8])
    if not added:
        return "it adds no test file"
    return ""


# The tests the test engineer wrote first: their files (path -> text), what each covers, the
# untestable items, their results on the base, the commit, why the set was rejected ("" when
# accepted), and the test-first contract with coverage and remaining problems. Replaced as a
# whole when the correction turn's tests are accepted (engine.Hooks._correct).
@dataclass
class AcceptanceTests:
    files: dict[str, str]          # path -> content
    tests: list[dict]
    untestable: list[dict]
    base_results: dict[str, str]   # test id -> passed | failed
    commit: str
    rejected: str = ""
    # The test-first contract (harness.decide.test_first): the interface the
    # tests use, the decisions made for open criteria, each criterion's
    # coverage and what is still wrong with it.
    contract: list[dict] = field(default_factory=list)
    decisions: list[dict] = field(default_factory=list)
    coverage: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    # Returns the interface and decisions every builder implements, whether or not the tests are
    # shared with it; "" for a rejected set.
    def contract_brief(self) -> str:
        from harness.decide.test_first import contract_text

        return "" if self.rejected else contract_text(self.contract, self.decisions)

    # Returns the test's result on the base; a file-level result (a file that failed to load) stands
    # for each test in it; "" when unknown.
    def base_state(self, test_id: str) -> str:
        return self.base_results.get(test_id) or self.base_results.get(test_id.split("::", 1)[0], "")

    # Returns the tests as builders are told them: each test with what it covers and its base result,
    # the criteria not checked by behaviour, and each file (its first 6000 characters); "" for a
    # rejected set.
    def brief(self) -> str:
        if self.rejected:
            return ""
        lines = [("ACCEPTANCE TESTS (written from the definition of done before building; "
                  "they must pass, and you must not change them. To run them while you work, "
                  "write each file below into your working directory unchanged: the harness "
                  "runs its own copy on your candidate):")]
        for t in self.tests:
            state = self.base_state(t.get("test_id", ""))
            lines.append(f"- {t.get('test_id')}: covers {t.get('covers')}"
                         + (f"; checks: {t['behaviour']}" if t.get("behaviour") else "")
                         + (" (fails on the base: not implemented yet, as expected)" if state == "failed"
                            else f" (on the base it {state})" if state else ""))
        weak = [c for c in self.coverage if c.get("status") in ("existence_only", "uncovered",
                                                                "not_implemented_yet")]
        if weak:
            lines.append("CRITERIA THESE TESTS DO NOT CHECK BY BEHAVIOUR (add tests that exercise "
                         "them, naming each with `# covers: ACn`):")
            lines += [f"- {c.get('id')}: {c.get('note') or c.get('status')}" for c in weak]
        for path, text in self.files.items():
            lines.append(f"\n--- {path}\n{text[:6000]}")
        return "\n".join(lines)


# Runs only these test files with pytest, confined (test_report.run).
# Returns: (test id -> passed or failed, the report: how the runner ended, its bounded and
#   redacted output, and each failing test's kind, cause and excerpt).
def run_selected_report(command_files: list[str], cwd: Path,
                        timeout: int = 600) -> tuple[dict[str, str], dict]:
    from harness.specialists import test_report

    return test_report.run(command_files, cwd, timeout)
