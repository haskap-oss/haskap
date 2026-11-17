# tests/entries/test_zaproxy_adapter.py
# Purpose: Checks the OWASP ZAP entry ("Check my web app for vulnerabilities"): its manifest
#   (no model, every connection, container-engine need, the passive-scan entry point and its
#   SARIF findings output), its pinned upstream (unchanged, Apache-2.0), its runner's launch
#   plan and SARIF conversion shim, and its hash-locked lockfile.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.entries import install, registry, support
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS


def _entry():
    e = registry.entries().get("zaproxy")
    assert e is not None, "zaproxy is not listed in adapters/index.yaml"
    return e


# ------------------------------------------------------------------ manifest

def test_its_manifest_is_a_no_model_container_engine_scanner():
    e = _entry()
    m = e.manifest
    assert m.kind == "own-client" and m.outcome == "Check my web app for vulnerabilities"
    assert m.models.protocol == "none"
    assert m.controls["risky_commands"] == "no-commands"
    assert m.sandbox.workspace == "ro"
    assert m.sandbox.needs == ("container-engine",)
    assert len(m.sandbox.engine_images) == 1
    img = m.sandbox.engine_images[0]
    assert img.ref == "ghcr.io/zaproxy/zaproxy"
    assert img.tag == "2.17.0"
    assert img.digest.startswith("sha256:")
    p = m.entry_points[0]
    assert p.id == "scan"
    assert [o.glob for o in p.outputs] == ["findings.sarif.json", "zap-report.json"]
    assert p.check is not None
    assert m.risk.tier == "R2"
    assert m.compute.gpu == "none"
    assert m.network.target == "app"


def test_a_no_model_entry_works_on_every_connection():
    e = _entry()
    assert {c: support.refusal(e.manifest, c) for c in CONNECTIONS} == dict.fromkeys(
        CONNECTIONS, "")


def test_its_upstream_copy_is_unchanged():
    e = _entry()
    assert e.source_refusal() == ""
    assert e.manifest.upstream.licence == "Apache-2.0"
    assert (e.source_dir / "LICENSE").is_file()


# ------------------------------------------------------------------ lockfile

def test_its_lockfile_is_hash_locked():
    text = (_entry().adapter_dir / "requirements.lock").read_text()
    reqs = [r for r in text.replace("\\\n", " ").splitlines()
            if r.strip() and not r.lstrip().startswith("#")]
    assert reqs and all("==" in r and "--hash=sha256:" in r for r in reqs)
    assert any(r.startswith("docker==") for r in reqs)


# ------------------------------------------------------------------ runner

def test_its_runner_builds_a_plan_with_the_docker_socket(tmp_path):
    from adapters.zaproxy_adapter import runner

    e = _entry()
    task = tmp_path / "target.md"
    task.write_text("http://localhost:8080\n")
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                     install_dir=tmp_path / "inst", workspace=tmp_path / "ws",
                     outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                     inputs={"target": task}, connection="api_key", model="",
                     proxy_port=1, proxy_token="")
    (tmp_path / "inst" / "venv" / "bin").mkdir(parents=True)
    (tmp_path / "inst" / "venv" / "bin" / "python").write_bytes(b"#!/usr/bin/env python3\n")
    plan = runner.RUNNER.prepare(ctx)
    assert "zaproxy_shim" in " ".join(str(a) for a in plan.argv)
    assert "http://localhost:8080" in plan.argv
    assert plan.env["DOCKER_HOST"] == "unix:///run/haskap-docker.sock"
    assert not any(v.startswith("hx-") for v in plan.env.values())


# ------------------------------------------------------------------ SARIF conversion

def test_zap_to_sarif_converts_a_report():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "zaproxy_shim",
        _entry().adapter_dir / "shim" / "zaproxy_shim" / "__main__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    report = {"site": [{"@name": "http://localhost", "alerts": [
        {"pluginid": "10038", "riskcode": "1", "name": "Content Security Policy",
         "desc": "No CSP header found.", "cweid": "693", "wascid": "15",
         "instances": [{"uri": "http://localhost/", "method": "GET"}]},
        {"pluginid": "10021", "riskcode": "2", "name": "X-Content-Type-Options",
         "desc": "Missing X-Content-Type-Options header.", "cweid": "693", "wascid": "15",
         "instances": [{"uri": "http://localhost/", "method": "GET"},
                       {"uri": "http://localhost/api", "method": "POST"}]}
    ]}]}
    sarif = mod.zap_to_sarif(report)
    assert sarif["version"] == "2.1.0"
    runs = sarif["runs"]
    assert len(runs) == 1
    assert runs[0]["tool"]["driver"]["name"] == "OWASP ZAP"
    results = runs[0]["results"]
    assert len(results) == 3
    assert results[0]["ruleId"] == "zap-10038"
    assert results[0]["level"] == "note"
    assert results[1]["ruleId"] == "zap-10021"
    assert results[1]["level"] == "warning"
    rules = {r["id"]: r for r in runs[0]["tool"]["driver"]["rules"]}
    assert "zap-10038" in rules and "zap-10021" in rules
    assert rules["zap-10021"]["properties"]["cweid"] == "693"


def test_zap_to_sarif_handles_an_empty_report():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "zaproxy_shim",
        _entry().adapter_dir / "shim" / "zaproxy_shim" / "__main__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    sarif = mod.zap_to_sarif({"site": []})
    assert sarif["version"] == "2.1.0"
    assert sarif["runs"][0]["results"] == []
