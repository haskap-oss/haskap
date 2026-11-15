# adapters/lighthouse_ci_adapter/shim/haskap_lhci.py
# Purpose: "Check how it looks" with Lighthouse CI, unmodified: runs its documented commands
#   on the pinned Node, `lhci collect` over the static site folder (served by its own static
#   server on this jail's loopback, Lighthouse run once per page in the pinned Chrome Headless
#   Shell) and `lhci assert` with its own recommended preset, in a working folder of its own
#   (so no lighthouserc file of the site's is read, and nothing is uploaded: `lhci upload` is
#   never run). Then writes what it found: Lighthouse's category scores per page
#   (OUT/lighthouse.json) and each failed assertion as a SARIF 2.1.0 result
#   (OUT/findings.sarif.json): its level from the preset's (error: error; warn: warning),
#   located by the page's file in the site folder.
# Used by: adapters/lighthouse_ci_adapter/runner.py (run inside the entry's jail with the
#   system Python: python3 -I haskap_lhci.py ...).
#
# Exit codes: 0 collected and asserted (findings or not); 3 nothing could be collected; 4 no
# page to check; 1 anything else.

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

PRESET = "lighthouse:recommended"
LEVELS = {"error": "error", "warn": "warning"}


# Returns: A page's file in the site folder from the URL Lighthouse CI's server gave it.
def page_of(url: str) -> str:
    path = unquote(urlparse(url).path).lstrip("/")
    return path or "index.html"


# Returns: The SARIF 2.1.0 log of ``failed`` (lhci assert's assertion results).
def sarif(failed: list[dict]) -> dict:
    rules, results = {}, []
    for a in failed:
        audit = str(a.get("auditId") or a.get("name") or "assertion")
        rules[audit] = {"id": audit, "shortDescription": {"text": str(a.get("auditTitle")
                                                                       or audit)}}
        what = (f"{a.get('auditTitle') or audit}: {a.get('name')} was {a.get('actual')}, "
                f"expected {a.get('operator')} {a.get('expected')}")
        results.append({"ruleId": audit, "level": LEVELS.get(str(a.get("level")), "warning"),
                        "message": {"text": what},
                        "locations": [{"physicalLocation": {"artifactLocation": {
                            "uri": page_of(str(a.get("url") or ""))}}}]})
    return {"version": "2.1.0", "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "runs": [{"tool": {"driver": {"name": "Lighthouse CI",
                                          "informationUri": "https://github.com/GoogleChrome/lighthouse-ci",
                                          "rules": list(rules.values())}},
                      "results": results}]}


# Returns: Each page's category scores from the reports lhci collect saved in ``lhci_dir``.
def scores(lhci_dir: Path) -> list[dict]:
    out = []
    for p in sorted(lhci_dir.glob("lhr-*.json")):
        try:
            lhr = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"page": page_of(str(lhr.get("finalDisplayedUrl")
                                        or lhr.get("requestedUrl") or "")),
                    "lighthouse": lhr.get("lighthouseVersion"),
                    "scores": {k: (v or {}).get("score")
                               for k, v in (lhr.get("categories") or {}).items()}})
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", required=True)
    ap.add_argument("--lhci", required=True)
    ap.add_argument("--browser", required=True)
    ap.add_argument("--site", required=True, type=Path)
    ap.add_argument("--pages", type=int, default=10)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--timeout", type=int, default=1500)
    # Public pages to check instead of the site folder (its collect --url, each repeated).
    ap.add_argument("--url", action="append", default=[])
    args = ap.parse_args(argv)
    if not args.url and not any(args.site.rglob("*.html")):
        print("there is no page to check", file=sys.stderr)
        return 4
    args.work.mkdir(parents=True, exist_ok=True)
    common = [args.node, args.lhci]
    what = ([f"--url={u}" for u in args.url] if args.url else
            [f"--staticDistDir={args.site}", f"--maxAutodiscoverUrls={args.pages}"])
    collect = subprocess.run(
        [*common, "collect", *what, "--numberOfRuns=1", f"--chromePath={args.browser}",
         "--settings.chromeFlags=--no-sandbox --disable-gpu --no-first-run"],
        cwd=args.work, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        timeout=args.timeout, check=False)
    (args.work / "collect.log").write_text(collect.stdout + collect.stderr, encoding="utf-8")
    lhci_dir = args.work / ".lighthouseci"
    found = scores(lhci_dir)
    if collect.returncode != 0 or not found:
        print((collect.stdout + collect.stderr).strip()[-2000:], file=sys.stderr)
        return 3
    assert_run = subprocess.run(
        [*common, "assert", f"--preset={PRESET}"], cwd=args.work, stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=args.timeout, check=False)
    try:
        failed = json.loads((lhci_dir / "assertion-results.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        failed = None
    if not isinstance(failed, list):
        print((assert_run.stdout + assert_run.stderr).strip()[-2000:], file=sys.stderr)
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "lighthouse.json").write_text(json.dumps(
        {"preset": PRESET, "pages": found, "failed_assertions": len(failed)}, indent=1),
        encoding="utf-8")
    (args.out / "findings.sarif.json").write_text(json.dumps(sarif(failed), indent=1),
                                                  encoding="utf-8")
    print(json.dumps({"pages": len(found), "failed_assertions": len(failed)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
