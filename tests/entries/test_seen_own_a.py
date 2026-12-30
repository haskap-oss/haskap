# tests/entries/test_seen_own_a.py
# Purpose: How the steps of projects with their own agents (aide to videolingo) are seen while they
#   run: each adapter says it of every step of every entry point, the lines a project or Haskap's
#   shim prints move its graph in their order and nothing else it prints does, each line a rule
#   waits for is one the shim really prints, and the shims' own parts that print them.
# Used by: pytest (scripts/run_tests.py collects it). Offline: records only, no jail.

from __future__ import annotations

import ast
import importlib.util
import re
import sys
import threading
import types

import pytest

from harness.entries import registry, signals
from harness.paths import harness_root

ADAPTERS = ("aide", "aider", "artex", "bambooai", "bernstein", "browser-use", "claude-code", "codex",
            "codex-security", "copilot-cli", "crewai", "gascity", "gemini-cli", "goose",
            "gpt-researcher", "hermes-agent", "jcode", "kimi-cli", "opencode", "openhands",
            "paper-qa", "pdf-math-translate", "pi", "pr-agent", "promptfoo", "pynguin", "qwen-code",
            "ralph-orchestrator", "roo-cli", "shinka-evolve", "spec-kit", "strix", "videolingo")


@pytest.mark.parametrize("entry", ADAPTERS)
def test_every_step_says_how_it_is_seen(entry):
    m = registry.load_one(entry).manifest
    assert signals.gaps(m) == {} and signals.problems(m) == []
    steps = {s for p in m.entry_points for s in m.graph.flow(p.id).step_ids()}
    after = [b.after for b in m.injection.between]
    assert after and set(after) <= steps
    # A run is held after a step only when something shows that step.
    dark = {r.step for p in m.entry_points for r in m.signals.for_point(p.id) if r.unseen}
    assert not set(after) & dark


# Returns: The step ``line`` moves the graph of ``point`` of ``entry`` to ("" for none).
def _step(entry: str, point: str, line: str) -> str:
    rules = registry.load_one(entry).manifest.signals.for_point(point)
    return next((r.step for r in rules
                 if signals.matches(r, {"kind": "tool", "log": True, "text": line})), "")


# (entry, entry point): what it prints, in its order, and the step each line begins ("" none).
PRINTED = {
    ("aide", "experiment"): [
        ("Copying the data into the workspace", "preview"), ("Previewing the data", "preview"),
        ("Choosing what to work on next", "policy"), ("Writing a plan and a script", "coder"),
        ("Running the script", "script"), ("Reviewing the script's output", "reviewer"),
        ("Writing the report", "report"), ("haskap_aide_run: AIDE kept no best solution", ""),
        ("Putting the best solution into your working copy", "best")],
    ("aider", "change"): [
        ("Aider v0.86.3", ""), ("Tokens: 2.3k sent, 120 received.", "agent"),
        ("Applied edit to app.py", "files"), ("Creating empty file new.py", "files")],
    ("artex", "test"): [
        ("[haskap_artex] PostgreSQL is ready", "appliance"),
        ("[haskap_artex] the panel is ready", "appliance")],
    ("bambooai", "analyse"): [
        ("Loading your data", "data"), ("Choosing its next action", "analyst"),
        ("Running a notebook cell", "cell"), ("Searching the web", "source"),
        ("Reading a source", "source"), ("Reviewing its own work", "analyst"),
        ("Drawing the report's figures", "plotter"), ("Checking the report's numbers", "guards"),
        ("Rewriting the report in plain language", "rewriter"),
        ("Running its cells again in a fresh process", "rerun")],
    ("bernstein", "compete"): [
        ("Starting the task server", "server"), ("Attempt 1 starts", "attempt-1"),
        ("Attempt 2 starts", "attempt-2"), ("Attempt 1 is working", "attempt-1"),
        ("Running your tests on attempt 1", "tests-1"),
        ("Running your tests on attempt 12", "tests-2"), ("Reviewing attempt 1", "review-1"),
        ("Reviewing attempt 2", "review-2"), ("Picking the winner", "pick")],
    ("bernstein", "orchestrate"): [
        ("Bernstein: the manager plans the tasks", "manager"),
        ("Bernstein: backend works on Add a page", "agents"),
        ("Bernstein: done: Add a page", "checks"),
        ("Bernstein: not done: Add a page (its test failed)", "checks"),
        ("Bernstein: putting what was merged in your working copy", "bring"),
        ("Bernstein: asking you about the pull request", "pull-request")],
    ("browser-use", "browse"): [
        ("Choosing its first step", "agent"), ("Chose its next step", "agent"),
        ("Running a cell in the browser", "cell"), ("Reading the output of its cell", "results"),
        ("Delivering its answer", "deliver"), ("Judging the run", "judge"),
        ("Using your tool save_note", "own"), ("Asking you what to do next", "you")],
    ("claude-code", "change"): [
        ("Choosing its next step", "agent"), ("Its sub-agent starts: Read the tests", "subagent")],
    ("codex", "change"): [
        (('{"type":"item.started","item":{"id":"item_4","type":"collab_tool_call",'
         '"tool":"spawn_agent","sender_thread_id":"t"}}'), "subagent"),
        (('{"type":"item.started","item":{"id":"item_5","type":"collab_tool_call",'
         '"tool":"wait","sender_thread_id":"t"}}'), ""),
        ('{"type":"question.asked","question":"Which one?"}', "question"),
        ('{"type":"item.started","item":{"id":"item_6","type":"image_generation"}}', "picture"),
        ('{"type":"memories.started"}', "memory")],
    ("codex-security", "scan"): [
        ("[00:00] Preparing scan", "lead"),
        ("[00:31] Scan phase: building threat model (0/12 files).", "lead"),
        ("[01:31] Running scan: building threat model · Files: 0/12", ""),
        ("[03:10] Scan phase: reviewing files (3/12 files).", "investigators"),
        ("[104:10] Scan phase: writing report (12/12 files).", "findings")],
    ("crewai", "report"): [
        ("crewAI: loading the project", ""), ("crewAI: Task Execution Planner is working", "planner"),
        ("crewAI: the crew's tasks begin", "kickoff"), ("crewAI: Crew Manager is working", "manager"),
        ("crewAI: Senior Researcher is working", "researcher"),
        ("crewAI: Senior Researcher uses haskap_search", "tools"),
        ("crewAI: Senior Researcher looks in your documents", "tools"),
        ("crewAI: Crew Manager asks a coworker, Reporting Analyst", "ask"),
        ("crewAI: Reporting Analyst is working", "analyst"), ("crewAI: Editor is working", "editor")],
    ("crewai", "run"): [
        ("crewAI: loading the project", "load"), ("crewAI: flow step begin", "flow"),
        ("crewAI: Poet is working", "agents"), ("crewAI: Poet uses a_tool", "tools"),
        ("crewAI: Poet asks a coworker, Critic", "delegate"), ("crewAI: asking you", "you"),
        ("crewAI: keeping the result", "collect")],
    ("gascity", "collaborate"): [
        ("10:00:01 $ gc init --template gastown -> 0", ""),
        ("10:00:09 The Mayor has the task", "mayor"),
        ("10:01:00 Polecat 1 works on: Add the flag", "polecat-1"),
        ("10:01:00 Polecat 2 works on: Document it", "polecat-2"),
        ("10:03:00 Your pack's painter-2 (codex) has: Draw it", "pack-agents"),
        ("10:05:00 The Refinery has: Add the flag", "refinery")],
    ("gpt-researcher", "research"): [
        ("Picking its role", "chooser"), ("Searching the web for the question itself", "first"),
        ("Planning its sub-queries", "planner"),
        ("Searching your documents for a sub-query", "docs"), ("Reading the pages you gave", "pages"),
        ("Searching the web for a sub-query", "web"), ("Asking your MCP servers", "mcp"),
        ("Searching arXiv", "arxiv"), ("Picking the passages that fit", "rank"),
        ("Writing the report", "writer"), ("Drawing the report's pictures", "pictures"),
        ("Writing the report's PDF and Word copies", "copies")],
    ("gpt-researcher", "multi-agent"): [
        ("First research on the question", "first"), ("Planning the report's sections", "planner"),
        ("Showing you its plan", "you"),
        ("Researching a section", "researcher"), ("Reviewing a section's draft", "reviewer"),
        ("Revising a section's draft", "reviser"),
        ("Writing the introduction and conclusion", "writer"),
        ("Checking the report's facts", "facts"), ("Adding charts", "charts"),
        ("Publishing the report", "publisher")],
    ("openhands", "solve"): [
        ("Choosing its next step", "agent"), ("Running a command", "terminal"),
        ("Working on a file", "editor"), ("Updating its plan", "tracker"),
        ("Using its browser", "browser"), ("Giving work to a sub-agent", "subagent"),
        ("Running a workflow", "workflow"), ("Starting a child conversation", "child"),
        ("Waiting for its child conversations", "child"),
        ("OpenHands finished its task.", "")],
    ("paper-qa", "answer"): [
        ("Searching the web for papers", "webpapers"), ("Web pages added as papers: 3", ""),
        ("Reading the papers into its index", "index"), ("Choosing its next tool", "agent"),
        ("Searching the papers", "search"), ("Gathering evidence", "evidence"),
        ("Writing an answer", "answer")],
    ("pdf-math-translate", "translate"): [
        ("Finding a page's layout", "yolo"), ("Grouping a page's text", "paragraphs"),
        ("Translating a page's paragraphs", "translator"),
        ("Setting a page's translation in place", "setter"),
        ("Writing the translated and bilingual PDFs", "pdfs")],
    ("pr-agent", "review"): [
        ("Taking your change", "changes"), ("Fitting the diff into one request", "fit"),
        ("Reviewing the change", "reviewer")],
    ("pr-agent", "describe"): [
        ("Describing the change", "describer"), ("Describing a part of the files", "chunks"),
        ("Writing the title and summary", "head")],
    ("pr-agent", "improve"): [
        ("Splitting the diff into parts", "split"), ("Looking for improvements", "suggester"),
        ("Scoring the suggestions", "reflection"), ("Keeping the scored suggestions", "keep")],
    ("pr-agent", "ask"): [("Answering your question", "answerer")],
    ("pr-agent", "changelog"): [("Writing the changelog entry", "changelog")],
    ("pr-agent", "docs"): [("Writing the documentation", "docs")],
    ("pr-agent", "labels"): [("Choosing labels", "labels")],
    ("pr-agent", "github"): [
        ("Reading it from GitHub", "pull"), ("pr-agent asks its model", "agent"),
        ("Asking you before it posts", "you")],
    ("promptfoo", "judge"): [
        ("Reading your files", "files"), ("Grading your files", "grader"),
        ("Writing the results", "results")],
    ("promptfoo", "eval"): [
        ("Reading your config", "config"), ("Writing the results", "results")],
    ("promptfoo", "redteam"): [
        ("Writing the attack probes", "probes"), ("Running the probes on your target", "scan"),
        ("Writing the results", "results")],
    ("pynguin", "generate"): [
        ("Analysing the module", "analyse"), ("Searching for tests", "search"),
        ("Adding assertions", "asserts"), ("Minimising the tests", "minimise"),
        ("Writing the tests", "write")],
    ("pynguin", "generate-with-model"): [
        ("Asking the run's model for tests", "model")],
    ("ralph-orchestrator", "review"): [
        ("ITERATION 1 | 🎭 reviewer_correctness | 0s elapsed | 1/5", "correctness"),
        ("ITERATION 2 | 🎭 reviewer_safety | 14s elapsed | 2/5", "safety"),
        ("ITERATION 3 | 🎭 coordinator | 31s elapsed | 3/5", "coordinator")],
    ("ralph-orchestrator", "build"): [
        ("ITERATION 1 | 🎭 planner | 0s elapsed | 1/12", "planner"),
        ("ITERATION 2 | 🔨 builder | 1m 4s elapsed | 2/12", "builder"),
        ("ITERATION 3 | 🎭 critic | 3m 0s elapsed | 3/12", "critic"),
        ("ITERATION 4 | 🎭 finalizer | 5m 9s elapsed | 4/12", "finalizer"),
        ("ITERATION 5 | 🧪 my-own-hat | 6m 2s elapsed | 5/12", "other")],
    ("ralph-orchestrator", "dashboard"): [
        ("Ralph's dashboard is ready in the live preview", "page")],
    ("shinka-evolve", "evolve"): [
        ("Starting initial program evaluation: gen=0", "first"),
        ("Generating proposal for generation 3", "parent"),
        ("Generated FIX patch type: fix", "mutator"), ("Generated patch type: diff", "mutator"),
        ("Applying patch with language: python", "apply"), ("Proposal → Eval: gen 3", "evaluator"),
        ("💾 DB ADD: Adding program to database - gen=3", "archive"),
        ("Writing the best program into your working copy", "evolved")],
    ("spec-kit", "init"): [
        ("specify init --here --integration claude", ""),
        ("Installing your agent's commands", "skills"), ("Adding the templates and scripts", "infra"),
        ("Writing the constitution", "constitution"), ("Adding its workflow", "workflow")],
    ("spec-kit", "workflow"): [
        ("specify workflow run", ""), ("  ▸ [specify] speckit.specify …", "specify"),
        ("  ▸ [review-spec] gate …", "review-spec"), ("  ▸ [plan] speckit.plan …", "plan"),
        ("  ▸ [review-plan] gate …", "review-plan"), ("  ▸ [tasks] speckit.tasks …", "tasks"),
        ("  ▸ [implement] speckit.implement …", "implement")],
    ("jcode", "change"): [("Google: reads mail", "google"),
                          ("Google: asks to change the calendar", "google")],
    ("jcode", "selfdev"): [("Crates: fetches what it is built from", "crates"),
                           ("Build: asks whether later runs use it", "offer")],
    ("jcode", "ambient"): [
        ("Message: I am looking around.", "message"), ("Asks: edit: Fix the typo", "permission"),
        ("Google: reads the calendar", "google"), ("Cycle: Fixed the typo.", "schedule")],
    ("strix", "test"): [("│  Penetration test initiated            │", "sandbox")],
    ("videolingo", "subtitle-video"): [
        ("Recognising the speech", "asr"), ("Taking your subtitles", "given"),
        ("Splitting sentences by grammar", "nlp"),
        ("Splitting long sentences by meaning", "meaning"),
        ("Summarising it and listing its terms", "terms"),
        ("Translating the sentences", "translator"), ("Fitting the subtitles", "fit"),
        ("Writing the source subtitles", "source-only"),
        ("Drawing the subtitles onto the video", "burn"), ("Dubbing the lines", "dub"),
        ("Merging the dubbed sound", "merge")],
}


@pytest.mark.parametrize("where", PRINTED, ids=" ".join)
def test_its_printed_lines_move_its_graph(where):
    for line, step in PRINTED[where]:
        assert _step(*where, line) == step, line


# Every step a rule waits for a line of is in the lines above, of one of its entry points.
def test_every_rule_by_a_line_is_tried_above():
    for entry in ADAPTERS:
        m = registry.load_one(entry).manifest
        waited = {r.step for p in m.entry_points for r in m.signals.for_point(p.id) if r.log}
        assert waited <= {s for (e, _), rows in PRINTED.items() if e == entry
                          for _, s in rows}, entry


# The entries whose rules wait for the project's own lines, not its shim's.
OWN_LINES = {"aider", "codex", "codex-security", "strix", "ralph-orchestrator"}
# What a shim's say() puts before each line, and the shim's folder where it is not "shim".
BEFORE = {"bernstein": "Bernstein: ", "crewai": "crewAI: ", "gascity": "10:00:00 ",
          "artex": "[haskap_artex] "}
FOLDERS = {"artex": "haskap_artex", "claude-code": "../_shared/injail"}


# Returns: Every text ``source`` holds, a value it fills in as "1".
def _texts(source: str) -> set[str]:
    out = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.add(node.value)
        elif isinstance(node, ast.JoinedStr):
            out.add("".join(v.value if isinstance(v, ast.Constant) else "1"
                            for v in node.values))
    return out


# Returns: The texts a JavaScript shim holds, each line and each part between filled-in values apart.
def _texts_js(source: str) -> set[str]:
    return {t for a, b in re.findall(r"`([^`]*)`|'([^'\n]*)'", source)
            for t in re.split(r"\$\{[^}]*\}|\\n", a or b)}


# A rule by a line waits for one its shim holds: a line reworded there and not in the manifest
# would leave its step dark.
@pytest.mark.parametrize("entry", [e for e in ADAPTERS if e not in OWN_LINES])
def test_each_line_a_rule_waits_for_is_in_its_shim(entry):
    m = registry.load_one(entry).manifest
    folder = harness_root() / "adapters" / f"{entry.replace('-', '_')}_adapter"
    texts = {t for f in (folder / FOLDERS.get(entry, "shim")).glob("*.py")
             for t in _texts(f.read_text(encoding="utf-8"))}
    # (A shim in JavaScript: how each text in it begins, and jcode's each part of one.)
    source = "".join(f.read_text(encoding="utf-8") for f in sorted((folder / "shim").glob("*.mjs")))
    texts |= set(re.findall(r"[`'\"]([^`'\"$\n]+)", source)) | _texts_js(source)
    lines = [BEFORE.get(entry, "") + t for t in texts] + sorted(texts)
    for p in m.entry_points:
        if (entry, p.id) in (("spec-kit", "workflow"), ("crewai", "report")):
            continue    # spec-kit's own lines; crewAI's agents, by their roles
        for r in m.signals.for_point(p.id):
            # (A second attempt's or polecat's number is filled in as it runs.)
            some = [*lines, *(ln.replace("1", "2") for ln in lines)]
            assert not r.log or any(re.search(r.log, ln) for ln in some), (p.id, r.log)


# Returns: The shim ``name`` of adapter ``entry``, loaded as a module.
def _shim(entry: str, name: str):
    path = harness_root() / "adapters" / f"{entry}_adapter" / "shim" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# On the Claude plan its session says its next step once a tool has answered, and each sub-agent
# it starts; what a sub-agent does itself is not its own step.
def test_claude_codes_session_says_its_steps():
    from adapters._shared.injail import session_notes

    def tool(name, **given):
        return {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "x"}, {"type": "tool_use", "name": name, "input": given}]}}
    answer = {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}
    said = [session_notes.begins(d) for d in (
        {"type": "system", "subtype": "init"}, tool("Bash", command="ls"), answer,
        tool("Agent", description="Read\nthe tests"), {**answer, "parent_tool_use_id": "t1"},
        {"type": "user", "isReplay": True, "message": {"content": [{"type": "text"}]}},
        {"type": "user", "message": {"content": "a note"}}, {"type": "result"}, None)]
    assert said == [["Choosing its next step"], [], ["Choosing its next step"],
                    ["Its sub-agent starts: Read the tests"], [], [], [], [], []]


# Gas City's beads say who has them once, when it changes, and not once they are closed.
def test_gas_citys_beads_say_who_has_them(capsys):
    shim = _shim("gascity", "haskap_gascity_collaborate")

    def bead(who, status="in_progress"):
        return {"b1": {"title": "Add the flag", "assignee": who, "status": status}}
    shim.say_hands({}, bead(""), {})
    shim.say_hands(bead(""), bead("work/gastown.furiosa"), {})
    shim.say_hands(bead("work/gastown.furiosa"), bead("work/gastown.furiosa"), {})
    shim.say_hands({}, bead("work/gastown.nux"), {})
    shim.say_hands(bead("work/gastown.nux"), bead("work/gastown.refinery", "open"), {})
    shim.say_hands({}, bead("work/gastown.refinery", "closed"), {})
    lines = capsys.readouterr().err.splitlines()
    assert [_step("gascity", "collaborate", ln) for ln in lines] == [
        "polecat-1", "polecat-2", "refinery"]
    # An agent of the project's own pack is named, with the coding agent it runs in.
    shim.say_hands({}, bead(f"work/{shim.OWN_PACK}.painter-2"), {"painter": "codex"})
    assert "Your pack's painter-2 (codex) has: Add the flag" in capsys.readouterr().err


# Ralph's line of each iteration is passed on from its log, and nothing else of it.
def test_ralphs_iterations_are_passed_on(tmp_path, capsys):
    shim = _shim("ralph_orchestrator", "haskap_ralph_build")
    log, ended = tmp_path / "ralph.log", threading.Event()
    box = "=" * 79
    log.write_text(f"\n{box}\n ITERATION 1 | 🎭 planner | 0s elapsed | 1/12\n{box}\nhello\n"
                   f"\n{box}\n ITERATION 2 | 🔨 builder | 9s elapsed | 2/12\n{box}\n",
                   encoding="utf-8")
    ended.set()
    shim.say_iterations(log, ended)
    assert [_step("ralph-orchestrator", "build", ln)
            for ln in capsys.readouterr().out.splitlines()] == ["planner", "builder"]


# `specify init` says each of its steps once, as its tracker first moves it.
def test_spec_kits_init_says_its_steps(monkeypatch, capsys):
    class StepTracker:
        def _update(self, key, status, detail):
            self.last = (key, status, detail)

    package, console = types.ModuleType("specify_cli"), types.ModuleType("specify_cli._console")
    console.StepTracker = StepTracker
    monkeypatch.setitem(sys.modules, "specify_cli", package)
    monkeypatch.setitem(sys.modules, "specify_cli._console", console)
    monkeypatch.setattr(sys, "__stdout__", sys.stdout)
    _shim("spec_kit", "haskap_specify").say_init_steps()
    tracker = StepTracker()
    for key, status in (("precheck", "done"), ("integration", "running"), ("integration", "done"),
                        ("shared-infra", "running"), ("constitution", "done"),
                        ("workflow", "skipped")):
        tracker._update(key, status=status, detail="")
    assert tracker.last == ("workflow", "skipped", "")
    assert [_step("spec-kit", "init", ln) for ln in capsys.readouterr().out.splitlines()] == [
        "skills", "infra", "constitution", "workflow"]


# ShinkaEvolve's log is kept whole, and only the lines that begin a step are passed on; a run past
# its time is ended.
def test_shinkas_log_is_kept_and_its_steps_passed_on(tmp_path, capsys):
    shim = _shim("shinka_evolve", "haskap_shinka_run")
    lines = ["Starting initial program evaluation: gen=0", "something else",
             "💾 DB ADD: Adding program to database - gen=0"]
    (tmp_path / "lines").write_text("\n".join(lines), encoding="utf-8")
    show = "import sys; sys.stdout.buffer.write(open(sys.argv[1], 'rb').read())"
    code = shim.logged([sys.executable, "-c", show, str(tmp_path / "lines")], tmp_path / "log", 60)
    assert code == 0 and (tmp_path / "log").read_text(encoding="utf-8").splitlines() == lines
    assert capsys.readouterr().out.splitlines() == [lines[0], lines[2]]
    assert shim.logged([sys.executable, "-c", "import time; time.sleep(60)"],
                       tmp_path / "log", 1) == "timeout"


# promptfoo's own red team says when its probes begin to run; what it prints is kept, and one past
# its time is ended.
def test_promptfoos_red_team_says_when_its_probes_run(tmp_path, capsys):
    import subprocess

    shim = _shim("promptfoo", "haskap_promptfoo")
    ran = shim.heard([sys.executable, "-c", "print('Generating'); print('Running scan...')"],
                     tmp_path, 60)
    assert ran.returncode == 0 and ran.stdout == "Generating\nRunning scan...\n"
    assert _step("promptfoo", "redteam", capsys.readouterr().out.strip()) == "scan"
    with pytest.raises(subprocess.TimeoutExpired):
        shim.heard([sys.executable, "-c", "import time; time.sleep(60)"], tmp_path, 1)


# Each agent of a project that is known by its own instructions, and the step they are of.
@pytest.mark.parametrize("entry, point, text, step", [
    ("artex", "test", 'You are the "planner" of a network-security platform', "planner"),
    ("artex", "test", 'You are an "executor" (work agent) in it', "worker"),
    ("bernstein", "compete", "Work in /run/scratch/attempt-1 only.", "attempt-1"),
    ("bernstein", "compete", "The candidate diff:\n--- /run/scratch/attempt-1/a", ""),
    ("claude-code", "change", "You are an agent for Claude Code, Anthropic's CLI", "subagent"),
    ("gascity", "collaborate", "cwd: /s/city/.gc/worktrees/work/polecats/gastown.nux", "polecat-2"),
    ("gascity", "collaborate", "cwd: /s/city/.gc/agents/work/witness", "witness"),
    ("hermes-agent", "solve",
     "You are a focused subagent working on a specific delegated task.", "subagents"),
    ("promptfoo", "eval",
     "You are grading output according to a user-specified rubric.", "rubric"),
    ("strix", "test", ("You are an advanced AI application security validation agent.\n"
     "YOU ARE THE ROOT AGENT. Your job"), "root"),
    ("strix", "test", "You are an advanced AI application security validation agent.\nYou follow",
     "subagents"),
    ("strix", "test", "You are an expert vulnerability report deduplication judge.", "dedupe")])
def test_an_agent_is_known_by_its_own_instructions(entry, point, text, step):
    rules = registry.load_one(entry).manifest.signals.for_point(point)
    assert next((r.step for r in rules if r.asks and re.search(r.asks, text)), "") == step


# A command its agent runs is its shell; a program's own start and Haskap's helpers are not.
@pytest.mark.parametrize("entry, point, step", [
    ("claude-code", "change", "shell"), ("codex", "change", "shell"),
    ("copilot-cli", "change", "shell"), ("gemini-cli", "change", "shell"),
    ("kimi-cli", "change", "shell"),
    ("opencode", "change", "shell"), ("pi", "change", "shell"), ("qwen-code", "change", "shell"),
    ("roo-cli", "change", "shell")])
def test_a_command_is_its_shell(entry, point, step):
    rules = registry.load_one(entry).manifest.signals.for_point(point)

    def of(command):
        return next((r.step for r in rules if signals.matches(
            r, {"kind": "command", "allowed": True, "command": command})), "")
    assert of("pytest -q") == step and of("git status --short") == step
    assert of("/usr/bin/python3 -I /x/haskap_web_mcp.py") == ""


# Hermes starts a shell of its own as it comes up; only the shell its terminal gives a command to
# is its terminal.
def test_hermes_terminal_is_its_commands_not_its_start():
    rules = registry.load_one("hermes-agent").manifest.signals.for_point("solve")

    def of(command):
        return next((r.step for r in rules if signals.matches(
            r, {"kind": "command", "allowed": True, "command": command})), "")
    assert of("/x/confined-shell/bash -c _HERMES_RUNTIME_PASSTHROUGH_A=1 pytest -q") == "terminal"
    assert of("/x/confined-shell/bash -c source /dev/fd/3 && pytest -q") == "terminal"
    assert of("/x/confined-shell/bash --version") == of("git status --short") == ""
