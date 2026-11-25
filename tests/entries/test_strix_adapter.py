# tests/entries/test_strix_adapter.py
# Purpose: Checks the Strix entry ("Test my app for security vulnerabilities"): its manifest
#   (own-client, LiteLLM model protocol, container-engine need, R3 risk, the pentest entry
#   point and its SARIF findings output), its pinned upstream (unchanged, Apache-2.0), its
#   runner's launch plan (headless, the model through the proxy, the Docker socket, telemetry
#   off, the pinned sandbox image), and its hash-locked lockfile.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.entries import broker, registry
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS


def _entry():
    e = registry.entries().get("strix")
    assert e is not None, "strix is not listed in adapters/index.yaml"
    return e


# ------------------------------------------------------------------ manifest

def test_its_manifest_is_an_own_client_pentest_agent():
    e = _entry()
    m = e.manifest
    assert m.kind == "own-client" and m.outcome == "Test my app for security vulnerabilities"
    assert m.models.protocol == "litellm"
    assert m.models.env.base_url == "OPENAI_BASE_URL"
    assert m.models.env.key == "OPENAI_API_KEY"
    assert m.sandbox.needs == ("container-engine",)
    assert len(m.sandbox.engine_images) == 1
    img = m.sandbox.engine_images[0]
    assert img.ref == "ghcr.io/usestrix/strix-sandbox"
    assert img.tag == "1.4.1"
    assert img.digest.startswith("sha256:")
    p = m.entry_points[0]
    assert p.id == "test"
    assert [o.glob for o in p.outputs] == ["findings.sarif.json", "report.md"]
    assert p.outputs[1].required is False
    assert p.check is not None
    assert m.risk.tier == "R3"
    # Its containers' commands are each checked by the engine Haskap gives it: never "no-commands",
    # with which the engine has no check to ask and refuses them all.
    assert m.controls["risky_commands"] == "environment-shim"
    assert m.compute.gpu == "none"
    assert m.network.target == "app"


def test_its_connections_route_through_the_proxy():
    m = _entry().manifest
    conns = m.models.connections
    assert conns["api_key"] == "proxy"
    assert conns["openrouter"] == "proxy"
    assert conns["local"] == "proxy"
    assert conns["claude_sub"] == "rehost"
    assert conns["chatgpt_sub"] == "rehost"


def test_its_upstream_copy_is_unchanged():
    e = _entry()
    assert e.source_refusal() == ""
    assert e.manifest.upstream.licence == "Apache-2.0"
    assert (e.source_dir / "LICENSE").is_file()


# ------------------------------------------------------------------ support matrix

def test_every_connection_is_named():
    m = _entry().manifest
    assert set(m.models.connections) == set(CONNECTIONS)


# ------------------------------------------------------------------ lockfile

def test_its_lockfile_is_hash_locked():
    text = (_entry().adapter_dir / "requirements.lock").read_text()
    reqs = [r for r in text.replace("\\\n", " ").splitlines()
            if r.strip() and not r.lstrip().startswith("#")]
    assert reqs and all("==" in r and "--hash=sha256:" in r for r in reqs)
    assert any("strix" in r.lower() or "litellm" in r.lower() for r in reqs)


# ------------------------------------------------------------------ runner

def _plan(tmp_path):
    from adapters.strix_adapter import runner

    e = _entry()
    task = tmp_path / "target.md"
    task.write_text("http://localhost:9090\n")
    (tmp_path / "inst" / "venv" / "bin").mkdir(parents=True)
    (tmp_path / "inst" / "venv" / "bin" / "python").write_bytes(b"#!/usr/bin/env python3\n")
    (tmp_path / "s" / "strix_runs").mkdir(parents=True)
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                     install_dir=tmp_path / "inst", workspace=tmp_path / "ws",
                     outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                     inputs={"target": task}, connection="api_key",
                     model="openai/gpt-5.5", proxy_port=broker.PROXY_PORT,
                     proxy_token="hx-grant-token")
    return e, runner.RUNNER.prepare(ctx)


def test_its_runner_builds_a_headless_plan_with_model_and_docker(tmp_path):
    _e, plan = _plan(tmp_path)
    argv_str = " ".join(str(a) for a in plan.argv)
    assert "strix.interface.main" in argv_str
    assert "-t" in plan.argv and "http://localhost:9090" in plan.argv
    assert "-n" in plan.argv
    assert "--fail-on" in plan.argv and "medium" in plan.argv
    # The model travels in STRIX_LLM (settings.py reads it), never on the CLI: Strix has no
    # --model, and its own -m/--scan-mode would read a model string as a scan mode.
    assert plan.env["STRIX_LLM"] == "openai/gpt-5.5"
    assert plan.env["DOCKER_HOST"] == "unix:///run/haskap-docker.sock"
    assert plan.env["OPENAI_BASE_URL"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert plan.env["OPENAI_API_KEY"] == "hx-grant-token"
    assert plan.env["DO_NOT_TRACK"] == "1"
    assert plan.env["STRIX_TELEMETRY"] == "off"
    assert plan.env["STRIX_IMAGE"] == "ghcr.io/usestrix/strix-sandbox:1.4.1"
    assert not any(v.startswith("hx-") for k, v in plan.env.items()
                   if k not in ("OPENAI_API_KEY", "LLM_API_KEY"))


# A parser built from Strix's own pinned option definitions (cli_args.py), so the runner's
# argv is checked against the real CLI, not a hand-written copy of it.
def _strix_scan_parser():
    import argparse
    import ast

    e = _entry()
    src = (e.source_dir / "strix" / "interface" / "cli_args.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    parser = argparse.ArgumentParser(add_help=False)

    def literal(node):
        return ast.literal_eval(node)

    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "parser"):
            continue
        flags = [literal(a) for a in node.args
                 if isinstance(a, ast.Constant) and isinstance(a.value, str)]
        if not flags:
            continue
        kw = {k.arg: k.value for k in node.keywords}
        opts: dict = {}
        if "dest" in kw:
            opts["dest"] = literal(kw["dest"])
        action = literal(kw["action"]) if "action" in kw else None
        if action in ("store_true", "append", "version"):
            if action == "version":
                # Avoid argparse's version machinery; the flag just needs to exist.
                opts["action"] = "store_true"
            else:
                opts["action"] = action
        else:
            if "choices" in kw:
                try:
                    opts["choices"] = list(literal(kw["choices"]))
                except (ValueError, TypeError):
                    # choices given as a name (e.g. FAIL_ON_SEVERITIES); leave unconstrained.
                    pass
            # --max-budget uses a >0 validator; model it so 0 is rejected here too.
            if isinstance(kw.get("type"), ast.Name) and kw["type"].id == "_positive_budget":
                def _pos(v):
                    f = float(v)
                    if f <= 0:
                        raise argparse.ArgumentTypeError("must be > 0")
                    return f
                opts["type"] = _pos
            if "default" in kw:
                try:
                    opts["default"] = literal(kw["default"])
                except (ValueError, TypeError):
                    opts["default"] = None
            else:
                opts["default"] = None
        try:
            parser.add_argument(*flags, **opts)
        except (argparse.ArgumentError, ValueError):
            pass
    return parser


def test_runner_argv_parses_against_strixs_real_cli(tmp_path):
    _e, plan = _plan(tmp_path)
    parser = _strix_scan_parser()
    strix_args = list(plan.argv[plan.argv.index("strix.interface.main") + 1:])
    # Strix's own parser accepts exactly what the runner passes.
    ns = parser.parse_args(strix_args)
    assert ns.target == ["http://localhost:9090"]
    assert ns.non_interactive is True
    assert ns.fail_on == "medium"
    # Scan mode left at Strix's default; no model leaked onto -m.
    assert ns.scan_mode == "deep"
    assert ns.max_budget_usd is None
    assert "openai/gpt-5.5" not in strix_args


def test_the_old_buggy_argv_would_be_rejected():
    # Guards the fix: -m <model> is Strix's scan mode (bad choice) and --max-budget-usd 0
    # fails its >0 validator. Both must be rejected by Strix's own option definitions.

    parser = _strix_scan_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["-t", "http://localhost:9090", "-n", "-m", "openai/gpt-5.5"])
    with pytest.raises(SystemExit):
        parser.parse_args(["-t", "http://localhost:9090", "-n", "--max-budget-usd", "0"])


# The forwarder a container's command starts through finds a bare program name ("sh") on the
# PATH there, as the container's own start would.
def test_a_bare_program_name_is_found_by_the_forwarder(tmp_path):
    import contextlib
    import os
    import signal
    import socket
    import subprocess
    import sys

    from harness.subscription import claude_code

    way = tmp_path / "way.sock"
    with socket.socket(socket.AF_UNIX) as srv, socket.socket() as s:
        srv.bind(str(way))
        srv.listen(1)
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        out = tmp_path / "said"
        # Its relay runs on after the command, as a child with a session of its own: found by
        # its own command line and ended here, never by a group (the worker's is this test's).
        proc = subprocess.Popen([sys.executable, "-I", str(claude_code.FORWARD), str(port),
                                 str(way), "--", "sh", "-c", f"echo started > {out}"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        assert proc.wait(timeout=30) == 0
    assert out.read_text().strip() == "started"
    for d in os.listdir("/proc"):
        with (contextlib.suppress(OSError, ValueError),
              open(f"/proc/{d}/cmdline", "rb") as fh):
            if str(way).encode() in fh.read().split(b"\0"):
                os.kill(int(d), signal.SIGKILL)
