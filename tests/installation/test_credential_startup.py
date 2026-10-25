# tests/installation/test_credential_startup.py
# Purpose: Checks that CLI startup never prints a credential value and that the
#   credential store is not imported from the `python -m harness.cli` entry module.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# What git does with .env files: a property of the repository, so only in a
# git checkout (an unpacked release archive has no repository).
_in_git = pytest.mark.skipif(
    subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=ROOT,
                   capture_output=True, check=False).returncode != 0,
    reason="not a git checkout (an unpacked release archive)")


# Checks that git ignores .env, .env.production and .env.local in this checkout.
@_in_git
def test_dotenv_file_is_gitignored():
    for name in (".env", ".env.production", ".env.local"):
        proc = subprocess.run(
            ["git", "check-ignore", name], cwd=ROOT, capture_output=True, check=False
        )
        assert proc.returncode == 0, f"{name} is not gitignored"


# Checks that `harness.cli preflight` reports key names only: none of the three
# planted key values appears in its output.
def test_preflight_never_prints_a_key_value(tmp_path):
    env = dict(
        os.environ,
        OPENHANDS_SUPPRESS_BANNER="1",
        ANTHROPIC_API_KEY="sk-secret-anthropic-value",
        OPENAI_API_KEY="sk-secret-openai-value",
        GEMINI_API_KEY="sk-secret-gemini-value",
    )
    proc = subprocess.run(
        [sys.executable, "-m", "harness.cli", "--config",
         "config/example-scratch.yaml", "preflight"],
        cwd=ROOT, capture_output=True, text=True, env=env, check=False,
    )
    combined = proc.stdout + proc.stderr
    for secret in ("secret-anthropic-value", "secret-openai-value",
                   "secret-gemini-value"):
        assert secret not in combined
    assert "API keys: all present" in combined


# Checks that assert_no_phone_home raises RuntimeError when AUTOMATION_CALLBACK_URL
# is set (the SDK would POST run metadata to it on workspace exit).
def test_the_automation_callback_egress_path_is_refused():
    from harness.record.observability import assert_no_phone_home

    with pytest.raises(RuntimeError):
        assert_no_phone_home({"AUTOMATION_CALLBACK_URL": "https://example.invalid/cb"})


# Checks the source of harness/ for `from harness.cli import` of _SECRETS,
# secret_for or harden_environment.
# `python -m harness.cli` runs the module as __main__, so an importer of
# harness.cli gets a second module object whose store is never filled. Both copies
# look fine at runtime, so the check reads the source.
def test_nothing_imports_the_store_from_the_cli_module():
    import ast

    offenders = []
    for path in sorted((ROOT / "harness").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "harness.cli":
                names = {a.name for a in node.names}
                leaked = names & {"_SECRETS", "secret_for", "harden_environment"}
                if leaked:
                    offenders.append(f"{path.name}: {sorted(leaked)}")
    assert not offenders, (
        "these import the credential store from the -m entrypoint, so they read "
        f"a different dict than the one it populates: {offenders}"
    )
