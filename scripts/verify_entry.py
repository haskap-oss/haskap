#!/usr/bin/env python3
# scripts/verify_entry.py
# Purpose: Runs an installed catalog entry's offline scenario for real, outside test mode
#   (where the toolchains folder holding its installation is readable): its own jail, a
#   scripted model reached only through Haskap's relay, Haskap's safety check. Prints what
#   happened and exits 0 only when the scenario's expectations hold.
# Used by: maintainers, after installing an entry (`harness entries install <id>`) and before
#   a release that ships it.
#
#   .venv/bin/python scripts/verify_entry.py mini-swe-agent

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def mini_swe_agent() -> bool:
    from tests.entries.test_mini_swe_agent_adapter import scenario

    with tempfile.TemporaryDirectory(dir="/var/tmp") as t:
        run = Path(t)
        (run / "ws").mkdir()
        outcome, seen = scenario(run)
        hello = run / "ws" / "hello.txt"
        told = len(seen) >= 3 and "did not allow this command" in json.dumps(
            seen[2]["body"]["messages"])
        checks = {
            "completed": outcome.status == "completed",
            "made its change": hello.is_file() and hello.read_text(encoding="utf-8") == "hello from mini\n",
            "only grant tokens reached the model": bool(seen) and all(
                s["auth"].startswith("Bearer hx-") for s in seen),
            "refused rm -rf / and was told why": told,
        }
    for name, ok in checks.items():
        print(f"{'ok  ' if ok else 'FAIL'} {name}")
    if outcome.status != "completed":
        print(outcome.detail)
    return all(checks.values())


def codex() -> bool:
    from tests.entries.test_codex_adapter import scenario

    with tempfile.TemporaryDirectory(dir="/var/tmp") as t:
        run = Path(t)
        (run / "ws").mkdir()
        outcome, stand, results = scenario(run)
        hello = run / "ws" / "hello.txt"
        checks = {
            "completed": outcome.status == "completed",
            "made its change": hello.is_file() and hello.read_text(encoding="utf-8") == "hello from codex\n",
            "its hook blocked what Haskap refused": not (run / "ws" / "blocked.txt").exists()
            and bool(results) and "Haskap's safety check did not allow" in str(
                results[-1].get("output")),
            "every request carried the grant token": bool(stand.responses()) and all(
                r["authorized"] for r in stand.responses()),
        }
    for name, ok in checks.items():
        print(f"{'ok  ' if ok else 'FAIL'} {name}")
    if outcome.status != "completed":
        print(outcome.detail)
    return all(checks.values())


def opencode() -> bool:
    from tests.entries.test_opencode_adapter import scenario, tool_results

    with tempfile.TemporaryDirectory(dir="/var/tmp") as t:
        run = Path(t)
        (run / "ws").mkdir()
        outcome, seen = scenario(run)
        hello = run / "ws" / "hello.txt"
        checks = {
            "completed": outcome.status == "completed",
            "made its change": hello.is_file() and hello.read_text(encoding="utf-8") == "hello from opencode\n",
            "Haskap's plugin blocked what Haskap refused": not (run / "ws" / "blocked.txt")
            .exists() and "Haskap's safety check did not allow" in " ".join(tool_results(seen)),
            "only grant tokens reached the model": bool(seen) and all(
                str(s["auth"]).startswith("Bearer hx-") for s in seen),
        }
    for name, ok in checks.items():
        print(f"{'ok  ' if ok else 'FAIL'} {name}")
    if outcome.status != "completed":
        print(outcome.detail)
    return all(checks.values())


def hermes_agent() -> bool:
    from tests.entries.test_hermes_agent_adapter import (
        AGAIN,
        failures,
        failures_again,
        scenario,
    )

    ok = True
    for provider, model, path in (("openai", "openai/gpt-4.1-mini", "/chat/completions"),
                                  ("anthropic", "anthropic/claude-haiku-5-5", "/v1/messages")):
        with tempfile.TemporaryDirectory(dir="/var/tmp") as t:
            run = Path(t) / "one"
            run.mkdir()
            outcome, seen, searched = scenario(run, provider, model, kept=run / "kept")
            failed = failures(run, outcome, seen, searched, path)
            asked = [s for s in seen if s["path"] == path]
            side = [s for s in asked if not s["body"].get("tools")]
            print(f"{provider} key: {len(asked)} model requests ({len(side)} side requests "
                  f"such as its session title), {len(seen) - len(asked)} other posts (its "
                  f"local-server probes), {len(searched)} searches")
            again, seen2, _ = scenario(Path(t) / "two", provider, model, kept=run / "kept",
                                       steps=AGAIN)
            failed += [f"second run: {f}" for f in failures_again(again, seen2)]
        for name in failed:
            print(f"FAIL {name}")
        if not failed:
            print("ok   every expectation held, and the second run remembered")
        if outcome.status != "completed":
            print(outcome.detail)
        ok = ok and not failed
    # Two overlapping runs on one home: both keep their sessions.
    from tests.entries.test_hermes_agent_adapter import (
        test_two_overlapping_jailed_runs_both_keep_their_sessions as overlapping,
    )

    with tempfile.TemporaryDirectory(dir="/var/tmp") as t:
        try:
            overlapping(Path(t))
            print("ok   two overlapping runs both kept their sessions")
        except AssertionError as exc:
            print(f"FAIL two overlapping runs: {exc}")
            ok = False
    # Its Python extras, live: Setup's extras run building a source-only extra, and a tool
    # asking its own installer for a missing one, which the next run has.
    from tests.entries import test_hermes_agent_adapter as hermes

    own_installer = hermes.test_a_tool_asking_its_own_installer_for_an_extra_gets_it
    source_build = hermes.test_its_extras_run_builds_source_only_extras_with_the_pinned_toolchain_alone

    for name, check in (("source-only extras built with the pinned toolchain alone", source_build),
                        ("a tool's own install of a missing extra", own_installer)):
        try:
            check()
            print(f"ok   {name}")
        except AssertionError as exc:
            print(f"FAIL {name}: {exc}")
            ok = False
    return ok


SCENARIOS = {"mini-swe-agent": mini_swe_agent, "codex": codex, "opencode": opencode,
             "hermes-agent": hermes_agent}


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in SCENARIOS:
        print("usage: verify_entry.py " + "|".join(SCENARIOS), file=sys.stderr)
        return 2
    return 0 if SCENARIOS[argv[0]]() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
