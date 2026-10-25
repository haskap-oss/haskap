# tests/support/workcopy_world.py
# Purpose: A real run paused with work in its working copy, for the moved-copy tests.
# Used by: tests/storage/test_moved_working_copy_run.py, tests/storage/test_origin_moved_during_pause.py,
#   tests/security/test_record_isolation_runs.py, tests/spending/test_checkpoint_names.py.
# The real sandboxed `harness run` on the scripted models (tests/support/standin.py, every model
# request logged: LOGGER), against a stand-in GitHub, with its working copies in a custom
# copy_root. Its builders change the target as a person's working tree changes: a tracked file
# edited, a new file that was never in the repository, a tracked file deleted, and a backup of an
# edited file (*.orig) that the harness keeps out of the candidate and sets aside. It pauses at its
# spending threshold in review, with its builders' commands done and their work saved.

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Every model request the scripted run makes, logged on its stderr.
LOGGER = '''
# ---------------------------------------------------------------- request log
_logged_decide = llm_mod.litellm_acompletion


async def _logged(**kw):
    import json as _j, os as _o
    props = sorted(finish_props(kw))
    text = text_of(kw)
    rec = {"props": props, "messages": len(kw.get("messages") or []),
            "security": "You are a security reviewer" in text,
            "acted": any((m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"
                         for m in kw.get("messages") or [])}
    # On stderr, which the test reads: the sandbox lets the run write
    # nowhere outside its own records.
    print("STAND-IN-REQUEST " + _j.dumps(rec), file=sys.stderr, flush=True)
    return await _logged_decide(**kw)

llm_mod.litellm_acompletion = _logged
'''


# The stand-in's request log, parsed from the run's own output (STAND-IN-REQUEST lines).
def requests(output: str) -> list[dict]:
    return [json.loads(line.split(" ", 1)[1]) for line in output.splitlines()
            if line.startswith("STAND-IN-REQUEST ")]


# The run's audit events.
def audit(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]

# The builders' one command: an edit, a new file, a deletion and a backup.
BUILD = ("printf 'def total_pages(items, per_page):\\n    return -(-len(items) // per_page)\\n'"
         " > src/paginate.py.new && cp src/paginate.py src/paginate.py.orig"
         " && mv src/paginate.py.new src/paginate.py"
         " && printf '\\nfrom src.paginate import total_pages\\n\\n\\n"
         "def test_a_partial_last_page_counts():\\n    assert total_pages([1, 2, 3], 2) == 2\\n'"
         " >> test_paginate.py"
         " && printf 'Pages round up: a partial last page is a page.\\n' > PAGES.md"
         " && rm src/legacy_pages.py")

OVERRIDE = f'''
# ---------------------------------------------------------------- the builders' work
_logged_then = llm_mod.litellm_acompletion


async def _workcopy(**kw):
    props = finish_props(kw)
    acted = any((m.get("role") if isinstance(m, dict) else getattr(m, "role", "")) == "tool"
                for m in kw.get("messages") or [])
    if "implemented" in props and not acted:
        await _logged_then(**kw)          # logged, as every request is
        return scripted_model.tool_call("terminal", {{"command": {BUILD!r}}})
    return await _logged_then(**kw)

llm_mod.litellm_acompletion = _workcopy
'''

# What the paused run's builders left, by path: the exact working state a
# resume must continue from (None: deleted).
EXPECTED = {
    "src/paginate.py": "def total_pages(items, per_page):\n    return -(-len(items) // per_page)\n",
    "PAGES.md": "Pages round up: a partial last page is a page.\n",
    "src/legacy_pages.py": None,
}
ORIG = "def total_pages(items, per_page):\n    return len(items) // per_page\n"


# Writes the CLI with the scripted models, every request logged, and the builders' command above,
# to <where>/scripted_harness.py. The SCRIPTED and PROXIED texts are read from this checkout's
# tests/support/standin.py (its constants, evaluated from its syntax tree); `root` is the checkout
# whose harness the script imports (a copy made by tests/support/checkout_clone.py), else this one.
# Returns: the script path.
def script(where: Path, root: Path | None = None) -> Path:
    import ast
    import textwrap

    found = {}
    for node in ast.parse((ROOT / "tests" / "support" / "standin.py").read_text()).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                and getattr(node.targets[0], "id", None) in ("SCRIPTED", "PROXIED"):
            found[node.targets[0].id] = eval(  # the tree's own constant
                compile(ast.Expression(node.value), "standin", "eval"), {"textwrap": textwrap})
    head, tail = found["SCRIPTED"].format(root=str(root or ROOT)).split("from harness import cli\n")
    where.mkdir(parents=True, exist_ok=True)
    path = where / "scripted_harness.py"
    path.write_text(head + LOGGER + OVERRIDE + found["PROXIED"] + "from harness import cli\n" + tail)
    return path


# One test's world: its folders, config, tickets, the harness's clone of the stand-in GitHub, the
# custom copy root, the child environment and the scripted CLI.
@dataclass
class World:
    tmp: Path
    home: Path
    cfg: Path
    tickets: Path
    ticket: Path
    clone: Path
    copy_root: Path
    env: dict
    script: Path
    work: Path

    # The runs folder.
    @property
    def runs(self) -> Path:
        return self.tmp / "runs"

    # Runs the scripted harness CLI with the world's config, tickets and repository plus `args`;
    # a `run` of the configuration's own team is given the person's approval to spend at the
    # configuration's budget (standin.spending_approval).
    # Returns: the completed process (output captured; a failure does not raise).
    def harness(self, *args: str, timeout: int = 900) -> subprocess.CompletedProcess:
        if args[:1] == ("run",) and "--workflow-json" not in args:
            from tests.support.standin import spending_approval

            args = (*args, *spending_approval(self.cfg / "pipeline.yaml"))
        return subprocess.run(
            [sys.executable, str(self.script), "--config", str(self.cfg / "pipeline.yaml"),
             "--tickets-root", str(self.tickets), "--repo", str(self.clone), *args],
            cwd=self.work, env=self.env, capture_output=True, text=True, timeout=timeout,
            check=False)


# Builds the world under `tmp`: XDG folders, the seeded stand-in GitHub with one more file to
# delete, the harness's clone, a config with a 0.9 review threshold (so the run pauses in review)
# and the custom copy root, the ticket, the child environment and the script.
# Returns: the World.
def make(tmp: Path) -> World:
    from harness.github.clones import ensure_clone
    from tests.support.github_world import FULL, git
    from tests.support.standin import seed_github

    home = tmp / "home"
    xdg = {"XDG_CONFIG_HOME": home / ".config", "XDG_STATE_HOME": home / ".local/state",
           "XDG_DATA_HOME": home / ".local/share", "XDG_CACHE_HOME": home / ".cache"}
    for d in xdg.values():
        d.mkdir(parents=True)
    _bare, git_base = seed_github(tmp)
    # A file the builders delete: one more commit on the stand-in's main.
    seed = tmp / "seed"
    (seed / "src" / "legacy_pages.py").write_text("LEGACY = True\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "a file the task removes")
    git(seed, "push", "-q", "origin", "main")
    clone = ensure_clone(FULL, "main", token=None, root=xdg["XDG_DATA_HOME"] / "haskap" / "clones",
                         git_base=git_base)
    copy_root = tmp / "custom-copies"
    cfg = tmp / "cfg"
    cfg.mkdir()
    (cfg / "agents.yaml").write_text((ROOT / "config/agents.yaml").read_text())
    lines = []
    for line in (ROOT / "config/pipeline.yaml").read_text().splitlines():
        key = line.split(":", 1)[0]
        if key == "runs_root":
            line = f'runs_root: "{tmp / "runs"}"'
        elif key == "test_command":
            line = f'test_command: "{sys.executable} -m pytest -q"'
        elif key == "    review":
            line = "    review: 0.9"           # the threshold it pauses at (one candidate)
        elif key == "copy_root":
            line = f'copy_root: "{copy_root}"'
        lines.append(line)
    if not any(x.startswith("copy_root:") for x in lines):
        lines.append(f'copy_root: "{copy_root}"')
    lines += [f'snapshot_root: "{tmp / "snapshots"}"']
    (cfg / "pipeline.yaml").write_text("\n".join(lines) + "\n")
    tickets = tmp / "tickets"
    tickets.mkdir()
    ticket = tickets / "0001-T-1.md"
    ticket.write_text(
        "# T-1: total_pages drops the final partial page.\n\n"
        "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
        "## Problem\n\nsrc/paginate.py:total_pages floors: total_pages([1,2,3], 2) returns 1 "
        "where it must return 2. Use ceiling division, add a regression test, note the rule "
        "in PAGES.md and remove the unused src/legacy_pages.py.\n\n"
        "## Expected files\n\n- src/paginate.py\n- test_paginate.py\n- src/legacy_pages.py\n\n"
        "## New files\n\n- PAGES.md\n\n"
        "## Definition of done\n\n1. total_pages([1,2,3], 2) == 2. 2. The suite passes.\n\n"
        "## Notes\n\n(none)\n")
    base_env = {k: v for k, v in os.environ.items() if not k.startswith(("HASKAP_", "XDG_"))}
    keep = {k: v for k, v in os.environ.items() if k.startswith("HASKAP_")
            and k not in ("HASKAP_ROOTS_HOME", "HASKAP_ARCHIVE_ROOT", "HASKAP_SCRIPTED_TOKENS")}
    (tmp / "rt").mkdir(mode=0o700)
    env = {**base_env, **{k: str(v) for k, v in xdg.items()}, **keep,
           "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
           "ANTHROPIC_API_KEY": "sk-test", "OPENAI_API_KEY": "sk-test",
           "XDG_RUNTIME_DIR": str(tmp / "rt"), "HASKAP_SCRIPTED_TOKENS": "4000",
           "HASKAP_ARCHIVE_ROOT": str(tmp / "archive"), "HASKAP_ROOTS_HOME": str(home)}
    work = tmp / "work"
    return World(tmp=tmp, home=home, cfg=cfg, tickets=tickets, ticket=ticket, clone=clone,
                 copy_root=copy_root, env=env, script=script(work / "bin"), work=work)


# Runs until it pauses.
# Returns: (run id, its working copy, its stderr).
# Errors: AssertionError when no run id is printed or the outcome is not paused_budget.
def pause(w: World) -> tuple[str, Path, str]:
    first = w.harness("run", "--ticket", str(w.ticket))
    out = first.stdout + first.stderr
    ids = [line.split()[2] for line in out.splitlines() if line.startswith("run id:")]
    assert ids, out[-3000:]
    run_dir = w.runs / ids[0]
    log = audit(run_dir)
    [outcome] = [e for e in log if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "paused_budget", out[-3000:]
    [wc] = [e for e in log if e["event"] == "working_copy"]
    return ids[0], Path(wc["path"]), first.stderr


# Approves the paused run's latest checkpoint for 40 USD.
# Returns: the approval id.
def approve(w: World, run_id: str) -> str:
    from harness.record import checkpoints

    paused = w.runs / run_id
    cp = checkpoints.latest(paused)
    return checkpoints.approve(paused, checkpoint_id=cp["checkpoint_id"],
                               checkpoint_sha=cp["sha256"], amount_usd=40.0, key=f"tab-{run_id}",
                               base_usd=float(cp["envelope_usd"]))["approval_id"]


# Resumes `run_id` as `new_id` with the budget approval.
# Returns: the completed process.
def resume(w: World, run_id: str, new_id: str, approval: str) -> subprocess.CompletedProcess:
    return w.harness("resume", "--new-run-id", new_id, "--budget-approval", approval, run_id)


# The logged requests that were builders' (their finish tool has `implemented`).
def builder_requests(stderr: str) -> list[dict]:
    return [r for r in requests(stderr) if "implemented" in r["props"]]


# The run's terminal spans whose input names legacy_pages (the builders' command); [] without spans.
def commands(run_dir: Path) -> list[dict]:
    try:
        spans = [json.loads(x) for x in (run_dir / "spans.jsonl").read_text().splitlines()]
    except FileNotFoundError:
        return []
    return [s for s in spans if s.get("tool_name") == "terminal"
            and "legacy_pages" in json.dumps(s.get("tool_input"))]
