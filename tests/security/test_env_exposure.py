# tests/security/test_env_exposure.py
# Purpose: Checks which environment variables reach the run sandbox, the
#   agents' processes and the provider runtimes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Canaries under the names that carry credentials or lead to them (tokens such
# as GITHUB_TOKEN, NPM_TOKEN, HF_TOKEN, VAULT_TOKEN; cloud keys AWS_*, AZURE_*;
# *_API_KEY; KUBECONFIG; an SSH agent and the session bus; an index URL with a
# password; every provider credential name) are exported where Haskap starts.
# None reaches:
# - the run sandbox's own process (sandbox.without_secrets, by the shape of
#   the name), unless the supervisor hands it over by name;
# - an agent's terminal or the documentation runner (confine.PASSED_ENV, an
#   allow-list), even when the variables are in the orchestrator's own
#   environment inside the sandbox;
# - another process's /proc/<pid>/environ, read from an agent's terminal
#   (Landlock keeps it from processes outside its domain);
# - the provider runtimes (Claude Code, Codex, Kimi Code), each given a minimal
#   environment of its own.

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from harness.runtime import confine, credentials, sandbox

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                reason=f"no sandbox here: {WHY or 'Landlock ABI below 6'}")

CANARIES = {
    "GITHUB_TOKEN": "canary-gh-1", "GH_TOKEN": "canary-gh-2", "NPM_TOKEN": "canary-npm",
    "HF_TOKEN": "canary-hf", "VAULT_TOKEN": "canary-vault", "AWS_ACCESS_KEY_ID": "canary-aws-1",
    "AWS_SECRET_ACCESS_KEY": "canary-aws-2", "AWS_SESSION_TOKEN": "canary-aws-3",
    "AZURE_CLIENT_SECRET": "canary-azure", "OPENAI_API_KEY": "canary-openai",
    "ANTHROPIC_API_KEY": "canary-anthropic", "SOME_SERVICE_API_KEY": "canary-svc",
    "DATABASE_PASSWORD": "canary-db", "KUBECONFIG": "/tmp/canary-kubeconfig",
    "SSH_AUTH_SOCK": "/tmp/canary-ssh-agent", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/canary-bus",
    "GOOGLE_APPLICATION_CREDENTIALS": "/tmp/canary-gcp.json", "DOCKER_HOST": "unix:///tmp/canary-docker",
    "PIP_INDEX_URL": "https://user:canary-pip@mirror.example/simple",
    "UNRELATED_CUSTOM_VALUE": "canary-custom",
    # Every provider credential Haskap knows (the GLM keys and Kimi's among them).
    **{name: f"canary-{name.lower()}" for name in credentials.PROVIDER_NAMES},
}
# Kept: what running programs need, and Haskap's own settings.
KEPT = {"LANG": "C.UTF-8", "HASKAP_TEST_SETTING": "kept-setting", "MAX_OUTPUT_TOKENS": "1000",
        "GIT_AUTHOR_NAME": "Test Author"}
GRANTED = "granted-canary-7f3a"

PROBE = r"""
import json, os, subprocess, sys
from pathlib import Path
args = json.loads(sys.argv[1])
work, scratch = Path(args["work"]), Path(args["scratch"])
out = {"top": {k: os.environ.get(k) for k in [*args["canaries"], *args["kept"], "HASKAP_TEST_GRANTED"]}}
# As if exported into the orchestrator's own environment inside the sandbox.
os.environ.update(args["canaries"])
from harness.agents.confined_tools import CONFINED_SHELL, terminal_env
from harness.specialists import doc_examples
script = ("env > env_terminal.txt; "
          "for f in /proc/[0-9]*/environ; do cat $f 2>/dev/null | tr '\\0' '\\n'; echo; done > proc_env.txt")
env = {**os.environ, **terminal_env([work], scratch)}
subprocess.run([str(CONFINED_SHELL), "-c", script], env=env, cwd=work, check=False, timeout=120)
doc_examples._runner("env > env_docs.txt", work, 120)
for name in ("env_terminal", "proc_env", "env_docs"):
    out[name] = (work / f"{name}.txt").read_text()
(Path(args["report"])).write_text(json.dumps(out))
"""


# Boundary: the run sandbox's entry, the terminal and documentation runner
# allow-list, and /proc/<pid>/environ. The PROBE program in a supervised sandbox
# reports its own environment, then exports the canaries and runs `env` and a
# read of every /proc/*/environ from the confined shell and the documentation
# runner: no canary may appear anywhere, the kept settings and the key handed
# over by name reach the sandbox's process, and the terminal sees only
# allow-listed names.
def test_no_secret_reaches_the_run_its_agents_or_another_process(monkeypatch, tmp_path):
    for k, v in {**CANARIES, **KEPT}.items():
        monkeypatch.setenv(k, v)
    work, scratch = tmp_path / "work", tmp_path / "scratch"
    work.mkdir()
    scratch.mkdir()
    b = sandbox.Binds()
    b.add_ro(sandbox.HARNESS_ROOT)
    sandbox.add_interpreter(b)
    b.add_rw(tmp_path)
    report = tmp_path / "report.json"
    args = {"work": str(work), "scratch": str(scratch), "report": str(report),
            "canaries": CANARIES, "kept": list(KEPT)}
    code = sandbox.run_supervised([sys.executable, "-c", PROBE, json.dumps(args)], b, cwd=work,
                                  env_extra={"HASKAP_TEST_GRANTED": GRANTED})
    assert code == 0
    out = json.loads(report.read_text())
    # The run's own process: no secret by name, its settings kept, a key handed over by name.
    # (A name that says nothing of a secret passes there: the orchestrator is
    # Haskap's own code; the allow-lists below stop it.)
    top = out["top"]
    secrets = [k for k in CANARIES if k != "UNRELATED_CUSTOM_VALUE"]
    assert [k for k in secrets if top.get(k)] == [], [k for k in secrets if top.get(k)]
    assert all(top[k] == v for k, v in KEPT.items()), top
    assert top["HASKAP_TEST_GRANTED"] == GRANTED
    # The agents' terminal and the documentation runner: the allow-list, though
    # the orchestrator had them all.
    for where in ("env_terminal", "env_docs"):
        seen = dict(line.split("=", 1) for line in out[where].splitlines() if "=" in line)
        assert not set(CANARIES) & set(seen), (where, sorted(set(CANARIES) & set(seen)))
        assert not [v for v in CANARIES.values() if v in out[where]], where
        shell = {"_", "PWD", "OLDPWD", "SHLVL",       # what the shell sets itself
                 "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",  # the run's non-secret local proxy
                 "http_proxy", "https_proxy", "no_proxy"}
        if where == "env_docs":                        # the runner's own scratch places
            import re

            from harness.specialists.doc_examples import SCRATCH_PLACES
            shell |= set(re.findall(r"([A-Z_]+)=", SCRATCH_PLACES))
        extra = set(seen) - confine.PASSED_ENV - shell - {k for k in seen if k.startswith("LC_")}
        assert not extra, (where, sorted(extra))
    # Another process's environment (the orchestrator's, with the key handed
    # to it and the canaries it took in) is not readable from the terminal.
    assert GRANTED not in out["proc_env"]
    assert not [v for v in CANARIES.values() if v in out["proc_env"]]


# Boundary: the provider runtimes' environments. With every canary exported, the
# environments built for Claude Code, Codex and Kimi Code contain none of their
# names or values.
def test_no_secret_reaches_a_provider_runtime(monkeypatch, tmp_path):
    from harness.subscription import claude_code, codex_runtime, kimi_server

    for k, v in {**CANARIES, **KEPT}.items():
        monkeypatch.setenv(k, v)
    envs = {"claude": claude_code.env(), "codex": codex_runtime._base_env(tmp_path / "codex"),
            "kimi": kimi_server._env(tmp_path / "kimi")}
    for name, env in envs.items():
        assert not set(CANARIES) & set(env), (name, sorted(set(CANARIES) & set(env)))
        assert not [v for v in CANARIES.values() if v in json.dumps(env)], name


# Unit check of sandbox.without_secrets: credential-shaped names (including
# npm_config__authtoken) are removed, while SSH_AUTH_SOCK, the session bus, an
# unrelated name and Haskap's own settings are kept.
def test_the_shape_of_a_secrets_name(monkeypatch):
    got = sandbox.without_secrets({**CANARIES, **KEPT, "HASKAP_PLAN_KEY": "x",
                                   "npm_config__authtoken": "y", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "1",
                                   "KIMI_CODE_OAUTH_HOST": "http://127.0.0.1:1"})
    removed = set(CANARIES) - {"UNRELATED_CUSTOM_VALUE", "SSH_AUTH_SOCK", "DBUS_SESSION_BUS_ADDRESS"}
    assert not removed & set(got), sorted(removed & set(got))
    assert "npm_config__authtoken" not in got
    for kept in (*KEPT, "HASKAP_PLAN_KEY", "CLAUDE_CODE_MAX_OUTPUT_TOKENS", "KIMI_CODE_OAUTH_HOST",
                 "UNRELATED_CUSTOM_VALUE"):
        assert kept in got, kept


# Unit check of sandbox.without_secrets: a credential-shaped name under Haskap's earlier
# prefix (harness.runtime.legacy_names.LEGACY_ENV_PREFIX) is removed like any other name;
# only HASKAP_ names are left to removal by name.
def test_a_secret_under_the_earlier_prefix_is_removed():
    from harness.runtime.legacy_names import LEGACY_ENV_PREFIX

    names = [LEGACY_ENV_PREFIX + n for n in ("GITHUB_TOKEN", "API_KEY", "SMTP_PASSWORD")]
    got = sandbox.without_secrets({**{n: "s3cret" for n in names},
                                   LEGACY_ENV_PREFIX + "COLOR": "1"})
    assert got == {LEGACY_ENV_PREFIX + "COLOR": "1"}, got
