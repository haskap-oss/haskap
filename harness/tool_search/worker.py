# harness/tool_search/worker.py
# Purpose: Runs the search model in one confined worker process that loads it once and answers embedding requests while Haskap runs.
# Used by: harness.haskap_agents.tool_search (the query and index embeddings),
#   harness.memory.meaning (whether the model is loaded or may be),
#   harness.tool_search.install (the self-check and the first index), tests/tool_search/.
#
# The worker is harness/tool_search/driver.py on Haskap's interpreter (-I -S -B), started as the
# confined drivers of harness.runtime.confined_driver are (harness.runtime.confine: Landlock,
# seccomp with no network; subprocess_env, so no credentials; the same hidden places), reading
# only the installed runtime and model folders and writing only its own scratch folder. Unlike
# those one-shot drivers it stays: it loads the model (about 1.2 GB) once, then answers one
# request line after another. It lowers its own CPU-time, memory and file limits before the
# model loads; a request that takes longer than its wall time, or a worker that ends, is
# stopped with its whole process tree, and the next call starts a new one. The worker is kept
# between calls only while the computer has KEEP_FREE_MB of memory available beside it;
# otherwise it is stopped after each call. It ends with Haskap (confine's supervisor watches
# Haskap's process) and at interpreter exit.

from __future__ import annotations

import array
import atexit
import base64
import json
import os
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from harness.runtime import file_lock
from harness.tool_search import runtime

HERE = Path(__file__).resolve().parent
RESULT_MARK = "HASKAP_TOOL_SEARCH_RESULT "
# CPU seconds, address space MB and largest file MB the worker allows itself (a kept worker
# that reaches its CPU time ends, and the next call starts another).
LIMITS = (3600, 6144, 16)
LOAD_SECONDS = 180.0
# The memory (MB) the computer must still have available, with the model loaded, to keep it.
KEEP_FREE_MB = 4096
MAX_TOKENS = 1024


# The worker cannot run or gave no answer; the message says why.
class WorkerError(RuntimeError):
    pass


# The worker was there and ended before its answer.
class WorkerEnded(WorkerError):
    pass


# Returns: MemAvailable of /proc/meminfo in MB (on Windows the memory GlobalMemoryStatusEx says
#   is available), or None when it cannot be read.
def available_mb() -> int | None:
    if sys.platform == "win32":
        from harness.platform.windows import windows_process

        free = windows_process.available_memory_bytes()
        return free // (1024 * 1024) if free is not None else None
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


# Returns: The threads the model runs on: half the CPUs, between 1 and 8.
def threads() -> int:
    return max(1, min(8, (os.cpu_count() or 2) // 2))


# The record of the running worker (its pid, the start time /proc gives it, and the Haskap
# process that owns it), so harness.install.busy, run by another process, can tell this idle
# helper from work under way: an upgrade then replaces an idle Haskap that searched before.
def record_path() -> Path:
    from harness.paths import state_dir

    return state_dir() / "tool-search-worker.json"


# Returns: The start time of process ``pid`` (/proc's field 22; on macOS and Windows what
#   run_control.proc_stat reads there), or "" when it cannot be read.
def _start_time(pid: int) -> str:
    if sys.platform in ("darwin", "win32"):
        from harness.runtime import run_control

        return str((run_control.proc_stat(pid) or {}).get("start") or "")
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    fields = raw.rsplit(")", 1)[-1].split()
    return fields[19] if len(fields) > 19 else ""


# Returns: The pid of the worker owner ``owner`` (a Haskap process's pid) keeps now, by its record
#   and while that same process (same start time) runs; None otherwise.
def idle_helper(owner: int) -> int | None:
    try:
        rec = json.loads(record_path().read_text())
        pid = int(rec.get("pid") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if pid > 1 and rec.get("owner") == owner and rec.get("start_time") \
            and _start_time(pid) == rec["start_time"]:
        return pid
    return None


# One confined worker process with the model loaded.
class Worker:
    # Keeps rt; nothing starts until the first call.
    def __init__(self, rt: runtime.Runtime):
        self.rt = rt
        self.proc: subprocess.Popen | None = None
        self.token = ""
        self.pin: int | None = None
        self.scratch: Path | None = None
        self.lines: queue.Queue = queue.Queue()
        self.err = bytearray()
        self.lock = threading.Lock()

    # Writes the record of worker ``pid`` (record_path), or with None removes the record of
    # ``gone`` when it is still that worker's. Never a reason the worker does not run.
    @staticmethod
    def _record(pid: int | None, gone: int | None = None) -> None:
        try:
            path = record_path()
            if pid is None:
                rec = json.loads(path.read_text())
                if rec.get("pid") == gone:
                    path.unlink()
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"pid": pid, "owner": os.getpid(),
                                       "start_time": _start_time(pid)}))
            file_lock.replace(tmp, path)
        except (OSError, ValueError, AttributeError):
            pass

    # Returns: Whether the worker process is running.
    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    # Starts the confined worker and loads the model.
    # Errors: WorkerError when confinement is unavailable here or the model does not load.
    def start(self) -> None:
        from harness.runtime import confine, confine_check, confined_driver, run_control
        from harness.runtime.run_env import subprocess_env

        try:
            confine_check.require_confined("check")
        except confine_check.ConfinementRefused as exc:
            raise WorkerError(f"the search model cannot be confined here: {exc}") from None
        self.token = secrets.token_hex(12)
        self.scratch = Path(tempfile.mkdtemp(prefix="haskap-tool-search-"))
        script = self.scratch / "haskap_tool_search_driver.py"
        shutil.copyfile(HERE / "driver.py", script)
        hidden = confined_driver.scope()
        shown = [self.scratch, self.rt.home, confine.CONFINE_PY.parent, Path(sys.prefix),
                 Path(sys.base_prefix)]
        argv = confine.command([sys.executable, "-I", "-S", "-B", str(script)], [self.scratch],
                               net=confine.NONE, hidden=hidden,
                               readable=[str(p) for p in dict.fromkeys(shown) if Path(p).exists()],
                               parent=os.getpid())
        env = confined_driver._environment(subprocess_env(harness_tools=False), self.scratch,
                                           self.token)
        env["MALLOC_ARENA_MAX"] = "2"
        self.proc = subprocess.Popen(argv, cwd=str(self.scratch), env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, start_new_session=True)
        pinned = run_control.pin_child(self.proc)
        self.pin = pinned[0] if pinned is not None else None
        self._record(self.proc.pid)
        self.lines = queue.Queue()
        self.err = bytearray()
        threading.Thread(target=self._read_out, args=(self.proc.stdout, self.lines), daemon=True,
                         name="haskap-tool-search-out").start()
        threading.Thread(target=self._read_err, args=(self.proc.stderr,), daemon=True,
                         name="haskap-tool-search-err").start()
        got = self._ask({"op": "load", "engine": str(self.rt.engine), "model": str(self.rt.model),
                         "threads": threads(), "limits": list(LIMITS),
                         "query_prompt": self.rt.query_prompt, "max_tokens": MAX_TOKENS},
                        LOAD_SECONDS)
        if not got.get("ok"):
            self.close()
            raise WorkerError(f"the search model did not load: {got.get('error')}")

    # Puts each stdout line on lines; None at the end.
    @staticmethod
    def _read_out(stream, lines: queue.Queue) -> None:
        try:
            for raw in stream:
                lines.put(raw.decode("utf-8", "replace"))
        except (OSError, ValueError):
            pass
        lines.put(None)

    # Keeps the last 4 KiB of stderr.
    def _read_err(self, stream) -> None:
        try:
            for chunk in iter(lambda: stream.read(4096), b""):
                self.err = (self.err + chunk)[-4096:]
        except (OSError, ValueError):
            pass

    # Sends one request and waits up to seconds for its answer line.
    # Returns: The answer dict.
    # Errors: WorkerError when the worker ends, prints too much or does not answer in time (it
    #   is then stopped).
    def _ask(self, req: dict, seconds: float) -> dict:
        try:
            self.proc.stdin.write((json.dumps(req) + "\n").encode())
            self.proc.stdin.flush()
        except (OSError, ValueError, AttributeError):
            self.close()
            raise WorkerEnded("the search model's worker ended: " + self._tail()) from None
        skipped = 0
        while True:
            try:
                line = self.lines.get(timeout=seconds)
            except queue.Empty:
                self.close()
                raise WorkerError(f"the search model gave no answer in {seconds:.0f} s") from None
            if line is None:
                self.close()
                raise WorkerEnded("the search model's worker ended: " + self._tail())
            if line.startswith(RESULT_MARK):
                try:
                    return json.loads(line[len(RESULT_MARK):])
                except ValueError:
                    return {"ok": False, "error": "its answer was not JSON"}
            skipped += len(line)
            if skipped > 200_000:
                self.close()
                raise WorkerError("the search model's worker printed too much")

    # Returns: The last lines the worker wrote to stderr, or how it ended.
    def _tail(self) -> str:
        text = self.err.decode("utf-8", "replace").strip().splitlines()
        code = self.proc.poll() if self.proc is not None else None
        return (" | ".join(text[-4:])[-600:] or f"exit code {code}")

    # Returns: The unit vectors of texts (array('f') each, in order); queries after the
    #   model's query instruction. Starts the worker when it is not running; one that had worked
    #   before and ends at this request (its CPU time is used up: a slow computer's whole library
    #   takes more than one worker has) is followed by a new one, which is asked once more.
    # Errors: WorkerError (see start and _ask).
    def embed(self, texts: list[str], *, query: bool, seconds: float = 120.0) -> list[array.array]:
        with self.lock:
            kept = self.alive()
            if not kept:
                self.close()
                self.start()
            req = {"op": "embed", "texts": list(texts), "query": bool(query)}
            try:
                got = self._ask(req, seconds)
            except WorkerEnded:
                if not kept:
                    raise
                self.start()
                got = self._ask(req, seconds)
            if not got.get("ok"):
                raise WorkerError(f"the search model failed: {got.get('error')}")
            return decode(got["vectors"], int(got["dim"]), int(got["count"]))

    # Stops the worker and its whole process tree, and removes its scratch folder.
    def close(self) -> None:
        from harness.runtime import untrusted

        proc, self.proc = self.proc, None
        if proc is not None:
            self._record(None, proc.pid)
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass
            untrusted._stop(proc, self.token, self.pin)
            if self.pin is not None:
                os.close(self.pin)
                self.pin = None
        if self.scratch is not None:
            file_lock.rmtree(self.scratch, ignore_errors=True)
            self.scratch = None


# Returns: count vectors of dim float32 values from their base64 little-endian bytes.
def decode(b64: str, dim: int, count: int) -> list[array.array]:
    a = array.array("f")
    a.frombytes(base64.b64decode(b64))
    if sys.byteorder != "little":
        a.byteswap()
    if len(a) != dim * count:
        raise WorkerError("the search model's answer has the wrong size")
    return [a[i * dim:(i + 1) * dim] for i in range(count)]


_SHARED: dict[str, Worker] = {}
_SHARED_LOCK = threading.Lock()


# Returns: The worker of rt shared by this process (one per installed folder).
def shared(rt: runtime.Runtime) -> Worker:
    with _SHARED_LOCK:
        w = _SHARED.get(str(rt.home))
        if w is None:
            w = _SHARED[str(rt.home)] = Worker(rt)
        return w


# Embeds texts with the shared worker of rt, then stops it unless the computer has
# KEEP_FREE_MB available beside it. (Stopped under the worker's lock: a search and the index's
# background rebuild share the worker, and one's stop must not end the worker the other has just
# started and is asking, nor remove its folder under it.)
# Returns: As Worker.embed.
# Errors: WorkerError.
def embed(rt: runtime.Runtime, texts: list[str], *, query: bool,
          seconds: float = 120.0) -> list[array.array]:
    w = shared(rt)
    try:
        return w.embed(texts, query=query, seconds=seconds)
    finally:
        free = available_mb()
        if free is None or free < KEEP_FREE_MB:
            with w.lock:
                w.close()


# Stops every shared worker (at interpreter exit, and for tests).
def close_all() -> None:
    with _SHARED_LOCK:
        workers = list(_SHARED.values())
        _SHARED.clear()
    for w in workers:
        w.close()


atexit.register(close_all)
