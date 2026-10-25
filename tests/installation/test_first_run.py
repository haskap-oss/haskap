# tests/installation/test_first_run.py
# Purpose: Checks what a new user needs on a first run: the setup entry point,
#   preflight's readiness block and the README's first screen.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each test covers one thing a person following the README in a fresh clone must
# be told, or one step that must work when followed literally.

from __future__ import annotations

import contextlib
import io
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# Autouse fixture (per test): disables the CLI's sandbox re-entry so preflight runs
# in this process, where the monkeypatches apply. The sandboxed path is checked in
# tests/security/test_boundaries.py.
@pytest.fixture(autouse=True)
def _in_process(monkeypatch):
    from harness import cli
    monkeypatch.setattr(cli, "_enter_sandbox", lambda *a, **k: None)


# ---------------------------------------------------- make setup

# Checks that the Makefile's setup target runs ./setup.sh and does not repeat its
# install steps (tests/installation/test_fresh_install.py runs it in a clean clone).
def test_make_setup_is_setup_sh():
    makefile = (ROOT / "Makefile").read_text()
    for target in ("setup:",):
        body = makefile[makefile.index("\n" + target):].split("\n\n", 1)[0]
        assert "./setup.sh" in body and "uv pip install" not in body, target


# ------------------------------------------ preflight says what to do

# Runs `harness preflight` in process against a small git repository with the two
# API keys set or removed, and the credential store emptied.
# Returns: (captured stdout, exit code).
def _preflight(monkeypatch, tmp_path, *, keys: bool) -> tuple[str, int]:
    from harness import cli

    repo = tmp_path / "target"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    for args in (["init", "-q", "."], ["config", "user.email", "t@t.t"],
                 ["config", "user.name", "t"], ["add", "-A"], ["commit", "-qm", "base"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)

    from harness.runtime import credentials
    monkeypatch.setattr(credentials, "_SECRETS", {})
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        if keys:
            monkeypatch.setenv(name, "not-a-real-key-but-present")
        else:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(ROOT)

    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli.main(["--repo", str(repo), "--test-command",
                         "python -m pytest -q", "preflight"])
    return out.getvalue(), code


# Wraps cli._print_readiness to capture the readiness checks preflight prints.
# Returns: a dict filled at print time with "checks" (by name) and "ok".
def _readiness(monkeypatch) -> dict:
    from harness import cli

    seen: dict = {}
    real = cli._print_readiness

    # Records the checks and the result, then prints them with the real printer.
    def keep(checks, ok, **kw):
        seen.update(checks={c.name: c for c in checks}, ok=ok)
        return real(checks, ok, **kw)

    monkeypatch.setattr(cli, "_print_readiness", keep)
    return seen


# Checks that without keys preflight exits 1 and ends with a READINESS block that
# names each missing key with an action and comes before PREFLIGHT FAILED.
def test_preflight_ends_with_a_readiness_block_that_names_every_gap(
        monkeypatch, tmp_path):
    seen = _readiness(monkeypatch)
    text, code = _preflight(monkeypatch, tmp_path, keys=False)
    assert code == 1
    block = text[text.index("READINESS"):]
    checks = seen["checks"]
    assert seen["ok"] is False
    assert checks["ANTHROPIC_API_KEY"].status == checks["OPENAI_API_KEY"].status == "missing"
    assert checks["ANTHROPIC_API_KEY"].action and checks["OPENAI_API_KEY"].action
    assert "ANTHROPIC_API_KEY" in block and "OPENAI_API_KEY" in block
    assert "->" in block, "a missing item carries no action"
    assert re.search(r"NOT READY: \d+ thing", block)
    assert block.index("READINESS") < block.index("PREFLIGHT FAILED"), (
        "the readiness block is not the last thing on screen")


# Checks that with keys preflight exits 0, names ./setup.sh as the next step and
# does not claim the providers answer (that check is not billed).
def test_preflight_says_ready_and_what_to_run_next(monkeypatch, tmp_path):
    seen = _readiness(monkeypatch)
    text, code = _preflight(monkeypatch, tmp_path, keys=True)
    assert code == 0, text[-800:]
    block = text[text.index("READINESS"):]
    checks = seen["checks"]
    assert seen["ok"] is True
    assert checks["ANTHROPIC_API_KEY"].status == checks["target repository"].status == "ok"
    assert "./setup.sh" in block, "the next step is the UI, where a first task is described"
    # Keys present is not keys working; said, with the check that is not billed.
    assert checks["providers answer"].status != "ok" and "not billed" in block


# Checks that preflight without a repository warns, with an action naming REPO=,
# because no repository does not mean the current directory.
def test_preflight_warns_that_no_repo_means_a_new_project(monkeypatch, tmp_path):
    from harness import cli

    seen = _readiness(monkeypatch)
    monkeypatch.chdir(ROOT)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cli.main(["preflight"])
    target = seen["checks"]["target repository"]
    assert target.status == "warn" and "REPO=" in target.action, target


# ------------------------------------------------------- the first screen

# Checks that the README names setup, the demo, the UI and preflight commands and
# that every relative link it has exists.
def test_the_readme_names_the_supported_commands_and_its_links_resolve():
    import re

    readme = (ROOT / "README.md").read_text()
    for cmd in ("./setup.sh", "make demo", "make ui", "make preflight"):
        assert cmd in readme, cmd
    links = re.findall(r"\]\(([^)#:]+)(?:#[^)]*)?\)", readme)
    assert "docs/providers.md" in links and "docs/access.md" in links
    for rel in links:
        assert (ROOT / rel).exists(), rel


# Checks that the README's first 15 lines say nothing is merged and that work is
# done on copies of the repository.
def test_the_first_screen_says_nothing_merges_and_nothing_is_touched():
    head = "\n".join((ROOT / "README.md").read_text().splitlines()[:15])
    assert "nothing is merged" in head
    assert "copies of the repository" in head


