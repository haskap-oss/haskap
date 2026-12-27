# adapters/hermes_agent_adapter/startup/haskap_away.py
# Purpose: Hermes Agent's own Modal and Daytona terminal backends (tools/environments/modal.py,
#   daytona.py, unchanged: a sandbox in the person's account), as Haskap runs them:
#   * the person is asked first, once a run: the service bills them, and the working copy is sent;
#   * the working copy (HASKAP_HERMES_SEND) is put in the sandbox's /workspace before the first
#     command (Hermes itself sends only its skills and caches there);
#   * what was changed there is brought back into the working copy when the sandbox ends (also when
#     Hermes ends it early, as on a command that takes too long), only what changed since it was
#     sent, so two sandboxes of one run (a sub-agent's own) do not undo each other;
#   * a sandbox that does not come up is ended at once.
#   In its batch (haskap_batch.py), whose prompts each get a sandbox of their own as upstream has it,
#   no working copy is named: nothing is sent or brought back, and the question was asked before.
# Used by: adapters/hermes_agent_adapter/startup/sitecustomize.py. Runs in Hermes' own processes.

from __future__ import annotations

import base64
import contextlib
import importlib.abc
import importlib.util
import os
import shlex
import sys
import tarfile
import tempfile
import threading
from pathlib import Path

SEND_ENV, LIFE_ENV = "HASKAP_HERMES_SEND", "HASKAP_HERMES_LIFE"
FOLDER = "/workspace"
PACKED = "/tmp/haskap-files.tar.gz"
# How long sending or bringing back may take, in seconds.
COPY_S = 900
# Makes the folder, also where the image's user may not write at its root.
MAKE = (f"mkdir -p {FOLDER} 2>/dev/null || {{ sudo -n mkdir -p {FOLDER} && "
        f"sudo -n chown \"$(id -u)\" {FOLDER}; }}")

_bringing = threading.Lock()


# How one of its backends moves files and runs a line of Haskap's own.
class _Modal:
    service = "Modal"

    @staticmethod
    def send(env, packed: Path) -> None:
        env._exec(f"{MAKE} && base64 -d | tar -xzf - -C {FOLDER}", timeout=COPY_S,
                  stdin=base64.b64encode(packed.read_bytes()).decode(), fail_label="sending files")

    @staticmethod
    def bring(env, packed: Path) -> None:
        packed.write_bytes(base64.b64decode(env._exec(
            f"set -o pipefail; tar -czf - -C {FOLDER} . | base64", timeout=COPY_S, capture=True,
            fail_label="bringing files back")))


class _Daytona:
    service = "Daytona"

    @staticmethod
    def _there(env, line: str) -> None:
        got = env._sandbox.process.exec(f"bash -c {shlex.quote(line)}", timeout=COPY_S)
        if got.exit_code:
            raise RuntimeError(f"in the Daytona sandbox: {str(got.result)[-400:]}")

    @classmethod
    def send(cls, env, packed: Path) -> None:
        env._sandbox.fs.upload_file(str(packed), PACKED)
        cls._there(env, f"{MAKE} && tar -xzf {PACKED} -C {FOLDER} && rm -f {PACKED}")

    @classmethod
    def bring(cls, env, packed: Path) -> None:
        cls._there(env, f"tar -czf {PACKED} -C {FOLDER} .")
        env._sandbox.fs.download_file(PACKED, str(packed))


# Puts the working copy in ``env``'s sandbox, and keeps what it was.
def _send(env, how) -> None:
    import away

    folder = os.environ.get(SEND_ENV)
    if not folder:
        return
    with tempfile.TemporaryDirectory() as tmp:
        packed = Path(tmp) / "files.tar.gz"
        with tarfile.open(packed, "w:gz") as tar:
            tar.add(folder, arcname=".")
        how.send(env, packed)
    env._haskap_sent = away.held(Path(folder))


# Brings back what changed in ``env``'s sandbox since it was sent (nothing before it was).
def _bring(env, how) -> None:
    import away

    with _bringing:
        sent = getattr(env, "_haskap_sent", None)
        if sent is None or env._sandbox is None:
            return
        folder = Path(os.environ[SEND_ENV])
        try:
            with tempfile.TemporaryDirectory() as tmp:
                packed, got = Path(tmp) / "files.tar.gz", Path(tmp) / "files"
                how.bring(env, packed)
                away.unpack(packed, got)
                away.into(got, folder, sent)
                env._haskap_sent = away.held(got)
        except Exception as exc:  # noqa: BLE001 - whatever stood in the way of it: said, and the run goes on
            print(f"The work done in the {how.service} sandbox could not be brought back: {exc}",
                  file=sys.stderr, flush=True)


# Gives the backend class ``cls`` what the header says, moving files as ``how`` does.
def _kept(cls, how) -> None:
    init, session, cleanup, run_bash = (cls.__init__, cls.init_session, cls.cleanup, cls._run_bash)

    def __init__(self, *args, **kw):
        import away

        image = str(kw.get("image") or (args[0] if args else ""))
        if not away.asked("Hermes Agent", how.service, image,
                          os.environ.get(SEND_ENV) or ""):
            raise RuntimeError(f"no {how.service} sandbox was started: the person did not say yes")
        if how is _Modal:
            # (Modal ends a sandbox after an hour unless told.)
            kw["modal_sandbox_kwargs"] = {"timeout": int(os.environ[LIFE_ENV]),
                                          **(kw.get("modal_sandbox_kwargs") or {})}
        try:
            init(self, *args, **kw)
        except BaseException:
            with contextlib.suppress(Exception):
                cleanup(self)
            raise

    def init_session(self):
        _send(self, how)
        session(self)

    def _run_bash(self, *args, **kw):
        handle = run_bash(self, *args, **kw)
        ends = handle._cancel_fn

        # (An interrupted command ends the sandbox: what it holds comes back first.)
        def cancel():
            _bring(self, how)
            ends()

        handle._cancel_fn = cancel
        return handle

    def cleaned(self):
        _bring(self, how)
        self._haskap_sent = None
        cleanup(self)

    cls.__init__, cls.init_session, cls._run_bash, cls.cleanup = (__init__, init_session, _run_bash,
                                                                 cleaned)


BACKENDS = {"tools.environments.modal": ("ModalEnvironment", _Modal),
            "tools.environments.daytona": ("DaytonaEnvironment", _Daytona)}


# Finds one of its backends' modules as Python would, and has its class kept once it is loaded.
class _Finder(importlib.abc.MetaPathFinder):
    looking = False

    def find_spec(self, name, path, target=None):
        if name not in BACKENDS or self.looking:
            return None
        self.looking = True
        try:
            spec = importlib.util.find_spec(name)
        finally:
            self.looking = False
        if spec is None or spec.loader is None:
            return spec
        run = spec.loader.exec_module

        def exec_module(module):
            run(module)
            cls, how = BACKENDS[name]
            _kept(getattr(module, cls), how)

        spec.loader.exec_module = exec_module
        return spec


def install() -> None:
    sys.meta_path.insert(0, _Finder())
