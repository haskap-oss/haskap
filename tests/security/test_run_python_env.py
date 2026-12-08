# tests/security/test_run_python_env.py
# Purpose: Checks that a Python package index URL carrying a password never reaches untrusted
#   code (harness.runtime.confine.untrusted_environment).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.runtime import confine


# confine.untrusted_environment drops a uv index URL that carries a password
# and keeps one that does not.
def test_an_index_url_carrying_a_password_never_reaches_untrusted_code():
    env = {"UV_DEFAULT_INDEX": "https://user:secret@mirror.example/simple", "PATH": "/bin"}
    assert "UV_DEFAULT_INDEX" not in confine.untrusted_environment(env)
    env["UV_DEFAULT_INDEX"] = "https://mirror.example/simple"
    assert confine.untrusted_environment(env)["UV_DEFAULT_INDEX"] == env["UV_DEFAULT_INDEX"]
