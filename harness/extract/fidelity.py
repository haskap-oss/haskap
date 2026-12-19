# harness/extract/fidelity.py
# Purpose: The fidelity-suite runner. For every case of an entry's fidelity suite
#   (adapters/<id>_adapter/extraction/fidelity.yaml: a task, starting files, settings and a
#   model script) it runs three things against the same scripted model: the original entry,
#   unmodified, in its own jail through harness.entries.run; the instrumented clone the same
#   way, recording every branch arm it takes; and the extracted spec on the reference
#   executor (harness.extract.executor). It then checks that the clone behaved exactly as
#   the original (trajectory, files, requests), that the extracted agent did too (the same
#   messages in the same order, exit status, submission, files, number of model requests,
#   and the same prompts and tool schemas on the wire), that both took the same branch
#   arms, and, over the whole suite, that every reachable arm of the spec was taken, no arm
#   declared unreachable was, and no arm was seen that the spec does not declare.
# Used by: scripts/extract_entry.py (fidelity), tests/extract/test_fidelity.py.
#
# The original and the clone run exactly as a run starts the entry; only documented options
# are added (a case's settings, e.g. -c agent.step_limit=2), and for the clone its copy and
# the recorder go first on PYTHONPATH. The adapter's runner is wrapped for that and given to
# harness.entries.run.run_entry as its runner.
#
# An entry without an instrumented clone (extraction.yaml ``method: wire``, e.g. Codex CLI)
# runs its suite through run_wire_suite: the original in its jail and the extracted spec on
# harness.extract.responses_agent, compared request by request on the wire (every request's
# instructions, input items, tools and settings, in harness.extract.wire's comparable form),
# by exit, last message and files; the original's branch arms are read from its traffic.
# With ``in_jail`` the extracted agent is run as a host step runs it instead (in the entry's
# jail, under the same entry run as the original, harness.host.extracted.Runner), its arms
# read from its trajectory.

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import SimpleNamespace

import yaml

from harness.extract import agentspec, executor, recorder, standin
from harness.extract.clone import OBSERVE_DIR, Clone, ExtractionConfig
from harness.runtime import file_lock, socket_path

OBSERVE_FILE = "hx-observe.jsonl"
NORMAL_EXITS = frozenset({"Submitted", "LimitsExceeded", "TimeExceeded", "RepeatedFormatError"})


# --- the suite -----------------------------------------------------------------------------

@dataclass(frozen=True)
class Case:
    id: str
    summary: str
    task: str
    script: list
    files: dict = field(default_factory=dict)
    settings: dict = field(default_factory=dict)
    expect: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Suite:
    entry_point: str
    model: str
    provider: str
    prices: dict
    # How a setting reaches the original: the option that replaces a value the runner
    # passes ({setting: "-l"}), or else the option template for any setting by its path.
    replace_option: dict
    setting_option: tuple[str, ...]
    trajectory: str
    cases: tuple[Case, ...]


# Returns: The suite file ``path``; on Windows each case with what its ``windows`` gives in the
#   place of its own (a script's commands for the shell the agent has there).
def _read_suite(path: Path) -> dict:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    for case in data["cases"]:
        there = case.pop("windows", {})
        if sys.platform == "win32":
            case.update(there)
    return data


# Returns: The suite in ``path``.
def load_suite(path: Path) -> Suite:
    data = _read_suite(path)
    return Suite(
        entry_point=data["entry_point"], model=data["model"], provider=data["provider"],
        prices=data.get("prices") or {}, replace_option=data.get("replace_option") or {},
        setting_option=tuple(data.get("setting_option") or ("-c", "{path}={value}")),
        trajectory=data.get("trajectory", "trajectory.traj.json"),
        cases=tuple(Case(id=c["id"], summary=c.get("summary", ""), task=c["task"],
                         script=list(c["script"]), files=dict(c.get("files") or {}),
                         settings=dict(c.get("settings") or {}),
                         expect=dict(c.get("expect") or {})) for c in data["cases"]))


# --- running each side ---------------------------------------------------------------------

@dataclass
class Side:
    name: str
    status: str  # Haskap's outcome: completed, failed or stopped
    exit_status: str
    submission: str
    messages: list
    files: dict
    requests: list  # each model request's messages, as the model received them
    arms: Counter = field(default_factory=Counter)
    events: list = field(default_factory=list)
    detail: str = ""
    wire_tools: list = field(default_factory=list)  # the tools each request offered


class _Wrapped:
    """The adapter's runner, unchanged, with a case's documented options added and, for the
    clone, its copy and the recorder first on PYTHONPATH."""

    def __init__(self, inner, suite: Suite, doc: dict, settings: dict,
                 clone_root: Path | None, observe_dir: Path | None) -> None:
        self.inner, self.suite, self.doc = inner, suite, doc
        self.settings, self.clone_root, self.observe_dir = settings, clone_root, observe_dir

    def prepare(self, ctx):
        plan = self.inner.prepare(ctx)
        argv = list(plan.argv)
        declared = self.doc["metadata"]["haskap"]["settings"]
        for name, value in self.settings.items():
            text = value if isinstance(value, str) else json.dumps(value)
            option = self.suite.replace_option.get(name)
            if option:
                argv[argv.index(option) + 1] = text
                continue
            argv += [part.replace("{path}", declared[name]["path"]).replace("{value}", text)
                     for part in self.suite.setting_option]
        env, ro = dict(plan.env), tuple(plan.ro)
        if self.clone_root is not None:
            env["PYTHONPATH"] = os.pathsep.join(p for p in (
                str(self.clone_root / "src"), str(self.observe_dir), env.get("PYTHONPATH", ""))
                if p)
            env["HX_OBSERVE_FILE"] = str(ctx.outputs_dir / OBSERVE_FILE)
            ro += (self.clone_root, self.observe_dir)
        return replace(plan, argv=tuple(argv), env=env, ro=ro)

    def interpret(self, ctx, returncode, outputs, problems):
        return self.inner.interpret(ctx, returncode, outputs, problems)


class _AllowAll:
    """The run's safety check for a fidelity case: its scripted commands are fixed and
    harmless, and the check is Haskap's, not the entry's (not part of what is extracted)."""

    async def check(self, action, **_kw):
        from harness.runtime import risk_checker

        return risk_checker.Decision(True, "a fidelity case's scripted command")


def _workspace(root: Path, files: dict) -> Path:
    root.mkdir(parents=True)
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


# Returns: Every file under ``root`` and its text ("<binary>" when not UTF-8).
def snapshot(root: Path) -> dict:
    out = {}
    for p in sorted(Path(root).rglob("*")):
        if p.is_file():
            try:
                out[p.relative_to(root).as_posix()] = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                out[p.relative_to(root).as_posix()] = "<binary>"
    return out


# Runs the original entry (or, with ``clone``, the instrumented clone) on ``case`` in its
# jail, against the stand-in. ``run_dir``, ``clone`` and ``observe_dir`` must be under
# ``root``, or be ``clone`` itself: the places the broker lets this run reach.
# Returns: The Side.
def run_jailed(cfg: ExtractionConfig, suite: Suite, doc: dict, case: Case, run_dir: Path,
               root: Path, *, clone: Path | None = None, observe_dir: Path | None = None) -> Side:
    from harness.entries import broker
    from harness.entries import run as entry_run

    ws = _workspace(run_dir / "ws", case.files)
    task = run_dir / "task.md"
    task.write_text(case.task, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxf-", dir=socket_path.SHORT_DIR))
    reach = [root, *([clone] if clone else [])]
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=reach).start()
    from harness.extract import wire

    runner = _Wrapped(wire.original_runner(cfg.entry.id), suite, doc, case.settings, clone,
                      observe_dir)
    try:
        with standin.StandIn(case.script, suite.model) as model:
            outcome = entry_run.run_entry(
                cfg.entry.id, suite.entry_point, proxy_state=wire.compared_state(),
                proxy_port=model.port, provider=suite.provider, workspace=ws,
                outputs_dir=run_dir / "out", scratch=run_dir / "scratch",
                inputs={"task": task}, connection="api_key", model=suite.model,
                checker=_AllowAll(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
                runner=runner)
            requests = [r["body"] for r in model.requests]
    finally:
        b.stop()
        file_lock.rmtree(ptmp, ignore_errors=True)
    traj_path = run_dir / "out" / suite.trajectory
    traj = json.loads(traj_path.read_text(encoding="utf-8")) if traj_path.is_file() else {}
    info = traj.get("info") or {}
    messages = traj.get("messages") or []
    events = recorder.read(run_dir / "out" / OBSERVE_FILE) if clone else []
    return Side(name="clone" if clone else "original", status=outcome.status,
                exit_status=str(info.get("exit_status", "")),
                submission=str(info.get("submission", "")), messages=messages,
                files=snapshot(ws), requests=[r.get("messages") or [] for r in requests],
                arms=recorder.arms_from_clone(doc, events, messages) if clone else Counter(),
                events=events, detail=outcome.detail,
                wire_tools=[r.get("tools") for r in requests])


# Runs the extracted spec on the reference executor on ``case``.
# Returns: The Side (its arms are the executor's decisions and its template arms).
def run_extracted(doc: dict, suite: Suite, case: Case, run_dir: Path,
                  sleep: Callable[[float], None] | None = None) -> Side:
    ws = _workspace(run_dir / "ws", case.files)
    model = standin.ScriptedModel(case.script, suite.model, suite.prices)
    kw = {"sleep": sleep} if sleep else {}
    result = executor.run(doc, model, {"task": case.task}, ws, settings=case.settings, **kw)
    arms = Counter(result.decisions)
    arms.update(recorder.arms_from_messages(doc, result.messages))
    return Side(name="extracted", status=result.outcome, exit_status=result.exit_status,
                submission=result.submission, messages=result.messages, files=snapshot(ws),
                requests=[r["messages"] for r in model.requests], arms=arms,
                detail=result.error)


# --- comparing -----------------------------------------------------------------------------

# Returns: ``messages`` in the form two runs are compared in: role, text, tool calls (id,
#   name, arguments) and tool_call_id; an exit's status and submission, and its text unless
#   it is an error's (whose wording is the client library's).
def normalize(messages: list) -> list[dict]:
    out = []
    for m in messages:
        role = m.get("role")
        n: dict = {"role": role}
        extra = m.get("extra") or {}
        if role == "exit":
            n["exit_status"] = extra.get("exit_status")
            n["submission"] = extra.get("submission")
            if n["exit_status"] in NORMAL_EXITS:
                n["content"] = recorder._text(m.get("content"))
        else:
            n["content"] = recorder._text(m.get("content"))
        if role == "assistant":
            n["tool_calls"] = [[t.get("id"), (t.get("function") or {}).get("name"),
                                (t.get("function") or {}).get("arguments")]
                               for t in m.get("tool_calls") or []]
        if role == "tool":
            n["tool_call_id"] = m.get("tool_call_id")
        out.append(n)
    return out


def _wire(messages: list) -> list[tuple]:
    return [(m.get("role"), recorder._text(m.get("content")), m.get("tool_call_id"))
            for m in messages]


def _first_difference(a: list, b: list, what: str) -> list[str]:
    for i, (x, y) in enumerate(zip(a, b, strict=False)):
        if x != y:
            return [f"{what}: message {i} differs: {json.dumps(x)[:300]} != {json.dumps(y)[:300]}"]
    if len(a) != len(b):
        return [f"{what}: {len(a)} messages != {len(b)}"]
    return []


def _same(a: Side, b: Side, *, wire: bool = True) -> list[str]:
    what = f"{b.name} vs {a.name}"
    problems = _first_difference(normalize(a.messages), normalize(b.messages), what)
    for attr in ("status", "exit_status", "submission", "files"):
        if getattr(a, attr) != getattr(b, attr):
            problems.append(f"{what}: {attr} {getattr(b, attr)!r} != {getattr(a, attr)!r}")
    if len(a.requests) != len(b.requests):
        problems.append(f"{what}: {len(b.requests)} model requests != {len(a.requests)}")
    elif wire:
        for i, (x, y) in enumerate(zip(a.requests, b.requests, strict=True)):
            if _wire(x) != _wire(y):
                problems.append(f"{what}: model request {i + 1} carried other messages")
                break
    return problems


# Returns: The arms of ``arms`` at branch points the executor decides (those with nodes).
def compared_arms(doc: dict, arms: Counter) -> Counter:
    decided = {bp["id"] for bp in recorder.branch_points(doc) if bp.get("nodes")}
    return Counter({k: v for k, v in arms.items() if k[0] in decided})


# Returns: Problems with what the clone recorded as declarations, against the spec and the
#   extracted run (the prompts it rendered, the tools and settings it offered), and with
#   the tools the original offered on the wire (traffic, the cross-check).
def _declarations(doc: dict, clone: Side, extracted: Side, original: Side) -> list[str]:
    seen = recorder.observed_declarations(clone.events)
    problems = []
    want = [(m["role"], m["content"]) for m in extracted.messages[:2]]
    if [tuple(p) for p in seen["prompts"][:2]] != want:
        problems.append("the clone rendered other first prompts than the spec")
    comps = doc["$referenced_components"]
    tools = [c["metadata"]["haskap"]["wire_schema"] for c in comps.values()
             if c["component_type"] == "ServerTool"]
    kwargs = comps["llm_config"]["metadata"]["haskap"].get("model_kwargs") or {}
    for offer in seen["offered"]:
        if offer["tools"] != tools:
            problems.append("the clone offered other tools than the spec")
            break
        if any(offer["settings"].get(k) != v for k, v in kwargs.items()):
            problems.append("the clone sent other model settings than the spec")
            break
    if seen["subagents"]:
        problems.append("the clone called sub-agents the spec does not declare")
    if any(t != tools for t in original.wire_tools):
        problems.append("the original offered other tools on the wire than the spec")
    return problems


# Returns: Problems with ``original`` against the case's expectations; its expected branch
#   arms are looked up in ``arms`` (what the clone recorded on the same case).
def _expectations(case: Case, original: Side, arms: Counter) -> list[str]:
    e = case.expect
    problems = []
    for key in ("status", "exit_status", "submission"):
        if key in e and getattr(original, key) != e[key]:
            problems.append(f"expected {key} {e[key]!r}, the original gave "
                            f"{getattr(original, key)!r}")
    for rel, text in (e.get("files") or {}).items():
        if original.files.get(rel) != text:
            problems.append(f"expected {rel} to hold {text!r}")
    for arm in e.get("arms") or []:
        bp, _, name = arm.rpartition(":")
        if not arms.get((bp, name)):
            problems.append(f"expected the arm {arm} to be taken")
    return problems


@dataclass
class CaseReport:
    case: str
    problems: list[str]
    arms: Counter  # the clone's arms
    original: Side | None = None
    clone: Side | None = None
    extracted: Side | None = None

    @property
    def ok(self) -> bool:
        return not self.problems


# Runs ``case`` on all three sides and compares them.
# Returns: The CaseReport.
def run_case(cfg: ExtractionConfig, suite: Suite, doc: dict, case: Case, clone: Clone,
             root: Path, sleep: Callable[[float], None] | None = None) -> CaseReport:
    base = root / case.id
    observe_dir = root / "observe"
    original = run_jailed(cfg, suite, doc, case, base / "original", root)
    cloned = run_jailed(cfg, suite, doc, case, base / "clone", root, clone=clone.root,
                        observe_dir=observe_dir)
    extracted = run_extracted(doc, suite, case, base / "extracted", sleep)
    problems = [*_same(original, cloned), *_same(original, extracted)]
    a, b = compared_arms(doc, cloned.arms), compared_arms(doc, extracted.arms)
    if a != b:
        diff = sorted(":".join(k) + f" {a.get(k, 0)} vs {b.get(k, 0)}"
                      for k in a.keys() | b.keys() if a.get(k) != b.get(k))
        problems.append("the clone and the extracted agent took other branch arms: "
                        + "; ".join(diff))
    problems += _declarations(doc, cloned, extracted, original)
    problems += _expectations(case, original, cloned.arms)
    return CaseReport(case=case.id, problems=problems, arms=cloned.arms, original=original,
                      clone=cloned, extracted=extracted)


@dataclass
class SuiteReport:
    cases: list[CaseReport]
    coverage: recorder.Coverage
    taken: int
    reachable: int

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.cases) and self.coverage.complete

    # Returns: A stable summary (no paths, no times) for a report file.
    def to_dict(self) -> dict:
        return {
            "ok": self.ok, "branch_coverage": f"{self.taken}/{self.reachable}",
            "missing": self.coverage.missing, "forbidden": self.coverage.forbidden,
            "undeclared": self.coverage.undeclared,
            "cases": [{"case": c.case, "ok": c.ok, "problems": c.problems,
                       "exit_status": c.original.exit_status if c.original else "",
                       "arms": sorted(f"{bp}:{arm}" for bp, arm in c.arms)}
                      for c in self.cases],
        }


# Runs the fidelity suite of ``cfg`` (all its cases, or those named in ``only``) with the
# instrumented clone ``clone``, under ``workdir``, one case at a time.
# Returns: The SuiteReport (its coverage counts only the cases run).
def run_suite(cfg: ExtractionConfig, clone: Clone, workdir: Path, *, only: list[str] | None = None,
              doc: dict | None = None,
              sleep: Callable[[float], None] | None = None) -> SuiteReport:
    doc = doc or agentspec.load(cfg.spec)
    suite = load_suite(cfg.fidelity)
    cases = [c for c in suite.cases if not only or c.id in only]
    root = Path(workdir).resolve() / "fidelity"
    root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(OBSERVE_DIR, root / "observe", dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    reports = [run_case(cfg, suite, doc, c, clone, root, sleep) for c in cases]
    taken: Counter = Counter()
    for r in reports:
        taken.update(r.arms)
    cov = recorder.coverage(doc, taken)
    got, total = cov.ratio(doc)
    return SuiteReport(cases=reports, coverage=cov, taken=got, reachable=total)


# --- entries extracted through the wire (no instrumented clone) -------------------------------

@dataclass(frozen=True)
class WireCase:
    id: str
    summary: str
    task: str
    script: list
    model: str
    files: dict = field(default_factory=dict)
    expect: dict = field(default_factory=dict)


@dataclass(frozen=True)
class WireSuite:
    entry_point: str
    provider: str
    refuse: dict
    cases: tuple[WireCase, ...]


# Returns: The wire suite in ``path`` (a fidelity.yaml with ``method: wire``).
def load_wire_suite(path: Path) -> WireSuite:
    data = _read_suite(path)
    return WireSuite(
        entry_point=data["entry_point"], provider=data["provider"],
        refuse=dict(data.get("refuse") or {}),
        cases=tuple(WireCase(id=c["id"], summary=c.get("summary", ""), task=c["task"],
                             script=list(c["script"]), model=c.get("model", data["model"]),
                             files=dict(c.get("files") or {}),
                             expect=dict(c.get("expect") or {})) for c in data["cases"]))


def _first_body_difference(a, b, where: str = "") -> str:
    if type(a) is not type(b):
        return f"{where or '.'}: {json.dumps(a)[:160]} != {json.dumps(b)[:160]}"
    if isinstance(a, dict):
        for k in sorted(a.keys() | b.keys()):
            if k not in a or k not in b:
                return f"{where}.{k}: only in the {'original' if k in a else 'extracted'}"
            d = _first_body_difference(a[k], b[k], f"{where}.{k}")
            if d:
                return d
        return ""
    if isinstance(a, list):
        for i, (x, y) in enumerate(zip(a, b, strict=False)):
            d = _first_body_difference(x, y, f"{where}[{i}]")
            if d:
                return d
        if len(a) != len(b):
            return f"{where}: {len(a)} items != {len(b)}"
        return ""
    return "" if a == b else f"{where}: {json.dumps(a)[:200]} != {json.dumps(b)[:200]}"


# Runs one wire case: the original in its jail and the extracted spec, under ``root``; with
# ``in_jail``, the extracted agent is run as the host runs it (``agent``, a
# harness.host.extracted.Agent: in the entry's jail, under the same entry run as the
# original: wire.run_extracted_jailed), else on the reference executor in this process.
# Returns: The CaseReport (its arms are the original's, read from its traffic).
def run_wire_case(cfg: ExtractionConfig, suite: WireSuite, doc: dict, case: WireCase,
                  root: Path, sleep: Callable[[float], None] | None = None, *,
                  in_jail: bool = False, agent=None) -> CaseReport:
    from harness.extract import responses_agent, responses_standin, wire
    from harness.runtime import toolchains
    from harness.subscription import native_codex

    if native_codex.enabled():
        # A wire case compares the extracted agent with the pinned Codex it was extracted
        # from; the Mac's verified native Codex is another version.
        raise ValueError(f"wire fidelity cases check against the pinned Codex "
                         f"{toolchains.declared().get('codex', {}).get('version', '')}, and this "
                         f"Mac runs the verified native Codex {native_codex.VERSION}: run them "
                         "on Linux")
    refusal = wire.Refusal(**suite.refuse)
    base = Path(root) / case.id
    o = wire.run_original(cfg.entry.id, suite.entry_point, f"{suite.provider}/{case.model}",
                          case.script, case.task, base / "original", files=case.files,
                          refusal=refusal)
    if in_jail:
        e = wire.run_extracted_jailed(agent, f"{suite.provider}/{case.model}", case.script,
                                      case.task, base / "extracted", files=case.files,
                                      refusal=refusal)
        mine_requests, mine_paths = e.requests, e.paths
        result = SimpleNamespace(exit_status="completed" if e.exit_code == 0 else "failed",
                                 decisions=e.arms or Counter())
        last_mine, files = e.last_message, e.files
    else:
        ws = wire._workspace(base / "extracted" / "ws", case.files)
        home = base / "extracted" / "codex-home"
        home.mkdir(parents=True, exist_ok=True)
        found = toolchains.codex() or {}
        binary = Path(found.get("binary") or "")
        model = responses_standin.ScriptedResponses(case.script)
        server = wire.RiskServer(refusal, Path(tempfile.mkdtemp(prefix="hxr-", dir=socket_path.SHORT_DIR)))
        try:
            result = responses_agent.run(
                doc, model, {"task": case.task}, sleep=sleep or (lambda _s: None),
                hook_env={"HASKAP_RISK_SOCKET": server.path},
                settings={"model": case.model, "cwd": str(ws), "codex_home": str(home),
                          "timezone": responses_agent.local_timezone(),
                          "apply_patch_program": str(binary) if binary.name else "",
                          "code_mode_host_program": str(
                              binary.with_name("codex-code-mode-host" + binary.suffix))
                          if binary.name else ""})
        finally:
            server.close()
            file_lock.rmtree(Path(server.path).parent, ignore_errors=True)
        mine_requests = model.requests
        mine_paths = {str(home): "<codex_home>", str(ws): "<cwd>",
                      str(base / "extracted"): "<run>"}
        last_mine = responses_agent.last_message(doc, result.exit_status, result.submission)
        files = wire.snapshot(ws)
    problems: list[str] = []
    a = wire.normalize(o.requests, o.paths)
    b = wire.normalize(mine_requests, mine_paths)
    for i, (x, y) in enumerate(zip(a, b, strict=False)):
        d = _first_body_difference(x, y)
        if d:
            problems.append(f"extracted vs original: request {i + 1} differs at {d}")
            break
    if len(a) != len(b):
        problems.append(f"extracted vs original: {len(b)} model requests != {len(a)}")
    status = "completed" if o.exit_code == 0 else "failed"
    if result.exit_status != status:
        problems.append(f"extracted vs original: exit {result.exit_status!r} != {status!r}")
    if last_mine != o.last_message:
        problems.append(f"extracted vs original: last message {last_mine!r} != "
                        f"{o.last_message!r}")
    if files != o.files:
        problems.append(f"extracted vs original: files {sorted(files)} != {sorted(o.files)}")
    arms = wire.arms_from_traffic(doc, o.requests, o.exit_code)
    mine = compared_arms(doc, Counter(result.decisions))
    if compared_arms(doc, arms) != mine:
        diff = sorted(":".join(k) + f" {arms.get(k, 0)} vs {mine.get(k, 0)}"
                      for k in arms.keys() | mine.keys() if arms.get(k) != mine.get(k))
        problems.append("the original and the extracted agent took other branch arms: "
                        + "; ".join(diff))
    e = case.expect
    if "exit_status" in e and status != e["exit_status"]:
        problems.append(f"expected exit_status {e['exit_status']!r}, the original gave "
                        f"{status!r}")
    for rel, text in (e.get("files") or {}).items():
        if o.files.get(rel) != text:
            problems.append(f"expected {rel} to hold {text!r}")
    if "last_message" in e and o.last_message != e["last_message"]:
        problems.append(f"expected the last message {e['last_message']!r}")
    for arm in e.get("arms") or []:
        bp, _, name = arm.rpartition(":")
        bp, name = (arm.split(":", 1)[0], arm.split(":", 1)[1]) if bp not in {
            x["id"] for x in recorder.branch_points(doc)} else (bp, name)
        if not arms.get((bp, name)):
            problems.append(f"expected the arm {arm} to be taken")
    side = Side(name="original", status=o.status, exit_status=status,
                submission=o.last_message or "", messages=[], files=o.files,
                requests=[r["body"].get("input") for r in o.requests], arms=arms,
                detail=o.detail)
    return CaseReport(case=case.id, problems=problems, arms=arms, original=side)


# Runs the wire suite of ``cfg`` (all its cases, or those in ``only``) under ``workdir``.
# Returns: The SuiteReport (coverage measured on the original's traffic).
def run_wire_suite(cfg: ExtractionConfig, workdir: Path, *, only: list[str] | None = None,
                   doc: dict | None = None,
                   sleep: Callable[[float], None] | None = None,
                   in_jail: bool = False) -> SuiteReport:
    doc = doc or agentspec.load(cfg.spec)
    suite = load_wire_suite(cfg.fidelity)
    cases = [c for c in suite.cases if not only or c.id in only]
    root = Path(workdir).resolve() / "fidelity"
    root.mkdir(parents=True, exist_ok=True)
    agent = None
    if in_jail:
        from harness.host import extracted as hx

        agent = next(a for a in hx.agents_of(cfg.entry) if a.path.resolve()
                     == Path(cfg.spec).resolve())
        if agentspec.dumps(doc) != agentspec.dumps(agent.doc):
            raise ValueError("in the jail, the suite runs the extracted agent's own spec file")
    reports = [run_wire_case(cfg, suite, doc, c, root, sleep, in_jail=in_jail, agent=agent)
               for c in cases]
    taken: Counter = Counter()
    for r in reports:
        taken.update(r.arms)
    cov = recorder.coverage(doc, taken)
    got, total = cov.ratio(doc)
    return SuiteReport(cases=reports, coverage=cov, taken=got, reachable=total)
