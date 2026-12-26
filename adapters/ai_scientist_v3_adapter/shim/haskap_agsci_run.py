# adapters/ai_scientist_v3_adapter/shim/haskap_agsci_run.py
# Purpose: Runs AI-Scientist-v3's pipeline (catalog_upstream/ai-scientist-v3, unmodified) once, through
#   its own command, `agsci run <task folder> key=value...` (src.agsci.main), inside the entry's
#   jail: its task folder (the one given, else the example the task names, else one holding
#   only the task's words, which its task_drafting phase drafts the rest of), its agent (the
#   one Haskap chose, with the run's model), its own container mode (its default) on Haskap's
#   container daemon with its agent image (built here from the adapter's pinned Containerfile
#   the first time the daemon does not have it), its own default phases, its run folder under
#   the outputs folder (study/), and the budgets and Hydra overrides the task's settings lines
#   give. Then writes Haskap's record (run.json: each phase's state, where its paper is) and a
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
# Its pipeline's own default phases (src/pipeline/config.py PipelineExecutionConfig.phases).
DEFAULT_PHASES = "task_drafting,investigation,ablations,final_evaluation,posthoc,paper"
_LINE = re.compile(r"^\s*(ideas|replications|analyses|ablations|repairs|refs|paper|example|agent|"
                   r"phases)\s*:\s*([\w.,-]+)\s*$",
                   re.IGNORECASE)
# Its OpenAlex polite-pool email (a plain contact address, not a key): its literature search
# sends it so OpenAlex serves the run from its faster pool (src/orchestrator/semantic_scholar.py,
# OPENALEX_EMAIL). A separate matcher because an email's @ is not in _LINE's value class.
_OPENALEX = re.compile(r"^\s*openalex\s*:\s*(\S+@\S+\.\S+)\s*$", re.IGNORECASE)
# A Hydra override of its own (`investigation.execution.workers=2`, `paper.review_rounds=1`,
# `+preset=grpo`), as a leading line of the task.
_OVERRIDE = re.compile(r"^\s*([+~]?[A-Za-z_][\w-]*(?:\.[\w-]+)*=\S.*?)\s*$")
# What Haskap sets itself and a task's override may not: its agent and model (the run's), its
# container (Haskap's daemon and image), where it writes, and its run's id.
OWNED = ("agent.name", "agent.model", "container.enabled", "container.image",
         "container.env_file", "container.auth_root", "paths.results_root", "run_id")


# Returns: ({phase: how it ended}, why a phase of the study in ``study`` failed or "") from its
#   own record of the run (pipeline_events.jsonl) and what its paper's checks say (the first of
#   its strategy's hard errors).
def ended_phases(study: Path) -> tuple[dict[str, str], str]:
    ended: dict[str, str] = {}
    why = ""
    for events in sorted(study.rglob("pipeline_events.jsonl")):
        for line in events.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            fields = event.get("fields") or {}
            if event.get("event") != "phase_end" or not fields.get("phase_name"):
                continue
            ended[str(fields["phase_name"])] = str(fields.get("status") or "")
            if fields.get("status") == "failed" and fields.get("reason"):
                why = f"{fields.get('label') or fields['phase_name']}: {fields['reason']}"
        checks = events.parent / "paper" / "strategy_validation_feedback.json"
        if ended.get("paper") == "failed" and checks.is_file():
            try:
                said = json.loads(checks.read_text(encoding="utf-8")).get("hard_errors") or []
            except (ValueError, AttributeError):
                said = []
            why = str(said[0]) if said else why
    return ended, why[:1500]


# Returns: (the task's words, its settings {name: value}, its Hydra overrides) from its text:
#   leading settings and override lines are taken off.
# Errors: ValueError for an override of what Haskap sets itself (OWNED).
def settings_of(text: str) -> tuple[str, dict[str, str], list[str]]:
    lines = text.strip().splitlines()
    got: dict[str, str] = {}
    overrides: list[str] = []
    while lines:
        if m := _LINE.match(lines[0]):
            got[m.group(1).lower()] = m.group(2)
        elif m := _OPENALEX.match(lines[0]):
            got["openalex"] = m.group(1)
        elif m := _OVERRIDE.match(lines[0]):
            key = m.group(1).split("=", 1)[0].lstrip("+~")
            if any(key == o or key.startswith(o + ".") for o in OWNED):
                raise ValueError(f"{key} is set by Haskap for the run")
            overrides.append(m.group(1))
        else:
            break
        lines = lines[1:]
    return "\n".join(lines).strip(), got, overrides


# Returns: The problem building its agent image ``tag`` from ``context`` on the run's container
#   daemon (through `docker`, its output on ours), or "" when the daemon has it.
def ensure_image(tag: str, context: Path) -> str:
    have = subprocess.run(["docker", "image", "inspect", tag], capture_output=True, text=True,
                          check=False, timeout=120)
    if have.returncode == 0:
        return ""
    print(f"Building its agent image {tag} (the first run only)", flush=True)
    built = subprocess.run(["docker", "build", "--pull=false", "-t", tag, "-f",
                            str(context / "Containerfile"), str(context)], check=False)
    return "" if built.returncode == 0 else f"its agent image did not build (exit {built.returncode})"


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
        # Only the task's words: its task_drafting phase drafts the rest from them.
        if not words:
            raise ValueError("it needs a task: what to study, a task folder or an example")
        dest.mkdir(parents=True)
    if words and not (dest / "task.md").is_file():
        (dest / "task.md").write_text(words + "\n", encoding="utf-8")
    return dest


# Returns: Its exit status, after its own `agsci review <paper>` (src/agsci/review.py: its
#   reviewer on the paper, its OpenAI settings from the environment, Haskap's tool route) wrote
#   the review to review.json, with Haskap's record (run.json) and summary.
def review(paper: Path, source: Path, out: Path, work: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "src.agsci.main", "review", str(paper),
           "--output", str(out / "review.json")]
    done = subprocess.run(cmd, cwd=str(source), check=False, text=True, errors="replace",
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    sys.stdout.write(done.stdout)
    (work / "agsci.log").write_text(done.stdout, encoding="utf-8")
    ok = done.returncode == 0 and (out / "review.json").is_file()
    record = {"returncode": done.returncode, "phases": {"review": "completed" if ok else "failed"},
              "paper": paper.name, "error": "" if ok else (done.stdout.strip().splitlines()
                                                         or [f"exit {done.returncode}"])[-1][:500]}
    (out / "run.json").write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    (out / "summary.md").write_text(
        f"# AI-Scientist-v3's review of {paper.name}\n\n"
        + ("The review is in review.json.\n" if ok else f"It did not finish: {record['error']}\n"),
        encoding="utf-8")
    return 0 if ok else 3


def main() -> int:
    ap = argparse.ArgumentParser()
    for name in ("--source", "--out", "--work"):
        ap.add_argument(name, required=True)
    ap.add_argument("--task", default="")
    ap.add_argument("--model", default="")
    # `agsci review` on a paper, or `agsci doctor` with the run's own settings, instead of a
    # study; an earlier run's outputs to resume.
    ap.add_argument("--review", default="")
    ap.add_argument("--doctor", action="store_true")
    ap.add_argument("--previous", default="")
    # Its agent (agent.name): the one Haskap chose for the run's connection (claude, codex or
    # opencode), each the host agent Haskap wrapped with its controls.
    ap.add_argument("--agent", default="claude", choices=("claude", "codex", "opencode", "pi",
                                                             "gemini"))
    ap.add_argument("--study", default="")
    args = ap.parse_args()
    out, work, source = Path(args.out), Path(args.work), Path(args.source)
    if args.review:
        return review(Path(args.review), source, out, work)
    try:
        words, settings, hydra = settings_of(Path(args.task).read_text(encoding="utf-8"))
        task = task_folder(work, source, Path(args.study) if args.study else None,
                           settings.get("example", ""), words)
    except (OSError, ValueError) as exc:
        print(f"AI-Scientist-v3 could not start: {exc}", file=sys.stderr)
        return 2
    # The task's OpenAlex contact email (openalex:), for its literature search's faster pool;
    # in the orchestrator's environment and, by the containers' pass list, its agents' too.
    if settings.get("openalex"):
        os.environ["OPENALEX_EMAIL"] = settings["openalex"]
    image = os.environ.get("HASKAP_AGSCI_IMAGE", "")
    # (Its own dry run, which starts nothing, needs no image built.)
    if image and os.environ.get("HASKAP_AGSCI_DRY_RUN") != "1":
        why = ensure_image(image, Path(os.environ["HASKAP_AGSCI_IMAGE_CONTEXT"]))
        if why:
            print(f"AI-Scientist-v3 could not start: {why}", file=sys.stderr)
            return 2
    phases = settings.get("phases", DEFAULT_PHASES)
    if settings.get("paper", "on").lower() in ("off", "no", "false", "0"):
        phases = ",".join(p for p in phases.split(",") if p != "paper")
    resume = []
    if args.previous:
        # An earlier run's study, continued where it stopped (its own resume, which does not
        # draft its task again).
        earlier = Path(args.previous) / "study"
        if not earlier.is_dir():
            print("AI-Scientist-v3 could not start: the earlier run's outputs have no study/",
                  file=sys.stderr)
            return 2
        if (out / "study").exists():
            shutil.rmtree(out / "study")
        shutil.copytree(earlier, out / "study", symlinks=True)
        phases = ",".join(p for p in phases.split(",") if p != "task_drafting")
        resume = ["investigation.execution.resume=true"]
    overrides = [f"agent.name={args.agent}", f"agent.model={args.model}",
                 # Its own container mode on Haskap's daemon, with Haskap's image; no .env of
                 # credentials (its agents' are Haskap's, through their wrappers), and its
                 # agents' sign-ins seeded from the run's own home (which holds none).
                 *(("container.enabled=true", f"container.image={image}",
                    "container.env_file=", f"container.auth_root={os.environ.get('HOME', '~')}")
                   if image else ("container.enabled=false",)),
                 f"paths.results_root={out / 'study'}", "run_id=haskap",
                 f"execution.phases={phases}",
                 *(f"{SETTINGS[k]}={int(v)}" for k, v in settings.items() if k in SETTINGS),
                 # Its references: at most five more than the fewest asked for.
                 *((f"paper.paper_max_refs={int(settings['refs']) + 5}",)
                   if "refs" in settings else ()),
                 *resume, *hydra]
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
    if args.doctor:
        # Its own checks, with the settings a study here runs with (its `run` quotes a list of
        # phases for Hydra itself; its `doctor` does not), its libraries' warnings left out.
        overrides = [f"execution.phases='{o.partition('=')[2]}'"
                     if o.startswith("execution.phases=") else o for o in overrides]
        done = subprocess.run([sys.executable, "-W", "ignore", "-m", "src.agsci.main", "doctor",
                               str(task), *overrides],
                              cwd=str(source), check=False, text=True, errors="replace",
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        log.write_text(done.stdout, encoding="utf-8")
        sys.stdout.write(done.stdout)
        (out / "doctor.md").write_text("# agsci doctor\n\n```\n" + done.stdout.strip()
                                       + "\n```\n", encoding="utf-8")
        (out / "run.json").write_text(json.dumps(
            {"returncode": done.returncode, "phases": {"doctor": "completed"
                                                       if done.returncode == 0 else "failed"},
             "error": "" if done.returncode == 0 else "some of its checks failed"},
            indent=1) + "\n", encoding="utf-8")
        (out / "summary.md").write_text("Its checks are in doctor.md.\n", encoding="utf-8")
        return 0 if done.returncode == 0 else 3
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
    ended, why = ended_phases(out / "study")
    pdfs = sorted(str(p.relative_to(out)) for p in (out / "study").rglob("paper.pdf"))
    record = {"returncode": code, "phases": ended, "paper": pdfs[0] if pdfs else "",
              "task": task.name, "settings": settings,
              "error": "" if code == 0 else why or (text.strip().splitlines() or
                                                    [f"exit {code}"])[-1][:500]}
    (out / "run.json").write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8")
    lines = [f"# AI-Scientist-v3 on {task.name}", "",
             *(f"- {k}: {v}" for k, v in ended.items()), "",
             f"Paper: {record['paper']}" if pdfs else "No paper was written.",
             *(("", f"Why: {why}") if why else ()),
             "", "Its whole run folder is in the outputs, under study/."]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if code != 0:
        return 3
    return 0 if all(v in ("completed", "degraded") for v in ended.values()) else 3


if __name__ == "__main__":
    sys.exit(main())
