# tests/support/recovery_world.py
# Purpose: Paused runs and their connections, for the tests of how a pause is recovered.
# Used by: tests/execution/test_paused_chain_recovery.py, tests/execution/test_pause_panel_ui.py,
#   tests/providers/test_limit_retry_ui.py.
# The runs are the demo scenarios' (tests/support/demo_scenarios.py): the production pipeline run on
# the stand-ins, with the pinned Claude Code as the GLM Coding Plan against
# tests/support/zai_coding_world.py and the Kimi Platform API against tests/support/kimi_standin.py,
# in a process of their own (`python -m tests.support.demo_scenarios`), whose records are then
# copied into the run directory a test serves. What a pause looks like now depends on the
# connections the person has, which a scenario's own process does not share with the test:
# `connections` saves them in the test's isolated state the way the page does, and `refused`
# records a key's refusal the way a run does, so the page and the recovery panel judge what a
# person would see. Nothing here reaches a provider.

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KEYS = {"glm-coding": "0123456789abcdef0123456789abcdef.CodingPlanStandIn",
        "kimi": "sk-kimi-platform-recovery-standin-0003",
        "openai": "sk-standin-accepted-key-0002", "anthropic": "sk-ant-standin-accepted-key-0001"}
# The API connection the scenarios' builder falls back to: its route and its name.
API_ROUTE, API_CONNECTION = "kimi", "Kimi Platform API"
RUN_IDS = {"chain-failed": "run-demo-failed", "chain-blocked": "run-demo-chain-blocked",
           "chain-exhausted": "run-demo-chain-exhausted", "chain-fallback": "run-demo-chain-fallback"}


# A demo scenario's run directory, run in a process of its own. Under the suite's run root it is run
# once for every test process of the run (shared under the root, guarded by a file lock; they read
# it, or copy it with `install`); otherwise it is left under `into`.
# Errors: AssertionError when the scenario process fails.
def scenario(kind: str, into: Path) -> Path:
    import fcntl
    import hashlib

    from tests.support import testroot

    root = testroot.current_root()
    if root is None:
        return _scenario(kind, into)
    lift = os.environ.get("HASKAP_POLICY_LIFT") or ""
    shared = Path(root) / "recovery-scenarios" / (
        kind + "-" + hashlib.sha256(lift.encode()).hexdigest()[:8])
    shared.parent.mkdir(exist_ok=True)
    with open(shared.parent / f".{shared.name}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        done = shared / "runs" / RUN_IDS[kind]
        if not (shared / ".done").exists():
            shutil.rmtree(shared, ignore_errors=True)
            _scenario(kind, shared)
            (shared / ".done").touch()
        return done


# Runs the scenario in a child process with a clean environment (no XDG_ or HASKAP_ variables but
# the toolchains, an isolated-toolchain root when given, a policy lift and the xdg layout).
# Returns: its run directory under `into`.
# Errors: AssertionError when the process fails.
def _scenario(kind: str, into: Path) -> Path:
    from tests.support.claude_fixture import _ROOT

    env = {k: v for k, v in os.environ.items() if not k.startswith(("XDG_", "HASKAP_"))}
    env["HASKAP_TOOLCHAINS"] = str(_ROOT)
    # A module's own lift of a restriction (tests/support/policy_lift.py) goes
    # with it; the scenario is local-only, where alone it is honoured.
    if os.environ.get("HASKAP_POLICY_LIFT"):
        env["HASKAP_POLICY_LIFT"] = os.environ["HASKAP_POLICY_LIFT"]
    if os.environ.get("HASKAP_TEST_ISOLATED_TOOLCHAINS"):
        env["HASKAP_TEST_ISOLATED_TOOLCHAINS"] = os.environ["HASKAP_TEST_ISOLATED_TOOLCHAINS"]
    env["HASKAP_LAYOUT"] = "xdg"           # never the checkout's own haskap-data (harness.paths)
    done = subprocess.run([sys.executable, "-m", "tests.support.demo_scenarios", kind, str(into)], cwd=ROOT,
                          env=env, capture_output=True, text=True, timeout=600, check=False)
    assert done.returncode == 0, done.stdout[-1500:] + done.stderr[-1500:]
    return into / "runs" / RUN_IDS[kind]


# Copies a scenario's run into the runs a server reads (a run is its directory).
# Returns: the copy.
def install(run_dir: Path, runs_root: Path, run_id: str | None = None) -> Path:
    dest = Path(runs_root) / (run_id or run_dir.name)
    shutil.copytree(run_dir, dest)
    return dest


# Connects these routes in the current (isolated) state, as the page saves a key, and records a
# refusal for each of `key_rejected` as a run does when the provider refused it. Only key routes
# (the APIs and the GLM Coding Plan); a plan sign-in is its own record.
def connections(*routes: str, key_rejected: tuple[str, ...] = ()) -> None:
    from harness.runtime import provider_keys

    for route in routes:
        provider_keys.save(route, KEYS[route])
    for route in key_rejected:
        refused(route)


# Records that the provider refused this route's key in a run: provider_keys.record_rejection for an
# API key, the account record (state "rejected") for the GLM Coding Plan.
def refused(route: str) -> None:
    if route == "glm-coding":
        from harness.subscription import glm_coding

        glm_coding.update_account(state="rejected")
    else:
        from harness.runtime import provider_keys

        provider_keys.record_rejection(route, "in a run")


# Records that the GLM Coding Plan reported a usage limit (with its reset time, when it gave one), as
# the broker keeps it.
# Errors: AssertionError for any other route.
def limited(route: str, reset_at: float | None) -> None:
    import time

    from harness.subscription import glm_coding

    assert route == "glm-coding"
    glm_coding.update_account(limit={"kind": "allowance_exhausted", "label": "usage limit",
                                     "at": time.time(), "reset_at": reset_at,
                                     "code": "zai_usage_limit"})
