# harness/extract/executor.py
# Purpose: A minimal reference executor for an extracted Agent Spec flow: it walks the flow
#   from its start node, does what each node's metadata.haskap.op says (render the first
#   messages, check the limits, take a model turn with the offered tools and the spec's
#   retry policy, parse and validate the tool calls, count format errors, run the commands,
#   check for a submission, exit), follows the control-flow edge of the branch taken, and
#   records every branch-point arm it takes. It knows nothing about any one project: all it
#   does is read from the spec. Its result is compared with the original's by
#   harness.extract.fidelity, which is how an extraction is shown to be complete.
# Used by: harness.extract.fidelity, tests/extract. A host (harness/host) can use it as the
#   reference semantics of the ops when it compiles a spec into its own graph.

from __future__ import annotations

import json
import os
import platform
import signal
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from jinja2 import StrictUndefined, Template

from harness.extract import agentspec, expr
from harness.extract.standin import Answer, ModelHTTPError


class SpecError(ValueError):
    pass


class _Failed(Exception):
    """A model call failed for good: the flow goes to the node's on_error."""

    def __init__(self, error_type: str, message: str) -> None:
        super().__init__(message)
        self.error_type = error_type


@dataclass
class Result:
    exit_status: str
    submission: str
    messages: list[dict]
    decisions: Counter = field(default_factory=Counter)  # (branch point, arm) -> times
    path: list[str] = field(default_factory=list)  # node ids in the order visited
    outcome: str = "completed"  # the end node's haskap_outcome
    error: str = ""


# Returns: Haskap's confine module (adapters/_shared/injail/confine.py): in a jail from the
#   in-jail helpers' folder on sys.path, else from this checkout.
def _confine():
    try:
        import confine  # type: ignore[import-not-found]
    except ImportError:
        from adapters._shared.injail import confine
    return confine


# Returns: The Landlock ABI a command started now is confined with (0 where the kernel cannot).
def confined_abi() -> int:
    c = _confine()
    v = c.abi()
    return v if v >= c.MIN_ABI else 0


# Returns: A preexec_fn putting the child in a Landlock domain of its own (confine.prepared),
#   dumpable again for the program it becomes; where the kernel cannot confine, the command
#   runs unconfined.
def confined_child():
    if sys.platform == "win32":
        # Windows runs no preexec_fn and has no Landlock: the command runs unconfined.
        return None
    return _confine().prepared()


# Ends ``proc`` (started in a session of its own) and every process it started: its process
#   group (os.killpg), or on Windows, which has none, its tree (taskkill /T). This module runs
#   in a jail from copies of its files, so it imports nothing of harness.runtime.
def _kill_group(proc: subprocess.Popen) -> None:
    if sys.platform == "win32":
        # (Given only where Windows is: nothing of this process's environment, credentials
        # included, reaches it.)
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True,
                       check=False, timeout=30,
                       env={k: os.environ[k] for k in ("SYSTEMROOT",) if k in os.environ})
        proc.kill()
        return
    os.killpg(proc.pid, signal.SIGKILL)


# Returns: ``command`` as Popen is given it: the string /bin/sh -c runs (shell=True), or on
#   Windows, where shell=True is cmd.exe, the same sh -c of the pinned BusyBox, as the entry
#   itself runs its commands there: the one its runner names in a jail (HASKAP_SH), else this
#   checkout's.
# Errors: RuntimeError on Windows when neither is here.
def _in_sh(command: str) -> dict:
    if sys.platform != "win32":
        return {"args": command, "shell": True}
    sh = os.environ.get("HASKAP_SH", "")
    if not sh:
        try:
            from harness.runtime import toolchains
        except ImportError:  # (In a jail, beside no more of Haskap than its staged files.)
            found = None
        else:
            found = toolchains.busybox()
        if found is None:
            raise RuntimeError("the commands' sh (the pinned BusyBox's) is not here")
        sh = str(found)
    return {"args": [sh, "sh", "-c", command]}


class LocalShell:
    """Runs a command as the spec's tool says: /bin/sh -c in its own session, stderr joined
    to stdout, the whole process group killed at the timeout. The variables ``hidden`` names
    (the model client's grant, set by the host) are never in a command's environment; with
    ``confine`` (set by the host in a jail) each runs in a Landlock domain of its own."""

    hidden: tuple[str, ...] = ()
    confine: bool = False

    # Returns: {"output", "returncode", "exception_info"} (and "extra" on an exception).
    def run(self, command: str, *, cwd: str, env: dict, timeout: int, error_text: str) -> dict:
        full = {k: v for k, v in (os.environ | env).items() if k not in self.hidden}
        try:
            proc = subprocess.Popen(**_in_sh(command), text=True, cwd=cwd or None,
                                    env=full, encoding="utf-8", errors="replace",
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    start_new_session=True,
                                    preexec_fn=confined_child() if self.confine else None)  # noqa: PLW1509
            try:
                stdout, _ = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                _kill_group(proc)
                stdout, _ = proc.communicate()
                raise subprocess.TimeoutExpired(command, timeout, output=stdout) from None
            return {"output": stdout, "returncode": proc.returncode, "exception_info": ""}
        except Exception as e:  # noqa: BLE001 - every failure is an observation, as upstream
            raw = getattr(e, "output", None)
            raw = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else (raw or "")
            return {"output": raw, "returncode": -1,
                    "exception_info": error_text.replace("{error}", str(e)),
                    "extra": {"exception_type": type(e).__name__, "exception": str(e)}}


class Executor:

    # ``doc``: the spec; ``model``: has request(messages, tools, settings) -> Answer and
    # raises ModelHTTPError; ``settings``: overrides by setting name; ``shell``: runs
    # commands; ``sleep`` and ``clock``: time (replaceable in tests).
    def __init__(self, doc: dict, model, *, settings: dict | None = None,
                 shell: LocalShell | None = None, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time,
                 process_env: dict | None = None) -> None:
        doc = agentspec.for_system(doc)
        problems = agentspec.validate(doc)
        if problems:
            raise SpecError("the spec is not valid: " + "; ".join(problems))
        self.doc = doc
        self.comps, self.edges = agentspec.graph(doc)
        self.meta = doc["metadata"]["haskap"]
        unknown = set(settings or {}) - set(self.meta["settings"])
        if unknown:
            raise SpecError(f"no such settings: {sorted(unknown)}")
        self.settings = {k: v["default"] for k, v in self.meta["settings"].items()}
        self.settings.update(settings or {})
        self.state = {k: json.loads(json.dumps(v["initial"]))
                      for k, v in self.meta["state"].items()}
        self.templates = self.meta["templates"]
        self.model = model
        self.shell = shell or LocalShell()
        self.sleep, self.clock = sleep, clock
        self.process_env = dict(os.environ if process_env is None else process_env)
        self.decisions: Counter = Counter()
        self._start = clock()
        self._inputs: dict = {}
        self._answer: Answer | None = None
        self._pending: dict | None = None
        self._error: _Failed | None = None

    # Runs the flow with ``inputs`` (by the flow's input titles).
    # Returns: The Result.
    def run(self, inputs: dict) -> Result:
        missing = [p["title"] for p in self.doc.get("inputs", []) if p["title"] not in inputs]
        if missing:
            raise SpecError(f"missing inputs: {missing}")
        self._inputs = dict(inputs)
        node_id = self.doc["start_node"]["$component_ref"]
        path: list[str] = []
        for _ in range(100_000):
            path.append(node_id)
            node = self.comps[node_id]
            h = node["metadata"]["haskap"]
            try:
                branch = getattr(self, "_op_" + h["op"])(node, h)
            except _Failed as failure:
                self._error = failure
                self._record(h.get("errors", {}).get("records", []))
                node_id = h["on_error"]
                continue
            if node["component_type"] == "EndNode":
                return Result(exit_status=branch, submission=self.state.get("submission", ""),
                              messages=self.state["messages"], decisions=self.decisions,
                              path=path, outcome=h.get("haskap_outcome", "completed"),
                              error=str(self._error or ""))
            self._record((h.get("records") or {}).get(branch or "default", []))
            for key, value in ((h.get("effects") or {}).get(branch or "default") or {}).items():
                self.state[key] = value
            key = (node_id, None if node["component_type"] != "BranchingNode" else branch)
            if key not in self.edges:
                raise SpecError(f"{node_id}: no edge for branch {branch!r}")
            node_id = self.edges[key]
        raise SpecError("the flow did not end")

    def _record(self, pairs) -> None:
        for bp, arm in pairs:
            self.decisions[(bp, arm)] += 1

    # --- rendering ---------------------------------------------------------------------------

    def _vars(self, **extra) -> dict:
        uname = platform.uname()._asdict()
        out: dict = {}
        out.update(self.templates)
        out.update(self.settings)
        out.update(uname)
        out.update(self.process_env)
        out.update({"n_model_calls": self.state.get("n_calls", 0),
                    "model_cost": self.state.get("cost", 0.0),
                    "elapsed_seconds": int(self.clock() - self._start)})
        out.update(self._inputs)
        out.update(extra)
        return out

    def _render(self, name: str, **extra) -> str:
        return Template(self.templates[name], undefined=StrictUndefined).render(**self._vars(**extra))

    def _rules(self, h: dict) -> str:
        env = {**self.settings, **self.state,
               "elapsed_seconds": int(self.clock() - self._start)}
        self.state["elapsed_seconds"] = env["elapsed_seconds"]
        for rule in h.get("rules", []):
            if expr.evaluate(rule["when"], env):
                return rule["branch"]
        return "default"

    # --- ops ---------------------------------------------------------------------------------

    def _op_init_messages(self, node, h) -> None:
        if h.get("start_clock"):
            self._start = self.clock()
        self.state["messages"] = [{"role": m["role"], "content": self._render(m["template"])}
                                  for m in h["messages"]]

    def _op_guard(self, node, h) -> str:
        return self._rules(h)

    def _op_count_format_error(self, node, h) -> str:
        self.state[h["counter"]] += 1
        branch = self._rules(h)
        self.state["messages"].append(self._pending)
        return branch

    def _op_check_submitted(self, node, h) -> str:
        return self._rules(h)

    def _op_exit(self, node, h) -> str:
        err = self._error
        status = h["exit_status"].replace("{error_type}", err.error_type if err else "")
        content = (h["content"].replace("{submission}", self.state.get("submission", ""))
                   .replace("{error}", str(err) if err else ""))
        if status != "Submitted":
            self.state["submission"] = ""
        self.state["messages"].append({"role": "exit", "content": content, "extra": {
            "exit_status": status, "submission": self.state.get("submission", "")}})
        return status

    def _op_llm_turn(self, node, h) -> None:
        self.state[h["count"]] += 1
        tools = [self.comps[t]["metadata"]["haskap"]["wire_schema"] for t in h["tools"]]
        llm = agentspec.resolve(self.doc, node["llm_config"])
        settings = dict(llm["metadata"]["haskap"].get("model_kwargs") or {})
        policy = h["retry"]["agent"]
        attempt = 0
        while True:
            attempt += 1
            self._record([(policy["records"], "first_attempt" if attempt == 1 else "retry")])
            try:
                answer = self._client_request(tools, settings, h["retry"]["client"])
                break
            except ModelHTTPError as e:
                etype = h["errors"]["by_status"].get(str(e.status), h["errors"]["otherwise"])
                if etype in policy["abort_on"] or attempt >= policy["max_attempts"]:
                    raise _Failed(etype, str(e)) from e
                w = policy["wait"]["exponential"]
                self.sleep(max(w["min"], min(w["multiplier"] * 2 ** (attempt - 1), w["max"])))
        self.state[h["add_cost_to"]] += answer.cost
        if answer.cost > 0:
            self._record([(h["cost"]["records"], "priced")])
        elif self.settings.get("cost_tracking") == "ignore_errors":
            self._record([(h["cost"]["records"], "unpriced_ignored")])
        else:
            self._record([(h["cost"]["records"], "unpriced_raise")])
            raise _Failed("RuntimeError", "the cost of a model call could not be found")
        self._answer = answer

    def _client_request(self, tools, settings, client: dict) -> Answer:
        tries = 0
        while True:
            messages = [{k: v for k, v in m.items() if k != "extra"}
                        for m in self.state["messages"]]
            try:
                return self.model.request(messages, tools, settings)
            except ModelHTTPError as e:
                retryable = (e.status in client["on_status"]
                             or e.status >= client["on_status_at_least"])
                if not retryable or tries >= client["max_retries"]:
                    raise
                tries += 1

    def _op_parse_tool_calls(self, node, h) -> str:
        a = self._answer
        bp = h["records_into"]
        errors = h["errors"]
        tvars = {"actions": [], "finish_reason": a.finish_reason}

        def fail(message: str, has_tool_calls: bool) -> str:
            text = Template(self.templates[h["template"]], undefined=StrictUndefined).render(
                error=message, has_tool_calls=has_tool_calls, **tvars)
            self._pending = {"role": "user", "content": text,
                             "extra": {"interrupt_type": "FormatError", "cost": a.cost}}
            return "format_error"

        if not a.tool_calls:
            self._record([(bp, "no_tool_calls")])
            return fail(errors["no_tool_calls"], False)
        actions = []
        for call in a.tool_calls:
            message = ""
            args: object = {}
            try:
                args = json.loads(call.arguments)
            except Exception as e:  # noqa: BLE001 - the parser's own message is shown
                self._record([(bp, "bad_arguments")])
                message = errors["bad_arguments"].replace("{error}", str(e))
            tool = h["tools"].get(call.name)
            if tool is None:
                self._record([(bp, "unknown_tool")])
                message += errors["unknown_tool"].replace("{name}", call.name)
            required = (tool or {"required": ["command"]})["required"]
            if not isinstance(args, dict) or any(r not in args for r in required):
                self._record([(bp, "missing_command")])
                message += errors["missing_argument"]
            if message:
                return fail(message.strip(), True)
            actions.append({"command": args[required[0]], "tool_call_id": call.id})
        self._record([(bp, "ok")])
        self.state["messages"].append({
            "role": "assistant", "content": a.content,
            "tool_calls": [{"id": t.id, "type": "function",
                            "function": {"name": t.name, "arguments": t.arguments}}
                           for t in a.tool_calls],
            "extra": {"actions": actions, "cost": a.cost}})
        return "default"

    def _op_run_tool_calls(self, node, h) -> None:
        actions = self.state["messages"][-1]["extra"]["actions"]
        into = h["records_into"]
        outputs: list[dict] = []
        for action in actions:
            out = self.shell.run(action["command"], cwd=self.settings.get("cwd", ""),
                                 env=dict(self.settings.get("env") or {}),
                                 timeout=int(self.settings["timeout"]),
                                 error_text=h["exception_info"])
            self._record([(into["execute"], "exception" if "extra" in out else "ran")])
            lines = out.get("output", "").lstrip().splitlines(keepends=True)
            marked = bool(lines) and lines[0].strip() == h["marker"]
            if marked and out["returncode"] == 0:
                self._record([(into["finished"], "submitted")])
                self.state["submitted"] = True
                self.state["submission"] = "".join(lines[1:])
                if h.get("submitting_output_kept", False):
                    outputs.append(out)
                break
            self._record([(into["finished"],
                           "marker_nonzero_returncode" if marked else "no_marker")])
            outputs.append(out)
        self._record([(into["padding"],
                       "padded" if len(outputs) < len(actions) else "all_executed")])
        padded = outputs + [dict(h["not_executed"])] * (len(actions) - len(outputs))
        for action, out in zip(actions, padded, strict=True):
            self.state["messages"].append({
                "role": "tool", "tool_call_id": action["tool_call_id"],
                "content": self._render(h["observation_template"], output=out),
                "extra": {"raw_output": out.get("output", ""),
                          "returncode": out.get("returncode"),
                          "exception_info": out.get("exception_info")}})


# Returns: The Result of running ``doc`` on ``inputs`` with ``model`` in ``workspace`` (the
#   spec's cwd setting), with ``settings`` overriding the spec's defaults.
def run(doc: dict, model, inputs: dict, workspace: Path, *, settings: dict | None = None,
        **kw) -> Result:
    return Executor(doc, model, settings={**(settings or {}), "cwd": str(workspace)},
                    **kw).run(inputs)
