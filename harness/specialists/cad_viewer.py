# harness/specialists/cad_viewer.py
# Purpose: Starts the confined workers of a model review (headless viewer, CAD kernel) and talks to them.
# Used by: harness.agents.cad_view_tool, harness.ui.cad_model.
#
# A model review has two workers, each a long-lived process started through
# harness.runtime.confine with no network (only Unix sockets) and its own scratch folder as the
# only place it may write:
#   the viewer (cad_viewer_worker): Chrome with three-cad-viewer, drawing the model's viewer data;
#   the kernel (cad_kernel_worker): the CAD runtime's Python, reading the candidate's STEP export
#     and answering exact geometry queries.
# Neither is given the candidate's files as writable: what they read stays as it is. Each request
# has a time limit; a worker that does not answer in time is stopped with everything it started,
# and so is every worker when its session closes or when the process that started it ends
# (confine's parent check). Works inside a run's sandbox as well as outside it.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from harness.paths import harness_root
from harness.runtime import confine
from harness.runtime.run_env import subprocess_env

HERE = Path(__file__).resolve().parent
VIEWER_WORKER = HERE / "cad_viewer_worker.py"
KERNEL_WORKER = HERE / "cad_kernel_worker.py"
# How long a worker may take to start, and to answer one request (seconds).
START_SECONDS = 120
REQUEST_SECONDS = 90
# What a computer without the CAD component is told (harness.cad.runtime.MISSING, without its
# full stop, as the other lines of missing()).
NEEDS_CAD = "The CAD tools are missing from this installation: run ./setup.sh to repair it"
# The longest temporary folder Chrome is given: it makes its own Unix socket beneath it
# (com.google.Chrome.XXXXXX/SingletonSocket), and a socket's path has at most 107 bytes.
SHORT_PATH = 60
# The largest picture a viewer draws.
MAX_SIZE = (1280, 960)


# Raised when a review worker cannot start or stops answering, with a reason a person can act on.
class ViewerError(RuntimeError):
    pass


# Returns the installed CAD runtime (harness.cad.runtime.find), or None when the CAD tools are
# not installed here.
def runtime():
    try:
        from harness.cad import runtime as cad_runtime
    except ImportError:
        return None
    return cad_runtime.find()


# Returns the CAD runtime's Python, or None when the CAD tools are not installed here.
def cad_python() -> Path | None:
    rt = runtime()
    return Path(rt.python) if rt is not None and rt.python else None


# Returns the folder holding three-cad-viewer's built files, or None when they are not installed.
def viewer_assets() -> Path | None:
    rt = runtime()
    c = Path(rt.viewer) if rt is not None and getattr(rt, "viewer", None) else None
    if c is not None and all((c / n).is_file() for n in ("three-cad-viewer.esm.min.js",
                                                          "three-cad-viewer.css")):
        return c
    return None


# Returns the places a review worker may not read: those of every CAD run (Haskap's data,
# settings, state and cache, the home folder, /tmp and a run's shared places:
# harness.cad.confined.hidden_places).
def _hidden() -> list[str]:
    from harness.cad import confined

    return confined.hidden_places()


# Returns the CAD runtime's folders a kernel worker reads: its home and its interpreter's.
def _runtime_places() -> list[Path]:
    rt = runtime()
    if rt is None:
        return []
    py = Path(rt.python)
    base = [Path(rt.base_prefix)] if getattr(rt, "base_prefix", "") else []
    return list(dict.fromkeys([Path(rt.home), py.parent.parent, py.resolve().parent.parent, *base]))


# Returns whether this computer has Google Chrome: on a Mac only a signature-verified one
# (harness.runtime.toolchain_install.resolve_chrome_app), never a google-chrome on PATH;
# elsewhere google-chrome or google-chrome-stable on PATH, as before.
def _chrome_here() -> bool:
    from harness.runtime import toolchains

    if toolchains.is_darwin():
        from harness.runtime import toolchain_install

        return toolchain_install.resolve_chrome_executable() is not None
    return any(shutil.which(c) for c in ("google-chrome", "google-chrome-stable"))


# On a Mac, names the signature-verified Chrome in the viewer's cfg ("chrome": its executable,
#   which the worker launches instead of Playwright's "chrome" channel, so the unverified
#   /Applications lookup Playwright would make is never used).
# Returns: The places the viewer's sandbox must read for it (the verified bundle only,
#   host_view.mac_chrome); () off macOS, where cfg is left as it was.
# Errors: ViewerError when no Chrome on this Mac passes the checks.
def _mac_chrome(cfg: dict) -> tuple[Path, ...]:
    from harness.runtime import host_view, toolchain_install, toolchains

    if not toolchains.is_darwin():
        return ()
    exe = toolchain_install.resolve_chrome_executable()
    places = host_view.mac_chrome()
    if exe is None or not places:
        raise ViewerError("Needs Google Chrome on this computer (one that passes its Developer "
                          "ID signature and notarization checks)")
    cfg["chrome"] = str(exe)
    return places


# Says what this computer lacks for a model review: [] when it has everything.
def missing() -> list[str]:
    out = []
    if cad_python() is None or viewer_assets() is None:
        out.append(NEEDS_CAD)
    if not _chrome_here():
        out.append("Needs Google Chrome on this computer")
    with contextlib.suppress(ImportError):
        import playwright  # noqa: F401
        return out
    return [*out, "Needs the browser component (Playwright)"]


# Returns: A worker's environment: base (subprocess_env's, so without credentials) with HOME and
#   the temporary folders in scratch (the temporary folders in tmpdir when given) and the
#   worker's token.
def _environment(base: dict[str, str], scratch: Path, token: str,
                 tmpdir: Path | None) -> dict[str, str]:
    from harness.runtime import untrusted

    env = confine.environment(base, scratch)
    env[untrusted.CHECK_ENV] = token
    env.update({"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"})
    if tmpdir is not None:
        env.update({k: str(tmpdir) for k in ("TMPDIR", "TMP", "TEMP")})
    return env


# One confined worker process: JSON lines in, JSON lines out, with a time limit per answer.
class Worker:
    # Starts argv confined (no network; writable: its scratch folder only; not readable: _hidden,
    #   except scratch and readable beneath them), with HOME and TMPDIR in its scratch folder, and
    #   waits for its first line. chrome (macOS: the viewer, "webgl") gives its policy the Chrome tool
    #   grants (macos_seatbelt.chrome_rules) once confine_check.chrome_problems is empty.
    # Errors: ViewerError when it cannot be confined, does not start, or says it is not ready.
    def __init__(self, name: str, argv: list[str], scratch: Path, base_env: dict | None = None,
                 readable: list[Path] | tuple = (), tmpdir: Path | None = None,
                 chrome: bool | str = False):
        from harness.runtime import confine_check, run_control

        self.name, self.scratch = name, scratch
        try:
            confine_check.require_confined("check")
            # On a Mac, a worker that starts Chrome gets the Chrome tool policy
            # (macos_seatbelt.chrome_rules), only after its controls pass.
            found = (confine_check.chrome_problems(webgl=chrome == "webgl") if chrome
                     else [])
            if found:
                raise confine_check.ConfinementRefused("check", found)
        except Exception as exc:  # nothing starts unconfined
            raise ViewerError(f"the {name} cannot be confined here: {exc}") from exc
        self.token = secrets.token_hex(12)
        with open(scratch / "stderr.txt", "w") as err:
            self.proc = subprocess.Popen(
                confine.command(argv, [scratch], net=confine.NONE, parent=os.getpid(),
                                hidden=_hidden(), chrome=chrome,
                                # confine itself loads harness/runtime once it is confined.
                                readable=[scratch, Path(confine.__file__).parent, *readable]),
                cwd=str(scratch),
                env=_environment(subprocess_env(base={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                                      "LANG": "C.UTF-8", **(base_env or {})}),
                                 scratch, self.token, tmpdir),
                text=True, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=err, start_new_session=True)
        pinned = run_control.pin_child(self.proc)
        self.pin = pinned[0] if pinned is not None else None
        self._lock = threading.Lock()
        self.closed = False
        try:
            self.ready = self._line(START_SECONDS)
        except ViewerError:
            self.stop()
            raise
        if not self.ready.get("ready"):
            self.stop()
            raise ViewerError(f"the {name} did not start: {self.ready.get('error') or 'no reason given'}")

    # Returns the next stdout line that is a JSON object.
    # Errors: ViewerError when none comes within seconds (the worker is stopped) or the worker ended.
    def _line(self, seconds: float) -> dict:
        got: list = []
        done = threading.Event()

        def read():
            try:
                while True:
                    line = self.proc.stdout.readline()
                    if not line:
                        break
                    if line.startswith("{"):
                        got.append(json.loads(line))
                        break
            except (OSError, ValueError):
                pass
            done.set()
        threading.Thread(target=read, daemon=True).start()
        if not done.wait(seconds):
            self.stop()
            raise ViewerError(f"the {self.name} did not answer within {int(seconds)} seconds and "
                              "was stopped")
        if not got:
            self.stop()
            raise ViewerError(f"the {self.name} ended" + self._tail())
        return got[0]

    # Returns ": " and the last line the worker wrote to its error output, or "".
    def _tail(self) -> str:
        try:
            lines = [x for x in (self.scratch / "stderr.txt").read_text(errors="replace").splitlines()
                     if x.strip()]
        except OSError:
            return ""
        return f": {lines[-1][:300]}" if lines else ""

    # Sends one request and returns the answer.
    # Errors: ViewerError when the worker has ended or does not answer in time.
    def request(self, req: dict, seconds: float = REQUEST_SECONDS) -> dict:
        with self._lock:
            if self.closed:
                raise ViewerError(f"the {self.name} has ended")
            try:
                self.proc.stdin.write(json.dumps(req) + "\n")
                self.proc.stdin.flush()
            except OSError as exc:
                self.stop()
                raise ViewerError(f"the {self.name} ended") from exc
            return self._line(seconds)

    # Says whether the worker process still runs.
    def alive(self) -> bool:
        return self.proc.poll() is None

    # Stops the worker and everything it started (its group and every process carrying its
    # token), once.
    def stop(self) -> None:
        from harness.runtime import untrusted

        if self.closed:
            return
        self.closed = True
        for pipe in (self.proc.stdin,):
            with contextlib.suppress(OSError):
                pipe.close()
        try:
            untrusted._stop(self.proc, self.token, self.pin)
        finally:
            if self.pin is not None:
                with contextlib.suppress(OSError):
                    os.close(self.pin)
                self.pin = None
            with contextlib.suppress(OSError):
                self.proc.stdout.close()


# The two workers of one model review over one exported model, opened lazily: the kernel on the
# STEP export, the viewer on the viewer data the kernel makes from that same export.
class Review:
    # Inputs: step is the candidate's STEP export (read, never written); size the picture size.
    def __init__(self, step: Path, size=(960, 720), root: str = "model"):
        self.step = Path(step)
        self.size = (max(320, min(int(size[0]), MAX_SIZE[0])),
                     max(240, min(int(size[1]), MAX_SIZE[1])))
        self.root = root
        from harness.runtime import tmp_sweep

        # A killed process's review folders go first; this one's is claimed (tmp_sweep).
        tmp_sweep.sweep()
        self.work = Path(tempfile.mkdtemp(prefix="haskap-cad-review-"))
        tmp_sweep.claim(self.work)
        self.kernel: Worker | None = None
        self.viewer: Worker | None = None
        self.viewer_data: dict = {}
        self.links: list[Path] = []

    # Returns the kernel worker, started on first use.
    # Errors: ViewerError when the CAD tools are missing or the export cannot be read.
    def kernel_worker(self) -> Worker:
        if self.kernel is None:
            py = cad_python()
            if py is None:
                raise ViewerError(NEEDS_CAD)
            scratch = self.work / "kernel"
            scratch.mkdir(exist_ok=True)
            self.kernel = Worker("CAD kernel", [str(py), "-I", str(KERNEL_WORKER),
                                                json.dumps({"model": str(self.step)})], scratch,
                                 readable=[self.work, HERE, HERE.parent / "cad", *_runtime_places()])
        return self.kernel

    # Asks the kernel one question.
    # Returns: its answer; {"ok": False, "error"} for a question it refused.
    def ask(self, req: dict) -> dict:
        return self.kernel_worker().request(req)

    # Returns the viewer worker, started on first use on viewer data made by the kernel from the
    # export (tessellate), copied out of the kernel's scratch folder.
    # Errors: ViewerError when something is missing or a worker fails.
    def viewer_worker(self) -> Worker:
        if self.viewer is None:
            tcv = viewer_assets()
            if tcv is None:
                raise ViewerError(NEEDS_CAD)
            made = self.ask({"op": "tessellate", "out": str(self.work / "kernel" / "viewer.json"),
                             "root": self.root})
            if not made.get("ok"):
                raise ViewerError(f"the model could not be prepared for viewing: {made.get('error')}")
            data = self.work / "viewer.json"
            shutil.copyfile(made["path"], data)
            self.viewer_data = made
            scratch = self.work / "viewer"
            scratch.mkdir(exist_ok=True)
            cfg = {"model": str(data), "tcv": str(tcv), "out": str(scratch), "size": list(self.size)}
            chrome_places = _mac_chrome(cfg)
            self.viewer = Worker("model viewer", [sys.executable, "-I", str(VIEWER_WORKER),
                                                  json.dumps(cfg)], scratch,
                                 base_env={"PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1"},
                                 readable=[self.work, harness_root(), Path(sys.prefix),
                                           Path(sys.base_prefix).resolve(), tcv, *chrome_places],
                                 tmpdir=self._short(scratch),
                                 # WebGL (SwiftShader) needs IOSurface besides Chrome's grants.
                                 chrome="webgl" if chrome_places else False)
        return self.viewer

    # Returns: a short name for folder (a link in the system's /tmp) when its path is too long for
    #   Chrome's own Unix socket there (at most 107 bytes with what Chrome adds), else the folder.
    # Side effects: makes the link, removed by close.
    def _short(self, folder: Path) -> Path:
        if len(str(folder)) <= SHORT_PATH:
            return folder
        try:
            link = Path("/tmp") / f"hkcad-{secrets.token_hex(4)}"
            os.symlink(folder, link)
        except OSError:
            return folder
        self.links.append(link)
        return link

    # Calls a viewer function (cad_viewer_worker.CALLS) and, with picture, draws a new picture.
    # Returns: the worker's answer ({"ok", "result", "state", "picture"} or {"ok": False, "error"}).
    def call(self, fn: str, *args, picture: bool = False) -> dict:
        return self.viewer_worker().request({"op": "call", "fn": fn, "args": list(args),
                                             "picture": picture})

    # Stops both workers and removes the review's scratch folder.
    def close(self) -> None:
        for w in (self.viewer, self.kernel):
            if w is not None:
                w.stop()
        for link in self.links:
            with contextlib.suppress(OSError):
                link.unlink()
        shutil.rmtree(self.work, ignore_errors=True)
        if not self.work.exists():
            from harness.runtime import tmp_sweep

            tmp_sweep.release(self.work)


# ------------------------------------------------------------------ the CAD check's record

# The kind of the exact model export a CAD check record names (harness.cad.check).
MODEL_KIND = "cad-model"


# Reads a JSON object from path: {} when it is missing or not an object.
def read_json(path: Path) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Returns the sha256 of a file's bytes.
def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# Returns the exact model export a CAD check record names: (path relative to its folder, sha256);
# ("", "") when it names none. The assembly (assembly.step) is preferred over a single part.
def model_export(record: dict) -> tuple[str, str]:
    xs = [x for x in record.get("exports") or [] if isinstance(x, dict)
          and x.get("kind") == MODEL_KIND and str(x.get("path") or "").endswith(".step")]
    xs.sort(key=lambda x: (Path(str(x["path"])).name != "assembly.step", str(x["path"])))
    return (str(xs[0]["path"]), str(xs[0].get("sha256") or "")) if xs else ("", "")


# Returns the CAD check's record of candidate in a run (harness.cad.check.bound: that commit,
# its files unchanged since the check) when it is bound to the candidate's tree (and id, when
# both name one); None otherwise.
def bound_record(run_dir: Path, candidate: dict) -> dict | None:
    from harness.cad import check

    rec = check.bound(Path(run_dir), str(candidate.get("commit") or ""))
    cand = (rec or {}).get("candidate") or {}
    if rec is None or str(cand.get("tree") or "") != str(candidate.get("tree") or ""):
        return None
    if cand.get("id") and candidate.get("id") and cand["id"] != candidate["id"]:
        return None
    return rec


# Opens a review of the model the CAD check bound to candidate in a run: copies the export into
# the review's own folder and checks the copy's digest against the record, so what is shown and
# measured is exactly the bound file, whatever happens to the record's folder afterwards.
# Returns: (the Review, the export's sha256); (None, why) when there is no record bound to the
#   candidate, it names no export, or the export is not the bound file.
def open_bound(run_dir: Path, candidate: dict, size=(960, 720)) -> tuple[Review | None, str]:
    from harness.cad import check

    rec = bound_record(run_dir, candidate)
    rel, want = model_export(rec or {})
    if rec is None or not rel:
        return None, ("the CAD check has no record of this candidate with its files as the check "
                      "left them, so nothing is shown")
    folder = check.record_dir(Path(run_dir), candidate["commit"])
    name = str(read_json(folder / Path(rel).parent / "assembly.json").get("name") or "model")
    review = Review(folder / rel, size, root=re.sub(r"[^A-Za-z0-9_.-]+", "_", name)[:60] or "model")
    copy = review.work / "model.step"
    try:
        shutil.copyfile(folder / rel, copy)
    except OSError as exc:
        review.close()
        return None, f"the model's export cannot be read: {exc}"
    digest = sha256(copy)
    if not want or want != digest:
        review.close()
        return None, ("the model's export is not the file the CAD check bound to this candidate "
                      "(its digest differs), so it is not shown")
    review.step = copy
    return review, digest
