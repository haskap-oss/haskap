# adapters/_shared/injail/custom_runner.py
# Purpose: Calls one method of a custom entry's runner (its adapter/runner.py) inside a sandbox
#   with no network, and prints what it returned as JSON.
# Used by: harness.custom_entries.confined, which starts it through the entry broker and checks
#   its answer as untrusted input.
#
# A built-in adapter's runner is imported by Haskap itself. A custom entry's is somebody else's
# code, so it is only ever loaded here: no network, no access to the person's files beyond what
# the run gives, and nothing of Haskap to import. It is written against the same two methods
# (harness/entries/contract.py): that file's own source is given with the request and run here
# under its own name, with stand-ins for the two types it names, so what a runner imports is the
# contract as it is today.
# Standard library only: it runs on the system's Python.

from __future__ import annotations

import dataclasses
import json
import sys
import types
from pathlib import Path

# The fields of a LaunchPlan that a custom entry's runner may set.
PLAN = ("argv", "env", "chdir", "ro", "rw")


# A mapping's keys as attributes, at every depth (the manifest and entry point a runner reads).
class Named(types.SimpleNamespace):
    @classmethod
    def of(cls, v):
        if isinstance(v, dict):
            return cls(**{str(k): cls.of(x) for k, x in v.items()})
        return tuple(cls.of(x) for x in v) if isinstance(v, list) else v


# Makes the modules a runner may import from Haskap: the contract, and the variables of a model
# client (adapters._shared.model_env), each from its real source.
def install_modules(sources: dict) -> types.ModuleType:
    def module(name: str, **has) -> types.ModuleType:
        m = types.ModuleType(name)
        m.__path__ = []
        m.__dict__.update(has)
        sys.modules[name] = m
        parent, _, leaf = name.rpartition(".")
        if parent:
            setattr(sys.modules[parent], leaf, m)
        return m

    module("harness")
    module("harness.entries")
    module("harness.entries.manifest", EntryPoint=Named)
    module("harness.entries.registry", Entry=Named)
    contract = module("harness.entries.contract")
    exec(compile(sources["contract"], "harness/entries/contract.py", "exec"), contract.__dict__)  # noqa: S102 - Haskap's own source
    module("adapters")
    module("adapters._shared")
    env = module("adapters._shared.model_env")
    exec(compile(sources["model_env"], "adapters/_shared/model_env.py", "exec"), env.__dict__)  # noqa: S102 - the same
    return contract


# Returns: The runner object the entry's runner.py defines (RUNNER).
def runner_of(path: str):
    m = types.ModuleType("custom_entry_runner")
    m.__file__ = path
    exec(compile(Path(path).read_text(encoding="utf-8"), path, "exec"), m.__dict__)  # noqa: S102 - the jail is for it
    runner = getattr(m, "RUNNER", None)
    if runner is None:
        raise ValueError("runner.py defines no RUNNER")
    return runner


# Returns: ``ctx`` (the request's plain data) as the contract's RunContext.
def context(contract, ctx: dict):
    places = ("install_dir", "workspace", "outputs_dir", "scratch")
    entry = Named.of(ctx["entry"])
    for k in ("adapter_dir", "source_dir"):
        setattr(entry, k, Path(getattr(entry, k)))
    given = {k: v for k, v in ctx.items() if k not in (*places, "entry", "entry_point", "inputs")}
    return contract.RunContext(
        entry=entry, entry_point=Named.of(ctx["entry_point"]),
        inputs={k: Path(v) for k, v in ctx["inputs"].items()},
        **{k: Path(ctx[k]) for k in places}, **given)


# Returns: The answer to one request: {"plan"} or {"outcome"}.
def answer(req: dict) -> dict:
    contract = install_modules(req["sources"])
    runner = runner_of(req["runner"])
    ctx = context(contract, req["ctx"])
    if req["op"] == "prepare":
        plan = runner.prepare(ctx)
        extra = [f.name for f in dataclasses.fields(contract.LaunchPlan)
                 if f.name not in PLAN and getattr(plan, f.name)
                 != (f.default if f.default is not dataclasses.MISSING else f.default_factory())]
        return {"plan": {"argv": [str(a) for a in plan.argv],
                         "env": {str(k): str(v) for k, v in dict(plan.env).items()},
                         "chdir": str(plan.chdir), "ro": [str(p) for p in plan.ro],
                         "rw": [str(p) for p in plan.rw], "extra": extra}}
    outputs = tuple(contract.OutputFile(name=o["name"], kind=o["kind"], path=Path(o["path"]),
                                        sha256=o["sha256"]) for o in req["outputs"])
    out = runner.interpret(ctx, int(req["returncode"]), outputs, tuple(req["problems"]))
    return {"outcome": {"status": str(out.status), "detail": str(out.detail or ""),
                        "said": str(out.said or ""),
                        "problems": [str(p) for p in out.problems]}}


# Reads the request from stdin and prints the answer as the last thing written to the real
# stdout; what the runner prints itself goes to stderr.
def main() -> int:
    out = sys.stdout
    sys.stdout = sys.stderr
    req = json.loads(sys.stdin.read())
    try:
        got = answer(req)
    except ValueError as exc:
        got = {"refused": str(exc)[:600]}
    except BaseException as exc:  # noqa: BLE001 - whatever it raises is said, never shown whole
        got = {"broken": f"{type(exc).__name__}: {str(exc)[:600]}"}
    out.write(json.dumps(got))
    out.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
