# tests/support/copilot_fixture.py
# Purpose: GitHub Copilot for the tests: a stand-in GitHub account and the stand-in GitHub Copilot
#   CLI (tests/support/copilot_standin.py), run by Haskap's own copilot_cli, copilot_signin and
#   copilot_runtime in their sandbox, in a local-only process.
# Used by: tests/subscriptions/test_copilot.py, tests/entries/test_copilot_entries.py.
# The `copilot` fixture writes the account the stand-in serves (``world``), gives its switches
# (``approve``, ``deny``, ``ignore-deny``) and signs in as a person does (``sign_in``). Nothing
# leaves this machine: the stand-in names a loopback sign-in page, and every process it starts
# runs in the CLI's own sandbox. The fixture fails the test when a process Haskap started is
# still running at its end.

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

STANDIN = Path(__file__).resolve().with_name("copilot_standin.py")
USER = {"login": "octocat", "host": "https://github.com", "copilot_plan": "individual",
        "access_type_sku": "monthly_subscriber_quota", "token_based_billing": False,
        "quota_reset_date_utc": "2026-12-01T00:00:00.000Z"}


# Returns: The processes that run the stand-in (zombies left out); with ``world``, only those
#   serving that world file (its path is in their environment, HASKAP_COPILOT_STANDIN_WORLD), so a
#   test counts its own and never another test's running beside it (run_tests.py's workers).
def descendants(world: Path | None = None) -> set[int]:
    if sys.platform == "win32":
        # No /proc, and no other process's environment to read: this test process's own
        # descendants that run the stand-in (each worker's tests are its own descendants), which
        # serve the world this process names to them.
        import os

        from tests.support.procs import started_here

        if world is not None and os.environ.get("HASKAP_COPILOT_STANDIN_WORLD") != str(world):
            return set()
        return {pid for pid, argv in started_here().items()
                if "copilot_standin.py" in " ".join(argv)}
    mark = f"HASKAP_COPILOT_STANDIN_WORLD={world}".encode() if world is not None else None
    out = set()
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            cmd = (p / "cmdline").read_bytes()
            stat = (p / "stat").read_text(encoding="utf-8", errors="replace")
            if b"copilot_standin.py" not in cmd or ") Z " in stat:
                continue
            if mark is not None and mark not in (p / "environ").read_bytes().split(b"\0"):
                continue
        except OSError:
            continue
        out.add(int(p.name))
    return out


class Copilot:
    def __init__(self, root: Path):
        self.root = root
        self.switches = root / "switches"
        self.switches.mkdir(parents=True, exist_ok=True)
        self.path = root / "world.json"
        self.world()

    # Writes what the stand-in serves: the account (``user`` merged over USER), its models and
    # its quota (None: the stand-in's own).
    def world(self, user: dict | None = None, models: list | None = None,
              quota: dict | None = None) -> None:
        doc = {"user": {**USER, **(user or {})}}
        if models is not None:
            doc["models"] = models
        if quota is not None:
            doc["quota"] = quota
        self.path.write_text(json.dumps(doc), encoding="utf-8")

    def switch(self, name: str, on: bool = True) -> None:
        p = self.switches / name
        if on:
            p.write_text("1", encoding="utf-8")
        else:
            p.unlink(missing_ok=True)

    # Signs in as a person does: Sign in with GitHub, then the code entered on GitHub's page.
    # Returns: The authenticated view.
    def sign_in(self) -> dict:
        from harness.subscription import copilot_signin

        view = copilot_signin.start()
        assert view["status"] == "pending", view
        assert view["user_code"] == "WXYZ-1234"
        self.switch("approve")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            out = copilot_signin.poll(view["id"])
            if out["status"] != "pending":
                assert out["status"] == "authenticated", out
                return out
            time.sleep(0.05)
        raise AssertionError("the sign-in did not finish")

    # Returns: Each -p turn the stand-in ran in session ``sid``: {"args", "agent", "prompt"}.
    def turns(self, sid: str) -> list[dict]:
        from harness.subscription import copilot_cli

        f = copilot_cli.config_home() / "session-state" / sid / "turns.jsonl"
        return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.is_file() else []


# Fixture (function scope): the stand-in GitHub Copilot CLI and account, in local-only mode.
@pytest.fixture
def copilot(monkeypatch):
    from harness.subscription import copilot_cli, copilot_signin

    monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
    monkeypatch.setenv(copilot_cli.STANDIN_ENV, str(STANDIN))
    root = copilot_cli.copilot_home() / "standin"
    root.mkdir(parents=True, exist_ok=True)
    world = root / "world.json"
    before = descendants(world)
    monkeypatch.setenv("HASKAP_COPILOT_STANDIN_WORLD", str(root / "world.json"))
    monkeypatch.setenv("HASKAP_COPILOT_STANDIN_SWITCHES", str(root / "switches"))
    copilot_signin._attempt.clear()
    c = Copilot(root)
    try:
        yield c
    finally:
        with copilot_signin._lock:
            for aid in list(copilot_signin._proc):
                copilot_signin._kill(aid)
            copilot_signin._attempt.clear()
        deadline = time.monotonic() + 10
        while descendants(world) - before and time.monotonic() < deadline:
            time.sleep(0.05)
        left = descendants(world) - before
        assert not left, f"processes left running: {sorted(left)}"


# Returns: Every file under ``root`` that holds ``text`` (for "no token is kept" checks).
def files_holding(root: Path, text: str) -> list[str]:
    out = []
    for p in Path(root).rglob("*"):
        try:
            if p.is_file() and text in p.read_text(errors="replace", encoding="utf-8"):
                out.append(str(p))
        except OSError:
            continue
    return out

