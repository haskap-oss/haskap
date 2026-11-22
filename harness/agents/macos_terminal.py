# harness/agents/macos_terminal.py
# Purpose: The native macOS workflow terminal: the SDK's command parser over a private socket pair to a Seatbelt-confined host shell.
# Used by: harness.agents.confined_terminal.

"""Native workflow terminal stream, reusing the SDK command parser.

No host terminal devices are exposed. A private socket pair carries bytes to
Haskap's execution client; the actual shell runs in a host-brokered Seatbelt
child. SDK prompt parsing, observations and output limits remain unchanged.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import socket
import subprocess
import threading
import time

from openhands.tools.terminal.definition import TerminalObservation
from openhands.tools.terminal.env import build_terminal_env, normalize_terminal_env
from openhands.tools.terminal.terminal.subprocess_terminal import SubprocessTerminal
from openhands.tools.terminal.terminal.terminal_session import TerminalSession

from harness.agents.confined_terminal import ConfinedTerminalExecutor
from harness.agents.confined_tools import CONFINED_SHELL
from harness.runtime.confine_check import ConfinementRefused, require_confined
from harness.runtime.run_env import subprocess_env


class NativeStreamTerminal(SubprocessTerminal):
    def initialize(self):
        if self._initialized:
            return
        if self.shell_path != str(CONFINED_SHELL):
            raise ConfinementRefused("terminal", ["unexpected native shell"])
        env = build_terminal_env(self._env)
        env.update(PS1=self.PS1, PS2="", TERM="dumb", PAGER="cat", GIT_PAGER="cat")
        master, slave = socket.socketpair()
        try:
            self.process = subprocess.Popen(
                [str(CONFINED_SHELL), "-i"],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                cwd=self.work_dir,
                # The SDK's sanitized terminal environment, then Haskap's own credential
                # stripping, as every other spawn gets; no Haskap tool is put on its PATH.
                env=subprocess_env(env, harness_tools=False),
                start_new_session=True,
                close_fds=True,
            )
        finally:
            slave.close()
        self._pty_master_fd = master.detach()
        flags = fcntl.fcntl(self._pty_master_fd, fcntl.F_GETFL)
        fcntl.fcntl(self._pty_master_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
        self.reader_thread = threading.Thread(
            target=self._read_output_continuously_pty, daemon=True
        )
        self.reader_thread.start()
        self._initialized = True
        init = f'set +m; set +H; export PROMPT_COMMAND=\'export PS1="{self.PS1}"\'; export PS2=""'
        self._write_pty(init.encode() + b"\n")
        time.sleep(0.3)
        self.clear_screen()

    def close(self):
        if self._closed:
            return
        process = self.process
        try:
            if process is not None and process.poll() is None:
                with contextlib.suppress(OSError):
                    self._write_pty(b"exit\n")
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
        finally:
            if self._pty_master_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(self._pty_master_fd)
            self._pty_master_fd = None
            self._closed = True
            self.process = None
            if self.reader_thread is not None:
                self.reader_thread.join(timeout=1)


class NativeConfinedTerminalExecutor(ConfinedTerminalExecutor):
    def __init__(
        self,
        working_dir,
        *,
        terminal_type="subprocess",
        shell_path=None,
        env=None,
        username=None,
        no_change_timeout_seconds=None,
        full_output_save_dir=None,
        **kw,
    ):
        if terminal_type != "subprocess" or shell_path != str(CONFINED_SHELL):
            raise ConfinementRefused(
                "terminal", ["native terminals require the fixed confined shell"]
            )
        if not (env or {}).get("HASKAP_CONFINE_NET"):
            raise ConfinementRefused(
                "terminal", ["native terminal network mode was not named"]
            )
        require_confined("terminal")
        self.shell_path = shell_path
        self._working_dir = working_dir
        self._username = username
        self._no_change_timeout_seconds = no_change_timeout_seconds
        self._terminal_type = terminal_type
        self._env = normalize_terminal_env(env)
        self._max_panes = 0
        # The SDK executor's own fields (SDK 1.63), as its __init__ sets them: no wait cap
        # unless one is given, and no tmux pane (there is no pool here).
        self._max_observation_wait_seconds = kw.get("max_observation_wait_seconds")
        self._unfinished_pane = None
        self.full_output_save_dir = full_output_save_dir
        self._pool = None
        self._sessions = {}
        self._sessions_lock = threading.Lock()
        self._pool_recovery_lock = threading.Lock()
        self._checked = None
        self._session = self._make_native_session()
        self._session.initialize()
        try:
            self._assert_confined()
        except BaseException:
            self.close()
            raise

    def _make_native_session(self):
        return TerminalSession(
            NativeStreamTerminal(
                self._working_dir,
                self._username,
                shell_path=str(CONFINED_SHELL),
                env=self._env,
            ),
            self._no_change_timeout_seconds,
        )

    def _reset_single_session(self):
        self._checked = None
        self._end_session()
        self._session = self._make_native_session()
        self._session.initialize()
        try:
            self._assert_confined()
        except BaseException:
            self._session.close()
            raise
        return TerminalObservation.from_text(
            text=self._RESET_TEXT, command="[RESET]", exit_code=0
        )
