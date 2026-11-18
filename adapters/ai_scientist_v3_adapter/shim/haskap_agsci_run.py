# adapters/ai_scientist_v3_adapter/shim/haskap_agsci_run.py
# Purpose: Runs AI-Scientist-v3's pipeline (catalog_upstream/ai-scientist-v3, unmodified) once, through
#   its own command, `agsci run <task folder> key=value...` (src.agsci.main), inside the entry's
#   jail: its task folder (the one given, else the example the task names, else one it drafts
#   from the task's words), its agent Claude Code with the run's model, no container, its run
#   folder under the outputs folder (study/), and the budgets the task's settings lines give.
#   Then writes Haskap's record (run.json: each phase's state, where its paper is) and a
#   summary (summary.md) from what it printed and wrote.
# Used by: adapters/ai_scientist_v3_adapter/runner.py (the entry point's command).
#
# Exit codes: 0 every phase it ran completed (or was degraded, as it reports a phase it can do
# without); 3 a phase failed; 2 it could not start.

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# A settings line of the task and the pipeline key it sets.
SETTINGS = {
    "ideas": "investigation.execution.max_idea_cycles",
    "replications": "ablations.execution.num_replications",
    "analyses": "posthoc.execution.max_selected_analyses",
    "ablations": "ablations.execution.max_ablations",
    "repairs": "paper.paper_max_repair_rounds",
    "refs": "paper.paper_min_refs",
}
# The phases it runs without a container (its own config refuses task_drafting and
# final_evaluation unless container.enabled=true, and Haskap gives it no Docker).
ALL_PHASES = "investigation,ablations,posthoc,paper"
_LINE = re.compile(r"^\s*(ideas|replications|analyses|ablations|repairs|refs|paper|example)"
                   r"\s*:\s*([\w.-]+)\s*$",
                   re.IGNORECASE)
_PHASE_END = re.compile(r"\bphase_end\b.*?\bphase_name=(\w+).*?\bstatus=(\w+)")


# Returns: (the task's words, its settings {name: value}) from its text: leading settings lines
#   are taken off.
def settings_of(text: str) -> tuple[str, dict[str, str]]:
    lines = text.strip().splitlines()
    got: dict[str, str] = {}
    while lines and (m := _LINE.match(lines[0])):
        got[m.group(1).lower()] = m.group(2)
        lines = lines[1:]
    return "\n".join(lines).strip(), got


# Returns: The task folder to run, made in ``work``: a copy of ``study`` when given, else of the
#   example named, else a new folder holding only task.md (its own drafting phase writes the
#   rest from it).
def task_folder(work: Path, source: Path, study: Path | None, example: str, words: str) -> Path:
    name = (study.name if study is not None else example) or "study"
    dest = work / "tasks" / re.sub(r"[^A-Za-z0-9_-]", "_", name)
    if dest.exists():
        shutil.rmtree(dest)
    if study is not None:
        shutil.copytree(study, dest, symlinks=False)
    elif example:
        src = source / "examples" / example
        if not src.is_dir():
            raise ValueError(f"it has no example {example!r}")
        shutil.copytree(src, dest, symlinks=False)
    else:
        raise ValueError("it needs a task folder with its evaluator (or `example: circpack`): "
                         "drafting one from words alone is its task_drafting phase, which runs "
                         "only in its container")
    if words and not (dest / "task.md").is_file():
        (dest / "task.md").write_text(words + "\n", encoding="utf-8")
    return dest


def main() -> int:
    ap = argparse.ArgumentParser()
    for name in ("--task", "--source", "--out", "--work", "--model"):
        ap.add_argument(name, required=True)
    ap.add_argument("--study", default="")
    args = ap.parse_args()
    out, work, source = Path(args.out), Path(args.work), Path(args.source)
    words, settings = settings_of(Path(args.task).read_text(encoding="utf-8"))
    try:
        task = task_folder(work, source, Path(args.study) if args.study else None,
                           settings.get("example", ""), words)
    except (OSError, ValueError) as exc:
        print(f"AI-Scientist-v3 could not start: {exc}", file=sys.stderr)
        return 2
    paper = settings.get("paper", "on").lower() not in ("off", "no", "false", "0")
    phases = ALL_PHASES if paper else ALL_PHASES.removesuffix(",paper")
    overrides = ["agent.name=claude", f"agent.model={args.model}", "container.enabled=false",
                 f"paths.results_root={out / 'study'}", "run_id=haskap",
                 f"execution.phases={phases}",
                 *(f"{SETTINGS[k]}={int(v)}" for k, v in settings.items() if k in SETTINGS),
                 # Its references: at most five more than the fewest asked for.
                 *((f"paper.paper_max_refs={int(settings['refs']) + 5}",)
                   if "refs" in settings else ())]
    if os.environ.get("HASKAP_AGSCI_PHASES"):
        phases = os.environ["HASKAP_AGSCI_PHASES"]
        overrides = [o for o in overrides if not o.startswith("execution.phases=")]
        overrides.append(f"execution.phases={phases}")
    if os.environ.get("HASKAP_AGSCI_DRY_RUN") == "1":
        # Its own dry run (tests): the configuration checked and its commands printed.
        overrides.append("execution.dry_run=true")
    out.mkdir(parents=True, exist_ok=True)
    if os.environ.get("AGENTIC_TEMP_ROOT"):
        Path(os.environ["AGENTIC_TEMP_ROOT"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    log = work / "agsci.log"
    cmd = [sys.executable, "-m", "src.agsci.main", "run", str(task), *overrides]
    print("agsci run " + " ".join(cmd[4:]), flush=True)
    with open(log, "w", encoding="utf-8") as fh:
        proc = subprocess.Popen(cmd, cwd=str(work), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors="replace")
        assert proc.stdout is not None
        for line in proc.stdout:
            fh.write(line)
            sys.stdout.write(line)
        code = proc.wait()
    text = log.read_text(encoding="utf-8", errors="replace")
    ended = {m.group(1): m.group(2) for m in _PHASE_END.finditer(text)}
    pdfs = sorted(str(p.relative_to(out)) for p in (out / "study").rglob("paper.pdf"))
    record = {"returncode": code, "phases": ended, "paper": pdfs[0] if pdfs else "",
              "task": task.name, "settings": settings,
              "error": "" if code == 0 else text.strip().splitlines()[-1][:500] if text.strip()
              else f"exit {code}"}
    (out / "run.json").write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    lines = [f"# AI-Scientist-v3 on {task.name}", "",
             *(f"- {k}: {v}" for k, v in ended.items()), "",
             f"Paper: {record['paper']}" if pdfs else "No paper was written.",
             "", "Its whole run folder is in the outputs, under study/."]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if code != 0:
        return 3
    return 0 if all(v in ("completed", "degraded") for v in ended.values()) else 3


if __name__ == "__main__":
    sys.exit(main())
