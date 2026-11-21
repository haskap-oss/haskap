# harness/extract/wire.py
# Purpose: Extraction through the wire, for an entry whose instrumented clone cannot be built
#   here (Codex CLI is Rust; its release build needs a musl cross toolchain, OpenSSL and
#   D-Bus headers this machine lacks): runs the original, unmodified, in its own jail
#   (without what an extracted agent has no part of: Haskap's web tools and ask tool, both
#   MCP servers, and its own sub-agents) against the Responses stand-in and keeps every
#   request it sends with the stand-in's
#   reply; captures the first request of each model class (the exact instructions, input
#   items, tools and settings it sends); puts two runs' traffic in a comparable form
#   (client-made ids, times, chunk ids, session ids and run folders replaced by stable
#   names); and reads the branch arms a run took from its traffic and its exit, in the arm
#   names the reference executor records, so the two can be compared and the suite's
#   coverage measured on the original itself. It also runs the extracted agent the way the
#   host runs it (run_extracted_jailed: in the entry's jail under the same entry run as the
#   original), for the suite to compare the original with that.
# Used by: harness.extract.fidelity (run_wire_suite), adapters/codex_adapter/extraction/
#   build_spec.py (captures), scripts/extract_entry.py (capture), tests/extract.

from __future__ import annotations

import json
import re
import shutil
import socket
import tempfile
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from harness.extract import responses_standin as rs

CAPTURE_TASK = "HX_CAPTURE_TASK: say done."


# --- the safety check a case scripts ---------------------------------------------------------

@dataclass(frozen=True)
class Refusal:
    """Which commands a case's safety check refuses: those containing ``contains``."""

    contains: str = ""
    reason: str = ""

    # Returns: (allowed, reason) for ``command``.
    def decide(self, command: str) -> tuple[bool, str]:
        if self.contains and self.contains in command:
            return False, self.reason
        return True, "a fidelity case's scripted command"


class _Checker:
    # Listens on ``folder``/risk.sock with ``refusal``'s answers.
    def __init__(self, refusal: Refusal) -> None:
        self.refusal = refusal

    async def check(self, action, **_kw):
        from harness.runtime import risk_checker

        ok, why = self.refusal.decide(str(action.command))
        return risk_checker.Decision(ok, why)


class RiskServer:
    """The same safety check over the Unix socket protocol the in-jail hook speaks
    (adapters/_shared/injail/risk_client.py), for the extracted agent's hook runs."""

    def __init__(self, refusal: Refusal, folder: Path) -> None:
        self.path = str(Path(folder) / "risk.sock")
        self.refusal = refusal
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.bind(self.path)
        self._sock.listen(8)
        self._stop = False
        threading.Thread(target=self._serve, daemon=True).start()

    # Answers one question per connection until closed.
    def _serve(self) -> None:
        while not self._stop:
            try:
                conn, _ = self._sock.accept()
            except OSError:
                return
            with conn:
                data = b""
                while b"\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                try:
                    ask = json.loads(data.split(b"\n", 1)[0] or b"{}")
                except ValueError:
                    ask = {}
                ok, why = self.refusal.decide(str(ask.get("command") or ""))
                conn.sendall(json.dumps({"allowed": ok, "reason": why}).encode() + b"\n")

    # Stops listening.
    def close(self) -> None:
        self._stop = True
        self._sock.close()


# --- running the original ---------------------------------------------------------------------

@dataclass
class Observed:
    status: str  # Haskap's outcome of the run
    exit_code: int
    requests: list  # {"body", "headers", "reply"} in order
    files: dict
    last_message: str | None  # the -o file's text; None when it was not written
    detail: str = ""
    paths: dict = field(default_factory=dict)  # run-specific path -> stable name
    arms: Counter | None = None  # an extracted agent's recorded branch arms


# Returns: The process exit code an Outcome's detail reports (0 for a finished turn).
def exit_code_of(detail: str) -> int:
    m = re.search(r"exited with status (-?\d+)", detail or "")
    return int(m.group(1)) if m else 0


# Returns: every file under ``root`` and its text.
def snapshot(root: Path) -> dict:
    out = {}
    for p in sorted(Path(root).rglob("*")):
        if p.is_file():
            try:
                out[p.relative_to(root).as_posix()] = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                out[p.relative_to(root).as_posix()] = "<binary>"
    return out


# Returns: ``root`` made, holding ``files``.
def _workspace(root: Path, files: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for rel, text in (files or {}).items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return root


# Runs entry ``entry_id``'s ``entry_point`` (unmodified, in its jail) on ``task`` with the
# model ``model`` (provider/slug) answered by ``script``, in ``run_dir``; commands matching
# ``refusal`` are refused by its safety check.
# Returns: The Observed run.
# Returns: A proxy state for a run compared with its extraction: the run's settings turn
#   Haskap's web tools off (the extracted agent reproduces the original with no MCP server).
def compared_state():
    from harness.runtime import proxy

    state = proxy.ProxyState({}, generations={})
    state.search_off = True
    return state


# Returns: The runner the original ``entry_id`` is run with to be compared with its extracted
#   agent: its adapter's own, with the entry's own sub-agents off where the adapter can turn
#   them off (``without_subagents``: Codex's), and Haskap's ask tool not offered
#   (_WithoutAsking), since an extracted agent has neither (no MCP server, as with the web
#   tools: compared_state).
def original_runner(entry_id: str):
    from harness.entries import registry
    from harness.entries import run as entry_run

    runner = entry_run.load_runner(registry.get(entry_id))
    off = getattr(runner, "without_subagents", None)
    return _WithoutAsking(off() if callable(off) else runner)


class _WithoutAsking:
    """A runner whose run is not offered Haskap's ask tool (RunContext.asks false: no
    haskap-ask MCP server, adapters/_shared/ask_tool.py); everything else its own."""

    def __init__(self, inner) -> None:
        self.inner = inner

    def prepare(self, ctx):
        import dataclasses

        return self.inner.prepare(dataclasses.replace(ctx, asks=False))

    def __getattr__(self, name):
        return getattr(self.inner, name)


def run_original(entry_id: str, entry_point: str, model: str, script: list, task: str,
                 run_dir: Path, *, files: dict | None = None,
                 refusal: Refusal | None = None) -> Observed:
    from harness.entries import broker
    from harness.entries import run as entry_run

    run_dir = Path(run_dir).resolve()
    ws = _workspace(run_dir / "ws", files or {})
    task_file = run_dir / "task.md"
    task_file.write_text(task, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxw-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        with rs.ResponsesStandIn(script) as stand:
            outcome = entry_run.run_entry(
                entry_id, entry_point, proxy_state=compared_state(),
                proxy_port=stand.port, provider=model.split("/", 1)[0], workspace=ws,
                outputs_dir=run_dir / "out", scratch=run_dir / "scratch",
                inputs={"task": task_file}, connection="api_key", model=model,
                checker=_Checker(refusal or Refusal()), broker_path=str(ptmp / broker.SOCKET_NAME),
                tmp=ptmp, runner=original_runner(entry_id))
            requests = list(stand.requests)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    last = run_dir / "out" / "last_message.md"
    return Observed(status=outcome.status, exit_code=exit_code_of(outcome.detail),
                    requests=requests, files=snapshot(ws),
                    last_message=last.read_text(encoding="utf-8") if last.is_file() else None,
                    detail=outcome.detail,
                    paths={str(run_dir / "scratch" / "codex-home"): "<codex_home>",
                           str(ws): "<cwd>", str(run_dir): "<run>"})


# Runs extracted agent ``agent`` (a harness.host.extracted.Agent of a Responses entry) as the
# host runs it: through the same entry run as the original (its grant, its jail, its way
# out, its risk check, its outputs), started by harness.host.extracted.Runner, on ``task``
# with the model ``model`` (provider/slug) answered by ``script``, in ``run_dir`` (laid out
# as run_original's); commands matching ``refusal`` are refused by its safety check.
# Returns: The Observed run (``arms``: the branch arms its trajectory records).
def run_extracted_jailed(agent, model: str, script: list, task: str, run_dir: Path, *,
                         files: dict | None = None,
                         refusal: Refusal | None = None) -> Observed:
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.host import extracted as hx

    run_dir = Path(run_dir).resolve()
    ws = _workspace(run_dir / "ws", files or {})
    task_file = run_dir / "task.md"
    task_file.write_text(task, encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxj-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        with rs.ResponsesStandIn(script) as stand:
            outcome = entry_run.run_entry(
                agent.entry.id, agent.entry_point,
                proxy_state=compared_state(), proxy_port=stand.port,
                provider=model.split("/", 1)[0], workspace=ws, outputs_dir=run_dir / "out",
                scratch=run_dir / "scratch", inputs={"task": task_file},
                connection="api_key", model=model, checker=_Checker(refusal or Refusal()),
                broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
                runner=hx.Runner(agent))
            requests = list(stand.requests)
    finally:
        b.stop()
        shutil.rmtree(ptmp, ignore_errors=True)
    last = run_dir / "out" / "last_message.md"
    traj = hx.trajectory_path(agent, run_dir, run_dir / "out")
    try:
        info = json.loads(traj.read_text(encoding="utf-8")).get("info") or {}
    except (OSError, ValueError):
        info = {}
    arms = Counter({(bp, arm): int(n) for bp, arm, n in info.get("decisions") or ()})
    return Observed(status=outcome.status, exit_code=0 if outcome.status == "completed" else 1,
                    requests=requests, files=snapshot(ws),
                    last_message=last.read_text(encoding="utf-8") if last.is_file() else None,
                    detail=outcome.detail, arms=arms,
                    paths={str(run_dir / "scratch" / "codex-home"): "<codex_home>",
                           str(ws): "<cwd>", str(run_dir): "<run>"})


# Captures the first request the original sends with each model of ``models`` (slugs), its
# task CAPTURE_TASK, into ``dest``/<slug>.json: the body and headers, with the run's
# workspace and Codex home named, for build_spec to template.
# Returns: {slug: the captured record}.
def capture(entry_id: str, entry_point: str, provider: str, models: list[str],
            dest: Path) -> dict:
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    out = {}
    for slug in models:
        work = Path(tempfile.mkdtemp(prefix="hxcap-"))
        o = run_original(entry_id, entry_point, f"{provider}/{slug}", [{"say": "Done."}],
                         CAPTURE_TASK, work / "run")
        if not o.requests:
            raise RuntimeError(f"{slug}: the original sent no request ({o.detail[-300:]})")
        first = o.requests[0]
        record = {"model": slug, "paths": o.paths, "body": first["body"],
                  "headers": {k: v for k, v in first["headers"].items()
                              if k in STATIC_HEADERS}}
        (dest / f"{slug}.json").write_text(json.dumps(record, indent=1, ensure_ascii=False)
                                           + "\n", encoding="utf-8")
        out[slug] = record
        shutil.rmtree(work, ignore_errors=True)
    return out


# The request headers that are the same on every run (compared); the rest carry ids, times
# and the host's name.
STATIC_HEADERS = ("accept", "content-type", "originator", "x-codex-beta-features",
                  "x-openai-internal-codex-responses-lite")


# --- the comparable form ----------------------------------------------------------------------

_ID = re.compile(r'"(msg|fco|ctco|at)_[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"')
_CHUNK = re.compile(r"(Chunk ID: |chunk_id\\+\":\\+\")[0-9a-f]{6}")
_WALL = re.compile(r"(Wall time:? )\d+(\.\d+)?( seconds)")
_WALL_JSON = re.compile(r"(wall_time_seconds\\+\":)[0-9.eE+-]+")
_SESSION = re.compile(r"(session ID |session_id\\+\": ?|session_id\\+\":)(-?\d+)")


# Returns: The requests ``requests`` (each {"body", "headers"}) in the form two runs are
#   compared in: client-made item ids, the thread key and client metadata, chunk ids, wall
#   times and session ids (numbered in order of appearance) replaced by stable names, and
#   the run's folders (``paths``: path -> name) by their names.
def normalize(requests: list, paths: dict) -> list:
    out = []
    sessions: dict[str, str] = {}
    for r in requests:
        body = dict(r.get("body") or {})
        body.pop("client_metadata", None)
        if "prompt_cache_key" in body:
            body["prompt_cache_key"] = "<thread>"
        text = json.dumps(body, sort_keys=True, ensure_ascii=False)
        for path in sorted(paths, key=len, reverse=True):
            text = text.replace(path, paths[path])
        text = _ID.sub(lambda m: f'"{m.group(1)}_<id>"', text)
        text = _CHUNK.sub(lambda m: m.group(1) + "<chunk>", text)
        text = _WALL.sub(lambda m: m.group(1) + "<t>" + m.group(3), text)
        text = _WALL_JSON.sub(lambda m: m.group(1) + "0", text)

        # Returns: the session id of ``m`` by its stable name.
        def session(m):
            name = sessions.setdefault(m.group(2), f"<s{len(sessions) + 1}>")
            return m.group(1) + name
        text = _SESSION.sub(session, text)
        headers = {k: v for k, v in (r.get("headers") or {}).items() if k in STATIC_HEADERS}
        out.append({"body": json.loads(text), "headers": headers})
    return out


# --- branch arms from traffic ------------------------------------------------------------------

def _meta(doc: dict) -> dict:
    return doc["metadata"]["haskap"]


# Returns: The error class of a reply that is not a completed response, by the spec's table
#   (an input classification: what was answered), or "completed".
def reply_class(doc: dict, r: rs.Reply) -> tuple[str, str]:
    errs = _meta(doc)["retry"]["errors"]
    if r.status != 200:
        code = str((r.error or {}).get("code") or "")
        typ = str((r.error or {}).get("type") or "")
        for rule in errs["http"]:
            if rule.get("status") not in (None, r.status):
                continue
            if rule.get("status_at_least") and r.status < rule["status_at_least"]:
                continue
            if "codes" in rule and code not in rule["codes"] and typ not in rule["codes"]:
                continue
            return rule["kind"], rule["then"]
        return errs["http_otherwise"]["kind"], errs["http_otherwise"]["then"]
    if r.failed is not None:
        for rule in errs["failed"]:
            if str(r.failed.get("code") or "") in rule["codes"]:
                return rule["kind"], rule["then"]
        return errs["failed_otherwise"]["kind"], errs["failed_otherwise"]["then"]
    if r.incomplete:
        rule = errs["incomplete"].get(r.incomplete, errs["incomplete"]["*"])
        return rule["kind"], rule["then"]
    if not r.completed:
        return errs["closed_early"]["kind"], errs["closed_early"]["then"]
    return "completed", "ok"


# Returns: the text of a tool output (a string or content items).
def _text(output) -> str:
    if isinstance(output, list):
        return "".join(str(p.get("text", "")) for p in output if isinstance(p, dict))
    return "" if output is None else str(output)


# Returns: each call's first output in a request's input, by call id.
def _outputs(body: dict) -> dict:
    out: dict = {}
    for i in body.get("input") or []:
        if i.get("type") in ("function_call_output", "custom_tool_call_output") \
                and i.get("name") is None:
            out.setdefault(i.get("call_id"), i)
    return out


# Returns: whether ``body`` is a compaction request.
def _is_compaction(doc: dict, body: dict) -> bool:
    items = body.get("input") or []
    want = _meta(doc)["compaction"]["prompt_item"]
    return bool(items) and items[-1] == want


# Returns: the profile kind a first request's shape shows.
def _profile_kind(doc: dict, body: dict) -> str:
    items = body.get("input") or []
    if items and items[0].get("type") == "additional_tools":
        return "code_mode"
    names = [t.get("name") for t in body.get("tools") or []]
    return "direct" if "apply_patch" in names else "fallback"


# Returns: The arms of ``output`` (a tool call's output text) for a call of ``name``.
def call_arms(doc: dict, name: str, kind: str, output, offered: dict) -> list[tuple[str, str]]:
    meta = _meta(doc)
    disp = meta["dispatch"]
    text = _text(output)
    if text.startswith(disp["unsupported"].split("{")[0]) and kind == "function_call":
        return [("tool.dispatch", "unsupported")]
    if text.startswith(disp["unsupported_custom"].split("{")[0]):
        return [("tool.dispatch", "unsupported_custom")]
    impl = offered.get(name, "")
    arms = [("tool.dispatch", impl)]
    if text.startswith(disp["bad_arguments"].split("{")[0]):
        return arms + [("tool.arguments", "invalid")]
    rt = meta["tools_runtime"]
    if impl in ("unified_exec", "write_stdin"):
        arms.append(("tool.arguments", "valid"))
    if impl == "unified_exec":
        if text.startswith(disp["hook_blocked"].split("{")[0]):
            return arms + [("hook.pre_tool_use", "blocked")]
        arms.append(("hook.pre_tool_use", "allowed"))
        if text.startswith(rt["unified_exec"]["spawn_failed"][:20]):
            return arms + [("exec.start", "failed")]
        if text == rt["unified_exec"]["escalation_rejected"]:
            return arms + [("exec.start", "escalation_rejected")]
        if text.startswith(rt["unified_exec"]["unknown_environment"].split("{")[0]):
            return arms + [("exec.start", "unknown_environment")]
        if text.startswith(rt["apply_patch"]["failed"].split("{")[0]) or re.match(
                r"Wall time: [^\n]*\nOutput:\n" + re.escape(
                    rt["apply_patch"]["applied"].split("{")[0][:10]), text):
            return arms + [("exec.intercept", "apply_patch")]
    if impl == "write_stdin":
        if text.startswith(rt["unified_exec"]["unknown_session"].split("{")[0]):
            return arms + [("write_stdin.session", "unknown")]
        arms.append(("write_stdin.session", "known"))
    if impl in ("unified_exec", "write_stdin"):
        m = re.search(r"\nProcess exited with code (-?\d+)\n", text)
        if m:
            arms.append(("exec.result", "exited_zero" if m.group(1) == "0" else
                         "exited_nonzero"))
        elif "\nProcess running with session ID " in text:
            arms.append(("exec.result", "running"))
        _head, _, rest = text.partition("\nOutput:\n")
        arms.append(("exec.output", "truncated" if rest.startswith(
            "Warning: truncated output") else "whole"))
    if impl == "code_mode_exec" and not text.startswith(("Script ", "Wall")):
        return arms + [("code_mode.script", "source_invalid")]
    if impl in ("code_mode_exec", "code_mode_wait"):
        if impl == "code_mode_wait":
            arms.append(("code_mode.wait", "missing" if re.search(
                r"Script error:\nexec cell \S+ not found", text) else "live"))
        status = text.split("\n", 1)[0]
        arms.append(("code_mode.script", "running" if status.startswith("Script running")
                     else {"Script completed": "completed", "Script failed": "failed",
                           "Script terminated": "terminated"}.get(status, "?" + status)))
    if impl == "apply_patch":
        arms.append(("apply_patch.result", "verification_failed" if text.startswith(
            rt["apply_patch"]["failed"].split("{")[0]) else "applied"))
    return arms


# Returns: The branch arms the run whose ``requests`` (each with its reply) ended with
#   ``exit_code`` took, read from its traffic, as Counter{(branch point, arm): times}.
def arms_from_traffic(doc: dict, requests: list, exit_code: int) -> Counter:
    meta = _meta(doc)
    arms: Counter = Counter()
    if not requests:
        return arms
    kind = _profile_kind(doc, requests[0]["body"])
    arms[("model.profile", kind)] += 1
    profile = next(p for p in meta["profiles"].values() if p["kind"] == kind)
    offered = {}
    comps = doc["$referenced_components"]
    for tid in profile["tools"]:
        h = comps[tid]["metadata"]["haskap"]
        offered[h["wire_schema"]["name"]] = h["implementation"]
    for i, req in enumerate(requests):
        r: rs.Reply = req["reply"]
        nxt = requests[i + 1]["body"] if i + 1 < len(requests) else None
        cls, then = reply_class(doc, r)
        compaction = _is_compaction(doc, req["body"])
        if compaction:
            trim = meta["compaction"].get("trim_codes") or ()
            code = str(((r.failed if r.failed is not None else r.error if r.status == 400
                         else None) or {}).get("code") or "")
            arms[("context.compaction",
                  "summarised" if cls == "completed" else "failed" if nxt is None
                  else "trimmed" if code and code in trim else "retry")] += 1
            continue
        if cls == "completed":
            arms[("model.reply", "completed")] += 1
        elif then == "ok":
            arms[("model.reply", f"follow_up:{cls}")] += 1
        else:
            arms[("model.reply", f"{'retry' if nxt is not None else 'stop'}:{cls}")] += 1
        calls = [it for it in r.items if it.get("type") in ("function_call", "custom_tool_call")]
        for it in r.items:
            if it.get("type") not in ("function_call", "custom_tool_call", "message",
                                      "reasoning"):
                arms[("output.item", "not_offered")] += 1
        outs = _outputs(nxt) if nxt is not None else {}
        notes = [i for i in (nxt or {}).get("input") or []
                 if i.get("type") == "custom_tool_call_output" and i.get("name") == "exec"]
        for note in notes:
            if any(c["call_id"] == note.get("call_id") for c in calls):
                arms[("code_mode.notify", "sent")] += 1
        for c in calls:
            if c["call_id"] in outs:
                for a in call_arms(doc, c.get("name", ""), c["type"],
                                   outs[c["call_id"]].get("output"), offered):
                    arms[a] += 1
        if r.status == 200 and (cls == "completed" or then == "ok"):
            follow = bool(calls) or then == "ok" and cls != "completed"
            arms[("turn.next", "tool_calls" if follow else "final")] += 1
            if follow and nxt is not None:
                arms[("context.check", "compact" if _is_compaction(doc, nxt)
                      else "below_limit")] += 1
    arms[("turn.end", "completed" if exit_code == 0 else "failed")] += 1
    return arms

