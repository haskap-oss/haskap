# adapters/mini_swe_agent_adapter/shim/haskap_mswea_modal.py
# Purpose: mini-swe-agent's own Modal environment (minisweagent.environments.extra.swerex_modal: a
#   sandbox in the person's Modal account, driven by SWE-ReX), as Haskap runs it:
#   * the person is asked first, once a run: their Modal account is billed, and their working copy
#     is sent there (HASKAP_MSWEA_SEND: the folder, sent into the sandbox's own working folder);
#   * every command is checked by Haskap's supervisor before it is sent (haskap_mswea_env);
#   * SWE-ReX's requests to its sandbox go by the run's one way out (it reads no proxy of its own);
#   * when the run ends, what the agent changed there is brought back into the working copy, and
#     the sandbox is ended at once (SWE-ReX leaves a running one until its time is up).
# Used by: adapters/mini_swe_agent_adapter/runner.py (the "swerex_modal" environment class of its
#   runs), haskap_mswea_run.py and haskap_mswea_extra.py (finish). Runs under the entry's own Python.

from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import sys
import tarfile
import tempfile
import weakref
from pathlib import Path

# (Modal's client trusts its own list of authorities, and one more file: the run's.)
os.environ.setdefault("MODAL_EXTRA_CA_CERT_FILE", os.environ.get("SSL_CERT_FILE", ""))

import away
import haskap_mswea_env
import swerex.runtime.remote as _remote
from minisweagent.environments.extra.swerex_modal import SwerexModalEnvironment
from swerex.runtime.abstract import Command, UploadRequest

# The folder whose files the sandbox works on, sent there and brought back.
SEND_ENV = "HASKAP_MSWEA_SEND"
# How much of the finished work is brought back in one answer, in bytes.
PIECE = 6 << 20
# Where the packed files are put in the sandbox on their way.
PACKED = "/tmp/haskap-files.tar.gz"
# The environments with a working copy to bring back; and the others, each ended once nothing holds
# it (a benchmark's instance) or when the program is over.
_open: list = []
_loose: weakref.WeakSet = weakref.WeakSet()


# SWE-ReX's HTTP client with its sessions told to use the proxy of the environment.
class _Through:
    def __init__(self, real) -> None:
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def ClientSession(self, *args, **kwargs):
        return self._real.ClientSession(*args, **{"trust_env": True, **kwargs})


if not isinstance(_remote.aiohttp, _Through):
    _remote.aiohttp = _Through(_remote.aiohttp)


# Asks the person, once a run, whether a sandbox of ``image`` may be started in their Modal account
# (and ``folder`` sent to it, when one is).
# Errors: RuntimeError when they said no, or no answer came.
def may_start(image: str, folder: str) -> None:
    if not away.asked("mini-swe-agent", "Modal", image, folder):
        raise RuntimeError("no Modal sandbox was started: you did not say yes")


class CheckedModalEnvironment(SwerexModalEnvironment):

    def __init__(self, **kwargs) -> None:
        self.folder = os.environ.get(SEND_ENV, "")
        self.over, self.sent = True, False
        self.system: dict[str, str] = {}
        may_start(str(kwargs.get("image") or ""), self.folder)
        # (Known before it starts, so one that does not come up is ended too.)
        self.over = False
        (_open.append if self.folder else _loose.add)(self)
        super().__init__(**kwargs)
        if self.folder:
            self._send()
            self.sent = True

    # Returns: What ``line`` printed in the sandbox. Errors: RuntimeError when it failed.
    def _there(self, line: str, timeout: float = 600) -> str:
        got = asyncio.run(self.deployment.runtime.execute(Command(
            command=line, shell=True, check=False, timeout=timeout)))
        if got.exit_code != 0:
            raise RuntimeError(f"in the Modal sandbox, {line[:80]!r} failed: {got.stderr[-400:]}")
        return got.stdout

    # Puts the working copy in the sandbox's working folder.
    def _send(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            packed = Path(tmp) / "files.tar.gz"
            with tarfile.open(packed, "w:gz") as tar:
                tar.add(self.folder, arcname=".")
            asyncio.run(self.deployment.runtime.upload(UploadRequest(
                source_path=str(packed), target_path=PACKED)))
        cwd = _quoted(self.config.cwd)
        self._there(f"mkdir -p {cwd} && tar -xzf {PACKED} -C {cwd} && rm -f {PACKED}")

    # Brings the sandbox's working folder back into the working copy.
    def _bring(self) -> None:
        self._there(f"tar -czf {PACKED} -C {_quoted(self.config.cwd)} .")
        with tempfile.TemporaryDirectory() as tmp:
            packed, got = Path(tmp) / "files.tar.gz", Path(tmp) / "files"
            with packed.open("wb") as f:
                n = 0
                while data := base64.b64decode(self._there(
                        f"dd if={PACKED} bs={PIECE} skip={n} count=1 2>/dev/null | base64")):
                    f.write(data)
                    n += 1
            away.unpack(packed, got)
            away.into(got, Path(self.folder))

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict:
        refused = haskap_mswea_env._refused(str(action.get("command", "")), cwd or self.config.cwd)
        if refused is not None:
            return refused
        return super().execute(action, cwd, timeout=timeout)

    # Its own, and what its prompts say of the system the commands run on (as its other
    # environments give it).
    def get_template_vars(self, **kwargs) -> dict:
        if not self.system:
            said = self._there("uname -s; uname -n; uname -r; uname -v; uname -m").splitlines()
            self.system = dict(zip(("system", "node", "release", "version", "machine"), said,
                                   strict=False))
        return super().get_template_vars(**{**self.system, **kwargs})

    # Brings the work back and ends the sandbox, once.
    def finish(self) -> None:
        if self.over:
            return
        self.over = True
        if self in _open:
            _open.remove(self)
        try:
            for left in (2, 1, 0) if self.sent else ():
                try:
                    self._bring()
                    break
                except Exception as exc:  # whatever stood in the way of it
                    if not left:
                        raise RuntimeError("the work done in the Modal sandbox could not be brought "
                                           f"back: {exc}") from exc
        finally:
            self.stop()

    def stop(self) -> None:
        if getattr(getattr(self, "deployment", None), "_sandbox", None) is None:
            return

        async def end() -> None:
            box = self.deployment.sandbox
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.deployment.runtime.close(), timeout=10)
            await box.terminate.aio()

        try:
            asyncio.run(end())
        except Exception as exc:  # noqa: BLE001 - whatever Modal answers, the run goes on
            print(f"The Modal sandbox could not be ended ({exc}); Modal ends it when its time is up.",
                  file=sys.stderr)

    # A benchmark's instance is over once nothing holds its environment.
    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            if not getattr(self, "over", True) and not self.folder:
                self.finish()


# Ends every sandbox still open, each one's work brought back first.
def finish() -> None:
    while _open:
        _open[0].finish()
    for env in tuple(_loose):
        env.finish()


def _quoted(path: str) -> str:
    import shlex

    return shlex.quote(path)
