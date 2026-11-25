# tests/entries/test_codex_security_adapter.py
# Purpose: Checks the Codex Security entry ("Scan my code for vulnerabilities"): its manifest
#   (own-client, openai-chat model protocol, R3 risk, the scan entry point and its SARIF
#   findings output), its pinned upstream (unchanged, Apache-2.0), its runner's launch plan
#   (the workspace scanned, the model through the proxy, telemetry off, the pinned Node), and
#   its npm lockfile.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.entries import broker, registry
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS


def _entry():
    e = registry.entries().get("codex-security")
    assert e is not None, "codex-security is not listed in adapters/index.yaml"
    return e


# ------------------------------------------------------------------ manifest

def test_its_manifest_is_a_model_using_scanner():
    e = _entry()
    m = e.manifest
    assert m.kind == "own-client" and m.outcome == "Scan my code for vulnerabilities"
    assert m.models.protocol == "openai-chat"
    assert m.models.env.base_url == "OPENAI_BASE_URL"
    assert m.models.env.key == "OPENAI_API_KEY"
    assert m.sandbox.workspace == "ro"
    p = m.entry_points[0]
    assert p.id == "scan"
    assert [o.glob for o in p.outputs] == ["findings.sarif.json"]
    assert p.check is not None
    # It runs commands, with no sandbox but Haskap's: said so, and each checked first.
    assert m.risk.tier == "R3" and "sandbox is off" in " ".join(m.risk.reasons)
    assert m.controls["risky_commands"] == "hooks"
    assert m.compute.gpu == "none"


def test_its_connections_route_through_the_proxy():
    m = _entry().manifest
    conns = m.models.connections
    assert conns["api_key"] == "proxy"
    assert conns["openrouter"] == "proxy"
    assert conns["local"] == "proxy"
    assert conns["claude_sub"] == "rehost"
    assert conns["chatgpt_sub"] == "rehost"


def test_every_connection_is_named():
    m = _entry().manifest
    assert set(m.models.connections) == set(CONNECTIONS)


def test_its_upstream_copy_is_unchanged():
    e = _entry()
    assert e.source_refusal() == ""
    assert e.manifest.upstream.licence == "Apache-2.0"
    assert (e.source_dir / "LICENSE").is_file()


# ------------------------------------------------------------------ lockfile

def test_its_lockfile_pins_packages_with_integrity_hashes():
    import json

    lock = _entry().adapter_dir / "package-lock.json"
    assert lock.is_file()
    data = json.loads(lock.read_text())
    pkgs = {k: v for k, v in data.get("packages", {}).items() if k}
    assert any("codex-security" in k for k in pkgs)
    assert all(v.get("integrity", "").startswith("sha512-") for v in pkgs.values()
               if v.get("integrity"))


# ------------------------------------------------------------------ runner

def test_its_runner_builds_a_plan_with_the_proxy_and_no_telemetry(tmp_path):
    from adapters.codex_security_adapter import runner

    e = _entry()
    task = tmp_path / "target.md"
    task.write_text("Scan the working copy for vulnerabilities\n")
    inst = tmp_path / "inst"
    (inst / "node" / "bin").mkdir(parents=True)
    (inst / "node" / "bin" / "node").write_bytes(b"#!/usr/bin/env node\n")
    cs_dir = inst / "node_modules" / "@openai" / "codex-security" / "bin"
    cs_dir.mkdir(parents=True)
    (cs_dir / "codex-security.mjs").write_bytes(b"#!/usr/bin/env node\n")
    codex = inst / "node_modules" / "@openai" / "codex-linux-x64" / "vendor" / "x" / "bin" / "codex"
    codex.parent.mkdir(parents=True)
    codex.write_bytes(b"")
    (tmp_path / "ws").mkdir()
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                     install_dir=inst, workspace=tmp_path / "ws",
                     outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                     inputs={"target": task}, connection="api_key",
                     model="openai/gpt-5.5", proxy_port=broker.PROXY_PORT,
                     proxy_token="hx-grant-token")
    plan = runner.RUNNER.prepare(ctx)
    argv_str = " ".join(str(a) for a in plan.argv)
    assert "codex-security.mjs" in argv_str
    assert "scan" in plan.argv
    assert str(tmp_path / "ws") in plan.argv
    assert "--fail-on-severity" in plan.argv and "medium" in plan.argv
    assert "--auth" in plan.argv and "api-key" in plan.argv
    assert plan.env["OPENAI_BASE_URL"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert plan.env["OPENAI_API_KEY"] == "hx-grant-token"
    # The run's model and no other; its Codex under Haskap's controls.
    assert plan.argv[plan.argv.index("--model") + 1] == "gpt-5.5"
    assert plan.env["HASKAP_CS_CODEX"] == str(codex)
    assert plan.env["CODEX_CLI_PATH"].endswith("codex_security_adapter/shim/codex")
    settings = plan.env["HASKAP_CS_SETTINGS"]
    assert "hooks.PreToolUse" in settings and "pretooluse_hook.py" in settings
    assert "shell_environment_policy.exclude" in settings
    assert (tmp_path / "s").stat().st_mode & 0o077 == 0
    assert plan.env["DO_NOT_TRACK"] == "1"
    assert "CODEX_SECURITY_STATE_DIR" in plan.env
    assert plan.env["PATH"].startswith(str(inst / "node" / "bin"))
    assert not any(v.startswith("hx-") for k, v in plan.env.items()
                   if k != "OPENAI_API_KEY")


# ------------------------------------------------------------------ its Codex (shim/codex)

# Starts shim/codex with ``argv`` in front of a stand-in Codex that prints what it was given.
def _shim(tmp_path, *argv):
    import json
    import os
    import subprocess

    fake = tmp_path / "codex-real"
    fake.write_text("#!/usr/bin/python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    fake.chmod(0o755)
    shim = _entry().adapter_dir / "shim" / "codex"
    out = subprocess.run([str(shim), *argv], capture_output=True, text=True, timeout=30, check=False, env={
        "PATH": os.environ["PATH"], "HASKAP_CS_CODEX": str(fake),
        "HASKAP_CS_SETTINGS": json.dumps(["features.hooks=true", "a=1"])})
    return out.returncode, (json.loads(out.stdout) if out.stdout.strip() else None), str(fake)


def test_its_codex_runs_without_a_sandbox_of_its_own_and_haskaps_settings_win(tmp_path):
    code, given, _ = _shim(tmp_path, "exec", "--experimental-json", "--config",
                           'default_permissions="scan"', "--config", 'model="gpt-5.5"',
                           "--sandbox", "read-only", "--config", "permissions.x={}",
                           "--config", "features.hooks=false")
    assert code == 0
    assert given == ["exec", "--experimental-json", "--config", 'model="gpt-5.5"', "--config",
                     "features.hooks=false", "--dangerously-bypass-approvals-and-sandbox",
                     "--dangerously-bypass-hook-trust", "-c", "features.hooks=true", "-c", "a=1"]


def test_only_codexs_own_test_command_is_run_outside_its_sandbox(tmp_path):
    shim = str(_entry().adapter_dir / "shim" / "codex")
    assert _shim(tmp_path, "sandbox", "--", shim, "--version")[:2] == (0, ["--version"])
    for inner in (["/bin/sh", "-c", "id"], [shim, "exec"], ["/bin/ls", "--version"]):
        assert _shim(tmp_path, "sandbox", "--", *inner)[:2] == (2, None)
    # Anything else is its own Codex's, unchanged.
    assert _shim(tmp_path, "plugin", "list")[1] == ["plugin", "list"]


def test_its_codex_does_not_start_without_haskaps_settings(tmp_path):
    import os
    import subprocess

    shim = _entry().adapter_dir / "shim" / "codex"
    out = subprocess.run([str(shim), "exec"], capture_output=True, text=True, timeout=30, check=False,
                         env={"PATH": os.environ["PATH"]})
    assert out.returncode == 127 and "not given" in out.stderr
