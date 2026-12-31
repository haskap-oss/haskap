# adapters/_shared/outputs.py
# Purpose: Collects an entry's declared outputs after it exits and checks each the same
#   way for every entry: found where its manifest says (its glob, under the outputs
#   folder, or the workspace for a code change), inside that folder (no link leading
#   out), valid for its artifact kind (harness.entries.kinds.check_file), hashed.
#   put writes a file of Haskap's own there once the entry has exited.
# Used by: harness.entries.run; the adapters that write an output of their entry's.

from __future__ import annotations

import hashlib
from pathlib import Path

from harness.entries import kinds as artifacts
from harness.entries.contract import OutputFile, RunContext
from harness.runtime import anchored

# Kinds an entry produces as changes to its workspace rather than as files it writes.
WORKSPACE_KINDS = frozenset({"candidate", "files"})


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# Writes ``text`` as the file ``rel`` of the outputs folder. The entry could write that folder: a
#   link it left there is replaced by the file, never followed to a file of the person's.
# Errors: OSError when it cannot be written (a folder of that name is there).
def put(ctx: RunContext, rel: str, text: str) -> None:
    anchored.put_bytes(ctx.outputs_dir, rel, text.encode("utf-8"))


# Returns: (the outputs found and valid, a problem line for each required output that is
#   missing or invalid and each output found outside its folder).
def collect(ctx: RunContext) -> tuple[tuple[OutputFile, ...], tuple[str, ...]]:
    found: list[OutputFile] = []
    problems: list[str] = []
    for port in ctx.entry_point.outputs:
        if port.kind in WORKSPACE_KINDS:
            # A code change is the workspace's diff, recorded by the run itself.
            continue
        root = ctx.outputs_dir.resolve()
        matches = artifacts.matches(root, port.glob or port.name)
        if not matches:
            if port.required:
                problems.append(f"{port.name}: not produced")
            continue
        for path in matches:
            real = path.resolve()
            if root not in real.parents and real != root:
                problems.append(f"{port.name}: {path.name} leads outside the outputs folder")
                continue
            if not port.required and real.is_file() and real.stat().st_size == 0:
                # An optional output written empty (a closing message with nothing in it)
                # was not produced; it is not a problem.
                continue
            why = artifacts.check_file(port.kind, real)
            if why:
                problems.append(f"{port.name}: {why}")
                continue
            found.append(OutputFile(name=port.name, kind=port.kind, path=real,
                                    sha256=_sha256(real)))
    return tuple(found), tuple(problems)
