# tests/installation/test_first_run.py
# Purpose: Checks what a new user needs on a first run: the setup entry point and
#   preflight's readiness block.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Each test covers one thing a person in a fresh clone must
# be told, or one step that must work when followed literally.

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------- make setup

# Checks that the Makefile's setup target runs ./setup.sh and does not repeat its
# install steps (tests/installation/test_fresh_install.py runs it in a clean clone).
def test_make_setup_is_setup_sh():
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    for target in ("setup:",):
        body = makefile[makefile.index("\n" + target):].split("\n\n", 1)[0]
        assert "./setup.sh" in body and "uv pip install" not in body, target


# Checks that setup.sh never reads $USER bare: it is unset under su, cron and
# `docker exec`, and `set -u` then stops the script before it starts Haskap.
def test_setup_sh_does_not_need_the_user_variable():
    import re

    text = (ROOT / "setup.sh").read_text(encoding="utf-8")
    assert not re.search(r'\$USER\b|\$\{USER\}', text)
