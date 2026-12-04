# harness/compute/execution.py
# Purpose: Dispatches declared measurements and binds their durable outputs to a run id.
# Used by: UI compute integrations and orchestration code; never exposes a credential.

from __future__ import annotations

import json
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from harness.loop.measure import parse_metrics

from . import journal, local, remote, resources, settings, ssh_remote
from .models import Limits, Measurement

RESULTS = Path("compute") / "executions"


def _name(resource: str | Mapping[str, Any]) -> str:
    if isinstance(resource, Mapping):
        return str(resource.get("id") or resource.get("name") or "")
    return str(resource)


def execute(run_dir: Path, declaration: Measurement | Mapping[str, Any], *, run_id: str,
            resource: str | Mapping[str, Any] = "local",
            limits: Limits | Mapping[str, Any] | None = None, request_id: str = "",
            transport=None,
            hosts: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    if not run_id or "\0" in run_id:
        raise ValueError("a compute result needs its run_id")
    run_dir = Path(run_dir)
    measurement = Measurement.from_record(declaration)
    effective = settings.for_run(run_dir) if limits is None else Limits.from_envelope(limits)
    name = _name(resource)
    kind = "local" if name.casefold() in ("local", "this pc") else "machine"
    execution_id = "execution-" + uuid.uuid4().hex[:12]
    request_id = request_id or "request-" + uuid.uuid4().hex[:12]
    keep = run_dir / RESULTS / execution_id
    output_dir = keep / "outputs"
    output_dir.mkdir(parents=True, exist_ok=True)
    public = {"run_id": run_id, "request_id": request_id, "execution_id": execution_id,
              "resource_id": "local" if kind == "local" else name, "resource_kind": kind,
              "command": list(measurement.argv), "limits": effective.record()}
    journal.append(run_dir, "execution_started", run_id=run_id, request_id=request_id,
                   detail={**public, "declaration": measurement.public_record()})
    try:
        if kind == "local":
            with tempfile.TemporaryDirectory(prefix="haskap-compute-") as temporary:
                root = Path(temporary)
                workspace, out = root / "workspace", root / "out"
                home, scratch = root / "home", root / "tmp"
                out.mkdir()
                home.mkdir()
                scratch.mkdir()
                local.stage_inputs(measurement, workspace)
                outcome = local.run(measurement, effective, workspace, out, home, scratch,
                                    run_id=run_id, execution_id=execution_id)
                outcome["outputs"] = local.copy_outputs(measurement, out, output_dir)
        else:
            if hosts is not None:
                # A stand-in machine (tests): its transport runs the commands.
                host = resources.find_saved(name, hosts=hosts)
                if host is None:
                    raise remote.RemoteExecutionError("The stand-in machine is not available.")
                outcome = remote.run(measurement, effective, host=dict(host),
                                     transport=transport, output_dir=output_dir,
                                     run_id=run_id, execution_id=execution_id)
            elif ssh_remote.is_ssh_only(name):
                # Reached by SSH alone: in its bubblewrap sandbox there, in place of an
                # instance (harness.compute.ssh_remote).
                outcome = ssh_remote.run(name, measurement, effective, output_dir=output_dir,
                                         run_id=run_id, execution_id=execution_id)
            else:
                with remote.on_machine(name, effective) as shell:
                    outcome = remote.run(measurement, effective, host={"id": name},
                                         transport=transport or shell,
                                         output_dir=output_dir, run_id=run_id,
                                         execution_id=execution_id)
    except Exception as exc:
        journal.append(run_dir, "execution_failed", run_id=run_id, request_id=request_id,
                       detail={**public, "error": type(exc).__name__})
        raise
    stdout_ref = RESULTS / execution_id / "stdout.txt"
    stderr_ref = RESULTS / execution_id / "stderr.txt"
    result_ref = RESULTS / execution_id / "result.json"
    (keep / "stdout.txt").write_text(outcome["stdout"], encoding="utf-8")
    (keep / "stderr.txt").write_text(outcome["stderr"], encoding="utf-8")
    metrics_path = output_dir / "metrics.json"
    record = {**public, "exit_code": int(outcome["exit_code"]), "seconds": outcome["seconds"],
              "timed_out": bool(outcome["timed_out"]),
              "cpu_limit_exceeded": bool(outcome["cpu_limit_exceeded"]),
              "outputs": list(outcome["outputs"]),
              # What the machine's memory scope read (a machine reached by SSH alone).
              **({"memory": outcome["memory"]} if outcome.get("memory") else {}),
              "metrics": parse_metrics(metrics_path),
              "stdout_ref": stdout_ref.as_posix(), "stderr_ref": stderr_ref.as_posix(),
              "result_ref": result_ref.as_posix(),
              "raw_ref": (RESULTS / execution_id).as_posix() + "/"}
    (keep / "result.json").write_text(json.dumps(record, indent=1, sort_keys=True), encoding="utf-8")
    journal.append(run_dir, "execution_finished", run_id=run_id, request_id=request_id,
                   detail=record)
    return {**record, "stdout": outcome["stdout"], "stderr": outcome["stderr"]}
