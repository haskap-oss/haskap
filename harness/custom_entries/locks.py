# harness/custom_entries/locks.py
# Purpose: Writes the locks of a custom entry that an agent just made: from the packages it asks for
#   (adapter/requirements.in, adapter/package.json) to every package they need, each pinned to its
#   version and the hash the package registry gives.
# Used by: harness.custom_entries.checking (of_run, for an entry made in the run), so the agent never
#   has to look up a hash.
#
# Nothing of a package runs: Python packages are resolved from their wheels' own metadata, Node
# packages from the registry's. What is asked for is only names and versions, never an address, a
# path or an option (which could name another place to fetch from or start a program).

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from harness.custom_entries import folder
from harness.custom_entries.refusals import CustomRefused
from harness.runtime import file_lock

ASKED, NODE_ASKED, NODE_LOCK = "requirements.in", "package.json", "package-lock.json"
LOCK_S = 600
_WANTED = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}(\[[A-Za-z0-9,._ -]{1,100}\])?\s*"
                     r"((===|==|~=|!=|<=|>=|<|>)\s*[A-Za-z0-9.*!+_-]{1,60}\s*,?\s*)*"
                     r"(;[A-Za-z0-9_.\"'<>=!() ,-]{1,300})?$")
_DEPENDENCIES = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")


# Writes the locks of the entry in ``where`` that its adapter asks for: the requirements.lock for
#   its requirements.in (an empty one for a Python entry that asks for none), the package-lock.json
#   for a package.json that has none.
# Returns: The locks written, as paths in the entry.
# Errors: CustomRefused saying what is asked for that is no name and version, or what the
#   package registry's tool said.
def write(where: Path) -> list[str]:
    adapter = Path(where) / folder.ADAPTER
    out = []
    if (adapter / ASKED).is_file():
        _python(where)
        out.append(f"{folder.ADAPTER}/{folder.LOCK}")
    elif not (adapter / folder.LOCK).exists() and _lists_none(where):
        (adapter / folder.LOCK).write_text("# It needs no packages.\n", encoding="utf-8")
        out.append(f"{folder.ADAPTER}/{folder.LOCK}")
    for asked in sorted(adapter.rglob(NODE_ASKED)):
        rel = asked.relative_to(where)
        if "node_modules" not in rel.parts and not asked.with_name(NODE_LOCK).exists():
            _node(where, rel)
            out.append(rel.with_name(NODE_LOCK).as_posix())
    return out


# Returns: Whether the entry in ``where`` runs on a Python of its own whose lock is missing, with no
#   packages asked for.
def _lists_none(where: Path) -> bool:
    from harness.custom_entries import manifest

    try:
        i = manifest.authored(where).full.install
    except CustomRefused:
        return False                # (What is wrong with it is said by the checks.)
    return i.method == "pip-venv" and i.lockfile == folder.LOCK


def _failed(file: str, proc) -> CustomRefused:
    said = (proc.stderr or proc.stdout or "").strip().splitlines()[-6:]
    return CustomRefused("The packages in {file} could not be locked: {why}", file=file,
                         why=" ".join(said)[-900:] or "no detail")


# Locks requirements.in with the pinned uv, wheels only, for every platform.
def _python(where: Path) -> None:
    from harness.custom_entries import manifest
    from harness.entries import install
    from harness.runtime.run_env import subprocess_env

    rel = f"{folder.ADAPTER}/{ASKED}"
    for line in folder.read(where, rel).decode("utf-8", errors="replace").splitlines():
        line = re.sub(r"(^|\s)#.*$", "", line).strip()
        if line and not _WANTED.match(line):
            raise CustomRefused("Its {file} may hold only names and versions of packages, not "
                                "“{line}”.", file=ASKED, line=line[:80])
    uv = install._pinned_uv()
    if uv is None:
        raise CustomRefused("The packages in {file} could not be locked: {why}", file=ASKED,
                            why="the pinned uv is not installed")
    try:
        version = manifest.authored(where).full.install.python or "3.12"
    except CustomRefused:
        version = "3.12"            # (What is wrong with it is said by the checks.)
    with file_lock.temporary_folder(prefix="hx-lock-") as d:
        shutil.copyfile(where / rel, Path(d) / ASKED)
        env = {"PATH": "/usr/bin:/bin", "HOME": d, "UV_CACHE_DIR": f"{d}/cache",
               "UV_NO_CONFIG": "1", "UV_PYTHON_DOWNLOADS": "never", **install._uv_network_env()}
        proc = subprocess.run(
            [str(uv), "pip", "compile", ASKED, "--quiet", "--universal", "--generate-hashes",
             "--only-binary", ":all:", "--no-annotate", "--no-header", "--python-version",
             version, "--python", install.python_for(version), "-o", folder.LOCK],
            cwd=d, env=subprocess_env(env, harness_tools=False), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=LOCK_S, check=False)
        if proc.returncode != 0:
            raise _failed(ASKED, proc)
        shutil.copyfile(Path(d) / folder.LOCK, where / folder.ADAPTER / folder.LOCK)


# Locks the package.json at ``rel`` with the pinned Node's npm, against the npm registry alone.
def _node(where: Path, rel: Path) -> None:
    from harness.runtime import toolchains
    from harness.runtime.toolchain_install import npm_ci

    try:
        doc = json.loads(folder.read(where, rel.as_posix()))
        asked = {k: dict(doc.get(k) or {}) for k in _DEPENDENCIES}
    except (ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise CustomRefused("The packages in {file} could not be locked: {why}",
                            file=NODE_ASKED, why="it is not a package.json") from exc
    for rows in asked.values():
        for name, version in rows.items():
            plain = str(version).removeprefix("npm:")
            if ":" in plain or (plain == str(version) and "/" in plain):
                raise CustomRefused("Its {file} may hold only names and versions of packages, "
                                    "not “{line}”.", file=NODE_ASKED,
                                    line=f"{name}: {version}"[:80])
    node = toolchains.node()
    if node is None:
        raise CustomRefused("The packages in {file} could not be locked: {why}",
                            file=NODE_ASKED, why="the pinned Node is not installed")
    with file_lock.temporary_folder(prefix="hx-lock-") as d:
        work, scratch = Path(d) / "work", Path(d) / "scratch"
        work.mkdir()
        scratch.mkdir()
        # (Only what is asked for: its own settings and workspaces stay out of it.)
        (work / NODE_ASKED).write_text(json.dumps({
            "name": "entry", "version": "1.0.0", "private": True,
            **{k: v for k, v in asked.items() if v}}), encoding="utf-8")
        proc = npm_ci(work, Path(node["bin"]), scratch, timeout=LOCK_S, optional=True,
                      lock_only=True)
        if proc.returncode != 0 or not (work / NODE_LOCK).is_file():
            raise _failed(NODE_ASKED, proc)
        lock = json.loads((work / NODE_LOCK).read_text(encoding="utf-8"))
        # (npm ci holds a lock to the package.json beside it, whose name and version it repeats.)
        root = lock.get("packages", {}).get("", {})
        for k in ("name", "version"):
            for at in (lock, root):
                at.pop(k, None)
                if doc.get(k):
                    at[k] = doc[k]
        (where / rel).with_name(NODE_LOCK).write_text(json.dumps(lock, indent=2) + "\n",
                                                      encoding="utf-8")
