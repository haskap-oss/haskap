# adapters/guarddog_adapter/shim/haskap_guarddog_scan.py
# Purpose: Runs GuardDog in one process inside the entry's jail, in two parts, and writes
#   its results: guarddog.json (its own result for each dependency file and each package) and
#   every finding as SARIF 2.1.0.
#   1. Its `verify` of each dependency file its adapter found (requirements.txt, package.json,
#      go.mod, Cargo.lock, Gemfile.lock, GitHub workflows), as its CLI runs it: each
#      dependency downloaded from its registry and checked with its source-code and metadata
#      rules, through the jail's one way out to the registries its manifest names; its own
#      SARIF (GuardDog's reporter).
#   2. Its local scan (its source-code rules, YARA) of each package the working copy holds,
#      after its own kernel-level sandbox (nono) is applied over them and the output folder,
#      as its CLI applies it to a scan (threat rules as errors, capability rules as notes);
#      an archive is unpacked by its own safe_extract into the scratch.
# Used by: adapters/guarddog_adapter/runner.py (argv: python -m haskap_guarddog_scan).
#
#   python -m haskap_guarddog_scan TARGETS.json OUT_DIR TMP_DIR [VERIFY.json]
#   TARGETS.json, VERIFY.json: [{"ecosystem": "npm" | "pypi" | ..., "path": ..., "uri": ...}]

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

LEVEL = {"threat": "error", "capability": "note"}


def _sarif(rows: list[dict], descriptions: dict[str, str]) -> dict:
    results, rules = [], {}
    for row in rows:
        for rule, found in sorted((row["result"].get("results") or {}).items()):
            if not found or not isinstance(found, list):
                continue
            level = LEVEL.get(rule.split("-", 1)[0], "warning")
            rules.setdefault(rule, {"id": rule, "shortDescription": {"text": descriptions.get(
                rule) or f"GuardDog rule: {rule}"}, "defaultConfiguration": {"level": level}})
            for f in found:
                where, _, line = str(f.get("location") or "").rpartition(":")
                uri = row["uri"] + ("/" + where if where and not row.get("archive") else "")
                loc = {"artifactLocation": {"uri": uri}}
                if line.isdigit() and not row.get("archive"):
                    loc["region"] = {"startLine": int(line)}
                text = str(f.get("message") or rule)
                if row.get("archive") and where:
                    text += f" (in {where}:{line} of the archive)"
                results.append({"ruleId": rule, "level": level, "message": {"text": text},
                                "locations": [{"physicalLocation": loc}]})
    return {"version": "2.1.0", "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "runs": [{"tool": {"driver": {"name": "GuardDog",
                                          "informationUri": "https://github.com/DataDog/guarddog",
                                          "rules": list(rules.values())}},
                      "results": results}]}


def _verify(files: list[dict], tmp: Path) -> tuple[list[dict], list[dict]]:
    from guarddog.ecosystems import ECOSYSTEM
    from guarddog.reporters.sarif import SarifReporter
    from guarddog.scanners import get_project_scanner

    rows, runs = [], []
    for f in files:
        eco = ECOSYSTEM(f["ecosystem"])
        try:
            deps, results = get_project_scanner(eco).scan_local(path=f["path"])
            sarif, _err = SarifReporter.render_verify(
                dependency_files=deps, rule_names=sorted(
                    {r for res in results for r in (res["result"].get("results") or {})}),
                scan_results=results, ecosystem=eco)
            for run in json.loads(sarif).get("runs") or []:
                for res in run.get("results") or []:
                    for loc in res.get("locations") or []:
                        art = loc.get("physicalLocation", {}).get("artifactLocation", {})
                        if art.get("uri", "").endswith(Path(f["path"]).name):
                            art["uri"] = f["uri"]
                runs.append(run)
            rows.append({**f, "dependencies": [
                {"name": r["dependency"], "version": r["version"],
                 "issues": r["result"].get("issues", 0), "errors": r["result"].get("errors"),
                 "results": r["result"].get("results")} for r in results]})
        except Exception as exc:  # noqa: BLE001 - GuardDog's failure on one file, recorded
            rows.append({**f, "error": str(exc)})
    return rows, runs


def main(argv: list[str]) -> int:
    targets = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    out, tmp = Path(argv[1]), Path(argv[2])
    tempfile.tempdir = str(tmp)
    verify = json.loads(Path(argv[3]).read_text(encoding="utf-8")) if len(argv) > 3 else []
    # Its dependency files first: they need its registries, which its own sandbox shuts off.
    verified, verify_runs = _verify(verify, tmp) if verify else ([], [])
    from guarddog.analyzer.sourcecode import get_sourcecode_rules
    from guarddog.ecosystems import ECOSYSTEM
    from guarddog.sandbox import apply_sandbox, is_available
    from guarddog.scanners import get_package_scanner
    from guarddog.utils.archives import safe_extract

    sandboxed = is_available()
    if sandboxed and targets:
        apply_sandbox(scan_paths=[t["path"] for t in targets],
                      writable_paths=[str(out), str(tmp)])
    rows, descriptions = [], {}
    for t in targets:
        eco = ECOSYSTEM(t["ecosystem"])
        for r in get_sourcecode_rules(eco):
            descriptions.setdefault(r.id, r.description)
        scanner = get_package_scanner(eco)
        path = t["path"]
        try:
            if os.path.isfile(path):
                unpacked = tempfile.mkdtemp(dir=tmp)
                safe_extract(path, unpacked)
                result = scanner.scan_local(unpacked)
            else:
                result = scanner.scan_local(path)
        except Exception as exc:  # noqa: BLE001 - GuardDog's failure on one package, recorded
            result = {"issues": 0, "errors": {"scan": str(exc)}, "results": {}}
        rows.append({**t, "archive": os.path.isfile(path), "result": result})
    (out / "guarddog.json").write_text(json.dumps(
        {"sandboxed": sandboxed, "packages": rows, "dependency_files": verified}, indent=1,
        default=str), encoding="utf-8")
    log = _sarif(rows, descriptions)
    log["runs"] += verify_runs
    (out / "findings.sarif.json").write_text(json.dumps(log, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
