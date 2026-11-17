# tests/installation/test_first_run.py
# Purpose: Checks what a new user needs on a first run: the setup entry point,
#   preflight's readiness block and the README's first screen.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each test covers one thing a person following the README in a fresh clone must
# be told, or one step that must work when followed literally.

from __future__ import annotations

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


# ------------------------------------------------------- the first screen

# Checks that the README names setup, the demo, the UI and the sandbox check commands (the
# loop's `make preflight` and `make demo` went with it, M13 S5) and that every relative link
# it has exists.
def test_the_readme_names_the_supported_commands_and_its_links_resolve():
    import re

    readme = (ROOT / "README.md").read_text()
    for cmd in ("./setup.sh", "make demo-empty", "make ui", "make sandbox-check"):
        assert cmd in readme, cmd
    for gone in ("make preflight", "make run", "make spec", "make metrics", "make weekly"):
        assert gone not in readme, gone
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


