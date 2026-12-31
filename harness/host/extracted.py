# harness/host/extracted.py
# Purpose: Extracted agents as steps of a host workflow (an `extracted` node of
#   harness.host.workflow). An extracted agent is an Open Agent Spec document an extraction
#   wrote and proved complete (adapters/<id>_adapter/extraction/<id>.<entry point>.agentspec
#   .json with its fidelity-report.json). This module finds one by its entry and its id,
#   says whether the host can run it, gives its credit (repository, commit, licence, and that
#   its prompts are the extracted ones, unmodified), and is the entry Runner
#   (harness.entries.contract) that runs it: the same jail, environment and binds the
#   entry's own adapter gives the original (its runner's LaunchPlan), started on the
#   original's own pinned Python, but running harness/host/extracted_injail.py with copies
#   of the reference executor's files (harness.extract.executor, the reference semantics of
#   the spec's ops) instead of the original's program. Everything around it is the entry
#   run's (harness.entries.run.run_entry, through harness.entries.step.run_in): a grant on
#   the run's proxy (re-hosted on a plan whose own client is not the entry's, exactly as the
#   original is), the broker's jail, the risk check every command asks first, the step's
#   budget admission, the adapter_* events, its outputs collected and checked by kind.
#   An agent that speaks OpenAI's Responses API (Codex CLI's turn, extracted through the
#   wire) runs on harness.extract.responses_agent instead, with Haskap's own streaming
#   client to the run's proxy (no LiteLLM): its entry has no Python environment of its own,
#   so it is started on the system's python3, with the executor's three pure-Python
#   libraries (Jinja2, MarkupSafe, PyYAML) copied from Haskap's own pinned environment
#   beside it. Its commands are checked through the spec's PreToolUse hook (the entry's own
#   hook, adapters/_shared/injail/pretooluse_hook.py), its patches applied and its scripts
#   run by the pinned binary's own apply_patch and code-mode host; it writes the entry's
#   summary output (last_message.md) as the original does, and its trajectory to the node's
#   record folder.
# Used by: harness.host.graph (the extracted node), harness.haskap_agents.catalog_view
#   (Designer's list_agents and its checks), tests/host/test_extracted*.py.

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from harness.runtime import anchored, file_lock

# The reference executor's files, copied into the node's folder for the jail (paths from
# the checkout's root); nothing else of Haskap's is.
RUNTIME_FILES = ("harness/extract/__init__.py", "harness/extract/agentspec.py",
                 "harness/extract/executor.py", "harness/extract/expr.py",
                 "harness/extract/standin.py")
# The protocol of an agent whose loop is Codex CLI's Responses-API turn, and the files its
# executor adds (paths from the checkout's root).
RESPONSES = "openai-responses"
RESPONSES_FILES = ("harness/extract/responses_agent.py", "harness/extract/responses_standin.py",
                   "harness/extract/code_mode.py", "harness/extract/images.py",
                   "harness/platform/windows/windows_terminal.py")
# The pure-Python libraries the reference executor imports, staged (their .py files only,
# from Haskap's own pinned environment, requirements.lock) under lib/ for an agent run on
# the system's python3 (a Responses agent: its entry has no Python environment).
LIBRARIES = ("jinja2", "markupsafe", "yaml")
# The node folder's subfolder an agent whose entry point declares no trajectory output
# writes its trajectory to (bound writable), and that file's name.
RECORD = "record"
RECORD_FILE = "trajectory.json"
MAIN = Path(__file__).with_name("extracted_injail.py")
MAIN_NAME = "hx_extracted.py"
# Windows: the variable the proxy's address is read from, as the jail puts the way out's real port
# in its environment and never in a file (extracted_injail.address).
BASE_ENV = "HASKAP_EXTRACTED_BASE"
# The node folder's subfolder holding what is staged for the jail (bound read-only).
STAGED = "agent"
# The words the credit gives for where an unmodified extraction's prompts come from.
PROMPTS = "extracted, unmodified"
# Settings Haskap sets for every run (the workspace, the commands' environment), never a
# workflow.
HASKAP_SETTINGS = frozenset({"cwd", "env"})
# The JSON Schema types a workflow's setting value may have, by the spec's setting type.
_TYPES = {"integer": (int,), "number": (int, float), "string": (str,), "boolean": (bool,)}


@dataclass(frozen=True)
class Agent:
    """One extracted agent of a listed entry."""

    entry: Any            # harness.entries.registry.Entry
    id: str               # the spec's id, e.g. "mini-swe-agent.solve"
    path: Path            # its .agentspec.json
    doc: dict
    sha256: str           # of the file's bytes
    report: dict          # its folder's fidelity-report.json ({} when there is none)

    @property
    def meta(self) -> dict:
        return (self.doc.get("metadata") or {}).get("haskap") or {}

    @property
    def entry_point(self) -> str:
        return str(self.meta.get("entry_point") or "")

    @property
    def name(self) -> str:
        return str(self.doc.get("name") or self.id)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Returns: The extracted agents of ``entry`` (a registry Entry), by file name order.
def agents_of(entry) -> list[Agent]:
    folder = Path(getattr(entry, "adapter_dir", "") or "") / "extraction"
    if not folder.is_dir():
        return []
    try:
        report = json.loads((folder / "fidelity-report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        report = {}
    out = []
    for f in sorted(folder.glob("*.agentspec.json")):
        try:
            raw = f.read_bytes()
            doc = json.loads(raw)
        except (OSError, ValueError):
            continue
        out.append(Agent(entry=entry, id=str(doc.get("id") or f.name), path=f, doc=doc,
                         sha256=_sha256(raw), report=report if isinstance(report, dict) else {}))
    return out


# Returns: The extracted agent ``agent_id`` of entry ``entry_id``.
# Errors: ValueError naming why there is none (no such entry, or no such agent).
def find(entry_id: str, agent_id: str, base: Path | None = None) -> Agent:
    from harness.entries import registry

    e = registry.get(entry_id, base)
    if e is None:
        raise ValueError(f"there is no catalog entry {entry_id!r}")
    found = agents_of(e)
    for a in found:
        if a.id == agent_id:
            return a
    have = ", ".join(a.id for a in found) or "none"
    raise ValueError(f"{e.manifest.name} has no extracted agent {agent_id!r} (it has: {have})")


# Returns: The executor ops the reference executor runs (for ``protocol``: a Responses-API
#   agent's, harness.extract.responses_agent's).
def executor_ops(protocol: str = "") -> frozenset[str]:
    if protocol == RESPONSES:
        from harness.extract import responses_agent

        cls = responses_agent.ResponsesExecutor
    else:
        from harness.extract import executor

        cls = executor.Executor
    return frozenset(n[4:] for n in dir(cls) if n.startswith("_op_"))


# Returns: Whether ``agent`` speaks OpenAI's Responses API (Codex CLI's turn).
def is_responses(agent: Agent) -> bool:
    return agent.meta.get("protocol") == RESPONSES


# Returns: The LLM configurations the flow's LLM nodes use.
def _llm_configs(doc: dict) -> list[dict]:
    from harness.extract import agentspec

    comps = doc.get("$referenced_components") or {}
    return [agentspec.resolve(doc, c.get("llm_config")) for c in comps.values()
            if c.get("component_type") == "LlmNode" and c.get("llm_config")]


# Returns: The model-name words on which the spec's LiteLLM client sets its "default_end"
#   cache-control marks (read from its llm_config's set_cache_control), or ().
# Errors: ValueError when it names a mode or a rule this host does not read.
def cache_control_words(doc: dict) -> tuple[str, ...]:
    words: set[str] = set()
    for llm in _llm_configs(doc):
        cc = ((llm.get("metadata") or {}).get("haskap") or {}).get("set_cache_control")
        if not cc:
            continue
        when = str(cc.get("when") or "")
        if cc.get("value") != "default_end" or "contains" not in when:
            raise ValueError(f"its client's cache-control rule {cc!r} is not one the host reads")
        words |= set(re.findall(r"[a-z0-9.-]+", when.split("contains", 1)[1].lower())) \
            - {"or", "and"}
    return tuple(sorted(words))


# Returns: The entry point of the agent's entry it is the extraction of, or None.
def _point(agent: Agent):
    return next((p for p in agent.entry.manifest.entry_points if p.id == agent.entry_point),
                None)


# Returns: The name of the entry point's data output its trajectory is written as, its
#   file name, or ("", "") when it declares none.
def trajectory_output(agent: Agent) -> tuple[str, str]:
    p = _point(agent)
    for o in getattr(p, "outputs", ()) or ():
        if o.name == "trajectory" and o.kind == "data":
            return o.name, str(o.glob or f"{o.name}.json")
    return "", ""


# Returns: Why the host cannot run ``agent`` ("" when it can): the spec does not check; its
#   extraction is not shown complete (its fidelity report); it speaks a protocol whose loop
#   the host does not run (only harness.extract.executor's flows and Codex CLI's
#   Responses-API turn); its loop uses an op its executor does not run; its model client is
#   not LiteLLM (a Responses agent: not the OpenAI Responses API); it takes an input other
#   than the task; its entry point is not declared by its entry, or (but for a Responses
#   agent, which writes its trajectory to the node's record folder) declares no trajectory
#   output.
def problem(agent: Agent) -> str:
    from harness.extract import agentspec

    bad = agentspec.validate(agent.doc)
    if bad:
        return f"its spec does not check: {'; '.join(bad[:3])}"
    if agent.report.get("ok") is not True:
        return "its extraction is not shown complete (its fidelity report has not passed)"
    protocol = str(agent.meta.get("protocol") or "")
    if protocol and protocol != RESPONSES:
        return (f"it speaks {protocol}, whose loop the host does not run (only flows of "
                f"harness.extract.executor's ops and the {RESPONSES} turn)")
    comps = agent.doc.get("$referenced_components") or {}
    ops = {((c.get("metadata") or {}).get("haskap") or {}).get("op")
           for c in comps.values() if c.get("component_type", "").endswith("Node")}
    missing = sorted(str(o) for o in ops - executor_ops(protocol))
    if missing:
        return f"its loop uses ops the host does not run: {', '.join(missing)}"
    for llm in _llm_configs(agent.doc):
        h = (llm.get("metadata") or {}).get("haskap") or {}
        if protocol == RESPONSES:
            if h.get("api") != RESPONSES:
                return f"its model client ({h.get('api') or 'unnamed'}) is not one the host runs"
            continue
        client = str(h.get("client") or "")
        if not client.startswith("LiteLLM"):
            return f"its model client ({client or 'unnamed'}) is not one the host runs"
    try:
        cache_control_words(agent.doc)
    except ValueError as exc:
        return str(exc)
    other = [p.get("title") for p in agent.doc.get("inputs") or () if p.get("title") != "task"]
    if other:
        return f"it takes inputs other than the task ({', '.join(map(str, other))})"
    if _point(agent) is None:
        return f"{agent.entry.manifest.name} has no entry point {agent.entry_point!r}"
    if protocol != RESPONSES and not trajectory_output(agent)[0]:
        return f"{agent.entry.manifest.name}'s {agent.entry_point} declares no trajectory output"
    return mac_programs_refusal(agent)


# Returns: Why ``agent`` cannot run in the Mac app ("" elsewhere, or when it can): an agent whose
#   spec was extracted from, and checked against, the pinned Codex's own apply_patch and
#   code-mode host needs those programs, and the Mac's verified Codex is another version,
#   installed as its one executable. Said before a plan names it, not when its step starts.
def mac_programs_refusal(agent: Agent) -> str:
    from harness.entries import install
    from harness.subscription import native_codex

    declared = agent.meta.get("settings") or {}
    if "apply_patch_program" not in declared or not native_codex.enabled():
        return ""
    return (f"this extracted agent applies patches and runs code mode with the pinned Codex "
            f"{install.declared_version('codex')}'s own programs, which are not on this Mac "
            f"(Haskap runs the verified native Codex {native_codex.VERSION} here, without "
            f"them): use the entry's own entry point instead")


# Returns: The settings of ``agent`` Haskap sets for every run, which a workflow may not:
#   the workspace and the commands' environment; for a Responses agent, every setting (its
#   model is the node's own, its home, shell, hooks and pinned programs the entry's).
def haskap_settings(agent: Agent) -> frozenset[str]:
    if is_responses(agent):
        return HASKAP_SETTINGS | frozenset(agent.meta.get("settings") or {})
    return HASKAP_SETTINGS


# Returns: The problems of ``settings`` (a workflow's overrides of the spec's settings): a
#   setting the spec does not have, one Haskap sets, or a value not of its type.
def settings_problems(agent: Agent, settings: dict) -> list[str]:
    declared = agent.meta.get("settings") or {}
    out = []
    mine = haskap_settings(agent)
    for k, v in (settings or {}).items():
        if k in mine:
            out.append(f"the setting {k!r} is Haskap's (the run's workspace, model and "
                       "commands)")
        elif k not in declared:
            out.append(f"{agent.id} has no setting {k!r} (it has: {', '.join(sorted(declared))})")
        else:
            want = _TYPES.get(str(declared[k].get("type")))
            if want is None or isinstance(v, bool) != (bool in want) \
                    or not isinstance(v, want):
                out.append(f"the setting {k!r} must be {declared[k].get('type')}, not {v!r}")
    return out


# Returns: The credit an extracted agent is shown and recorded with: its entry, its id and
#   name, the upstream repository, commit, tag, licence and authors, whether anything was
#   modified (and what), where its prompts come from, its spec file and sha256, its
#   fidelity result and what runs it.
def credit(agent: Agent) -> dict:
    prov = agent.meta.get("provenance") or {}
    mods = [str(m) for m in prov.get("modifications") or ()]
    modified = bool(prov.get("modified"))
    report = agent.report
    cases = report.get("cases") or []
    return {"entry": agent.entry.id, "agent": agent.id, "name": agent.name,
            "repo": str(prov.get("repo") or ""), "commit": str(prov.get("commit") or ""),
            "tag": str(prov.get("tag") or ""), "licence": str(prov.get("licence") or ""),
            "authors": str(prov.get("authors") or ""), "modified": modified,
            "modifications": mods,
            "prompts": PROMPTS if not modified else "extracted, modified: " + "; ".join(mods),
            "spec": agent.path.name, "spec_sha256": agent.sha256,
            "fidelity": (f"{'passed' if report.get('ok') else 'not passed'}: "
                         f"{report.get('branch_coverage', '?')} branch arms over "
                         f"{len(cases)} cases") if report else "no report",
            "run_by": ("Haskap's reference executor (harness.extract."
                       + ("responses_agent" if is_responses(agent) else "executor")
                       + ") in the entry's own jail")}


# Returns: The .py files of library ``name`` in the environment Haskap runs in, as
#   {path under lib/: bytes}.
# Errors: ValueError when it is not installed there.
def _library(name: str) -> dict[str, bytes]:
    found = importlib.util.find_spec(name)
    if found is None or not found.submodule_search_locations:
        raise ValueError(f"the library {name} is not installed in Haskap's environment")
    root = Path(next(iter(found.submodule_search_locations)))
    return {f"lib/{name}/{p.relative_to(root).as_posix()}": p.read_bytes()
            for p in sorted(root.rglob("*.py")) if "__pycache__" not in p.parts}


# Returns: Every file staged for ``agent``'s jail, {staged path: bytes}: the reference
#   executor's files (a Responses agent's executor too, and its libraries), a package
#   marker, the in-jail program and the spec (checked to be the agent's exact bytes).
# Errors: ValueError when the spec changed since it was read, or a library is missing.
def staged_files(agent: Agent) -> dict[str, bytes]:
    from harness.paths import harness_root

    root = harness_root()
    rels = RUNTIME_FILES + (RESPONSES_FILES if is_responses(agent) else ())
    out = {rel: (root / rel).read_bytes() for rel in rels}
    out["harness/__init__.py"] = (b"# The package of Haskap's reference executor, staged for an "
                                  b"extracted agent's jail (harness.host.extracted).\n")
    out[MAIN_NAME] = MAIN.read_bytes()
    spec = agent.path.read_bytes()
    if _sha256(spec) != agent.sha256:
        raise ValueError(f"{agent.path.name} changed since it was read")
    out["spec.json"] = spec
    if is_responses(agent):
        for name in LIBRARIES:
            out.update(_library(name))
    return out


# Returns: {staged path: sha256} of every file staged for ``agent`` (as staged now).
def staged_hashes(agent: Agent) -> dict[str, str]:
    return {rel: _sha256(data) for rel, data in staged_files(agent).items()}


# Copies what the jail runs into ``dest`` (replacing what is there): staged_files.
# Returns: {staged path: sha256} of every file staged.
# Errors: ValueError when the spec changed since it was read.
def stage(dest: Path, agent: Agent) -> dict[str, str]:
    if dest.exists():
        file_lock.rmtree(dest)
    out: dict[str, str] = {}
    for rel, data in staged_files(agent).items():
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        out[rel] = _sha256(data)
    return out


# Returns: The provider protocol LiteLLM speaks to the proxy for ``model`` (route/model), as
#   every LiteLLM-based adapter decides it.
def _protocol(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    return wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT


# Returns: The address of the run's proxy as the staged request names it: itself, or on Windows the
#   variable that holds it (BASE_ENV).
def _base(ctx) -> str:
    from adapters._shared import model_env

    return "{env:" + BASE_ENV + "}" if sys.platform == "win32" else model_env.base_url(ctx)


class Runner:
    """The entry Runner of one run of an extracted agent (see the module's purpose)."""

    # ``settings``: the workflow's overrides of the spec's settings (checked).
    def __init__(self, agent: Agent, settings: dict | None = None) -> None:
        self.agent = agent
        self.settings = dict(settings or {})
        self.staged: dict[str, str] = {}

    # Returns: The LaunchPlan: the entry's own runner's (environment, working directory,
    #   binds), its command replaced by the in-jail program on the entry's own Python (a
    #   Responses agent's: the system's python3), the staged folder bound read-only (and a
    #   Responses agent's record folder writable).
    # Errors: ValueError when the entry has no Python environment (for a LiteLLM agent), the
    #   pinned binary is missing (for a Responses agent), the task is missing or a setting
    #   is refused.
    def prepare(self, ctx):
        from harness.entries import install
        from harness.entries import run as entry_run
        from harness.paths import harness_root

        bad = settings_problems(self.agent, self.settings)
        if bad:
            raise ValueError("; ".join(bad))
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError(f"{self.agent.id} needs a task")
        responses = is_responses(self.agent)
        reads: tuple[Path, ...] = ()
        if responses:
            from harness.entries import broker
            from harness.extract import images

            try:
                # (On Windows its name alone: the jail runs Haskap's own interpreter for it.)
                python = "/usr/bin/python3" if sys.platform == "win32" \
                    else broker._system_python()
            except broker.Refused as exc:
                raise ValueError(str(exc)) from exc
        else:
            python = install.venv_python(Path(ctx.install_dir) / "venv")
            if not python.exists():
                raise ValueError(f"{ctx.entry.manifest.name}'s installation has no Python "
                                 "environment for its extracted agent")
        # (Its original's headless run, where its entry's own run is another.)
        own = entry_run.load_runner(ctx.entry)
        plan = getattr(own, "prepare_headless", own.prepare)(ctx)
        staged = Path(ctx.scratch).parent / STAGED
        self.staged = stage(staged, self.agent)
        shared = (harness_root() / "adapters" / "_shared" / "injail").resolve()
        request = {"inputs": {"task": Path(task).read_text(encoding="utf-8")},
                   "shared": str(shared), "credit": credit(self.agent)}
        rw = plan.rw
        if responses:
            record = Path(ctx.scratch).parent / RECORD
            record.mkdir(parents=True, exist_ok=True)
            request.update(self._responses(ctx, plan))
            # (On a machine too: it is sent what the program reads, once, as any pinned tree.)
            program, reads = images.program(staged / "harness/extract/images.py")
            request["settings"]["image_program"] = program
            request["trajectory"] = str(record / RECORD_FILE)
            rw = tuple(dict.fromkeys((*plan.rw, record)))
        else:
            request.update(self._litellm(ctx))
        (staged / "request.json").write_text(json.dumps(request, indent=1), encoding="utf-8")
        ro = tuple(dict.fromkeys((*plan.ro, staged, shared, *reads)))
        env = plan.env
        if sys.platform == "win32":
            from adapters._shared import model_env

            env = {**env, BASE_ENV: model_env.base_url(ctx)}
        return replace(plan, argv=(str(python), "-I", str(staged / MAIN_NAME), str(staged)),
                       ro=ro, rw=rw, env=env)

    # Returns: A LiteLLM agent's part of the request: its settings, its client (LiteLLM to
    #   the run's proxy) and its trajectory output.
    def _litellm(self, ctx) -> dict:
        from adapters._shared import model_env

        _name, traj = trajectory_output(self.agent)
        return {"settings": {**self.settings, "cwd": str(ctx.workspace)},
                "client": {"kind": "litellm",
                           "model": model_env.litellm_model(ctx, _protocol(ctx.model)),
                           "api_base": _base(ctx),
                           "cache_control": list(cache_control_words(self.agent.doc))},
                "trajectory": str(Path(ctx.outputs_dir) / traj)}

    # Returns: A Responses agent's part of the request: its settings as the entry's own
    #   runner sets them for the original (the node's model, the workspace, CODEX_HOME, the
    #   pinned binary as apply_patch and its code-mode host), its client (Haskap's
    #   streaming client to the run's proxy, the grant token from the variable the entry's
    #   key is read from), and where its summary goes (the entry's summary output).
    # Errors: ValueError when the pinned binary is not installed.
    def _responses(self, ctx, plan) -> dict:
        from harness.runtime import toolchains

        declared = self.agent.meta.get("settings") or {}
        why = mac_programs_refusal(self.agent)
        if why:
            raise ValueError(why)
        found = toolchains.codex() if "apply_patch_program" in declared else {}
        if found is None:
            raise ValueError("the pinned Codex is not installed")
        binary = Path(found.get("binary") or "") if found else None
        key_env = str(getattr(ctx.entry.manifest.models.env, "key", "") or "")
        if not key_env or plan.env.get(key_env) != ctx.proxy_token:
            raise ValueError("its entry's runner gives the grant token in no variable")
        home = plan.env.get("CODEX_HOME") or str(Path(ctx.scratch) / "codex-home")
        settings = {"model": ctx.model, "cwd": str(ctx.workspace), "codex_home": home}
        if binary is not None:
            settings["apply_patch_program"] = str(binary)
            settings["code_mode_host_program"] = str(
                binary.with_name("codex-code-mode-host" + binary.suffix))
        summary = next((o for o in getattr(ctx.entry_point, "outputs", ()) or ()
                        if o.name == "summary" and o.kind == "document" and o.glob), None)
        return {"settings": settings,
                "client": {"kind": "responses",
                           "url": _base(ctx) + "/responses",
                           "key_env": key_env},
                "last_message": (str(Path(ctx.outputs_dir) / summary.glob)
                                 if summary is not None else "")}

    # Returns: The Outcome: completed when the program exited 0 (its flow ended at a
    #   completed end) and every required output is there; failed otherwise, with the exit
    #   status its trajectory gives.
    def interpret(self, ctx, returncode, outputs, problems):
        from harness.entries.contract import Outcome

        folder, outputs_dir = Path(ctx.scratch).parent, Path(ctx.outputs_dir)
        info = (_trajectory(trajectory_path(self.agent, folder, outputs_dir), outputs_dir, folder)
                or {}).get("info") or {}
        status = str(info.get("exit_status") or "no exit status")
        if returncode == 0 and not problems:
            return Outcome(status="completed", outputs=outputs,
                           detail=f"{self.agent.name} (extracted) ended {status}.")
        why = f": {info['error']}" if info.get("error") else ""
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"{self.agent.name} (extracted) ended {status}{why} "
                              f"(exit {returncode}).")


# Returns: The trajectory at ``path`` as data, None when there is none, or it is in none of the folders ``roots``. The agent's
#   own jail can write in those, so nothing is read through a link it left there, nor from a pipe.
def _trajectory(path: Path | None, *roots: Path) -> Any:
    root = next((r for r in roots if path is not None and path.is_relative_to(r)), None)
    try:
        data = anchored.read_bytes(root, path.relative_to(root).as_posix()) if root is not None else None
        return json.loads(data.decode("utf-8")) if data is not None else None
    except (OSError, ValueError):
        return None


# Returns: Where ``agent``'s run in node folder ``folder`` (its outputs in ``outputs_dir``)
#   writes its trajectory: its entry point's trajectory output, else (a Responses agent)
#   the folder's record file; None when it writes none.
def trajectory_path(agent: Agent, folder: Path, outputs_dir: Path) -> Path | None:
    _name, traj = trajectory_output(agent)
    if traj:
        return Path(outputs_dir) / traj
    if is_responses(agent):
        return Path(folder) / RECORD / RECORD_FILE
    return None


# Returns: (the agent's typed outputs as its spec declares them: each string output its
#   trajectory's info gives, by title; the problems: an output of the wrong type) from the
#   collected outputs of its run (``outputs``: name, kind, path relative to ``run_dir``),
#   or, for an agent whose trajectory is not an output, from its record in node folder
#   ``folder``.
def typed_outputs(agent: Agent, outputs: list[dict], run_dir: Path,
                  folder: Path | None = None) -> tuple[dict, list[str]]:
    name, _traj = trajectory_output(agent)
    if name:
        rec = next((o for o in outputs if o.get("name") == name), None)
        doc = _trajectory(Path(run_dir) / str(rec.get("path")), Path(run_dir)) if rec else None
    else:
        folder = Path(folder) if folder is not None else None
        doc = _trajectory(trajectory_path(agent, folder, folder / "outputs"), folder) if folder is not None else None
    info = (doc or {}).get("info") or {}
    out: dict = {}
    problems: list[str] = []
    for p in agent.doc.get("outputs") or ():
        title = str(p.get("title") or "")
        if p.get("type") != "string" or title not in info:
            continue
        if not isinstance(info[title], str):
            problems.append(f"its output {title} is not a string")
            continue
        out[title] = info[title][:20000]
    return out, problems
