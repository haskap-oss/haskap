# tests/subscriptions/test_launcher_env.py
# Purpose: Checks that the runtime launcher strips credentials from its child's
#   environment, whether the base is given or taken from this process.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
import sys

from harness.subscription import launcher

PRINT = "import json, os; print(json.dumps(dict(os.environ)))"


# Starts a Python child through launcher.spawn with the given keyword arguments and
# returns the environment it printed, as a dict.
def _env_of(**kw) -> dict:
    import json

    p = launcher.spawn([sys.executable, "-c", PRINT], stdout=subprocess.PIPE, text=True, **kw)
    out, _ = p.communicate(timeout=30)
    return json.loads(out)


# Checks that credential variables in base_env are removed and plain variables are kept.
def test_a_credential_in_the_base_never_reaches_the_runtime():
    got = _env_of(base_env={"PATH": "/usr/bin:/bin", "HOME": "/tmp",
                            "ANTHROPIC_API_KEY": "sk-made-up", "SOME_API_KEY": "made-up",
                            "PLAIN": "kept"})
    assert "ANTHROPIC_API_KEY" not in got and "SOME_API_KEY" not in got
    assert got.get("PLAIN") == "kept"


# Checks that with base_env=None this process's own credential variables do not reach
# the child.
def test_this_process_s_credentials_are_stripped_when_no_base_is_given(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-made-up")
    assert "OPENAI_API_KEY" not in _env_of(base_env=None)
