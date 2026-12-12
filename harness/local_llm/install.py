# harness/local_llm/install.py
# Purpose: Installs a pinned local model runtime or model through Haskap's installer (each download checked by size and sha256 as it arrives, then a self-check before the marker is written), one at a time in the background with progress and Cancel, and removes one (a runtime with the models that go with it).
# Used by: harness.local_llm.route (Settings: Install, Download, Cancel, Remove, Delete),
#   tests/local_llm/.
#
# Nothing is downloaded until the person pressed Install or Download. In a temporary
# folder beside the destination:
#   * llama.cpp and Ollama: the release archive is downloaded and must have the pinned size and
#     sha256 (harness.voice.install.fetch hashes as it arrives), then unpacked (tar's "data"
#     filter; zstd by python-zstandard), and its program must have the pinned sha256 (when one
#     is pinned). Self-check: the program, confined with no network, must print its version.
#   * vLLM: the pinned vllm wheel must be the one the hash-locked requirements file names; uv
#     makes a Python environment on Haskap's interpreter and installs the file into it
#     (--require-hashes, wheels only, --no-deps); the licence scan may object only to the
#     distributions the pin names as non-free (NVIDIA's CUDA libraries). Self-check: vLLM's
#     version, read by that environment's Python, confined with no network.
#   * a model: its licence must be one the licence policy allows freely and it must fit this
#     computer (harness.local_llm.hardware) before anything is downloaded; each file comes from
#     its source at the pinned revision (Ollama: the manifest kept in the checkout must have its
#     pinned sha256, and each layer it names is fetched by digest and must hash to it), each by
#     size and sha256. Self-check: the installed runtime serves it from the new folder and it
#     answers one chat request (harness.local_llm.server.trial).
# Only then are runtime.json and the marker written and the folder renamed into place; Cancel
# stops at the next block (or ends uv) and nothing of it is kept. Nothing updates itself.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

from harness.local_llm import catalogue, hardware, settings
from harness.runtime import file_lock, run_control, toolchains
from harness.runtime.toolchain_install import InstallError

# How long a runtime's version self-check may take (seconds).
CHECK_SECONDS = 120.0


# The person cancelled the install.
class Cancelled(Exception):
    pass


# Returns: The version strings a runtime's program may print ("1.0.0 (b12359)" gives "1.0.0",
#   "b12359" and "12359").
def version_tokens(version: str) -> set[str]:
    out = set()
    for part in version.replace("(", " ").replace(")", " ").split():
        out.add(part)
        if part.startswith("b") and part[1:].isdigit():
            out.add(part[1:])
    return out


# Downloads url into dest at its pinned size and sha256 (voice input's fetch: hashed as it
# arrives; progress(bytes) may raise Cancelled).
def _fetch(url: str, dest: Path, size: int, sha256: str, progress=None) -> None:
    from harness.voice import install as voice_install

    dest.parent.mkdir(parents=True, exist_ok=True)
    voice_install.fetch(url, dest, int(size), str(sha256).lower(), progress=progress)


# Unpacks archive (kind "tar.gz" or "tar.zst") into dest with tar's data filter.
# Errors: InstallError for another kind; tarfile errors propagate.
def _unpack(archive: Path, kind: str, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    if kind == "tar.gz":
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(dest, filter="data")
    elif kind == "tar.zst":
        import zstandard

        with open(archive, "rb") as fh, zstandard.ZstdDecompressor().stream_reader(fh) as raw, \
                tarfile.open(fileobj=raw, mode="r|") as tar:
            tar.extractall(dest, filter="data")
    else:
        raise InstallError(f"refused: unknown archive kind {kind!r}")


# Runs argv confined with no network (reading the given folders beneath Haskap's), for a
# version self-check.
# Returns: (exit code, its output). Errors: InstallError when it cannot be confined here.
def run_confined(argv: list[str], readable: list[Path], timeout: float = CHECK_SECONDS) -> tuple[int, str]:
    from harness.runtime import confine, confine_check, confined_driver
    from harness.runtime.run_env import subprocess_env

    try:
        confine_check.require_confined("check")
    except confine_check.ConfinementRefused as exc:
        raise InstallError(f"refused: the self-check cannot be confined here: {exc}") from None
    hidden = confined_driver.scope()
    with tempfile.TemporaryDirectory(prefix="haskap-local-llm-check-") as tmp:
        scratch = Path(tmp)
        shown = [*readable, scratch, confine.CONFINE_PY.parent, Path(sys.prefix),
                 Path(sys.base_prefix)]
        full = confine.command(argv, [scratch], net=confine.NONE, hidden=hidden,
                               readable=[str(p) for p in dict.fromkeys(shown) if Path(p).exists()],
                               parent=os.getpid())
        env = confine.environment(subprocess_env(harness_tools=False), scratch)
        try:
            done = subprocess.run(full, cwd=tmp, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=timeout, check=False, start_new_session=True)
        except subprocess.TimeoutExpired:
            return -9, "it did not finish in time"
    return done.returncode, (done.stdout or "") + (done.stderr or "")


# Checks that runtime r's program in home runs (confined, no network) and prints its version.
# Returns: The line that names it. Errors: InstallError when it does not.
def check_runtime(r, home: Path) -> str:
    prog = catalogue.program(r, home)
    if r.id == "vllm":
        argv = [str(prog), "-I", "-c", "import vllm; print('vllm', vllm.__version__)"]
    else:
        argv = [str(prog), "--version"]
    code, out = run_confined(argv, [home])
    tokens = version_tokens(r.version)
    line = next((ln for ln in out.splitlines() if any(t in ln for t in tokens)), "")
    if not line:
        tail = " | ".join(out.strip().splitlines()[-4:])[-400:]
        raise InstallError(f"refused: {r.label}'s self-check did not print its version "
                           f"{r.version} (exit {code}: {tail or 'no output'})")
    return line.strip()


# Returns: The licence scan's problems with a vLLM environment that are not the non-free
#   distributions its pin names (r.nonfree: name prefixes).
def licence_problems(r, home: Path) -> list[str]:
    from harness.runtime import licences

    prefixes = tuple(p.lower().replace("-", "_") for p in r.nonfree if p)
    # A distribution's name ("nvidia_cublas-13.1.dist-info") or a package folder ("nvidia/").
    named = lambda part: any(part.startswith(p) or part == p.rstrip("_")
                             for p in prefixes)
    out = []
    for problem in licences.scan(home):
        first = problem.split(" ", 1)[0].lower()
        parts = [p.replace("-", "_") for p in first.split("/") if p]
        if prefixes and any(named(part) for part in parts):
            continue
        out.append(problem)
    return out


# Installs vLLM's environment into home/venv with uv from its requirements file, reporting the
#   bytes uv's cache holds as progress (which may raise Cancelled: uv is then ended).
# Returns: The installed distributions' versions. Errors: InstallError when uv is missing or fails.
def _vllm_env(r, home: Path, work: Path, progress=None) -> dict:
    from harness.paths import harness_root
    from harness.runtime.run_env import subprocess_env
    from harness.voice import install as voice_install

    uv = toolchains.uv()
    if uv is None:
        raise InstallError("refused: uv is not installed; run ./setup.sh first")
    req = harness_root() / r.requirements
    text = req.read_text(encoding="utf-8") if req.is_file() else ""
    wheel = r.wheel or {}
    if not wheel.get("sha256") or f"sha256:{wheel['sha256']}" not in text \
            or f"vllm=={r.version}" not in text:
        raise InstallError(f"refused: {r.requirements} does not lock vLLM {r.version} with the "
                           "pinned wheel's sha256")
    env = {**voice_install._env(), "UV_CACHE_DIR": str(work / "uv-cache"), "UV_NO_PROGRESS": "1"}
    env = subprocess_env(env, harness_tools=False)
    venv = home / "venv"
    made = subprocess.run([str(uv), "venv", "--quiet", "--python", sys.executable, str(venv)],
                          cwd=work, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                          check=False)
    if made.returncode != 0:
        raise InstallError(f"refused: making vLLM's environment failed: {made.stderr.strip()[-400:]}")
    proc = subprocess.Popen(
        [str(uv), "pip", "install", "--quiet", "--python", str(venv / "bin" / "python"),
         "--link-mode", "copy", "--require-hashes", "--only-binary", ":all:", "--no-deps",
         "--no-compile", "-r", str(req)],
        cwd=work, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
        start_new_session=True)
    try:
        while proc.poll() is None:
            if progress is not None:
                progress(min(_tree_bytes(work / "uv-cache"), r.download_bytes))
            time.sleep(0.5)
    except BaseException:
        with contextlib.suppress(ProcessLookupError):
            run_control.signal_popen_group(proc, run_control.KILL)
        proc.wait()
        raise
    out = proc.stdout.read() if proc.stdout else ""
    if proc.returncode != 0:
        tail = " | ".join(out.strip().splitlines()[-4:])[-600:]
        raise InstallError(f"refused: installing vLLM failed: {tail or 'no output'}")
    versions = {}
    for dist in venv.glob("lib/python*/site-packages/*.dist-info"):
        name, _, version = dist.name.removesuffix(".dist-info").rpartition("-")
        versions[name] = version
    return versions


# Returns: The bytes of the files beneath folder.
def _tree_bytes(folder: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(folder):
        for f in files:
            try:
                total += os.lstat(os.path.join(dirpath, f)).st_size
            except OSError:
                pass
    return total


# Installs runtime r unless it is installed already.
# Inputs: progress(done_bytes) is called as the download arrives (it may raise Cancelled).
# Returns: A line for the person.
# Errors: InstallError when it is not available here, a file is not the pinned one, the licence
#   scan objects or the self-check fails (nothing is installed then); Cancelled; OSError and
#   URLError propagate.
def install_runtime(r, progress=None) -> str:
    if r.unavailable:
        raise InstallError(f"refused: {r.label} cannot be installed here: {r.unavailable}")
    why = catalogue.licence_problem(r.licence)
    if why:
        raise InstallError(f"refused: {r.label} is not installed: {why}")
    if catalogue.runtime_installed(r):
        return f"{r.label} is installed at {catalogue.runtime_home(r)}"
    dest = catalogue.runtime_home(r)
    dest.parent.mkdir(parents=True, exist_ok=True)
    digest = catalogue.runtime_digest(r)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".local-llm-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        info: dict = {"format": 1, "digest": digest, "id": r.id, "version": r.version,
                      "licence": r.licence, "source": r.source}
        if r.id == "vllm":
            info["versions"] = _vllm_env(r, home, Path(tmp), progress)
            problems = licence_problems(r, home / "venv")
            if problems:
                raise InstallError("refused: vLLM's environment would hold parts outside the "
                                   "declared licence policy: " + "; ".join(problems[:5]))
        else:
            if not r.url or not r.sha256 or not r.size or not r.binary:
                raise InstallError(f"refused: config/toolchains.yaml does not pin {r.label} by "
                                   "URL, size, sha256 and program")
            archive = Path(tmp) / "download"
            _fetch(r.url, archive, r.size, r.sha256, progress)
            _unpack(archive, r.unpack, home)
            archive.unlink()
            prog = catalogue.program(r, home)
            if not prog.is_file():
                raise InstallError(f"refused: {r.label}'s archive does not hold {r.binary}")
            if r.binary_sha256 and toolchains.file_sha256(prog) != r.binary_sha256:
                raise InstallError(f"refused: {r.label}'s program is not the pinned one")
            info["url"] = r.url
        if progress is not None:
            progress(r.download_bytes)
        info["check"] = check_runtime(r, home)
        (home / catalogue.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        (home / toolchains.MARKER).write_text(digest + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    return f"{r.label} {r.version} installed at {dest}; its self-check said: {info['check']}"


# Returns: The files to fetch for model m of runtime r: (relative destination, url, size,
#   sha256), and for Ollama the manifest's bytes and where they go.
# Errors: InstallError when the Ollama manifest kept in the checkout is not the pinned one.
def model_files(r, m) -> tuple[list[tuple[str, str, int, str]], tuple[str, bytes] | None]:
    if m.runtime != "ollama":
        return ([(f"{catalogue.MODEL_DIR}/{Path(str(f['path'])).name}",
                  f"{m.source.rstrip('/')}/resolve/{m.revision}/{f['path']}", int(f["size"]),
                  str(f["sha256"]).lower()) for f in m.files], None)
    from harness.paths import harness_root

    pin = m.manifest
    try:
        body = (harness_root() / str(pin["path"])).read_bytes()
    except OSError as exc:
        raise InstallError(f"refused: {pin['path']} cannot be read ({exc})") from None
    if len(body) != int(pin["size"]) or hashlib.sha256(body).hexdigest() != str(pin["sha256"]):
        raise InstallError(f"refused: {pin['path']} is not the pinned manifest of {m.served}")
    doc = json.loads(body)
    name, _, tag = m.served.partition(":")
    out = []
    for layer in [doc["config"], *doc["layers"]]:
        digest = str(layer["digest"])
        if not digest.startswith("sha256:") or len(digest) != 71:
            raise InstallError(f"refused: the manifest of {m.served} names a layer by {digest!r}")
        out.append((f"{catalogue.OLLAMA_DIR}/blobs/sha256-{digest[7:]}",
                    f"{r.registry}/v2/library/{name}/blobs/{digest}", int(layer["size"]),
                    digest[7:]))
    where = f"{catalogue.OLLAMA_DIR}/manifests/registry.ollama.ai/library/{name}/{tag or 'latest'}"
    return out, (where, body)


# Installs model m (of runtime r, which must be installed) unless it is installed already.
# Inputs: progress(done_bytes) as install_runtime's.
# Returns: A line for the person, with what it answered in its self-check.
# Errors: InstallError when its licence is not allowed, it does not fit this computer, its
#   runtime is not installed, a file is not the pinned one or the self-check fails; Cancelled;
#   OSError and URLError propagate.
def install_model(r, m, progress=None, check=True) -> str:
    from harness.local_llm import server

    why = catalogue.licence_problem(m.licence)
    if why:
        raise InstallError(f"refused: {m.label} is not downloaded: {why}")
    ok, words = hardware.fits(m)
    if not ok:
        raise InstallError(f"refused: {m.label} is not downloaded. {words}")
    if not catalogue.runtime_installed(r):
        raise InstallError(f"refused: {r.label} is not installed; install it first")
    if catalogue.model_installed(m):
        return f"{m.label} is downloaded at {catalogue.model_home(m)}"
    dest = catalogue.model_home(m)
    dest.parent.mkdir(parents=True, exist_ok=True)
    files, manifest = model_files(r, m)
    done = 0
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".local-llm-model-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir()
        for rel, url, size, sha in files:
            base = done
            _fetch(url, home / rel, size, sha,
                   progress=(lambda got, b=base: progress(b + got)) if progress else None)
            done += size
        if manifest is not None:
            (home / manifest[0]).parent.mkdir(parents=True, exist_ok=True)
            (home / manifest[0]).write_bytes(manifest[1])
        if progress is not None:
            progress(m.size)
        info = {"format": 1, "digest": catalogue.model_digest(m), "id": m.id, "runtime": r.id,
                "model": {"label": m.label, "served": m.served, "family": m.family,
                          "licence": m.licence, "source": m.source, "revision": m.revision}}
        (home / catalogue.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        if check:
            try:
                info["check"] = server.trial(r, m, m_home=home)
            except server.ServerError as exc:
                raise InstallError(f"refused: {m.label} did not pass its self-check: {exc}") \
                    from None
            (home / catalogue.INFO).write_text(json.dumps(info, indent=1) + "\n", encoding="utf-8")
        (home / toolchains.MARKER).write_text(catalogue.model_digest(m) + "\n", encoding="utf-8")
        file_lock.rmtree(dest, ignore_errors=True)
        home.rename(dest)
    said = (info.get("check") or {}).get("answer", "")
    return f"{m.label} downloaded at {dest}" + (f"; its self-check answered: {said!r}" if said else "")


# ---------------------------------------------------------------- one at a time, in the background

# The install under way or failed: {"kind": "runtime" | "model", "runtime", "model", "state":
#   "installing" | "failed", "done", "total", "error", "cancelling"}; {} when none.
_JOB: dict = {}
_CANCEL = threading.Event()
_LOCK = threading.Lock()


# Returns: A copy of the install under way or failed ({} when none).
def job() -> dict:
    with _LOCK:
        return dict(_JOB)


# Returns: A failure in words for the person.
def plain(exc: BaseException) -> str:
    from harness.voice import choices

    return choices._plain(exc)  # type: ignore[arg-type]


# Starts installing runtime rid, or model mid of runtime rid, in the background (one install at
# a time).
# Returns: Its state. Errors: ValueError for one not pinned, installed already, or another
#   install under way.
def start(rid: str, mid: str = "") -> dict:
    r = catalogue.runtime(rid)
    if r is None:
        raise ValueError(f"{rid!r} is not one of the runtimes Haskap offers.")
    m = r.model(mid) if mid else None
    if mid and m is None:
        raise ValueError(f"{mid!r} is not one of the models Haskap offers for {r.label}.")
    if m is None:
        if catalogue.runtime_installed(r):
            raise ValueError(f"{r.label} is installed already.")
        ok, words = hardware.suits(r)
        if not ok:
            raise ValueError(words)
    else:
        if not catalogue.runtime_installed(r):
            raise ValueError(f"Install {r.label} first.")
        if catalogue.model_installed(m):
            raise ValueError(f"{m.label} is downloaded already.")
        ok, words = hardware.fits(m)
        if not ok:
            raise ValueError(words)
    what = m or r
    total = m.size if m is not None else r.download_bytes
    with _LOCK:
        if _JOB.get("state") == "installing":
            if _JOB.get("runtime") == rid and _JOB.get("model", "") == mid:
                return dict(_JOB)
            raise ValueError("Something else is being downloaded; wait for it to finish, or "
                             "cancel it.")
        _JOB.clear()
        _JOB.update(kind="model" if m else "runtime", runtime=rid, model=mid, state="installing",
                    done=0, total=total, error="", cancelling=False, label=what.label)
        _CANCEL.clear()

    def seen(n: int) -> None:
        if _CANCEL.is_set():
            raise Cancelled()
        with _LOCK:
            _JOB["done"] = min(int(n), total)

    def work() -> None:
        try:
            if m is None:
                install_runtime(r, progress=seen)
                if not settings.load().get("runtime"):
                    settings.save(runtime=r.id)
            else:
                install_model(r, m, progress=seen)
                doc = settings.load()
                if not doc.get("model") or doc.get("runtime") != r.id:
                    settings.save(runtime=r.id, model=m.id)
        except Cancelled:
            with _LOCK:
                _JOB.clear()
            return
        except Exception as exc:  # noqa: BLE001 - every failure is shown to the person
            with _LOCK:
                _JOB.update(state="failed", done=0, error=plain(exc), cancelling=False)
            return
        with _LOCK:
            _JOB.clear()

    threading.Thread(target=work, name=f"local-llm-install-{rid}-{mid}", daemon=True).start()
    with _LOCK:
        return dict(_JOB)


# Cancels the install under way: it stops at its next block and nothing of it is kept.
# Returns: Its state. Errors: ValueError when none is under way.
def cancel() -> dict:
    with _LOCK:
        if _JOB.get("state") != "installing":
            raise ValueError("Nothing is being downloaded.")
        _CANCEL.set()
        _JOB["cancelling"] = True
        return dict(_JOB)


# Clears a failed install's words (the person read them).
def dismiss() -> None:
    with _LOCK:
        if _JOB.get("state") == "failed":
            _JOB.clear()


# Returns: The folders of runtime rid's installed models (any pin's, current or earlier).
def _model_folders(rid: str) -> list[Path]:
    root = toolchains.install_root()
    pre = f"{catalogue.MODEL_PREFIX}{rid.replace('_', '-')}-"
    return sorted(p for p in root.glob(pre + "*") if p.is_dir() and p.parent == root) \
        if root.is_dir() else []


# Returns: What removing runtime rid takes with it: [{"id", "label", "size"}] of its downloaded
#   models.
def goes_with(rid: str) -> list[dict]:
    r = catalogue.runtime(rid)
    out = []
    for m in r.models if r is not None else ():
        if catalogue.model_installed(m):
            out.append({"id": m.id, "label": m.label, "size": m.size})
    return out


# Removes runtime rid and every model downloaded for it (they run only on it); stops its server
# and clears the runtime and model picked when they were these.
# Errors: ValueError for one not pinned, or while something of it is being downloaded.
def remove_runtime(rid: str) -> None:
    from harness.local_llm import server

    r = catalogue.runtime(rid)
    if r is None:
        raise ValueError(f"{rid!r} is not one of the runtimes Haskap offers.")
    with _LOCK:
        if _JOB.get("runtime") == rid:
            if _JOB.get("state") == "installing":
                raise ValueError(f"Something of {r.label} is being downloaded; cancel it first.")
            _JOB.clear()
    if server.read_state().get("runtime") == rid:
        server.stop()
    root = toolchains.install_root()
    pre = f"{catalogue.PREFIX}{rid.replace('_', '-')}-"
    for home in [*(sorted(root.glob(pre + "*")) if root.is_dir() else []), *_model_folders(rid)]:
        if home.is_dir() and home.parent == root:
            file_lock.rmtree(home)
    doc = settings.load()
    if doc.get("runtime") == rid:
        settings.save(runtime=None, model=None)


# Deletes model mid of runtime rid. The model picked is not deleted (pick another first).
# Errors: ValueError for one not pinned, the one picked, or one being downloaded.
def remove_model(rid: str, mid: str) -> None:
    m = catalogue.model(rid, mid)
    if m is None:
        raise ValueError(f"{mid!r} is not one of the models Haskap offers.")
    doc = settings.load()
    if doc.get("runtime") == rid and doc.get("model") == mid:
        raise ValueError(f"{m.label} is the one picked. Pick another first, then delete it.")
    with _LOCK:
        if _JOB.get("runtime") == rid and _JOB.get("model") == mid:
            if _JOB.get("state") == "installing":
                raise ValueError(f"{m.label} is being downloaded; cancel it instead.")
            _JOB.clear()
    pre = f"{catalogue.MODEL_PREFIX}{rid.replace('_', '-')}-{mid}-"
    for home in _model_folders(rid):
        if home.name.startswith(pre):
            file_lock.rmtree(home)
