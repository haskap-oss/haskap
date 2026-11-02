# harness/agents/confined_tools.py
# Purpose: The agents' file and terminal tools, with every write they make confined.
# Used by: harness.agents.roles (CONFINED_SHELL, EDITOR_TOOL, terminal_env), harness.agents.confined_terminal
#   (CONFINED_SHELL); the OpenHands SDK tool registry through register_tool at import.
#
# Two tools act on the filesystem: the terminal and the file editor. The
# terminal's shell is started through harness/runtime/confined_shell, so it and
# everything it runs inherit the confinement (harness.agents.confined_terminal,
# imported at the end of this module, registers it). The file editor normally
# runs inside the orchestrator; here its executor relays each action to a confined
# worker process (harness/runtime/editor_worker.py). The tool the model sees is the
# SDK's own (same name, schema and description), so the path guard and the
# prompts are unchanged. harness/runtime/confine.py defines what confinement allows.
# The editor worker may create, change or delete files only beneath the role's
# writable paths and its scratch directory, and has no network (confine.command's
# default). Both read what the run's sandbox exposes except the run's shared places
# (sandbox.agent_scope: other agents' copies, snapshots and scratch, the run's records,
# the orchestrator's /tmp), where only their own place is readable. A picture file it views
# reaches the model as an image only when the agent's model client takes images
# (harness.agents.image_gate); otherwise image_gate.NOTE stands in its place.

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

from openhands.sdk.tool import ToolExecutor, register_tool
from openhands.tools.file_editor import FileEditorTool
from openhands.tools.file_editor.definition import (
    FileEditorAction,
    FileEditorObservation,
)

from harness.runtime import confine
from harness.runtime.run_env import subprocess_env

CONFINED_SHELL = Path(__file__).resolve().parents[1] / "runtime" / "confined_shell"
EDITOR_WORKER = Path(__file__).resolve().parents[1] / "runtime" / "editor_worker.py"
EDITOR_TOOL = "HaskapFileEditorTool"


# Returns: (hidden, readable) for a confined agent tool inside a run's sandbox: the places
#   it may not read (sandbox.agent_scope; [] outside a sandbox) and, beneath them, what
#   it may read besides its writable places: what the sandbox keeps readable (the checkout,
#   the interpreter, the toolchains), places (its workspace), the git directory of
#   each git worktree among them (its .git file's gitdir and that gitdir's common
#   directory) and the candidate's Python environment the call uses
#   (run_python.current, read only for a reviewer). A place that is itself one of the hidden
#   places (the run's working copy, bound writable as a whole, which a view-only role such as
#   research or the planner works in) is not hidden from it: on the same path its own place
#   is the deeper claim. Places hidden beneath it stay hidden, and so does the copy's folder
#   of builders' worktrees (repo_copy.WORKTREE_DIR): every candidate's working folder,
#   uncommitted files included, this run's and other runs'. Such a place is listable
#   (confine.LIST_ONLY): it has a hidden folder beneath it, which would leave it no rule.
#   What the run shares with a view-only role is given to it on its own: a candidate's
#   commit as a snapshot (harness.review.snapshot), hand-offs in its message.
def read_scope(places: list[Path]) -> tuple[list[str], list[str]]:
    from harness.runtime import run_python, sandbox

    hidden, keep = sandbox.agent_scope()
    if not hidden:
        return [], []
    from harness.runtime.repo_copy import WORKTREE_DIR

    own = {os.path.realpath(p) for p in places}
    shared = [h for h in hidden if os.path.realpath(h) in own]
    # Never all of them: no hidden place at all would make everything readable.
    hidden = [h for h in hidden if os.path.realpath(h) not in own] or hidden
    if shared:
        hidden = [*hidden, *(os.path.join(h, WORKTREE_DIR) for h in shared)]
    out = [*keep, *(str(p) for p in places),
           *(confine.LIST_ONLY + h for h in shared)]
    for p in places:
        dot = Path(p) / ".git"
        try:
            if not dot.is_file() or dot.is_symlink():
                continue
            text = dot.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if not text.startswith("gitdir:"):
            continue
        gitdir = (Path(p) / text.partition(":")[2].strip()).resolve()
        out.append(str(gitdir))
        common = gitdir / "commondir"
        try:
            if common.is_file():
                out.append(str((gitdir / common.read_text().strip()).resolve()))
        except OSError:
            pass
    rp = run_python.current()
    if rp is not None and rp.tree is not None:
        out.append(str(rp.place))
    return hidden, list(dict.fromkeys(out))


# Builds the environment the terminal tool needs for its shell to start confined (read by
# confined_shell), with HOME and the temp variables inside the scratch directory.
# Inputs: writable are the workspaces the shell may change; network is the terminal mode
#   (harness.runtime.terminal_net, enforced by confine.py and confine_net when the shell
#   starts): "open" any address but the cloud metadata ones, loopback only to the system
#   resolver, the configured indexes and the shell's own listeners; "registries" only
#   Haskap's allow-listing proxy to the package registries, the configured loopback
#   indexes and the shell's own listeners; "none" no internet socket.
# Returns: the environment dict. Its write list is writable, what
#   run_python.agent_writable allows of the Python environment in use, and scratch; that
#   environment (run_python.current: the candidate's or the run's own) is first on PATH,
#   with uv's variables, when there is one (harness.runtime.run_python.terminal). Inside a
#   run's sandbox its hide and read lists are read_scope(writable).
# Errors: ProtectionUnavailable through protected_fs.ensure inside the sandbox.
# Side effects: makes the task's protected inputs in writable read-only first
#   (harness.runtime.protected_fs), for the shell and all it starts; for "registries",
#   starts this process's registry proxy (terminal_net.confine_env).
def terminal_env(writable: list[Path], scratch: Path, network: str = "open") -> dict[str, str]:
    from harness.runtime import protected_fs, run_python, terminal_net

    protected_fs.ensure(writable)
    native_protected = {}
    if sys.platform == "darwin":
        import json

        from harness.runtime import macos_seatbelt
        native_protected = {"HASKAP_CONFINE_PROTECTED": json.dumps(macos_seatbelt.protected_paths([*writable, scratch]))}
    bash = shutil.which("bash") or "/bin/bash"
    hidden, readable = read_scope(list(writable))
    # The environment this call uses: its candidate's when it works for one
    # (run_python.use), writable for a builder and its helpers, read only for
    # a reviewer; the run's own otherwise.
    return run_python.terminal({
        **native_protected,
        confine.ENV_WRITE: os.pathsep.join(
            str(p) for p in [*writable, *run_python.agent_writable(), scratch]),
        "HASKAP_CONFINE_PYTHON": sys.executable,
        "HASKAP_CONFINE_PY": str(confine.CONFINE_PY),
        "HASKAP_CONFINE_SHELL": bash,
        confine.ENV_NET: terminal_net.confine_env(network),
        confine.ENV_HIDE: os.pathsep.join(hidden), confine.ENV_READ: os.pathsep.join(readable),
        "HOME": str(scratch), "TMPDIR": str(scratch), "TMP": str(scratch),
        "TEMP": str(scratch),
    })


# Relays the SDK file-editor actions to one confined worker process per conversation. The
# worker is started on first use and again after it exits; a lock serialises requests.
class ConfinedEditorExecutor(ToolExecutor[FileEditorAction, FileEditorObservation]):
    """Relays file-editor actions to a confined worker, one per conversation."""

    # Inputs: workspace is the worker's working directory; writable and scratch are the only
    # places it may change.
    def __init__(self, workspace: str, writable: list[str], scratch: str) -> None:
        self.workspace, self.writable, self.scratch = workspace, writable, scratch
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        # Set by ``ConfinedFileEditorTool.create`` for a Documentation call on
        # an API route: no second whole read of a file it already has
        # (harness.specialists.doc_tools.for_executor).
        self.shaper = None
        # Whether a picture file it views may go to the model as an image
        # (harness.agents.image_gate); set by ``create`` from the agent's model
        # client, and none by default.
        self.images = False

    # Starts the confined editor worker process (stdin and stdout pipes, its own session).
    # Returns: the Popen handle.
    # Errors: ConfinementRefused through confine_check.require_confined where confinement is
    #   unavailable; ProtectionUnavailable through protected_fs.ensure.
    # Side effects: makes the task's protected inputs read-only first; starts a process.
    def _start(self) -> subprocess.Popen:
        from harness.runtime import confine_check, protected_fs

        confine_check.require_confined("editor")
        protected_fs.ensure(self.writable)
        hidden, readable = read_scope([Path(self.workspace), *map(Path, self.writable)])
        argv = confine.command([sys.executable, "-I", str(EDITOR_WORKER), self.workspace],
                               [*self.writable, self.scratch], hidden=hidden,
                               readable=readable)
        return subprocess.Popen(argv, cwd=self.workspace, text=True,
                                env=confine.environment(
                                    {**subprocess_env(), "OPENHANDS_SUPPRESS_BANNER": "1"},
                                    self.scratch),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=True)

    # Runs one file-editor action, through the output shaper when there is one.
    # Returns: the worker's observation, with image_gate.NOTE in place of a picture file's
    #   image unless ``images``; a shaper refusal (for example a second whole read of a
    #   file) is an error observation and never reaches the worker.
    def __call__(self, action: FileEditorAction, conversation=None) -> FileEditorObservation:
        from harness.agents import image_gate

        return image_gate.withheld(self._shaped(action), self.images)

    # Runs one file-editor action, through the output shaper when there is one.
    def _shaped(self, action: FileEditorAction) -> FileEditorObservation:
        if self.shaper is None:
            return self._relay(action)
        args, key = action.model_dump(mode="json"), f"e{id(action)}"
        again = self.shaper.refuse("file_editor", args, key)
        if again:
            return FileEditorObservation.from_text(text=again, command=action.command,
                                                   is_error=True)
        obs = self._relay(action)
        self.shaper.after("file_editor", args, [{"type": "text", "text": obs.text}],
                          bool(obs.is_error), key)
        return obs

    # Sends one action to the worker and returns its observation.
    # Returns: the worker's observation, or an error observation when the worker cannot be
    #   written to, exits, or answers with __error__. Lines on its stdout that do not start
    #   with "{" are skipped.
    # Errors: ConfinementRefused through _start; a JSON or validation error from a malformed
    #   answer line is not caught.
    # Side effects: starts the worker when none is running; a failed worker is dropped and
    #   started again on the next call.
    def _relay(self, action: FileEditorAction) -> FileEditorObservation:
        request = json.dumps(action.model_dump(mode="json")) + "\n"
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._proc = self._start()
            try:
                self._proc.stdin.write(request)
                self._proc.stdin.flush()
                while True:
                    line = self._proc.stdout.readline()
                    if not line:
                        raise EOFError("the confined editor exited")
                    if line.startswith("{"):
                        break           # anything else is library noise on stdout
            except (OSError, EOFError) as exc:
                self._proc = None
                return FileEditorObservation.from_text(
                    text=f"the file editor is unavailable: {exc}", command=action.command,
                    is_error=True)
        data = json.loads(line)
        if "__error__" in data:
            return FileEditorObservation.from_text(text=data["__error__"],
                                                   command=action.command, is_error=True)
        return FileEditorObservation.model_validate(data)

    # Kills the worker process, if it is running, and waits up to 5 s for it.
    def close(self) -> None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                self._proc.kill()
                self._proc.wait(timeout=5)
            self._proc = None


# The SDK's file editor tool, executed by a confined worker.
class ConfinedFileEditorTool(FileEditorTool):
    """The SDK's file editor, executed by a confined worker."""

    # Builds the SDK's file editor tools with one ConfinedEditorExecutor, the output shaper
    # from harness.specialists.doc_tools.for_executor, and images only when the agent's model
    # client takes them (image_gate.of_agent_holder).
    # Errors: ValueError without a scratch directory.
    @classmethod
    def create(cls, conv_state, writable: list[str] | None = None,  # type: ignore[override]
               scratch: str | None = None):
        if scratch is None:
            raise ValueError("a confined file editor needs its scratch directory")
        tools = FileEditorTool.create(conv_state=conv_state)
        executor = ConfinedEditorExecutor(conv_state.workspace.working_dir,
                                          list(writable or []), scratch)
        from harness.specialists import doc_tools

        executor.shaper = doc_tools.for_executor(conv_state.workspace.working_dir)
        from harness.agents import image_gate

        executor.images = image_gate.of_agent_holder(conv_state)

        return [t.set_executor(executor) for t in tools]


register_tool(EDITOR_TOOL, ConfinedFileEditorTool)

# The terminal, registered under its own name: started confined or not at all.
from harness.agents import confined_terminal  # noqa: F401
