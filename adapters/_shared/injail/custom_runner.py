# adapters/_shared/injail/custom_runner.py
# Purpose: Runs the adapter code of a custom entry (its adapter/runner.py, and its sender.py)
#   inside a sandbox with no network, and says what it answered as JSON.
# Used by: harness.custom_entries.confined, which starts it through an entry broker and checks
#   its answer as untrusted input.
#
# A built-in adapter's runner is imported by Haskap itself. A custom entry's is somebody else's
# code, so it is only ever loaded here. It is written against the same contract, and may import
# what a built-in adapter's may: Haskap's own code (harness, adapters) is in this sandbox
# read-only, with none of the person's data beside it, and Haskap's accounts module reads a store
# that holds only the accounts this entry declared and the person connected.
#
#   python -I -B custom_runner.py <Haskap's folder> [<a folder of its libraries> ...]
# One JSON request on the first line of stdin; the answer is the last line of the real stdout.
# In between, a sender's questions are lines {"ask": ...}, each answered by one line on stdin.

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# What a runner may define beside prepare, interpret and ended, called by its name.
HOOKS = ("home_listing", "home_items", "home_item_text", "home_forget", "home_use", "home_turn_job",
         "home_jobs", "home_job_started", "check_extra", "accounts_needed")


# Returns: ``v`` (from the request) with each {"$path": text} as a Path, {"$home": 1} as the home the
#   entry keeps and {"$entry": 1} as the entry.
def given(v, entry):
    if isinstance(v, dict):
        if set(v) == {"$path"}:
            return Path(v["$path"])
        if set(v) == {"$home"}:
            from harness.entries import homes

            return homes.home(entry.id)
        if set(v) == {"$entry"}:
            return entry
        return {k: given(x, entry) for k, x in v.items()}
    return [given(x, entry) for x in v] if isinstance(v, list) else v


# Returns: ``v`` as plain JSON data, a Path or anything else as its text.
def plain(v):
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, dict):
        return {str(k): plain(x) for k, x in v.items()}
    return [plain(x) for x in v] if isinstance(v, (list, tuple, set, frozenset)) else str(v)


# Returns: The module file ``name`` of the adapter defines.
def module_of(entry, name: str):
    import importlib.util

    path = entry.adapter_dir / name
    sys.path.insert(0, str(entry.adapter_dir))      # (Its own modules beside it.)
    found = importlib.util.spec_from_file_location("custom_entry_" + Path(name).stem, path)
    module = importlib.util.module_from_spec(found)
    found.loader.exec_module(module)
    return module


# What a sender of the entry's is given: harness.entries.senders.Context's methods, each asked
# of Haskap outside this sandbox.
class SenderContext:
    def __init__(self, entry, folder: Path, out) -> None:
        self.entry, self.folder, self._out = entry, folder, out

    # Asks Haskap ``what`` with ``more``. Returns: its answer.
    def _of(self, what: str, **more):
        self._out.write(json.dumps({"ask": what, **more}) + "\n")
        self._out.flush()
        return json.loads(sys.stdin.readline())

    def ask(self, question: str, choices: list) -> dict:
        return self._of("person", question=str(question), choices=plain(choices))

    def work(self, name: str) -> Path:
        import secrets

        d = self.folder / f"{Path(name).name}-{secrets.token_hex(4)}"
        d.mkdir(parents=True)
        return d

    def jailed(self, argv, *, env, ro, rw, chdir, hosts=(), timeout_s: int = 120):
        got = self._of("jailed", argv=[str(a) for a in argv], env=plain(dict(env)),
                       ro=[str(p) for p in ro], rw=[str(p) for p in rw], chdir=str(chdir),
                       hosts=[str(h) for h in hosts], timeout_s=int(timeout_s))
        return got["last"], got["reached"]


# Returns: The answer to one request.
def answer(req: dict, out) -> dict:
    from harness.custom_entries import registry
    from harness.entries import accounts, homes
    from harness.machines import vm_guest

    if req.get("accounts"):
        accounts.use_store(Path(req["accounts"]))
    if kept := os.environ.get("HASKAP_ENTRY_HOME"):
        # (Where this sandbox shows the home the entry keeps: harness.custom_entries.confined.)
        homes.home = lambda _entry_id: Path(kept)
    entry = registry.made(req["slug"], req["digest"], Path(req["where"]), trying=True)
    registry.known_here(entry)
    op = req["op"]
    if op == "send":
        fn = module_of(entry, "sender.py").SENDERS[req["name"]]
        return {"value": plain(fn(req["request"], SenderContext(entry, Path(req["folder"]),
                                                                out)))}
    module = module_of(entry, "runner.py")
    if op == "hook":
        if req["name"] not in HOOKS:
            raise ValueError("no such hook")
        args = given(req["args"], entry)
        return {"value": plain(getattr(module, req["name"])(*args))}
    runner = getattr(module, "RUNNER", None)
    if runner is None:
        raise ValueError("runner.py defines no RUNNER")
    ctx = vm_guest.context_from(req["ctx"], entry, Path(req["install_dir"]))
    if op == "prepare":
        got = runner.prepare(ctx)
        return {"plan": vm_guest.plan_data(got), "ended": callable(getattr(runner, "ended", None)),
                "client_env": plain(list(getattr(runner, "client_env", ()) or ()))}
    if op == "ended":
        runner.ended(ctx)
        return {"value": None}
    from harness.entries.contract import OutputFile

    outputs = tuple(OutputFile(name=o["name"], kind=o["kind"], path=Path(o["path"]),
                               sha256=o["sha256"]) for o in req["outputs"])
    end = runner.interpret(ctx, int(req["returncode"]), outputs, tuple(req["problems"]))
    return {"outcome": {"status": str(end.status), "detail": str(end.detail or ""),
                        "said": str(end.said or ""), "cannot": plain(end.cannot),
                        "problems": [str(p) for p in end.problems]}}


# Reads the request and writes the answer; what the adapter prints itself goes to stderr.
def main(argv: list[str]) -> int:
    out = sys.stdout
    sys.stdout = sys.stderr
    sys.path[:0] = argv
    req = json.loads(sys.stdin.readline())
    try:
        got = answer(req, out)
    except ValueError as exc:
        got = {"refused": str(exc)[:2000]}
    except BaseException as exc:  # noqa: BLE001 - whatever it raises is said, never shown whole
        got = {"broken": f"{type(exc).__name__}: {str(exc)[:2000]}"}
    out.write(json.dumps(got) + "\n")
    out.flush()
    sys.stderr.flush()
    os._exit(0)         # (Threads or exit hooks it left behind say nothing more.)


if __name__ == "__main__":
    main(sys.argv[1:])
