# harness/entries/run.py
# Purpose: Runs one entry point of a catalog entry under Haskap's controls, from inside a
#   run: checks the entry is supported on the connection, mints a grant on the run's
#   proxy that expires unless kept alive and is revoked at the end, opens the proxy relay
#   and the risk-check service in the run's private /tmp, asks the entry's adapter what
#   to start, has the supervisor's broker (harness.entries.broker) start it in its own
#   jail, keeps the grant alive while it runs, pauses, resumes or stops it on request,
#   then collects and checks its outputs and asks the adapter how it ended.
# Used by: harness.loop (the adapter step), harness.cli (`harness entries run`),
#   tests/entries.
#
# The same code runs every entry: an adapter only says what to start and how to read
# its exit (harness.entries.contract.Runner). What the entry may reach is decided by the
# broker, never by this side; what its model requests may do is decided by the proxy on
# the grant.

from __future__ import annotations

import importlib.util
import json
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path

from adapters._shared import outputs as collect_outputs
from harness.entries import broker, proxy_grant_ttl, registry, risk_service, support
from harness.entries.contract import Outcome, RunContext, Runner
from harness.runtime import proxy_socket

# How often the grant is kept alive while the entry runs.
HEARTBEAT = 30.0


class EntryRefused(ValueError):
    pass


# Returns: The Runner the entry's adapter defines (adapters/<id>_adapter/runner.py,
#   ``RUNNER``), loaded from its file.
# Errors: EntryRefused when the adapter has no runner.
def load_runner(entry: registry.Entry) -> Runner:
    path = entry.adapter_dir / "runner.py"
    spec = importlib.util.spec_from_file_location(
        f"haskap_entry_{entry.id.replace('-', '_')}", path)
    if spec is None or spec.loader is None or not path.is_file():
        raise EntryRefused(f"{entry.manifest.name}'s adapter has no runner.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    runner = getattr(module, "RUNNER", None)
    if runner is None:
        raise EntryRefused(f"{path} defines no RUNNER")
    return runner


# The controls a caller holds over a running entry: set ``stop`` to stop it; set and
# clear ``paused`` to pause and resume it.
class Controls:

    def __init__(self) -> None:
        self.stop = threading.Event()
        self.paused = threading.Event()


# Runs ``entry_point_id`` of ``entry_id`` and waits for it.
# Inputs: proxy_state and provider: the run's ProxyState and the provider route its
#   grant goes to; proxy_port is the run's proxy port; workspace, outputs_dir, scratch
#   are folders the run may write (the broker refuses others); inputs map input names to
#   files; connection and model are what it runs on; checker is the run's RiskChecker;
#   broker_path is the broker's socket as the run sees it; tmp is the run's private /tmp
#   as it sees it (where the relay and risk sockets are made); call_id is the call admitted
#   on the run's budget ledger that its model requests are reserved and charged against.
# Returns: The Outcome (a refused start is a "failed" Outcome with the reason).
# Errors: EntryRefused when the entry is not listed, not supported on the connection, or
#   its adapter cannot prepare the run; nothing has started then.
def run_entry(entry_id: str, entry_point_id: str, *, proxy_state, proxy_port: int,
              provider: str, workspace: Path, outputs_dir: Path, scratch: Path,
              inputs: dict[str, Path], connection: str, model: str, checker,
              broker_path: str, tmp: Path = Path("/tmp"), base: Path | None = None,
              controls: Controls | None = None, goal: str = "", call_id: str = "",
              on_event: Callable[[dict], None] | None = None) -> Outcome:
    controls = controls or Controls()
    emit = on_event or (lambda _e: None)
    entry = registry.get(entry_id, base)
    if entry is None:
        raise EntryRefused(f"no catalog entry {entry_id!r}")
    m = entry.manifest
    why = support.refusal(m, connection, "local")
    if why:
        raise EntryRefused(why)
    point = next((p for p in m.entry_points if p.id == entry_point_id), None)
    if point is None:
        raise EntryRefused(f"{m.name} has no entry point {entry_point_id!r}")
    from harness.entries import install

    installed = install.installed(entry)
    if installed is None:
        raise EntryRefused(f"{m.name} is not installed as pinned")
    runner = load_runner(entry)
    for d in (outputs_dir, scratch):
        d.mkdir(parents=True, exist_ok=True)
    token, grant_id = proxy_state.mint(role=f"entry:{entry.id}", entry_id=entry.id,
                                       adapter=provider, call_id=call_id,
                                       ttl=proxy_grant_ttl())
    risky = m.controls["risky_commands"] in ("environment-shim", "hooks")
    try:
        with proxy_socket.serve(proxy_port, parent=tmp) as relay, \
                risk_service.serve(checker, agent=entry.id, goal=goal, parent=tmp) as risk:
            ctx = RunContext(
                entry=entry, entry_point=point, install_dir=installed, workspace=workspace,
                outputs_dir=outputs_dir, scratch=scratch, inputs=dict(inputs),
                connection=connection, model=model, proxy_port=broker.PROXY_PORT,
                proxy_token=token, risk_socket=broker.RISK_INSIDE if risky else "")
            try:
                plan = runner.prepare(ctx)
            except ValueError as exc:
                raise EntryRefused(f"{m.name} cannot run this: {exc}") from exc
            request = {
                "op": "launch", "entry": entry.id,
                "plan": {"argv": list(plan.argv), "env": dict(plan.env),
                         "chdir": str(plan.chdir), "ro": [str(p) for p in plan.ro],
                         "rw": [str(p) for p in plan.rw]},
                "proxy_socket": _as_tmp(relay, tmp),
                "risk_socket": _as_tmp(risk, tmp) if risky else "",
            }
            emit({"event": "adapter_started", "entry_id": entry.id,
                  "entry_point": point.id, "commit": m.upstream.commit,
                  "connection": connection, "model": model, "grant_id": grant_id})
            exited = _launch_and_wait(request, broker_path, proxy_state, grant_id,
                                      controls, point.timeout_s, emit)
    finally:
        proxy_state.revoke(grant_id=grant_id)
    if exited.get("event") == "refused":
        outcome = Outcome(status="failed", detail=str(exited.get("reason") or ""))
    elif exited.get("stopped"):
        outcome = Outcome(status="stopped", detail=str(exited.get("why") or "stopped"))
    else:
        found, problems = collect_outputs.collect(ctx)
        outcome = runner.interpret(ctx, int(exited.get("returncode", -1)), found, problems)
        tail = str(exited.get("output") or "").strip()
        if outcome.status == "failed" and tail:
            # What it last printed, so a failure says why without opening its records.
            from dataclasses import replace

            outcome = replace(outcome, detail=(outcome.detail + "\n" + tail[-1500:]).strip())
    emit({"event": "adapter_finished", "entry_id": entry.id, "entry_point": point.id,
          "status": outcome.status, "detail": outcome.detail,
          "outputs": [{"name": o.name, "kind": o.kind, "path": str(o.path),
                       "sha256": o.sha256} for o in outcome.outputs],
          "problems": list(outcome.problems), "grant_id": grant_id})
    return outcome


# Returns: ``path`` (made under ``tmp``) as the run names it, /tmp/<relative>, for the
#   broker to find in the run's private /tmp.
def _as_tmp(path: Path, tmp: Path) -> str:
    return "/tmp/" + Path(path).relative_to(tmp).as_posix()


def _launch_and_wait(request: dict, broker_path: str, proxy_state, grant_id: str,
                     controls: Controls, timeout_s: int, emit) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(broker_path)
        f = s.makefile("rwb", buffering=0)
        f.write(json.dumps(request).encode() + b"\n")
        first = json.loads(f.readline() or b"{}")
        if first.get("event") != "started":
            return first if first.get("event") == "refused" else {
                "event": "refused", "reason": "the entry broker did not start it"}
        answers: list[dict] = []
        done = threading.Event()

        def read() -> None:
            for line in iter(f.readline, b""):
                try:
                    answers.append(json.loads(line))
                except ValueError:
                    continue
                if answers[-1].get("event") == "exited":
                    break
            done.set()

        threading.Thread(target=read, daemon=True).start()
        deadline = time.monotonic() + timeout_s
        beat = time.monotonic()
        paused = False
        paused_at = 0.0
        why = ""
        stop_sent = False
        while not done.wait(0.2):
            now = time.monotonic()
            if now - beat >= HEARTBEAT:
                proxy_state.extend(grant_id, proxy_grant_ttl())
                beat = now
            if controls.paused.is_set() != paused:
                paused = controls.paused.is_set()
                f.write(json.dumps({"op": "pause" if paused else "resume"}).encode() + b"\n")
                emit({"event": "adapter_control", "control": "pause" if paused else "resume",
                      "grant_id": grant_id})
                if paused:
                    # Time paused does not count against the entry point's limit.
                    paused_at = now
                else:
                    deadline += now - paused_at
            if not why and controls.stop.is_set():
                why = "stopped by the person"
            if not why and not paused and now >= deadline:
                why = f"stopped at its time limit ({timeout_s} s)"
            if why and not stop_sent:
                stop_sent = True
                f.write(json.dumps({"op": "stop"}).encode() + b"\n")
                emit({"event": "adapter_control", "control": "stop", "reason": why,
                      "grant_id": grant_id})
        exited = next((a for a in answers if a.get("event") == "exited"),
                      {"event": "exited", "returncode": -1, "stopped": True})
        if why:
            exited = {**exited, "stopped": True, "why": why}
        return exited
