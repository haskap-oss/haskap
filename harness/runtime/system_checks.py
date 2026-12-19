# harness/runtime/system_checks.py
# Purpose: Run bounded owner-requested offline installation checks and the guarded test suite.
# Used by: harness.ui.server and tests/system/test_checks.py.
"""Owner-triggered offline checks with fixed commands and one bounded worker.

Nothing accepts a shell command, test path, environment or working directory
from the browser. The full suite retains its read guard and credential stripping.
Results are memory-only; raw test output is not exposed to the UI.
"""
from __future__ import annotations

import importlib.util
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_LOCK = threading.Lock()
_JOB: dict = {'state': 'idle'}
_PROCESS = None


def snapshot() -> dict:
    with _LOCK:
        job = dict(_JOB)
    job['suite_available'] = ((ROOT / 'dev/tools').is_dir()
                              and importlib.util.find_spec('pytest') is not None)
    return job


def command(kind: str) -> list[str]:
    if kind == 'quick':
        return [sys.executable, '-I', str(ROOT / 'tests/system/check_installation.py')]
    if kind == 'full':
        return [sys.executable, '-I', str(ROOT / 'scripts/run_tests.py'), '-n', '1', 'tests/', '-q']
    raise ValueError('Choose installation checks or the full test suite.')


# Sends ``sig`` to the job's own process group (it was started in a session of its own). Windows
# has no process groups and no signal but a process's end: there the job and what it started
# are ended (harness.runtime.switchgate.kill_tree, through the handle its Popen holds).
def _end_group(proc, sig: int) -> None:
    if sys.platform == 'win32':
        from harness.runtime import switchgate
        switchgate.kill_tree(proc, wait=5.0)
        return
    try:
        os.killpg(proc.pid, sig)
    except ProcessLookupError:
        pass


def _run(kind: str) -> None:
    global _PROCESS
    from harness.runtime.run_env import subprocess_env

    env = subprocess_env(cwd=ROOT)
    # A full suite must not fall back to reading a live installation's home.
    env['HASKAP_SANDBOX_TESTS'] = 'required'
    env.pop('HASKAP_LIVE_PROVIDER_TESTS', None)
    state, code, details = 'failed', None, []
    try:
        with tempfile.TemporaryFile() as output:
            with _LOCK:
                if _JOB.get('cancel_requested'):
                    state = 'cancelled'
                    return
                proc = subprocess.Popen(command(kind), cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                        stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
                _PROCESS = proc
            try:
                code = proc.wait(timeout=60 if kind == 'quick' else 1800)
                state = 'cancelled' if _JOB.get('cancel_requested') else 'passed' if code == 0 else 'failed'
            except subprocess.TimeoutExpired:
                # The suite runner gives its readguard children 60 seconds to
                # clean up. Keep that allowance, then end this job's own process
                # group rather than only its parent. Never signal by process name.
                _end_group(proc, signal.SIGTERM)
                try:
                    proc.wait(timeout=75)
                except subprocess.TimeoutExpired:
                    pass
                finally:
                    _end_group(proc, getattr(signal, 'SIGKILL', signal.SIGTERM))
                    proc.wait()
                state = 'timed_out'
            output.seek(0, 2)
            output.seek(max(0, output.tell() - 65536))
            text = output.read().decode('utf-8', errors='replace')
            # Only identifiers/counts from the runner: no captured credentials,
            # account information, assertions or provider responses leave it.
            for line in text.splitlines():
                identity = re.match(r'^(FAILED|ERROR) (tests/[A-Za-z0-9_/]+\.py(?:::[A-Za-z0-9_]+)*)', line)
                if identity:
                    details.append(identity.group(1) + ' ' + identity.group(2))
                elif re.fullmatch(r'(?:FAIL|ERROR): test_[A-Za-z0-9_]+ \([A-Za-z0-9_.]+\)', line):
                    details.append(line[:220])
                elif re.fullmatch(r'Ran \d+ tests? in [0-9.]+s', line):
                    details.append(line)
                elif re.fullmatch(r'(?:\d+ (?:passed|failed|skipped|errors?|warnings?|deselected|xfailed|xpassed)(?:, )?)+ in [0-9.]+s(?: \([0-9:]+\))?', line.strip('=').strip()):
                    details.append(line.strip('=').strip()[:220])
    except Exception:  # noqa: BLE001 - any failure to run the checks is reported as failed
        state = 'failed'
    finally:
        with _LOCK:
            _PROCESS = None
            _JOB.update(state=state, exit_code=code, finished=time.time(), details=details[-100:])


def cancel() -> None:
    """Request cleanup when the backend closes; never target unrelated processes."""
    with _LOCK:
        if _JOB.get('state') != 'running':
            return
        _JOB['cancel_requested'] = True
        proc = _PROCESS
    if proc is not None:
        _end_group(proc, signal.SIGTERM)


def start(kind: str) -> tuple[int, dict]:
    command(kind)  # Validate before changing state or starting a thread.
    if kind == 'full' and not snapshot()['suite_available']:
        return 409, {'error': 'The complete suite needs the optional developer package and pytest. Installation checks are available now.'}
    with _LOCK:
        if _JOB.get('state') == 'running':
            return 409, {'error': 'A system check is already running.'}
        _JOB.clear()
        _JOB.update(state='running', kind=kind, started=time.time(), details=[])
        threading.Thread(target=_run, args=(kind,), daemon=True).start()
    return 202, snapshot()
