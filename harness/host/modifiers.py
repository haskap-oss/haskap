# harness/host/modifiers.py
# Purpose: Run modifiers: how one run goes, without changing its workflow. Haskap attaches them
#   from the person's answers (or the person does), for the whole run or one step; they are
#   never stored in a saved workflow, only with the run (host/run.json, and a host_modifiers
#   event on its records). A closed registry of kinds (KINDS), each with its settings' schema,
#   its scope (run, step, or either) and per-adapter support in the contract style of
#   connections: an entry supports a modifier, or it does not apply to it (what the manifest
#   itself says: a model for an entry that calls none, tests for one that changes no files), or
#   its manifest declares an exception with a plain reason (``modifiers.exceptions``), so
#   Haskap never offers one an entry cannot honour (tests/entries/test_modifiers.py holds every
#   listed entry to it, both ways).
#   The kinds: spread reviewers (Haskap's reviews by models of other families than the
#   builders'), the model of a step, a step's spending cap and time limit, a checkpoint before
#   a step (or at a declared point between an entry's own steps), this run's approval mode
#   (any mode; real-world actions, risk tier R3, and a GitHub project's changes still always
#   ask), tests that must pass (Haskap's fail-to-pass check), and where deliverables go (a
#   branch, a pull request, a folder or only the run). "A machine per step" places that step on a
#   machine (an Incus instance there: harness.machines.placement), as its entry's compute
#   support allows.
# Used by: harness.host.cli (`harness host run --modifiers`), harness.host.graph (each one's
#   effect), harness.host.apply (approval mode, where deliverables go), harness.entries.manifest
#   (ModifierException names a kind), harness.ui.host_runs, tests/host/test_host_modifiers.py,
#   tests/entries/test_modifiers.py.

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from harness.runtime.typed import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
)


class _Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SpreadReviewers(_Settings):
    # "route/model" reviewers to use first; none: Haskap picks connected models of other
    # families than the builders'.
    models: list[StrictStr] = Field(default_factory=list)


class ModelOfStep(_Settings):
    model: StrictStr


# ``max_requests`` is the step's own request limit, which wins over the person's choice for the
# entry and for every entry (harness.runtime.request_limit), higher or lower, or "none".
class SpendingCap(_Settings):
    max_usd: StrictFloat | StrictInt | None = None
    max_requests: StrictInt | Literal["none"] | None = None


class TimeLimit(_Settings):
    seconds: StrictInt = Field(ge=10, le=7 * 24 * 3600)


class Checkpoint(_Settings):
    question: StrictStr = ""
    # A point between the step's entry's own steps (its manifest's injection.between): Haskap
    # holds it there instead of asking before the step.
    after_own: StrictStr = ""


class ApprovalMode(_Settings):
    mode: Literal["ask", "auto_checks", "full_auto"]


class TestsMustPass(_Settings):
    command: StrictStr = ""
    fail_to_pass: list[StrictStr] = Field(default_factory=list)


class DeliverablesTo(_Settings):
    to: Literal["branch", "pull_request", "folder", "run_only"]
    folder: StrictStr = ""
    branch: StrictStr = ""


# What the plan inferred a step on a machine needs beyond its manifest (harness.machines.fit:
# shown in the plan, checked again before the step starts there).
class InferredNeeds(_Settings):
    gpu: bool = False
    gpu_memory_gb: StrictFloat | StrictInt | None = Field(default=None, gt=0, le=512)
    disk_gb: StrictFloat | StrictInt | None = Field(default=None, gt=0, le=100_000)
    why: StrictStr = ""


class MachineOfStep(_Settings):
    machine: StrictStr
    needs: InferredNeeds | None = None


def _machine_words(s: dict) -> str:
    from harness.machines import fit

    need = fit.inferred_words(s.get("needs") or {})
    if s["machine"] == "local":
        return "This step runs on this PC"
    return (f"This step runs on the machine {s['machine']}"
            + (f", which must have {need}" if need else ""))


# One kind of modifier: its id, its name and what it does in words, its scopes, its settings'
# schema, and whether it can be attached yet (a slot another part of Haskap fills says who).
@dataclass(frozen=True)
class Kind:
    id: str
    name: str
    scopes: tuple[str, ...]
    schema: type[_Settings]
    words: Callable[[dict], str]
    available: bool = True
    slot_for: str = ""


def _cap_words(s: dict) -> str:
    most, n = s.get("max_usd"), s.get("max_requests")
    parts = ([f"${most:g}"] if most is not None else []) + (
        [f"{n} model requests"] if n is not None and n != "none" else [])
    if n == "none":
        return ("No request limit for this step" + (f"; at most {parts[0]}" if parts else "")
                + "; its time limit still applies")
    return "At most " + " and ".join(parts) + " for this step"


KINDS: dict[str, Kind] = {k.id: k for k in (
    # (Its id stays for runs started before; Spread models, on the plan's card, attaches it.)
    Kind("spread_reviewers", "Spread models", ("run",), SpreadReviewers,
         lambda s: ("Reviews by models of other families than the builders'"
                    + (f", first {', '.join(s['models'])}" if s.get("models") else ""))),
    Kind("model", "Model for a step", ("step",), ModelOfStep,
         lambda s: f"This step runs on {s['model']}"),
    Kind("spending_cap", "Spending cap for a step", ("step",), SpendingCap, _cap_words),
    Kind("time_limit", "Time limit for a step", ("step",), TimeLimit,
         lambda s: f"This step stops after {s['seconds']} s"),
    Kind("checkpoint", "Checkpoint", ("step",), Checkpoint,
         lambda s: (f"Held after its own step {s['after_own']} for you" if s.get("after_own")
                    else "Asks you before this step starts")),
    Kind("approval_mode", "Approval mode for this run", ("run",), ApprovalMode,
         lambda s: {"ask": "Asks you every time", "auto_checks":
                    "Approved for you when Haskap's checks pass",
                    "full_auto": "Full auto"}[s["mode"]]
         + "; real-world actions always ask"),
    Kind("tests_must_pass", "Tests must pass", ("run", "step"), TestsMustPass,
         lambda s: ("Its tests must pass" + (f" ({s['command']})" if s.get("command") else "")
                    + (f", and {len(s['fail_to_pass'])} must fail before and pass after"
                       if s.get("fail_to_pass") else ""))),
    Kind("deliverables_to", "Where deliverables go", ("run",), DeliverablesTo,
         lambda s: {"branch": "An approved change goes on a branch of your repository",
                    "pull_request": ("An approved change goes on a branch, ready for you to "
                                     "open a pull request"),
                    "folder": f"Approved deliverables are copied to {s.get('folder')}",
                    "run_only": "Deliverables stay in the run"}[s["to"]]),
    # The machines' work (harness.machines): the step runs in an Incus instance there.
    Kind("machine", "Machine for a step", ("step",), MachineOfStep, _machine_words),
)}
# How strict each approval mode is (more asks more).
_STRICT = {"full_auto": 0, "auto_checks": 1, "ask": 2}


# ------------------------------------------------------------------ support per adapter

def _code(m) -> bool:
    return any(o.kind in ("files", "candidate") for p in m.entry_points for o in p.outputs)


def _calls_model(m) -> bool:
    return getattr(m, "models", None) is None or getattr(m.models, "protocol", "") != "none"


def _gated(m, connection: str) -> bool:
    from harness.entries import support

    return bool(connection) and getattr(m, "models", None) is not None \
        and m.models.connections.get(connection) == "native" \
        and support.NATIVE_WAY.get(connection) == "gate"


# Returns: Whether ``m``'s adapter has Haskap count its requests itself (its LaunchPlan's
#   meter_bound: harness.entries.meter_service), which a spending cap in requests sets.
def _metered(m) -> bool:
    from harness.entries import registry

    try:
        e = registry.get(m.id)
        return e is not None and "meter_bound=" in (e.adapter_dir / "runner.py").read_text(
            encoding="utf-8")
    except (OSError, ValueError):
        return False


# Returns: Why modifier ``kind`` does not apply to manifest ``m`` at all, from what the manifest
#   itself says ("" when it applies).
def not_applicable(m, kind: str) -> str:
    if kind in ("model", "spending_cap") and not _calls_model(m):
        return "it calls no model"
    if kind == "tests_must_pass" and not _code(m):
        return "it makes no change to your files to test"
    return ""


# Returns: What ``m``'s adapter does not deliver of modifier ``kind`` on ``connection`` ("" for
#   any), whatever its manifest declares (support.gap's style).
def gap(m, kind: str, connection: str = "") -> str:
    if not_applicable(m, kind) or not KINDS[kind].available:
        return ""
    if kind == "machine":
        return _machine_gap(m, connection)
    if kind == "spending_cap" and _gated(m, connection) and not _metered(m):
        return ("on this connection its requests go through its own sign-in, not Haskap's "
                "proxy, and Haskap does not count them while it runs")
    return ""


# Returns: (status, why) of modifier ``kind`` for manifest ``m`` on ``connection`` ("" for the
#   adapter as a whole): "supported"; "not_applicable" with why; "exception" with its declared
#   reason; "unsupported" with the gap's words when nothing is declared (a contract failure);
#   "not_available" for a slot not filled yet.
def support(m, kind: str, connection: str = "") -> tuple[str, str]:
    k = KINDS.get(kind)
    if k is None:
        return "unsupported", f"there is no modifier {kind!r}"
    if not k.available:
        return "not_available", f"not available yet: {k.slot_for}"
    why = not_applicable(m, kind)
    if why:
        return "not_applicable", why
    declared = exception(m, kind, connection)
    if declared is not None:
        return "exception", " ".join(declared.reason.split())
    if kind == "machine":
        # The compute contract's own exceptions (manifest exceptions: on "machine") say why.
        why = _machine_exception(m, connection)
        if why:
            return "exception", why
    why = gap(m, kind, connection)
    if why:
        return "unsupported", why
    return "supported", ""


# Returns: What ``m``'s adapter does not do on a machine on ``connection`` (every connection
#   when ""), from the compute contract (harness.entries.support.gap on "machine").
def _machine_gap(m, connection: str) -> str:
    from harness.entries import manifest, support

    for c in [connection] if connection else list(manifest.CONNECTIONS):
        if not connection and m.exception(c, "machine") is not None:
            continue
        why = support.gap(m, c, "machine")
        if why:
            return why
    return ""


# Returns: The reason of ``m``'s compute exception on a machine for ``connection`` (for "": one
#   that covers every connection), or "".
def _machine_exception(m, connection: str) -> str:
    from harness.entries import manifest

    cells = [connection] if connection else list(manifest.CONNECTIONS)
    found = [m.exception(c, "machine") for c in cells]
    if all(x is not None for x in found) and found:
        return " ".join(found[0].reason.split())
    return ""


# Returns: The exception ``m`` declares for modifier ``kind`` on ``connection`` (one for every
#   connection, or for that one), or None.
def exception(m, kind: str, connection: str = ""):
    sup = getattr(m, "modifiers", None)
    for x in (sup.exceptions if sup is not None else ()):
        if x.modifier == kind and (not x.connection or x.connection == connection):
            return x
    return None


# Returns: The support matrix of ``m``: {kind: {"status", "why"}}, for its page and the planner.
def matrix(m, connection: str = "") -> dict[str, dict]:
    return {k: dict(zip(("status", "why"), support(m, k, connection), strict=True))
            for k in KINDS}


# ------------------------------------------------------------------ attached to a run

class ModifierError(ValueError):
    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


# Returns: Modifiers ``given`` (a list of {"kind", "step"?, "settings"?}) checked for workflow
#   ``wf`` (harness.host.workflow.HostWorkflow) run on ``model``: each a known kind that can be
#   attached, in a scope it has, on a step of the workflow that can take it, its settings by its
#   schema, honoured by the step's entry on its connection (support), once per kind and step.
#   Each comes back as {"kind", "scope", "step", "settings", "words"}.
# Errors: ModifierError with every problem.
def check(given, wf, model: str) -> list[dict]:
    from harness.entries import registry
    from harness.entries import support as sup

    if given in (None, ""):
        return []
    if not isinstance(given, list):
        raise ModifierError(["modifiers are a list"])
    out, problems, seen = [], [], set()
    for i, g in enumerate(given):
        where = f"modifier {i + 1}"
        if not isinstance(g, dict) or set(g) - {"kind", "step", "settings"}:
            problems.append(f"{where}: give its kind, step and settings only")
            continue
        k = KINDS.get(str(g.get("kind") or ""))
        if k is None:
            problems.append(f"{where}: there is no modifier {g.get('kind')!r} "
                            f"(there are {', '.join(KINDS)})")
            continue
        where = f"{k.name}"
        if not k.available:
            problems.append(f"{where} is not available yet ({k.slot_for})")
            continue
        step = str(g.get("step") or "")
        scope = "step" if step else "run"
        if scope not in k.scopes:
            problems.append(f"{where} is for " + (" or ".join(
                "the whole run" if s == "run" else "one step" for s in k.scopes)))
            continue
        try:
            settings = k.schema.model_validate(g.get("settings") or {}).model_dump()
        except ValueError as exc:
            problems.append(f"{where}: its settings are not right: {exc}")
            continue
        if (k.id, step) in seen:
            problems.append(f"{where} is given twice" + (f" for {step}" if step else ""))
            continue
        seen.add((k.id, step))
        node = wf.node(step) if step else None
        if step and (node is None or node.type not in ("entry", "agent", "extracted")):
            problems.append(f"{where}: {step!r} is not an entry, agent or extracted step of "
                            "this workflow")
            continue
        targets = [node] if node is not None else [
            n for n in wf.nodes if n.type in ("entry", "agent", "extracted")]
        why = _settings_problem(k.id, settings, node, model)
        if why:
            problems.append(f"{where}: {why}")
            continue
        refused = []
        for n in targets:
            eid = n.entry if n.type in ("entry", "extracted") else n.agent
            e = registry.get(eid)
            if e is None:
                continue
            route = (getattr(n, "model", "") or model).split("/", 1)[0]
            conn = sup.connection_of(route) if route else ""
            status, why = support(e.manifest, k.id, conn)
            if k.id == "spending_cap" and settings.get("max_usd") is not None \
                    and _gated(e.manifest, conn):
                status, why = "unsupported", ("a plan's requests have no price to count there: "
                                              "cap its model requests")
            if status in ("unsupported", "exception") or (
                    status == "not_applicable" and node is not None):
                refused.append(f"{e.manifest.name} at {n.id}: {why}")
        if refused and (node is not None or len(refused) == len(targets)):
            problems.append(f"{where} cannot be honoured: " + "; ".join(refused))
            continue
        out.append({"kind": k.id, "scope": scope, "step": step, "settings": settings,
                    "words": k.words(settings)})
    if problems:
        raise ModifierError(problems)
    return out


# Returns: Why ``settings`` of modifier ``kind`` (on ``node``, None for the run) cannot be used.
def _settings_problem(kind: str, s: dict, node, model: str) -> str:
    from harness.host import workflow as hw

    if kind == "model" and ("/" not in s["model"] or not s["model"].split("/", 1)[1]):
        return f"the model is route/model, not {s['model']!r}"
    if kind == "spending_cap":
        from harness.runtime import request_limit

        if s["max_usd"] is None and s["max_requests"] is None:
            return "give at most how many dollars or model requests (or both)"
        if (s["max_usd"] is not None and s["max_usd"] <= 0) or (
                s["max_requests"] not in (None, "none") and s["max_requests"] < 1):
            return "a cap is more than nothing"
        if s["max_requests"] not in (None, "none") and s["max_requests"] > request_limit.MAX:
            return f"a limit of requests is at most {request_limit.MAX:,}, or none"
    if kind == "spread_reviewers":
        bad = hw.check_setting_problems([], [], s["models"])
        if bad:
            return "; ".join(bad)
    if kind == "tests_must_pass":
        bad = hw.check_setting_problems(s["fail_to_pass"], [], [])
        if bad:
            return "; ".join(bad)
        if not s["command"].strip() and not s["fail_to_pass"]:
            return "give the test command, or the tests that must fail before and pass after"
    if kind == "checkpoint" and s["after_own"]:
        from harness.entries import injection, registry

        eid = getattr(node, "entry", "") or getattr(node, "agent", "")
        e = registry.get(eid) if eid else None
        declared = {b.after for b in injection.of(e.manifest).between} if e else set()
        if s["after_own"] not in declared:
            return (f"{s['after_own']!r} is not a point between its entry's own steps "
                    f"(it has {', '.join(sorted(declared)) or 'none'})")
    if kind == "machine" and s["machine"] != "local":
        # ("local" is this computer, in Haskap's own sandbox: it needs no Incus.)
        from harness.machines import placement

        why = placement.problem(s["machine"])
        if why:
            return f"{s['machine']}: {why}"
    if kind == "deliverables_to":
        if s["to"] == "folder":
            p = Path(s["folder"]).expanduser()
            if not s["folder"] or not p.is_absolute():
                return "the folder is a full path"
            home = Path.home().resolve()
            if p.resolve() != home and home not in p.resolve().parents:
                return "the folder is inside your home folder"
        elif s["folder"]:
            return "a folder is only for deliverables that go to a folder"
        if s["branch"] and (s["to"] not in ("branch", "pull_request") or not __import__("re")
                            .fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,100}", s["branch"])
                            or ".." in s["branch"] or s["branch"].endswith((".lock", "/"))):
            return "the branch is a plain branch name, for a branch or a pull request"
    return ""


# Returns: The modifier of ``kind`` for step ``step`` of ``run`` (its step's own, else the run's
#   when the kind may be for the run), or None: its settings.
def of(run, kind: str, step: str = "") -> dict | None:
    mods = list(getattr(run, "modifiers", ()) or ())
    own = next((m for m in mods if m["kind"] == kind and m["step"] == step and step), None)
    if own is not None:
        return own["settings"]
    whole = next((m for m in mods if m["kind"] == kind and not m["step"]), None)
    return whole["settings"] if whole is not None else None


# Gives ``run`` (a harness.host.graph.HostRun) its run-wide modifiers' effects on its settings:
# spread reviewers (the reviewers given first, then connected models of other families than
# the run's), tests that must pass (the run's test command and fail-to-pass tests).
def apply_to_run(run) -> None:
    s = of(run, "spread_reviewers")
    if s is not None:
        from harness.checks import review as rv
        from harness.providers import family_of

        try:
            mine = family_of(run.model)
        except (ValueError, KeyError):
            mine = ""
        others = []
        for m in rv.connected():
            try:
                fam = family_of(m)
            except (ValueError, KeyError):
                continue
            if fam and fam != mine:
                others.append(m)
        run.reviewers = tuple(dict.fromkeys([*s["models"], *others, *run.reviewers]))
    t = of(run, "tests_must_pass")
    if t is not None:
        if t["command"]:
            run.tests = t["command"]
        run.fail_to_pass = tuple(dict.fromkeys([*run.fail_to_pass, *t["fail_to_pass"]]))


# Returns: The approval mode ``mode`` (the Settings one) as this run's modifier makes it.
def approval_mode(run, mode: str) -> str:
    s = of(run, "approval_mode")
    return s["mode"] if s is not None else mode


# Returns: Whether ``a`` is stricter than ``b`` (asks more).
def stricter(a: str, b: str) -> bool:
    return _STRICT.get(a, 2) > _STRICT.get(b, 2)


# Returns: The modifiers as the host_modifiers event records them.
def recorded(mods: list[dict]) -> list[dict[str, str]]:
    return [{"kind": m["kind"], "scope": m["scope"], "step": m["step"],
             "settings": json.dumps(m["settings"], sort_keys=True), "words": m["words"]}
            for m in mods]
