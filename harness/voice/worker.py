# harness/voice/worker.py
# Purpose: Keeps one confined driver (by default the speech driver; also Smart Turn's) running for a voice call and talks to it in lines: a request sent, its answers read as they come.
# Used by: harness.voice.speech (the call's speaker, listener and Smart Turn end-of-turn worker),
#   tests/voice/.
#
# Confined as every driver run is (harness.runtime.confined_driver.run, whose parts it uses):
# Landlock (it reads only the engine and model folders it is shown and writes only its own
# scratch folder), seccomp with no network, the limits the driver sets on itself (CPU seconds,
# memory, file size, no core files), its own process group and run token. Unlike a one-shot
# run it stays up between requests: the call's speech model loads once. It is stopped (the
# whole tree, as a one-shot run is) by close(), when its stdout ends, or after MAX_SECONDS.

from __future__ import annotations

import json
import os
import queue
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from harness.runtime import file_lock

HERE = Path(__file__).resolve().parent
MARK = "HASKAP_SPEECH "
# The longest a worker lives (a call longer than this starts a new one).
MAX_SECONDS = 4 * 3600
# How long its model may take to load.
LOAD_SECONDS = 90.0


# The worker could not start or stopped; the message says why in words.
class WorkerError(RuntimeError):
    pass


class Worker:
    # Inputs: name (for its scratch folder and records), engine (the engine folder), shown (the
    #   further folders and files it reads: the model files), tts / vad / smart_turn (what it
    #   loads, as the driver's load request names them), memory_mb and cpu_seconds its limits.
    #   driver is the driver script beside this module (copied into the scratch folder as
    #   "haskap_<driver>"); aux are the further modules copied beside it (src beside this module,
    #   dst its name in the scratch folder), which it may import there. The defaults are the
    #   call's sherpa-onnx speech driver (Kokoro and Silero VAD); Smart Turn (harness.voice.speech
    #   .SmartTurn) passes its own onnxruntime driver and numpy frontend.
    def __init__(self, name: str, *, engine: Path, shown: list[Path], tts: dict | None = None,
                 vad: dict | None = None, smart_turn: dict | None = None, memory_mb: int = 3072,
                 cpu_seconds: int = 3 * 3600, driver: str = "speech_driver.py",
                 aux: tuple[tuple[str, str], ...] = (("speakable.py", "speakable.py"),),
                 mark: str = MARK):
        self.name, self.engine, self.shown = name, Path(engine), [Path(p) for p in shown]
        self.driver, self.aux, self.mark = driver, aux, mark
        self.script = "haskap_" + driver
        self.load = {"op": "load", "engine": str(engine), "tts": tts, "vad": vad,
                     "smart_turn": smart_turn, "limits": [cpu_seconds, memory_mb, 64]}
        self.answers: queue.Queue = queue.Queue()
        self.proc: subprocess.Popen | None = None
        self.token = secrets.token_hex(12)
        self.pin = None
        self.tmp: tempfile.TemporaryDirectory | None = None
        self.err = bytearray()
        self.started = 0.0
        self.rate = 0
        self._mu = threading.Lock()

    # Starts the driver and waits for its model to load.
    # Errors: WorkerError when it cannot be confined here or the model did not load.
    def start(self) -> None:
        from harness.runtime import confine, confine_check, run_control
        from harness.runtime import confined_driver as cd
        from harness.runtime.run_env import subprocess_env

        try:
            confine_check.require_confined("check")
        except confine_check.ConfinementRefused as exc:
            raise WorkerError(f"the speech engine cannot be confined here, so it does not run: "
                              f"{exc}") from None
        self.tmp = file_lock.temporary_folder(prefix=f"haskap-{self.name}-",
                                              ignore_cleanup_errors=True)
        scratch = Path(self.tmp.name)
        shutil.copyfile(HERE / self.driver, scratch / self.script)
        for src, dst in self.aux:
            shutil.copyfile(HERE / src, scratch / dst)
        hidden = cd.scope()
        shown = [scratch, self.engine, *self.shown, confine.CONFINE_PY.parent, Path(sys.prefix),
                 Path(sys.base_prefix)]
        argv = confine.command(
            [sys.executable, "-I", "-S", "-B", str(scratch / self.script)],
            [scratch], net=confine.NONE, hidden=hidden,
            readable=[str(p) for p in dict.fromkeys(shown) if Path(p).exists()],
            parent=os.getpid())
        self.proc = subprocess.Popen(
            argv, cwd=str(scratch),
            env=cd._environment(subprocess_env(harness_tools=False), scratch, self.token),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True)
        pinned = run_control.pin_child(self.proc)
        self.pin = pinned[0] if pinned is not None else None
        self.started = time.monotonic()
        # (Each thread is handed its stream: close() lets go of self.proc while they run.)
        threading.Thread(target=self._read, args=(self.proc.stdout,), daemon=True,
                         name=f"{self.name}-out").start()
        threading.Thread(target=self._drain, args=(self.proc.stderr,), daemon=True,
                         name=f"{self.name}-err").start()
        self.send(self.load)
        got = self.get(LOAD_SECONDS)
        if not got or got.get("op") != "loaded":
            why = (got or {}).get("error") or self.said() or "it did not answer"
            self.close()
            raise WorkerError(f"the speech model did not load: {why}")
        self.rate = int(got.get("rate") or 0)

    # Reads the driver's answer lines into answers (None once its stdout ends).
    def _read(self, stdout) -> None:
        try:
            for raw in stdout:
                line = raw.decode("utf-8", "replace").rstrip("\n")
                if not line.startswith(self.mark):
                    continue
                try:
                    obj = json.loads(line[len(self.mark):])
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    self.answers.put(obj)
        except (OSError, ValueError):
            pass
        self.answers.put(None)

    # Keeps the last 8 KiB of the driver's stderr (its error, when it stops).
    def _drain(self, stderr) -> None:
        try:
            for chunk in iter(lambda: stderr.read(4096), b""):
                self.err = (self.err + chunk)[-8192:]
        except (OSError, ValueError):
            pass

    # Returns: The last lines the driver wrote on stderr ("" when none).
    def said(self) -> str:
        return " | ".join(self.err.decode("utf-8", "replace").strip().splitlines()[-4:])[-600:]

    # Returns: Whether the driver is running (and not past MAX_SECONDS).
    def alive(self) -> bool:
        return (self.proc is not None and self.proc.poll() is None
                and time.monotonic() - self.started < MAX_SECONDS)

    # Sends one request. Errors: WorkerError when the driver is not running.
    def send(self, obj: dict) -> None:
        if not self.alive():
            raise WorkerError("the speech engine stopped" + (f": {self.said()}" if self.said()
                                                            else ""))
        with self._mu:
            try:
                self.proc.stdin.write((json.dumps(obj) + "\n").encode())
                self.proc.stdin.flush()
            except (OSError, ValueError) as exc:
                raise WorkerError(f"the speech engine stopped: {exc}") from None

    # Returns: The next answer, or None when none came within timeout seconds or the driver
    #   stopped.
    def get(self, timeout: float) -> dict | None:
        try:
            return self.answers.get(timeout=timeout)
        except queue.Empty:
            return None

    # Stops the driver and everything it started, and removes its scratch folder.
    def close(self) -> None:
        from harness.runtime import untrusted

        proc, self.proc = self.proc, None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except OSError:
                pass
            untrusted._stop(proc, self.token, self.pin)
            if self.pin is not None:
                try:
                    os.close(self.pin)
                except OSError:
                    pass
                self.pin = None
        if self.tmp is not None:
            self.tmp.cleanup()
            self.tmp = None
