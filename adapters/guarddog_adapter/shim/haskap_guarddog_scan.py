# adapters/guarddog_adapter/shim/haskap_guarddog_scan.py
# Purpose: Runs GuardDog in one process inside the entry's jail, in two parts, and writes
#   its results: guarddog.json (its own result for each dependency file and each package) and
#   every finding as SARIF 2.1.0.
#   1. Its `verify` of each dependency file its adapter found (requirements.txt, package.json,
#      go.mod, Cargo.lock, Gemfile.lock, GitHub workflows), as its CLI runs it: each
#      dependency downloaded from its registry and checked with its source-code and metadata
#      rules, through the jail's one way out to the registries its manifest names; its own
#      SARIF (GuardDog's reporter).
#   2. Its local scan (its source-code rules, YARA) of each package the working copy holds
#      (npm packages, Python packages, archives, Go module folders),
#      after its own kernel-level sandbox (nono) is applied over them and the output folder,
#      as its CLI applies it to a scan (threat rules as errors, capability rules as notes);
#      an archive is unpacked by its own safe_extract into the scratch.
# Used by: adapters/guarddog_adapter/runner.py (argv: python -m haskap_guarddog_scan).
#
#   python -m haskap_guarddog_scan TARGETS.json OUT_DIR TMP_DIR [VERIFY.json [REMOTE.json]]
#   TARGETS.json, VERIFY.json: [{"ecosystem": "npm" | "pypi" | ..., "path": ..., "uri": ...}]

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

LEVEL = {"threat": "error", "capability": "note"}


# Says ``words`` of the step it is at, for the run's live graph (the manifest's signals).
def _say(words: str) -> None:
    print("Haskap: " + words, flush=True)


# Has GuardDog's analyzer say, as each begins, that it checks the metadata and the source of the
#   dependencies of a file (once for a file, by its first dependency; its work is its own).
# Returns: What begins a new file.
def _tell_checks():
    import functools

    from guarddog.analyzer import analyzer

    said: set[str] = set()

    # Wraps its method ``name`` to say ``words`` the first time.
    def told(name: str, words: str) -> None:
        call = getattr(analyzer.Analyzer, name)

        @functools.wraps(call)
        def run(self, *args, **kw):
            if name not in said:
                said.add(name)
                _say(words)
            return call(self, *args, **kw)
        setattr(analyzer.Analyzer, name, run)

    told("analyze_metadata", "checking the dependencies' metadata")
    told("analyze_sourcecode", "checking the dependencies' source")
    return said.clear


# Returns: Whether GuardDog's own kernel-level sandbox (nono, guarddog.sandbox.is_available) can
#   start here. nono has no Windows build, so it is not installed there (requirements.lock's
#   marker) and GuardDog scans without it (its --no-sandbox), inside Haskap's jail alone.
def _sandbox_available() -> bool:
    if sys.platform == "win32":
        return False
    from guarddog.sandbox import is_available

    return is_available()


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
                if sys.platform == "win32":
                    where = where.replace("\\", "/")     # (a SARIF uri's separator)
                # (A Go module that is the working copy itself has the uri ".".)
                base = row["uri"] if row["uri"] != "." else ""
                uri = (base + "/" + where).lstrip("/") if where and not row.get("archive") \
                    else row["uri"]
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


def _verify(files: list[dict], tmp: Path, remote: dict) -> tuple[list[dict], list[dict]]:
    from guarddog.ecosystems import ECOSYSTEM
    from guarddog.reporters.sarif import SarifReporter
    from guarddog.scanners import get_project_scanner

    rows, runs = [], []
    again = _tell_checks()
    for f in files:
        again()
        _say(f"downloading the dependencies {f['uri']} names")
        eco = ECOSYSTEM(f["ecosystem"])
        try:
            # Its rule choice, as its `verify` applies it (guarddog.cli._verify).
            rule_param = _rule_param(eco, remote.get("rules"), remote.get("exclude"))
            deps, results = get_project_scanner(eco).scan_local(path=f["path"],
                                                                rules=rule_param)
            ran = rule_param or {r for res in results
                                 for r in (res["result"].get("results") or {})}
            sarif, _err = SarifReporter.render_verify(
                dependency_files=deps, rule_names=sorted(ran), scan_results=results,
                ecosystem=eco)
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
        except Exception as exc:
            rows.append({**f, "error": str(exc)})
    return rows, runs


# Returns: ``rules`` (its -r) or every rule of ``eco`` but ``exclude`` (its -x), as its CLI
#   decides them (guarddog.cli._get_rule_param); None for all.
def _rule_param(eco, rules, exclude):
    from guarddog.cli import _get_rule_param

    return _get_rule_param(tuple(rules or ()), tuple(exclude or ()), eco)


# Returns: A row for each registry package or archive URL the task names, each scanned by its
#   own CLI in a process of its own, as `guarddog <ecosystem> scan <name or url> [--version v]
#   --output-format json` runs (its rule choice, --metadata and --zip-password as given): its
#   download, then its own kernel-level sandbox before the source-code rules (--no-sandbox
#   only where that sandbox cannot start, as for the local scan below).
def _remote(remote: dict, tmp: Path) -> list[dict]:
    import subprocess

    sandbox = _sandbox_available()
    rows = []
    for p in remote.get("packages") or ():
        url = "://" in p["name"]
        _say(f"checking {p['name']}, a folder on disk" if p.get("local") else
             f"downloading {p['name']}")
        argv = [sys.executable, "-m", "guarddog", p["ecosystem"], "scan", p["name"],
                "--output-format", "json",
                *(("--version", p["version"]) if p.get("version") else ()),
                *(a for r in remote.get("rules") or () for a in ("-r", r)),
                *(a for r in remote.get("exclude") or () for a in ("-x", r)),
                *(("--metadata", remote["metadata"]) if url and remote.get("metadata")
                  else ()),
                *(("--zip-password", remote["zip_password"])
                  if url and remote.get("zip_password") else ()),
                *(() if sandbox else ("--no-sandbox",))]
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=1800,
                                  check=False, cwd=tmp, env={**os.environ, "TMPDIR": str(tmp)})
            sys.stderr.write(done.stderr)
            result = json.loads(done.stdout) if done.returncode == 0 else {
                "issues": 0, "results": {},
                "errors": {"scan": (done.stderr.strip().splitlines() or [
                    f"exited with status {done.returncode}"])[-1]}}
            if not p.get("local") and not (result.get("errors") or {}).get("download-package") \
                    and done.returncode == 0:
                # (An archive by its URL has no registry entry: its metadata only when given.)
                if not url or remote.get("metadata"):
                    _say(f"checked {p['name']}'s metadata")
                _say(f"checked {p['name']}'s source")
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            result = {"issues": 0, "errors": {"scan": str(exc)}, "results": {}}
        # A local folder the task names carries its own uri (the folder's own path, not the
        # jail's); a registry package or archive URL is named by what the task gave.
        rows.append({"ecosystem": p["ecosystem"], "path": "",
                     "uri": p.get("uri") or (p["name"] if url else f"{p['ecosystem']}:{p['name']}")
                            + (f"@{p['version']}" if p.get("version") else ""),
                     "archive": url, "sandboxed": sandbox, "result": result})
    return rows


def main(argv: list[str]) -> int:
    targets = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    out, tmp = Path(argv[1]), Path(argv[2])
    tempfile.tempdir = str(tmp)
    verify = json.loads(Path(argv[3]).read_text(encoding="utf-8")) if len(argv) > 3 else []
    remote = json.loads(Path(argv[4]).read_text(encoding="utf-8")) if len(argv) > 4 else {}
    _say(f"dependency files: {len(verify)}, packages on disk: {len(targets)}")
    # Its dependency files first: they need its registries, which its own sandbox shuts off.
    verified, verify_runs = _verify(verify, tmp, remote) if verify else ([], [])
    # Then the registry packages the task names, each downloaded and scanned as its own
    # `guarddog <ecosystem> scan <name>` does (its scan_remote), with its rule choice.
    remote_rows = _remote(remote, tmp)
    from guarddog.analyzer.sourcecode import get_sourcecode_rules
    from guarddog.ecosystems import ECOSYSTEM
    from guarddog.scanners import get_package_scanner
    from guarddog.utils.archives import safe_extract

    # Its --metadata (one local package's metadata, its metadata rules on) and --zip-password,
    # as its CLI reads them.
    info = None
    if remote.get("metadata") and targets:
        info = json.loads(Path(remote["metadata"]).read_text(encoding="utf-8"))
    zip_password = remote["zip_password"].encode() if remote.get("zip_password") else None
    sandboxed = _sandbox_available()
    if sandboxed and targets:
        from guarddog.sandbox import apply_sandbox

        apply_sandbox(scan_paths=[t["path"] for t in targets],
                      writable_paths=[str(out), str(tmp)])
    rows, descriptions = list(remote_rows), {}
    if targets:
        _say("checking the packages on disk")
    for r_eco in {r["ecosystem"] for r in remote_rows}:
        for r in get_sourcecode_rules(ECOSYSTEM[r_eco.upper()]):
            descriptions.setdefault(r.id, r.description)
    for t in targets:
        eco = ECOSYSTEM(t["ecosystem"])
        for r in get_sourcecode_rules(eco):
            descriptions.setdefault(r.id, r.description)
        scanner = get_package_scanner(eco)
        path = t["path"]
        try:
            if os.path.isfile(path):
                unpacked = tempfile.mkdtemp(dir=tmp)
                safe_extract(path, unpacked, zip_password=zip_password
                             if path.lower().endswith((".zip", ".whl", ".egg")) else None)
                result = scanner.scan_local(
                    unpacked, _rule_param(eco, remote.get("rules"), remote.get("exclude")),
                    info=info)
            else:
                result = scanner.scan_local(
                    path, _rule_param(eco, remote.get("rules"), remote.get("exclude")),
                    info=info)
        except Exception as exc:
            result = {"issues": 0, "errors": {"scan": str(exc)}, "results": {}}
        rows.append({**t, "archive": os.path.isfile(path), "result": result})
    (out / "guarddog.json").write_text(json.dumps(
        {"sandboxed": sandboxed, "packages": rows, "dependency_files": verified}, indent=1,
        default=str), encoding="utf-8")
    log = _sarif(rows, descriptions)
    log["runs"] += verify_runs
    (out / "findings.sarif.json").write_text(json.dumps(log, indent=1), encoding="utf-8")
    return 0


# Starts this again on an environment of its own in the jail's private /tmp (never brought
#   back from a machine, and holding no link in a run's writable places) whose site-packages
#   names (one .pth) the installation's packages and every PYTHONPATH folder (GuardDog's
#   pinned source, this shim), so GuardDog is importable as an installed package is: the
#   processes its own sandbox starts with no environment variables (nono's sandboxed_exec: its
#   sandboxed extraction of a downloaded package) find it too, as without Haskap. Returns
#   (only) when it already runs there, or cannot.
def _layered(args: list[str]) -> None:
    import sysconfig

    # (Not on Windows, where nono, whose processes it is for, does not run: _sandbox_available.)
    if os.environ.get("HASKAP_GUARDDOG_LAYERED") or sys.prefix == sys.base_prefix \
            or sys.platform == "win32":
        return
    venv = Path(sys.prefix)
    try:
        cfg = (venv / "pyvenv.cfg").read_text(encoding="utf-8")
        real = os.readlink(venv / "bin" / "python")
        dest = Path(tempfile.mkdtemp(prefix="haskap-python-", dir="/tmp"))
    except OSError:
        return
    site = Path(sysconfig.get_paths()["purelib"])
    own = dest / site.relative_to(venv)
    own.mkdir(parents=True)
    (dest / "bin").mkdir()
    (dest / "pyvenv.cfg").write_text(cfg, encoding="utf-8")
    python = dest / "bin" / "python"
    # (The link the installation's own python is, as the jail binds that path.)
    os.symlink(real, python)
    paths = [str(site), *(p for p in os.environ.get("PYTHONPATH", "").split(":") if p)]
    (own / "haskap-guarddog.pth").write_text("\n".join(paths) + "\n", encoding="utf-8")
    os.execve(str(python), [str(python), "-m", "haskap_guarddog_scan", *args],
              {**os.environ, "HASKAP_GUARDDOG_LAYERED": "1"})


if __name__ == "__main__":
    _layered(sys.argv[1:])
    sys.exit(main(sys.argv[1:]))
