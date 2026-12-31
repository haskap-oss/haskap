# harness/local_llm/server.py
# Purpose: Starts the model server of the local model picked when a request needs it (never from a button), confined, on a free loopback port, held to the model's memory limit; says its state in words; and stops it after it sat idle.
# Used by: harness.providers.local_models (prepare() before the proxy sends a request, base_url()
#   where it sends it), harness.local_llm.install (trial(): the self-check of a model before its
#   marker is written), harness.local_llm.route (state() for Settings), tests/local_llm/.
#
# One model server at a time on this computer, whichever Haskap process needs it: the state is
# <state_dir>/local-llm/server.json (written atomically: the runtime, the model, its port, its
# process, its systemd scope, when it was last used, its phase) and every start or stop holds
# server.lock (an flock) and this process's own lock. ensure() returns the running server's
# address when it is the model picked and answers its health check; otherwise it stops what runs
# and starts the picked model's server:
#   * the runtime's program (llama-server, ollama serve, or vLLM's OpenAI server) with the model's
#     context, its served name and 127.0.0.1:<a free port>, the runtime's variables set by
#     /usr/bin/env on the command line (confine passes only an allow-list of the environment);
#   * confined by harness.runtime.confine with the "loopback" network: it listens on loopback
#     and reaches only what its own process tree listens on (nothing on the internet, no other
#     service of this computer); it writes only its scratch folder (and, for vLLM, the NVIDIA
#     device files); it reads nothing beneath Haskap's folders, the home folder or /tmp except
#     its runtime's folder and its model's folder; its confine supervisor ends it when the Haskap
#     process that started it ends;
#   * in a systemd user scope with MemoryMax at the model's memory_mb (llama.cpp's with the
#     conversations it keeps on top: hardware.kept_mb) and no swap
#     (harness.runtime.memory_limit), so the kernel holds the whole tree to it. Where a memory
#     limit cannot be set, it does not start (fails closed).
# It is ready once its health check answers (and, for Ollama, the model is loaded). Every caller
# marks it used; the process that started it watches it (a thread) and stops it once it has had
# no connection and no use for idle_minutes (the state then says "Stopped after being idle"),
# or records that it ended by itself. Its output goes to server.log beside the state (kept under
# LOG_MAX bytes). A request still goes through Haskap's model proxy: this only says where.

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from harness.local_llm import catalogue, hardware, settings
from harness.runtime import file_lock, run_control

STATE = "server.json"
LOCK = "server.lock"
LOG = "server.log"
LOG_MAX = 4 * 1024 * 1024
HOST = "127.0.0.1"
# How long a start may take: READY_BASE seconds plus one for each READY_PER_MB megabytes of
# the model, at most READY_MAX.
READY_BASE, READY_PER_MB, READY_MAX = 90.0, 150, 1800.0
WATCH_SECONDS = 15.0
# The phases a state file records, and the words Settings says for each.
WORDS = {"not_running": "Not running", "starting": "Starting", "ready": "Ready",
         "idle": "Stopped after being idle", "ended": "Stopped", "failed": "Could not start"}
# The NVIDIA device files vLLM is given (only those that exist).
NVIDIA_DEVICES = ("/dev/nvidiactl", "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools", "/dev/nvidia0",
                  "/dev/nvidia1", "/dev/nvidia2", "/dev/nvidia3")


# The model server could not be started or reached; the message says why, in plain words.
class ServerError(RuntimeError):
    pass


_LOCAL = threading.RLock()
_WATCHING: dict = {}


# Returns: The folder of the state, the lock, the log and the scratch folders.
def folder() -> Path:
    from harness import paths

    p = paths.state_dir() / "local-llm"
    p.mkdir(parents=True, exist_ok=True)
    return p


# Holds this process's lock and the cross-process flock while it runs.
@contextlib.contextmanager
def _locked():
    with _LOCAL:
        fd = os.open(folder() / LOCK, os.O_RDWR | os.O_CREAT | file_lock.CLOEXEC, 0o600)
        try:
            file_lock.flock(fd, file_lock.LOCK_EX)
            yield
        finally:
            with contextlib.suppress(OSError):
                file_lock.flock(fd, file_lock.LOCK_UN)
            os.close(fd)


# Returns: The state file's contents ({} when none or unreadable).
def read_state() -> dict:
    try:
        doc = json.loads((folder() / STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


# Writes the state file atomically (0600).
def _write_state(doc: dict) -> None:
    from harness.runtime import private_json

    private_json.write_json(folder() / STATE, doc)


# Returns: Whether process pid lives and is in the systemd scope unit (or, with no unit, lives).
def _alive(pid: int, unit: str = "") -> bool:
    if not pid:
        return False
    proc = _WATCHING.get("proc")
    if proc is not None and proc.pid == int(pid) and proc.poll() is not None:
        return False                    # this process's child, ended (and now reaped)
    if sys.platform == "win32":
        # No os.kill(pid, 0) (it would end the process there), no /proc, no systemd scope.
        from harness.runtime import run_control

        return run_control.pid_alive(pid)
    try:
        os.kill(int(pid), 0)
        # (The kernel cuts a program's name at 15 bytes, in the middle of a letter too.)
        stat = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="replace")
        if stat.rsplit(")", 1)[1].split()[0] == "Z":
            return False                # ended, not yet reaped by its parent
    except (OSError, ValueError, IndexError):
        return False
    if not unit:
        return True
    try:
        return unit in Path(f"/proc/{int(pid)}/cgroup").read_text(encoding="utf-8")
    except OSError:
        return False


# Returns: Whether a TCP connection to loopback port is established (someone is talking to the
#   server now), read from /proc/net/tcp and tcp6.
def _connected(port: int) -> bool:
    want = f":{int(port):04X}"
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            rows = Path(name).read_text(encoding="utf-8").splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            parts = row.split()
            if len(parts) > 3 and parts[3] == "01" and (parts[1].endswith(want)
                                                       or parts[2].endswith(want)):
                return True
    return False


# Returns: A loopback port free now.
def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return int(s.getsockname()[1])


# Returns: The picked (runtime, model) when the person chose "Haskap runs it for you",
#   and the runtime and model are pinned and installed; else (None, None).
def picked() -> tuple:
    doc = settings.load()
    if settings.way() != "haskap":
        return None, None
    r = catalogue.runtime(str(doc.get("runtime") or ""))
    m = r.model(str(doc.get("model") or "")) if r is not None else None
    if r is None or m is None or not catalogue.runtime_installed(r) \
            or not catalogue.model_installed(m):
        return None, None
    return r, m


# Returns: (argv, health path, base path) of the server of model m on runtime r at port, its
#   runtime installed in rt_home and its model in m_home: the variables it reads are set by
#   /usr/bin/env on the command line.
def command(r, m, port: int, scratch: Path, rt_home: Path | None = None,
            m_home: Path | None = None) -> tuple[list[str], str, str]:
    prog = str(catalogue.program(r, rt_home))
    where = catalogue.model_path(m, m_home)
    if r.id == "llama_cpp":
        return ([prog, "--model", str(where), "--host", HOST, "--port", str(port),
                 "--alias", m.served, "--ctx-size", str(m.context), "--parallel", "1",
                 # (Its own default, 8 GB, would push the model out of the server's memory limit.)
                 "--cache-ram", str(hardware.kept_mb(m)),
                 "--jinja", "--no-webui"], "/health", "/v1")
    if r.id == "ollama":
        # Ollama writes a cache of each model's metadata (models/metadata/sha256-*.json) into
        # its models folder the first time it loads it, and answers 500 when it cannot; the
        # model's own folder stays read-only (checked files), so its models folder is one in
        # the server's scratch: the model's blobs and manifests linked read-only, and the cache
        # its own.
        models = scratch / "models"
        (models / "metadata").mkdir(parents=True, exist_ok=True)
        for part in ("blobs", "manifests"):
            link = models / part
            if not link.is_symlink():
                link.symlink_to(Path(where) / part, target_is_directory=True)
        env = {"HOME": str(scratch), "OLLAMA_HOST": f"{HOST}:{port}", "OLLAMA_MODELS": str(models),
               "OLLAMA_CONTEXT_LENGTH": str(m.context), "OLLAMA_KEEP_ALIVE": "-1",
               "OLLAMA_NOPRUNE": "1", "OLLAMA_NO_CLOUD": "1", "OLLAMA_NUM_PARALLEL": "1",
               "OLLAMA_MAX_LOADED_MODELS": "1"}
        return (["/usr/bin/env", *(f"{k}={v}" for k, v in env.items()), prog, "serve"],
                "/api/version", "/v1")
    if r.id == "vllm":
        env = {"HOME": str(scratch), "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
               "VLLM_NO_USAGE_STATS": "1", "DO_NOT_TRACK": "1",
               "VLLM_CACHE_ROOT": str(scratch / "vllm-cache"), "XDG_CACHE_HOME": str(scratch)}
        return (["/usr/bin/env", *(f"{k}={v}" for k, v in env.items()), prog, "-m",
                 "vllm.entrypoints.openai.api_server", "--model", str(where),
                 "--served-model-name", m.served, "--host", HOST, "--port", str(port),
                 "--max-model-len", str(m.context), "--gpu-memory-utilization", "0.9",
                 "--disable-log-requests",
                 # Its tool calls as the client's tool calls, and its reasoning apart from its
                 # answer (the parsers its pin names): without them vLLM gives a tool call back
                 # as text, and an agent never runs it.
                 *(["--enable-auto-tool-choice", "--tool-call-parser", m.tool_parser]
                   if m.tool_parser else []),
                 *(["--reasoning-parser", m.reasoning_parser] if m.reasoning_parser else [])],
                "/health", "/v1")
    raise ServerError(f"Haskap does not know how to run {r.label}.")


# Returns: The path a runtime's server answers its health check on.
def health_path(r) -> str:
    return "/api/version" if r.id == "ollama" else "/health"


# Returns: The argv that runs argv confined (network "loopback") in a memory-limited systemd
#   scope (unit) of memory_mb, writing only scratch and the given devices, reading only the
#   runtime's and the model's folders beneath Haskap's.
# Errors: ServerError when a memory limit cannot be set here or confinement is unavailable.
def wrap(argv: list[str], *, memory_mb: int, unit: str, scratch: Path, readable: list[Path],
         devices: list[str] = ()) -> list[str]:
    from harness.runtime import confine, confine_check, confined_driver, memory_limit

    why = memory_limit.problem()
    if why:
        raise ServerError(f"The model server cannot be held to its memory limit here, so it "
                          f"does not start: {why}.")
    try:
        confine_check.require_confined("check")
    except confine_check.ConfinementRefused as exc:
        raise ServerError(f"The model server cannot be confined here, so it does not start: "
                          f"{exc}") from None
    hidden = confined_driver.scope()
    shown = [*readable, scratch, confine.CONFINE_PY.parent, Path(sys.prefix),
             Path(sys.base_prefix)]
    inner = confine.command(argv, [scratch, *devices], net=confine.LOOPBACK, hidden=hidden,
                            readable=[str(p) for p in dict.fromkeys(shown) if Path(p).exists()],
                            parent=os.getpid())
    return [*memory_limit.argv(int(memory_mb), unit), *inner]


# Returns: Whether the server at base answers path with 200 within timeout seconds.
def _healthy(base: str, path: str, timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(base + path, timeout=timeout) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


# Loads an Ollama model into its server (an empty generate request with keep_alive -1).
# Errors: ServerError when it cannot be loaded.
def _ollama_load(base: str, name: str, timeout: float) -> None:
    body = json.dumps({"model": name, "keep_alive": -1}).encode()
    req = urllib.request.Request(base + "/api/generate", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()
    except (urllib.error.URLError, OSError) as exc:
        raise ServerError(f"Ollama could not load the model: {getattr(exc, 'reason', exc)}") \
            from None


# Returns: The last lines of the server's log, for a failure's words.
def _log_tail(lines: int = 6) -> str:
    try:
        text = (folder() / LOG).read_text(errors="replace", encoding="utf-8")
    except OSError:
        return ""
    return " | ".join(text.strip().splitlines()[-lines:])[-600:]


# Stops the server of state st: its systemd scope, then its process group, then waits for it.
def _stop(st: dict) -> None:
    from harness.runtime import memory_limit
    from harness.runtime.run_env import subprocess_env

    pid, unit = int(st.get("pid") or 0), str(st.get("unit") or "")
    if unit:
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run([shutil.which("systemctl") or "systemctl", "--user", "stop",
                            f"{unit}.scope"], capture_output=True, timeout=30, check=False,
                           env={**subprocess_env(harness_tools=False), **memory_limit.bus_env()})
    if pid and _alive(pid, unit):
        watched = _WATCHING.get("proc")
        for sig in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
            with contextlib.suppress(OSError):
                if sys.platform != "win32":
                    os.killpg(pid, sig)
                elif watched is not None and watched.pid == pid:
                    # Windows: through the handle this process holds (no group, and a bare
                    # pid may be another process's by now); one it did not start is left.
                    run_control.signal_popen_group(watched, sig)
            for _ in range(50):
                if not _alive(pid, unit):
                    break
                time.sleep(0.1)
    proc = _WATCHING.pop("proc", None)
    if proc is not None and proc.pid == pid:
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=5)
    scratch = st.get("scratch")
    if scratch and Path(scratch).parent == folder():
        file_lock.rmtree(scratch, ignore_errors=True)


# Returns: How long a start of model m may take (seconds).
def ready_seconds(m) -> float:
    return min(READY_MAX, READY_BASE + m.size / (READY_PER_MB * 1024 * 1024))


# Starts the server of model m on runtime r (installed in rt_home and m_home) and waits until it
# is ready. Holds the locks (the caller's).
# Returns: Its state (phase "ready").
# Errors: ServerError (the state then records "failed" with why).
def _start(r, m, rt_home: Path | None = None, m_home: Path | None = None,
           trial: bool = False) -> dict:
    from harness.runtime import memory_limit
    from harness.runtime.run_env import subprocess_env

    port = free_port()
    token = secrets.token_hex(6)
    scratch = folder() / f"run-{token}"
    scratch.mkdir(mode=0o700)
    argv, health, base_path = command(r, m, port, scratch, rt_home, m_home)
    rt_home = catalogue.runtime_home(r) if rt_home is None else rt_home
    m_home = catalogue.model_home(m) if m_home is None else m_home
    devices = [d for d in NVIDIA_DEVICES if os.path.exists(d)] if r.id == "vllm" else []
    unit = memory_limit.unit_name(f"local-model-{token}")
    base = f"http://{HOST}:{port}"
    st = {"version": 1, "runtime": r.id, "model": m.id, "served": m.served, "port": port,
          "base": base + base_path, "unit": unit, "pid": 0, "starter": os.getpid(),
          "scratch": str(scratch), "phase": "starting", "started": time.time(),
          "last_used": time.time(), "memory_mb": m.memory_mb, "trial": trial}
    _write_state(st)
    try:
        kept = hardware.kept_mb(m) if r.id == "llama_cpp" else 0
        full = wrap(argv, memory_mb=m.memory_mb + kept, unit=unit, scratch=scratch,
                    readable=[rt_home, m_home], devices=devices)
        if f"--unit={unit}" not in full:
            # No scope of its own (a test's stand-in): known by its process alone.
            st["unit"] = unit = ""
        log = open(folder() / LOG, "wb")  # noqa: SIM115 - handed to the server process
        try:
            env = {**subprocess_env(harness_tools=False), **memory_limit.bus_env(),
                   "HOME": str(scratch), "TMPDIR": str(scratch)}
            proc = subprocess.Popen(full, cwd=str(scratch), env=env, stdin=subprocess.DEVNULL,
                                    stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        finally:
            log.close()
    except (ServerError, OSError) as exc:
        file_lock.rmtree(scratch, ignore_errors=True)
        _write_state({**st, "phase": "failed", "error": str(exc), "pid": 0})
        raise ServerError(str(exc)) from None
    _WATCHING["proc"] = proc
    st["pid"] = proc.pid
    _write_state(st)
    deadline = time.monotonic() + ready_seconds(m)
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        if _healthy(base, health):
            try:
                if r.id == "ollama":
                    _ollama_load(base, m.served, max(5.0, deadline - time.monotonic()))
            except ServerError as exc:
                _stop(st)
                _write_state({**st, "phase": "failed", "error": str(exc), "pid": 0})
                raise
            st.update(phase="ready", ready=time.time(), last_used=time.time())
            _write_state(st)
            if not trial:
                _watch()
            return st
        time.sleep(0.25)
    ended = proc.poll()
    tail = _log_tail()
    _stop(st)
    why = (f"{r.label} ended while starting (exit {ended})" if ended is not None
           else f"{r.label} did not become ready in {int(ready_seconds(m))} seconds")
    error = why + (f". Its last output: {tail}" if tail else "")
    _write_state({**st, "phase": "failed", "error": error, "pid": 0})
    raise ServerError(error)


# Returns: The base URL of the picked model's server, started first when it is not running (or
#   runs another model), and marks it used.
# Errors: ServerError when no model is picked (or installed), or it cannot be started.
def ensure() -> str:
    r, m = picked()
    if r is None:
        raise ServerError("No local model is picked. Pick a downloaded one in Settings, Models, "
                          "Local model.")
    with _locked():
        st = read_state()
        if st.get("phase") == "ready" and st.get("runtime") == r.id and st.get("model") == m.id \
                and _alive(int(st.get("pid") or 0), str(st.get("unit") or "")) \
                and _healthy(str(st["base"]).removesuffix("/v1"), health_path(r)):
            st["last_used"] = time.time()
            _write_state(st)
            if int(st.get("starter") or 0) == os.getpid():
                _watch()
            return str(st["base"])
        if st.get("pid"):
            _stop(st)
        return str(_start(r, m)["base"])


# Marks the running server used now (a request is about to go to it).
def touch() -> None:
    with _locked():
        st = read_state()
        if st.get("phase") == "ready":
            st["last_used"] = time.time()
            _write_state(st)


# Returns: The running server's base URL when it is the picked model's and ready, else "".
def running_base() -> str:
    st = read_state()
    r, m = picked()
    if r is None or st.get("phase") != "ready" or st.get("model") != m.id \
            or st.get("runtime") != r.id or not _alive(int(st.get("pid") or 0),
                                                       str(st.get("unit") or "")):
        return ""
    return str(st.get("base") or "")


# Stops the server that runs (if any). why is what the state then says: "idle" or "ended".
def stop(why: str = "ended") -> None:
    with _locked():
        st = read_state()
        if st.get("pid") or st.get("phase") in ("starting", "ready"):
            _stop(st)
            _write_state({**st, "phase": why, "pid": 0, "stopped": time.time()})


# Starts this process's watcher thread (once): it stops the server it started after idle.
def _watch() -> None:
    with _LOCAL:
        t = _WATCHING.get("thread")
        if t is not None and t.is_alive():
            return
        t = threading.Thread(target=_watcher, name="local-model-idle", daemon=True)
        _WATCHING["thread"] = t
        t.start()


# The watcher: every WATCH_SECONDS, while the state is a server this process started, stops it
# once it has had no connection and no use for idle_minutes; records one that ended by itself;
# keeps its log under LOG_MAX. Ends when the state is no longer this process's server.
def _watcher() -> None:
    while True:
        time.sleep(WATCH_SECONDS)
        if _WATCHING.get("thread") is not threading.current_thread():
            return
        with _locked():
            st = read_state()
            if int(st.get("starter") or 0) != os.getpid() or st.get("phase") != "ready":
                return
            pid, unit, port = int(st.get("pid") or 0), str(st.get("unit") or ""), int(st["port"])
            if not _alive(pid, unit):
                _stop(st)
                _write_state({**st, "phase": "ended", "pid": 0, "stopped": time.time(),
                              "error": _log_tail()})
                return
            if _connected(port):
                st["last_used"] = time.time()
                _write_state(st)
            elif time.time() - float(st.get("last_used") or 0) > catalogue.idle_minutes() * 60:
                _stop(st)
                _write_state({**st, "phase": "idle", "pid": 0, "stopped": time.time()})
                return
            with contextlib.suppress(OSError):
                if (folder() / LOG).stat().st_size > LOG_MAX:
                    os.truncate(folder() / LOG, 0)


# Starts model m of runtime r from the folders being installed (rt_home, m_home), checks it
# answers one chat request, and stops it: the self-check before a model's marker is written.
# Another server that runs is stopped first (one at a time); the next request starts it again.
# Returns: {"answer": what it said, "seconds": how long the request took}.
# Errors: ServerError when it does not start or does not answer.
def trial(r, m, rt_home: Path | None = None, m_home: Path | None = None) -> dict:
    with _locked():
        st = read_state()
        if st.get("pid"):
            _stop(st)
            _write_state({**st, "phase": "ended", "pid": 0, "stopped": time.time()})
        st = _start(r, m, rt_home, m_home, trial=True)
        try:
            return chat(str(st["base"]), m.served, "Reply with the one word: ready",
                        timeout=ready_seconds(m))
        finally:
            _stop(st)
            _write_state({**st, "phase": "ended", "pid": 0, "stopped": time.time()})


# Sends one chat request straight to a server at base (the self-check; never a person's request,
# which goes through the proxy).
# Returns: {"answer", "seconds"}. Errors: ServerError when it does not answer with text.
def chat(base: str, model: str, prompt: str, timeout: float = 120.0, max_tokens: int = 64) -> dict:
    body = json.dumps({"model": model, "messages": [{"role": "user", "content": prompt}],
                       "max_tokens": max_tokens, "temperature": 0}).encode()
    req = urllib.request.Request(base + "/chat/completions", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            doc = json.loads(resp.read() or b"{}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ServerError(f"the model did not answer: {getattr(exc, 'reason', exc)}") from None
    msg = ((doc.get("choices") or [{}])[0].get("message") or {}) if isinstance(doc, dict) else {}
    text = str(msg.get("content") or msg.get("reasoning_content") or msg.get("reasoning") or "")
    if not text.strip():
        raise ServerError("the model answered with no text")
    return {"answer": text.strip()[:400], "seconds": round(time.monotonic() - started, 2)}


# Returns: The server's state for Settings: {"state": a WORDS key, "words", "model", "runtime",
#   "error", "port"}; "not_running" when nothing was started, "ended" when it stopped, and the
#   state of a server that died is read as "ended".
def state() -> dict:
    st = read_state()
    phase = str(st.get("phase") or "not_running")
    if phase in ("starting", "ready") and not st.get("trial") and st.get("pid") \
            and not _alive(int(st.get("pid") or 0), str(st.get("unit") or "")):
        phase = "ended"
    if st.get("trial"):
        phase = "not_running" if phase in ("ended", "failed") else phase
    if phase not in WORDS:
        phase = "not_running"
    words = WORDS[phase]
    if phase == "failed" and st.get("error"):
        words = f"{words}: {st['error']}"
    return {"state": phase, "words": words, "model": str(st.get("model") or ""),
            "runtime": str(st.get("runtime") or ""), "error": str(st.get("error") or ""),
            "port": int(st.get("port") or 0) if phase in ("starting", "ready") else 0}
