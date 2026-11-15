# adapters/promptfoo_adapter/shim/haskap_promptfoo.py
# Purpose: promptfoo, unmodified, on the pinned Node: its documented `promptfoo eval`, in one of
#   two modes, then what it found as SARIF 2.1.0 (OUT/findings.sarif.json: each failed test
#   or rubric an error, located by its file), its own results (OUT/results.json) and a short
#   report (OUT/report.md):
#   * judge: its standalone assertions mode (--assertions with --model-outputs) over the files
#     given, one llm-rubric assertion with the person's rubric, graded by the run's model
#     (--grader): no other model is asked;
#   * eval: the person's promptfooconfig.yaml as it is, its providers replaced by the run's
#     model (--providers) and its grader the same (--grader).
#   Everything else of promptfoo's that could reach out is off by its own settings (telemetry,
#   update checks, sharing, remote generation), it writes no database (--no-write), keeps no
#   cache (--no-cache), and its home and config folder are the run's scratch.
# Used by: adapters/promptfoo_adapter/runner.py (run inside the entry's jail with the system
#   Python: python3 -I haskap_promptfoo.py ...).
#
# Exit codes: 0 it evaluated (failures or not); 3 it could not evaluate; 4 nothing to judge;
# 1 anything else.

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

TEXT = (".md", ".markdown", ".txt", ".rst", ".html", ".htm", ".json", ".yaml", ".yml",
        ".csv", ".tex")
MAX_FILES = 20
MAX_CHARS = 50_000


# Returns: The files to judge under ``root`` (text files, no hidden folder, sorted, at most
#   MAX_FILES), relative.
def files_in(root: Path) -> list[str]:
    out = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        if p.suffix.lower() in TEXT and p.is_file() and not p.is_symlink() and not any(
                s.startswith(".") or s == "node_modules" for s in rel.parts):
            out.append(rel.as_posix())
    return out[:MAX_FILES]


# Returns: The SARIF 2.1.0 log of promptfoo's failed results in ``results`` (its -o JSON),
#   each located by ``where(result)``.
def sarif(results: list[dict], where) -> dict:
    out = []
    for r in results:
        if r.get("success"):
            continue
        grade = r.get("gradingResult") or {}
        why = str(grade.get("reason") or r.get("error") or "it did not pass")[:1500]
        test = (r.get("testCase") or {}).get("description") or ""
        out.append({"ruleId": "llm-rubric" if r.get("_judge") else "promptfoo-test",
                    "level": "error",
                    "message": {"text": (f"{test}: " if test else "") + why},
                    "locations": [{"physicalLocation": {"artifactLocation": {
                        "uri": where(r)}}}],
                    "properties": {"score": grade.get("score")}})
    return {"version": "2.1.0", "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
            "runs": [{"tool": {"driver": {"name": "promptfoo",
                                          "informationUri": "https://github.com/promptfoo/promptfoo",
                                          "rules": [{"id": "llm-rubric"},
                                                    {"id": "promptfoo-test"}]}},
                      "results": out}]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", required=True)
    ap.add_argument("--promptfoo", required=True)
    ap.add_argument("--mode", choices=("judge", "eval"), required=True)
    ap.add_argument("--root", required=True, type=Path)
    ap.add_argument("--rubric", type=Path)
    ap.add_argument("--config", type=Path)
    ap.add_argument("--provider", required=True)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--timeout", type=int, default=1500)
    args = ap.parse_args(argv)
    work = args.work
    work.mkdir(parents=True, exist_ok=True)
    results_file = work / "results.json"
    common = ["--grader", args.provider, "-o", str(results_file), "--no-write", "--no-cache",
              "--no-table", "--no-progress-bar", "--no-share", "-j", "1"]
    if args.mode == "judge":
        names = files_in(args.root)
        if not names:
            print("there is nothing to judge", file=sys.stderr)
            return 4
        rubric = args.rubric.read_text(encoding="utf-8").strip()
        outputs = [{"output": (args.root / n).read_text(encoding="utf-8",
                                                         errors="replace")[:MAX_CHARS],
                    "tags": [n]} for n in names]
        (work / "outputs.json").write_text(json.dumps(outputs), encoding="utf-8")
        # JSON is YAML: promptfoo reads it as its assertions file.
        (work / "assertions.yaml").write_text(json.dumps(
            [{"type": "llm-rubric", "value": rubric}]), encoding="utf-8")
        cmd = [args.node, args.promptfoo, "eval", "--assertions", "assertions.yaml",
               "--model-outputs", "outputs.json", *common]
    else:
        cmd = [args.node, args.promptfoo, "eval", "-c", str(args.config),
               "--providers", args.provider, *common]
    ran = subprocess.run(cmd, cwd=work, stdin=subprocess.DEVNULL, capture_output=True,
                         text=True, timeout=args.timeout, check=False)
    (work / "promptfoo.log").write_text(ran.stdout + ran.stderr, encoding="utf-8")
    try:
        doc = json.loads(results_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print((ran.stdout + ran.stderr).strip()[-2000:], file=sys.stderr)
        return 3
    rows = ((doc.get("results") or {}).get("results") or []) if isinstance(doc, dict) else []
    if not rows:
        print((ran.stdout + ran.stderr).strip()[-2000:], file=sys.stderr)
        return 3
    for r in rows:
        r["_judge"] = args.mode == "judge"
    if args.mode == "judge":
        def where(r):
            tags = str((r.get("vars") or {}).get("tags") or "")
            return tags or "?"
    else:
        rel = args.config.name

        def where(r):
            return rel
    passed = sum(1 for r in rows if r.get("success"))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "results.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    (args.out / "findings.sarif.json").write_text(json.dumps(sarif(rows, where), indent=1),
                                                  encoding="utf-8")
    lines = [f"# promptfoo {args.mode}", "", f"{passed} of {len(rows)} passed.", ""]
    for r in rows:
        grade = r.get("gradingResult") or {}
        lines.append(f"- **{'pass' if r.get('success') else 'fail'}** {where(r)}"
                     + (f" (score {grade.get('score')})" if grade.get("score") is not None
                        else "") + f": {str(grade.get('reason') or r.get('error') or '')[:500]}")
    (args.out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"passed": passed, "total": len(rows)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
