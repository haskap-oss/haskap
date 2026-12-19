# harness/subscription/search_gate_check.py
# Purpose: Checks that Haskap's search hook answers in the runtime's sandbox before a session is granted search.
# Used by: harness.subscription.codex_runtime, harness.subscription.kimi_runtime (``check`` at session
#   start, ``late`` when answering a hook's question).
# The Kimi Code CLI and Codex run Haskap's ``PreToolUse`` hook (``search_gate_hook``)
# before each search and send nothing it blocks, but both let the call run when the
# hook cannot start, is killed or times out: the hook fails open. Under strict search
# limits a session is therefore granted search
# only after ``check`` passes: the hook's own command, run in the runtime's own
# sandbox, asked twice about a made-up search, followed Haskap's yes (exit 0) and its
# no (exit 2). Neither runtime calls its hook without a model turn, so the check runs
# the hook as the runtime would, not through the runtime. Not covered (said in
# ``routes.ENFORCEMENT``): a hook that passed and later fails to start, is killed or
# stalls past the runtime's time limit lets that one call run; the runtimes then stop
# the turn under strict limits and turn search off for the session.

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from harness.runtime import file_lock
from harness.runtime.run_env import subprocess_env

# The check's session directories are named so; never a runtime's session id.
PREFIX = "haskap-check-"
# The most one question of the check may take (the hook's start in its
# sandbox, its question, Haskap's answer and its exit).
CHECK_SECONDS = 20.0
# How long before the hook stops waiting (``search_gate_hook.WAIT_SECONDS``)
# Haskap stops answering yes: a later yes could be read by no hook, and the
# search would be counted although nothing was sent.
LATE_MARGIN_SECONDS = 5.0
REFUSAL = "Haskap's start check: this search is refused."


# Whether the hook that wrote ``ask`` has stopped, or is within
# ``LATE_MARGIN_SECONDS`` of stopping, waiting for an answer; True when ``ask``
# cannot be read. A late question gets no yes, so no search is counted for it.
def late(ask: Path, now: float | None = None) -> bool:
    from harness.subscription import search_gate_hook

    try:
        age = (time.time() if now is None else now) - ask.stat().st_mtime
    except OSError:
        return True
    return age > search_gate_hook.WAIT_SECONDS - LATE_MARGIN_SECONDS


# Returns: ``argv`` as one command for the shell a runtime runs its hook commands with: a POSIX
#   shell's quoting; on Windows, the shell the runtime uses there (``windows_shell``):
#   "powershell" (the pinned Codex runs ``powershell -NoProfile -Command <command>``
#   with the hook's input on stdin: every argument a literal string, the program
#   started with the call operator), or "cmd" (the Kimi Code CLI runs
#   ``cmd.exe /d /s /c "<command>"``: the command line Windows' programs read back as
#   ``argv``, subprocess.list2cmdline, with the program named by its file name alone and
#   found on the PATH ``cmd_env`` gives: in Windows' sandbox cmd.exe starts no program named by
#   a full path, since it looks the path up from the drive's root, which an AppContainer may
#   not list).
def hook_command(argv, *, windows_shell: str = "cmd") -> str:
    parts = [str(a) for a in argv]
    if sys.platform != "win32":
        return " ".join(shlex.quote(a) for a in parts)
    if windows_shell == "powershell":
        return powershell_command(parts)
    return subprocess.list2cmdline([Path(parts[0]).name, *parts[1:]])


# Returns: ``argv`` as ``hook_command`` gives it for PowerShell, on any system.
def powershell_command(argv) -> str:
    return _POWERSHELL.format(" ".join("'" + a.replace("'", "''") + "'" for a in argv))


# Returns: What the environment of a Windows runtime that runs a ``hook_command`` of the cmd
#   form for ``program`` holds: a PATH with the program's own folder first (then Windows'
#   system folder), and cmd.exe told not to look in its working folder first (the agent can
#   write there: a program it left there would otherwise be run as the hook).
def cmd_env(program: str) -> dict[str, str]:
    root = os.environ.get("SystemRoot") or r"C:\Windows"
    return {"PATH": os.pathsep.join([os.path.dirname(os.path.abspath(program)),
                                     os.path.join(root, "System32")]),
            "NoDefaultCurrentDirectoryInExePath": "1"}


# A hook PowerShell runs in Windows' sandbox: PowerShell cannot open the folders
# above its working folder there, so it starts at C:\, where no program may start.
# A drive rooted at the working folder lets the program start there; stopping on
# any error makes a hook that cannot start fail rather than pass, and at once:
# without module autoloading PowerShell does not search its modules for a missing
# program first. The program inherits PowerShell's stdin, so the hook's input
# reaches it byte for byte.
_POWERSHELL = ("& {{ $ErrorActionPreference = 'Stop'; $PSModuleAutoLoadingPreference = 'None'; "
               "$null = New-PSDrive -Name HaskapHook -PSProvider FileSystem "
               "-Root ([Environment]::CurrentDirectory); Set-Location -LiteralPath HaskapHook:; "
               "& {0}; if ($LASTEXITCODE) {{ exit $LASTEXITCODE }} }}")


# Returns: the program and arguments that run ``command`` (a ``hook_command``) as
#   the runtime runs it: PowerShell's ``-Command`` for the PowerShell form, cmd.exe's
#   ``/c`` for the cmd form (its program first, so cmd.exe reads the rest as written, as it
#   does the runtime's ``/s /c "<command>"``), else the command split back into its
#   arguments; [] when it cannot be split.
def run_argv(command: str) -> list[str]:
    if sys.platform == "win32":
        shell = Path(os.environ.get("SystemRoot") or r"C:\Windows")
        if command.startswith("& {"):
            return [str(shell / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
                    "-NoProfile", "-Command", command]
        from harness.runtime import windows_process

        parts = windows_process.split(command)
        return [str(shell / "System32" / "cmd.exe"), "/d", "/c", *parts] if parts else []
    try:
        return shlex.split(command)
    except ValueError:
        return []


# Runs the hook once with a made-up search on stdin and answers its question.
# Inputs: ``answer`` is written once the hook asks; a question that is not the one
#   sent gets ``REFUSAL`` instead.
# Returns: (asked, exit code, last 300 characters of stderr); the exit code is None
#   (and stderr "") when the hook outlived ``timeout`` and was killed.
# Side effects: Starts the hook process in a new session with a minimal environment;
#   writes the answer file atomically.
def _ask(argv: list[str], here: Path, sid: str, call: str, *, tool_name: str, id_key: str,
         answer: str, timeout: float, env: dict[str, str] | None = None
         ) -> tuple[bool, int | None, str]:
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", start_new_session=True,
                            env=subprocess_env({"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                                                **(env or {})}, harness_tools=False))
    asked = False
    try:
        try:
            proc.stdin.write(json.dumps({"session_id": sid, "tool_name": tool_name, id_key: call,
                                         "tool_input": {"query": "Haskap start check"}}))
            proc.stdin.close()
        except OSError:
            pass
        deadline = time.monotonic() + timeout
        ask, out = here / f"ask-{call}.json", here / f"answer-{call}"
        while time.monotonic() < deadline and proc.poll() is None and not asked:
            try:
                q = json.loads(ask.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                time.sleep(0.02)
                continue
            asked = q.get("tool_call_id") == call and q.get("tool_name") == tool_name
            tmp = out.with_suffix(".tmp")
            tmp.write_text(answer if asked else REFUSAL, encoding="utf-8")
            tmp.replace(out)
        rc = proc.wait(timeout=max(0.1, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        return asked, None, ""
    err = (proc.stderr.read() if proc.stderr else "") or ""
    return asked, rc, err.strip()[-300:]


# Checks the hook, run as ``command`` inside ``jail`` (the runtime's sandbox), with a
# yes question then a no question in a fresh session directory under ``gate_root``.
# Inputs: ``tool_name`` and ``id_key`` name the search and its call id as the
#   runtime does; ``env`` is what the runtime's environment adds that the hook depends on
#   (``cmd_env`` for the cmd form on Windows).
# Returns: "" when the hook followed both answers; otherwise the reason in plain words.
# Errors: Does not raise; any failure becomes the reason.
# Side effects: Starts the hook twice; removes its session directory afterwards.
def check(command: str, gate_root: Path, *, tool_name: str, id_key: str,
          jail: Callable[[list[str]], list[str]] | None = None,
          timeout: float = CHECK_SECONDS, env: dict[str, str] | None = None) -> str:
    argv = run_argv(command)
    if not argv:
        return "Haskap's search hook has no command"
    sid = PREFIX + uuid.uuid4().hex[:16]
    here = Path(gate_root) / sid
    try:
        file_lock.mkdir_private(here, parents=True, exist_ok=True)
        argv = jail(argv) if jail is not None else argv
        for call, answer, want in (("check-yes", "allow", 0), ("check-no", REFUSAL, 2)):
            asked, rc, err = _ask(argv, here, sid, call, tool_name=tool_name, id_key=id_key,
                                  answer=answer, timeout=timeout, env=env)
            if rc is None:
                return f"Haskap's search hook did not finish within {int(timeout)} s"
            if not asked:
                return ("Haskap's search hook did not start or did not ask (exit "
                        f"{rc}{': ' + err if err else ''})")
            if rc != want:
                return (f"Haskap's search hook answered {'yes' if want == 0 else 'no'} with exit "
                        f"{rc}, not {want}")
    except Exception as exc:  # noqa: BLE001 - any failure of the check: no search
        what = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, FileNotFoundError) and not exc.filename:
            what += f": {argv[0]}"          # (Windows does not name a program it cannot start)
        return f"Haskap's search hook could not be checked ({what})"[:300]
    finally:
        file_lock.rmtree(here, ignore_errors=True)
    return ""
