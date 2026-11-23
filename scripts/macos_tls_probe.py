#!/usr/bin/env python3
# scripts/macos_tls_probe.py
# Purpose: On a real Mac, check that the pinned Codex's connection works inside its own
#   Seatbelt policy (harness.subscription.native_codex.app_server_policy) with the CA bundle
#   it is given (native_codex.TLS_ENVIRONMENT), and show why that bundle is needed. Each
#   line is one program run under the exact policy, to chatgpt.com, with no credentials:
#   - the readiness control (native_codex.tls_control's handshake; nothing sent after it);
#   - /usr/bin/curl, LibreSSL, --cacert the bundle (a HEAD request): expected PASS;
#   - /usr/bin/curl, Secure Transport (CURL_SSL_BACKEND=secure-transport): expected FAIL,
#     since the policy withholds trustd and SecurityServer (the bug's cause);
#   - the pinned Codex's own client (``codex doctor --json`` in an empty CODEX_HOME: one
#     unauthenticated HEAD to chatgpt.com/backend-api/codex/responses) with the bundle:
#     expected PASS; and without it (Security.framework): expected FAIL.
#   Everything runs in one temporary folder, removed afterwards. Prints PASS or FAIL per
#   line and whether each was the expected outcome; exits 0 when every line was.
# Used by: a person on a Mac: python3 scripts/macos_tls_probe.py

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

HOST = "chatgpt.com"
CURL = "/usr/bin/curl"


def run(policy: str, argv: list[str], env: dict[str, str], cwd: Path,
        timeout: int = 60) -> subprocess.CompletedProcess:
    from harness.runtime import macos_seatbelt
    from harness.runtime.run_env import subprocess_env

    clean = subprocess_env(env, harness_tools=False)
    return subprocess.run([macos_seatbelt.SANDBOX_EXEC, "-p", policy, *argv], env=clean, cwd=cwd,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=timeout, check=False)


def curl(policy, home, work, *, secure_transport: bool) -> tuple[bool, str]:
    from harness.subscription import native_codex

    env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
    argv = [CURL, "-sS", "-I", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "20"]
    if secure_transport:
        env["CURL_SSL_BACKEND"] = "secure-transport"
    else:
        argv += ["--cacert", native_codex.TLS_CA_FILE]
    p = run(policy, [*argv, f"https://{HOST}/"], env, work)
    return p.returncode == 0, (f"HTTP {p.stdout.strip()}" if p.returncode == 0
                               else (p.stderr.strip().splitlines() or [f"exit {p.returncode}"])[-1])


def codex(policy, home, work, binary: Path, *, bundle: bool) -> tuple[bool, str]:
    from harness.subscription import native_codex

    for child in home.iterdir():
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "CODEX_HOME": str(home), "LANG": "C"}
    if bundle:
        env = native_codex.tls_environment(env)
    p = run(policy, [str(binary), "doctor", "--json"], env, work, timeout=120)
    try:
        report = json.loads(p.stdout)
        check = report["checks"]["network.provider_reachability"]
    except (ValueError, KeyError, TypeError):
        return False, f"no doctor report (exit {p.returncode})"
    details = check.get("details") or {}
    said = "; ".join(f"{k}: {v}" for k, v in details.items() if "URL" in k or "inference" in k)
    return check.get("status") == "ok", said or str(check.get("summary") or "")


def main() -> int:
    if sys.platform != "darwin":
        print("This probe runs on a Mac only (sandbox-exec, Security.framework).")
        return 2
    from harness.subscription import native_codex

    found = native_codex.find()
    place = Path(tempfile.mkdtemp(prefix="haskap-tls-probe-")).resolve()
    rows = []
    try:
        home, work = place / "home", place / "work"
        home.mkdir(mode=0o700)
        work.mkdir(mode=0o700)
        policy = native_codex.app_server_policy(home=home, workdir=work,
                                                binary=found["binary"] if found else None)
        result = native_codex._run_tls_control(native_codex.TLS_CONTROL_HOST,
                                               native_codex.TLS_CONTROL_PORT)
        why = native_codex.tls_reason(result)
        rows.append(("readiness control: TLS handshake, CA bundle", True, not why,
                     why or f"{(result or {}).get('version', '')} to {HOST}"))
        rows.append(("curl LibreSSL --cacert bundle", True,
                     *curl(policy, home, work, secure_transport=False)))
        rows.append(("curl Secure Transport (trust daemons withheld)", False,
                     *curl(policy, home, work, secure_transport=True)))
        if found is None:
            rows.append((f"pinned Codex {native_codex.VERSION}", True, False,
                         "not installed (install it from Model providers)"))
        else:
            rows.append((f"Codex {native_codex.VERSION} with the CA bundle", True,
                         *codex(policy, home, work, found["binary"], bundle=True)))
            rows.append((f"Codex {native_codex.VERSION} without it (Security.framework)", False,
                         *codex(policy, home, work, found["binary"], bundle=False)))
    finally:
        shutil.rmtree(place, ignore_errors=True)
    all_expected = True
    for name, want, ok, said in rows:
        expected = ok == want
        all_expected &= expected
        print(f"{'PASS' if ok else 'FAIL'}  {name}"
              + ("" if expected else "  [UNEXPECTED]") + (f"  ({said})" if said else ""))
    print("All as expected." if all_expected else "Some results were not as expected.")
    return 0 if all_expected else 1


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
