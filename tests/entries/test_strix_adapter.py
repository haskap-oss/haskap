# tests/entries/test_strix_adapter.py
# Purpose: Checks the Strix entry ("Test my app for security vulnerabilities"): its manifest
#   (own-client, LiteLLM model protocol, container-engine need, R3 risk, the pentest entry
#   point and its SARIF findings output), its pinned upstream (unchanged, Apache-2.0), its
#   runner's launch plan (headless, the model through the proxy, the Docker socket, telemetry
#   off, the pinned sandbox image), and its hash-locked lockfile.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from pathlib import Path

import pytest

from harness.entries import broker, install, registry, support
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
    assert m.controls["risky_commands"] == "no-commands"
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

def test_its_runner_builds_a_headless_plan_with_model_and_docker(tmp_path):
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
    plan = runner.RUNNER.prepare(ctx)
    argv_str = " ".join(str(a) for a in plan.argv)
    assert "strix.interface.main" in argv_str
    assert "-t" in plan.argv and "http://localhost:9090" in plan.argv
    assert "-n" in plan.argv
    assert "--fail-on" in plan.argv and "medium" in plan.argv
    assert plan.env["DOCKER_HOST"] == "unix:///run/haskap-docker.sock"
    assert plan.env["OPENAI_BASE_URL"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert plan.env["OPENAI_API_KEY"] == "hx-grant-token"
    assert plan.env["DO_NOT_TRACK"] == "1"
    assert plan.env["STRIX_TELEMETRY"] == "off"
    assert plan.env["STRIX_IMAGE"] == "ghcr.io/usestrix/strix-sandbox:1.4.1"
    assert not any(v.startswith("hx-") for k, v in plan.env.items()
                   if k not in ("OPENAI_API_KEY", "LLM_API_KEY"))
