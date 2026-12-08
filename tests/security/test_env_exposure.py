# tests/security/test_env_exposure.py
# Purpose: Checks that no credential-shaped environment variable reaches the provider
#   runtimes.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Canaries under the names that carry credentials or lead to them (tokens such
# as GITHUB_TOKEN, NPM_TOKEN, HF_TOKEN, VAULT_TOKEN; cloud keys AWS_*, AZURE_*;
# *_API_KEY; KUBECONFIG; an SSH agent and the session bus; an index URL with a
# password; every provider credential name) are exported where Haskap starts.
# None reaches the provider runtimes (Claude Code, Codex, Kimi Code), each given a
# minimal environment of its own.

from __future__ import annotations

import json

from harness.runtime import credentials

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
