#!/usr/bin/env python3
# scripts/extract_entry.py
# Purpose: Extracts a catalog entry's agents at maintainer time, once per adapter, and shows
#   the extraction is complete: builds its Agent Spec from its declarations and code (spec),
#   makes the instrumented clone and checks it is upstream plus exactly its observe-only
#   patches (clone), runs the upstream test subset on upstream and on the clone and compares
#   every outcome (behaviour), and runs the fidelity suite: the original in its jail, the
#   clone, and the extracted spec on the reference executor, compared case by case, with
#   branch coverage measured on the clone (fidelity). "all" does each in turn.
#   An entry extracted through the wire (extraction.yaml ``method: wire``: Codex CLI, whose
#   clone cannot be built here) has no clone or behaviour step: "capture" records the first
#   request the original sends for each model (wire/<model>.json, which the spec is built
#   from and checked against; on Windows wire/windows/<model>.json, which the spec's own part
#   for Windows is built from), and its fidelity suite compares the original with the
#   extracted spec request by request, measuring coverage on the original's traffic.
# Used by: maintainers, when an entry's adapter is added or its pin moves. Never at run time.
#
#   .venv/bin/python scripts/extract_entry.py mini-swe-agent all
#   .venv/bin/python scripts/extract_entry.py mini-swe-agent spec --check
#   .venv/bin/python scripts/extract_entry.py mini-swe-agent fidelity --case submit --keep
#   .venv/bin/python scripts/extract_entry.py codex capture
#   .venv/bin/python scripts/extract_entry.py codex all --report
#
# Needs the entry installed as pinned (`harness entries install <id>`) and bubblewrap for the
# jailed runs. No model, network or key is used: the model is a scripted stand-in. Exits 0
# only when every step asked for passed. catalog_upstream/<id> is only read; the clone is a temporary copy.

from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from harness.extract import agentspec, clone, fidelity

REPORT = "fidelity-report.json"


# Returns: The spec the entry's builder (extraction/build_spec.py, ``build(entry)``) makes.
def build_spec(cfg: clone.ExtractionConfig) -> dict:
    s = importlib.util.spec_from_file_location(
        f"haskap_extract_{cfg.entry.id.replace('-', '_')}", cfg.builder)
    module = importlib.util.module_from_spec(s)
    s.loader.exec_module(module)
    return module.build(cfg.entry)


def _spec(cfg, args) -> bool:
    doc = build_spec(cfg)
    problems = agentspec.validate(doc)
    for p in problems:
        print(f"  spec: {p}")
    text = agentspec.dumps(doc)
    if args.check:
        same = cfg.spec.is_file() and cfg.spec.read_text(encoding="utf-8") == text
        print(f"spec: {cfg.spec.name} is {'up to date' if same else 'OUT OF DATE'}")
        return same and not problems
    cfg.spec.write_text(text, encoding="utf-8")
    print(f"spec: wrote {cfg.spec} ({len(text)} bytes)")
    return not problems


def _clone(cfg, work: Path) -> clone.Clone | None:
    c = clone.make_clone(cfg, work / "clone")
    problems = clone.verify_clone(cfg, c)
    for p in problems:
        print(f"  clone: {p}")
    print(f"clone: {len(c.patch_files)} patches on {len(c.patched)} files, "
          f"{'verified' if not problems else 'NOT upstream plus its patches'}")
    return None if problems else c


def _behaviour(cfg, c: clone.Clone, work: Path) -> bool:
    r = clone.behaviour_check(cfg, c, work / "behaviour")
    for p in r.problems:
        print(f"  behaviour: {p}")
    print(f"behaviour: {r.passed} upstream tests passed, {len(r.upstream)} run; the clone "
          f"{'behaves the same' if not r.problems else 'DIFFERS'}; the tests reached "
          f"{len(r.observed_sites)} recorded arms")
    return not r.problems


def _capture(cfg) -> bool:
    from harness.extract import declarations, wire

    dest = cfg.folder / "wire" / ("windows" if sys.platform == "win32" else "")

    models = list(declarations.read_codex_models(
        cfg.entry.source_dir / "codex-rs" / "models-manager" / "models.json"))
    models.append(cfg.capture["fallback_model"])
    got = wire.capture(cfg.entry.id, "change", cfg.capture.get("provider", "openai"), models, dest)
    print(f"capture: {len(got)} first requests in {dest}")
    return len(got) == len(models)


def _fidelity(cfg, c: clone.Clone | None, work: Path, args) -> bool:
    if cfg.method == "wire":
        report = fidelity.run_wire_suite(cfg, work, only=args.case or None)
    else:
        report = fidelity.run_suite(cfg, c, work, only=args.case or None)
    for case in report.cases:
        print(f"  {'ok  ' if case.ok else 'FAIL'} {case.case}"
              f" ({case.original.exit_status if case.original else '?'})")
        for p in case.problems:
            print(f"       {p}")
    cov = report.coverage
    print(f"fidelity: {sum(c.ok for c in report.cases)}/{len(report.cases)} cases agree; "
          f"branch coverage {report.taken}/{report.reachable} reachable arms")
    for label, items in (("never taken", cov.missing), ("unreachable but taken", cov.forbidden),
                         ("not in the spec", cov.undeclared)):
        if items:
            print(f"  {label}: {', '.join(items)}")
    if args.report and not args.case:
        path = cfg.folder / REPORT
        path.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
        print(f"fidelity: wrote {path}")
    return report.ok


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("entry")
    ap.add_argument("step", choices=["spec", "capture", "clone", "behaviour", "fidelity", "all"])
    ap.add_argument("--check", action="store_true", help="spec: compare, do not write")
    ap.add_argument("--case", action="append", help="fidelity: run only this case")
    ap.add_argument("--report", action="store_true",
                    help="fidelity: write fidelity-report.json next to the suite")
    ap.add_argument("--keep", action="store_true", help="keep the working folder")
    args = ap.parse_args(argv)
    cfg = clone.load_config(args.entry)
    ok = True
    if args.step == "capture":
        return 0 if _capture(cfg) else 1
    if args.step in ("spec", "all"):
        ok &= _spec(cfg, args)
    if args.step == "spec":
        return 0 if ok else 1
    work = clone.workdir()
    if cfg.method == "wire":
        print(f"clone: none (extracted through the wire): {cfg.no_clone_because}")
        try:
            if args.step in ("fidelity", "all"):
                ok &= _fidelity(cfg, None, work, args)
            why = clone.upstream_untouched(cfg)
            if why:
                print(f"upstream: {why}")
                ok = False
        finally:
            if args.keep:
                print(f"kept {work}")
            else:
                shutil.rmtree(work, ignore_errors=True)
        print("extraction: " + ("complete" if ok else "NOT complete"))
        return 0 if ok else 1
    try:
        c = _clone(cfg, work)
        ok &= c is not None
        if c is not None and args.step in ("behaviour", "all"):
            ok &= _behaviour(cfg, c, work)
        if c is not None and args.step in ("fidelity", "all"):
            ok &= _fidelity(cfg, c, work, args)
        why = clone.upstream_untouched(cfg)
        if why:
            print(f"upstream: {why}")
            ok = False
    finally:
        if args.keep:
            print(f"kept {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)
    print("extraction: " + ("complete" if ok else "NOT complete"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
