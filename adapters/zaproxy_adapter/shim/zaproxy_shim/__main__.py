# adapters/zaproxy_adapter/shim/zaproxy_shim/__main__.py
# Runs inside the entry's jail. Talks to the container engine over its Docker socket,
# starts ZAP's baseline scan in its container, collects the JSON report, converts it to
# SARIF 2.1.0, and writes both to the outputs folder.

from __future__ import annotations

import json
import sys
from pathlib import Path

import docker

SARIF_VERSION = "2.1.0"
ZAP_IMAGE = "ghcr.io/zaproxy/zaproxy"
REPORT_PATH_IN_CONTAINER = "/zap/wrk/report.json"


def run_scan(target_url: str, outputs_dir: Path) -> int:
    client = docker.DockerClient(base_url="unix:///run/haskap-docker.sock")
    try:
        container = client.containers.create(
            ZAP_IMAGE,
            command="sleep infinity",
            detach=True,
        )
        container.start()
        try:
            _exit_code, _output = container.exec_run(
                ["zap-baseline.py", "-t", target_url,
                 "-J", REPORT_PATH_IN_CONTAINER,
                 "-z", "-silent",
                 "-s", "-I"],
                workdir="/zap",
            )
            bits, _stat = container.get_archive(REPORT_PATH_IN_CONTAINER)
            import io
            import tarfile
            stream = io.BytesIO(b"".join(bits))
            with tarfile.open(fileobj=stream) as tar:
                member = tar.getmembers()[0]
                f = tar.extractfile(member)
                if f is not None:
                    report_data = json.loads(f.read())
                    (outputs_dir / "zap-report.json").write_text(
                        json.dumps(report_data, indent=1), encoding="utf-8")
                    sarif = zap_to_sarif(report_data)
                    (outputs_dir / "findings.sarif.json").write_text(
                        json.dumps(sarif, indent=1), encoding="utf-8")
        finally:
            container.kill()
            container.remove(force=True)
    finally:
        client.close()
    return 0


def zap_to_sarif(zap_report: dict) -> dict:
    results = []
    for site in zap_report.get("site", []):
        for alert in site.get("alerts", []):
            risk = int(alert.get("riskcode", 0))
            level = {0: "none", 1: "note", 2: "warning", 3: "error"}.get(risk, "warning")
            rule_id = f"zap-{alert.get('pluginid', 'unknown')}"
            for instance in alert.get("instances", [{}]):
                uri = instance.get("uri", "")
                method = instance.get("method", "")
                loc = {"physicalLocation": {
                    "artifactLocation": {"uri": uri},
                }}
                results.append({
                    "ruleId": rule_id,
                    "level": level,
                    "message": {"text": f"[{method}] {alert.get('name', '')}: "
                                        f"{alert.get('desc', '').strip()[:200]}"},
                    "locations": [loc],
                })
    rules = {}
    for site in zap_report.get("site", []):
        for alert in site.get("alerts", []):
            rid = f"zap-{alert.get('pluginid', 'unknown')}"
            if rid not in rules:
                risk = int(alert.get("riskcode", 0))
                rules[rid] = {
                    "id": rid,
                    "shortDescription": {"text": alert.get("name", rid)},
                    "helpUri": alert.get("reference", ""),
                    "defaultConfiguration": {
                        "level": {0: "none", 1: "note", 2: "warning",
                                  3: "error"}.get(risk, "warning"),
                    },
                    "properties": {
                        "cweid": alert.get("cweid", ""),
                        "wascid": alert.get("wascid", ""),
                    },
                }
    return {
        "version": SARIF_VERSION,
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [{
            "tool": {"driver": {
                "name": "OWASP ZAP",
                "semanticVersion": "2.17.0",
                "rules": list(rules.values()),
            }},
            "results": results,
        }],
    }


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("usage: zaproxy_shim TARGET_URL OUTPUTS_DIR", file=sys.stderr)
        sys.exit(1)
    target_url, outputs_dir = sys.argv[1], Path(sys.argv[2])
    sys.exit(run_scan(target_url, outputs_dir))
