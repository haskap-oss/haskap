# harness/tool_search/install.py
# Purpose: Installs tool search's pinned runtime and model into their own folder, each file checked by hash, proves the model with a confined self-check, then builds the first index.
# Used by: harness.runtime.toolchain_install (INSTALLERS["tool-search"]: `./setup.sh install
#   tool-search`, and `./setup.sh` without --required-only), `python -m harness.tool_search.install`,
#   tests/tool_search/.
#
# What it does, in this order, in a temporary folder beside the destination: uv installs the
# wheels config/tool_search/requirements.txt pins (--require-hashes, wheels only, --no-deps)
# into engine/; each model file and the licence file are downloaded from their pinned Hugging
# Face revision (or copied from an earlier tool-search folder holding the same bytes) and must
# have the pinned size and sha256, else nothing is installed; harness.runtime.licences.scan
# checks the runtime's declared licences (PyTorch's expression also names BSL-1.0 and the
# LLVM exception, which harness.entries.areas lists as free though the shared installation
# policy does not, so for those two only that list decides); the confined worker embeds the
# check texts of config/tool_search/check.json and each vector must match the reference
# implementation's (cosine at least min_cosine), the query nearer the first document. Only
# then are runtime.json and the marker written and the folder renamed into place. Then the
# index of the catalog's skills is built (harness.haskap_agents.tool_search.build_index); if
# that fails, the first search builds it. Nothing installed here updates itself.

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from harness.runtime import file_lock, toolchains
from harness.runtime.run_env import subprocess_env
from harness.runtime.toolchain_install import InstallError
from harness.tool_search import runtime


# Returns: The environment for uv, before subprocess_env strips the credentials at each spawn:
#   the system PATH, uv never downloading a Python.
def _env() -> dict:
    base = dict(os.environ)
    base["PATH"] = os.pathsep.join(["/usr/local/bin", "/usr/bin", "/bin"])
    base["UV_PYTHON_DOWNLOADS"] = "never"
    base.pop("VIRTUAL_ENV", None)
    return base


# Returns: The files to fetch: (relative path under model/, url, size, sha256) for each model
#   part and the licence file (as model/LICENSE).
# Errors: InstallError when the section lacks a part, a size or a sha256.
def wanted(decl: dict) -> list[tuple[str, str, int, str]]:
    model = decl.get("model") or {}
    files = model.get("files") or {}
    lic = model.get("licence_file") or {}
    out = []
    if not model.get("source") or not model.get("revision"):
        raise InstallError("refused: config/toolchains.yaml (tool_search) does not pin the "
                           "model's repository and revision")
    for part in runtime.PARTS:
        entry = files.get(part)
        if not isinstance(entry, dict) or not entry.get("path") or not entry.get("sha256") \
                or not entry.get("size"):
            raise InstallError("refused: config/toolchains.yaml (tool_search) does not pin every "
                               "model file by path, size and sha256")
        out.append((str(entry["path"]),
                    runtime.file_url(model["source"], model["revision"], str(entry["path"])),
                    int(entry["size"]), str(entry["sha256"]).lower()))
    if not all(lic.get(k) for k in ("source", "revision", "path", "size", "sha256")):
        raise InstallError("refused: config/toolchains.yaml (tool_search) does not pin the "
                           "model's licence file by repository, revision, size and sha256")
    out.append((runtime.LICENCE, runtime.file_url(lic["source"], lic["revision"], lic["path"]),
                int(lic["size"]), str(lic["sha256"]).lower()))
    return out


# Returns: An earlier tool-search folder's copy of model/rel with this size and sha256, or None.
def _earlier_copy(rel: str, size: int, sha256: str, skip: Path) -> Path | None:
    root = toolchains.install_root()
    for home in sorted(root.glob(f"{runtime.PREFIX}*")) if root.is_dir() else []:
        f = home / runtime.MODEL / rel
        if home != skip and f.is_file() and f.stat().st_size == size \
                and runtime.sha256_file(f) == sha256:
            return f
    return None


# Returns: The runtime folder's licence problems: licences.scan's, except a distribution whose
#   only objections are identifiers harness.entries.areas lists as free (permissive licences
#   and the exceptions that only give more permission).
def licence_problems(engine: Path) -> list[str]:
    from harness.entries import areas
    from harness.runtime import licences

    out = []
    for problem in licences.scan(engine):
        m = re.match(r"(\S+\.dist-info) declares the licence (.+), which is outside", problem)
        named = [x.strip() for x in m.group(2).split(",")] if m else []
        if named and named != ["none"] and all(x in areas.PERMISSIVE or x in areas.FREE_EXCEPTIONS
                                               for x in named):
            continue
        out.append(problem)
    return out


# Installs the wheels into home/engine with uv (hash-checked, wheels only).
# --no-cache: the wheels are copied into the folder (--link-mode copy), so uv's own cache would
# keep a second copy of each outside it (about the size of the engine again).
# Returns: The runtime's versions.
# Errors: InstallError when uv fails (a hash mismatch included).
def _engine(uv: Path, home: Path, requirements: Path, work: Path) -> dict:
    engine = home / runtime.ENGINE
    engine.mkdir(parents=True)
    done = subprocess.run(
        [str(uv), "pip", "install", "--quiet", "--python", sys.executable, "--target", str(engine),
         "--link-mode", "copy", "--no-cache", "--require-hashes", "--only-binary", ":all:", "--no-deps",
         "--no-compile", "-r", str(requirements)],
        cwd=work, env=subprocess_env({**_env(), "UV_CACHE_DIR": str(work / "uv-cache")},
                                     harness_tools=False),
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800, check=False)
    if done.returncode != 0:
        tail = " | ".join((done.stderr or done.stdout).strip().splitlines()[-4:])[-600:]
        raise InstallError(f"refused: installing the search model's runtime failed: "
                           f"{tail or 'no output'}")
    file_lock.rmtree(engine / "bin", ignore_errors=True)
    versions = {}
    for dist in engine.glob("*.dist-info"):
        name, _, version = dist.name.removesuffix(".dist-info").rpartition("-")
        versions[name] = version
    return versions


# Returns: The cosine similarity of two vectors.
def _cos(a, b) -> float:
    num = sum(x * y for x, y in zip(a, b))
    den = (sum(x * x for x in a) ** 0.5) * (sum(y * y for y in b) ** 0.5)
    return num / den if den else 0.0


# Embeds the pinned check texts with the folder being installed, confined, and compares them
#   with the reference implementation's vectors.
# Returns: {"query_cosine", "document_cosines", "nearer"}.
# Errors: InstallError when the model does not run or its vectors differ.
def self_check(rt: runtime.Runtime, check: dict) -> dict:
    from harness.tool_search import worker

    w = worker.Worker(rt)
    try:
        q = w.embed([check["query"]], query=True)[0]
        docs = w.embed(list(check["documents"]), query=False)
    except worker.WorkerError as exc:
        raise InstallError(f"refused: the search model's self-check failed: {exc}") from None
    finally:
        w.close()
    least = float(check.get("min_cosine") or 0.99)
    qc = _cos(q, check["query_vector"])
    dc = [_cos(d, ref) for d, ref in zip(docs, check["document_vectors"])]
    nearer = _cos(q, docs[0]) > _cos(q, docs[1])
    if qc < least or min(dc) < least or not nearer:
        raise InstallError(f"refused: the search model's vectors are not the reference "
                           f"implementation's (cosine {qc:.4f} for the query, "
                           f"{', '.join(f'{c:.4f}' for c in dc)} for the documents; at least "
                           f"{least} needed{'' if nearer else '; the query is nearer the wrong document'})")
    return {"query_cosine": round(qc, 5), "document_cosines": [round(c, 5) for c in dc],
            "nearer": nearer}


# Installs the declared tool search unless it is installed already, then builds the index.
# Returns: A line for the person.
# Errors: InstallError when nothing is pinned for this computer, uv is missing, a wheel or file
#   is not the pinned one, the licence scan objects, or the self-check fails (then nothing is
#   installed). OSError and URLError propagate.
def install_tool_search() -> str:
    from harness.paths import harness_root
    from harness.voice.install import fetch

    decl = runtime.declared()
    if not decl or not decl.get("requirements"):
        raise InstallError("refused: config/toolchains.yaml pins no search model (tool_search)")
    if toolchains.unavailable(decl):
        raise InstallError(f"refused: {toolchains.unavailable(decl)}")
    files = wanted(decl)
    found = runtime.find()
    if found is not None:
        return f"Tool search is installed at {found.home}" + _pruned() + _index_line()
    uv = toolchains.uv()
    if uv is None and sys.platform == "win32":
        # Windows has no ./setup.sh to install uv: the pinned one, checked by its sha256.
        from harness.runtime.toolchain_install import install_uv

        print(f"    tool search: {install_uv()}", flush=True)
        uv = toolchains.uv()
    if uv is None:
        raise InstallError("refused: uv is not installed; run ./setup.sh first")
    check = json.loads((harness_root() / str(decl.get("check"))).read_text(encoding="utf-8"))
    dest = runtime.home_dir(decl)
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = runtime.digest(decl)
    model = decl["model"]
    total = sum(f[2] for f in files) // (1 << 20)
    print(f"    tool search: installing PyTorch (CPU) and {model.get('name')} (about "
          f"{total + 800} MB; each file checked by its sha256)", flush=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".tool-search-") as tmp:
        home = Path(tmp) / "home"
        versions = _engine(uv, home, harness_root() / decl["requirements"], Path(tmp))
        problems = licence_problems(home / runtime.ENGINE)
        if problems:
            raise InstallError("refused: the search model's runtime would hold parts outside "
                               "the declared licence policy: " + "; ".join(problems[:5]))
        print(f"    tool search: PyTorch installed; downloading {model.get('name')}'s files "
              f"({total} MB)", flush=True)
        for rel, url, size, sha256 in files:
            target = home / runtime.MODEL / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            earlier = _earlier_copy(rel, size, sha256, dest)
            if earlier is not None:
                shutil.copyfile(earlier, target)
            else:
                fetch(url, target, size, sha256)
        from harness.runtime import licences

        licences.write_notices(home / runtime.ENGINE)
        rt = runtime.Runtime(home=home, engine=home / runtime.ENGINE, model=home / runtime.MODEL,
                             revision=str(model["revision"]),
                             query_prompt=str(model.get("query_prompt") or ""),
                             name=str(model.get("name") or ""))
        # (Loading the model and answering a few searches with it takes a minute or so on a CPU,
        # writing nothing: said, so the install never looks stuck.)
        print(f"    tool search: checking {model.get('name')} on this computer (it loads the model "
              "and answers a few searches; about a minute)", flush=True)
        checked = self_check(rt, check)
        info = {"format": 1, "digest": digest, "versions": versions,
                "model": {k: model.get(k) for k in ("name", "licence", "source", "revision")},
                "licence_file": model.get("licence_file"), "check": checked}
        (home / runtime.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        (home / toolchains.MARKER).write_text(digest + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    return (f"Tool search installed at {dest} (PyTorch {versions.get('torch')}, "
            f"{model.get('name')} at revision {str(model['revision'])[:12]}; wheels and model "
            f"files checked against their sha256; self-check cosine {checked['query_cosine']})"
            + _pruned() + _index_line())


# Removes the folders of earlier pins of tool search (runtime.superseded; each its own PyTorch
# and model, about 2 GB) once the declared one is installed, except one a process runs from.
# Returns: "; removed the earlier ..." naming them, or "".
def _pruned() -> str:
    gone = toolchains.remove_idle(runtime.superseded())
    return f"; removed the earlier folder{'s' if len(gone) > 1 else ''} {', '.join(gone)}" if gone else ""


# Builds the index of the catalog's skills now.
# Returns: "; index: ..." saying how many skills it holds, or that the first search builds it.
def _index_line() -> str:
    from harness.haskap_agents import tool_search

    try:
        n = tool_search.build_index()
    except Exception as exc:  # noqa: BLE001 - the first search builds it instead
        return f"; the index was not built ({str(exc)[:200]}), so the first search builds it"
    return f"; index of {n} skills at {tool_search.index_path()}"


if __name__ == "__main__":
    from harness.platform import leaving

    with leaving.process():
        try:
            print(install_tool_search())
        except InstallError as exc:
            print(exc, file=sys.stderr)
            sys.exit(1)
