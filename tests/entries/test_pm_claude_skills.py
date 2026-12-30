# tests/entries/test_pm_claude_skills.py
# Purpose: Checks PM Claude Skills, the one entry of mohitagw15856/pm-claude-skills: its pin, every
#   skill of its library offered (red-team-review, assumption-audit and explain-simply, once Plan
#   Critique and Explain Simply, among them), its MCP server pinned, its plan critique Critics
#   Haskap's group chat can invite, its explain-simply the skill a run's "Explain this" runs (no
#   guest of the group chat: Haskap gives no pack a role of its own making), that it works on every
#   kind of connection, and a run of the real, pinned Codex jailed by the broker as any pack run
#   is, against the Responses stand-in: it reads the pack's skill, writes its answer in the working
#   copy, and cannot change the skills. Its schedules: set by its own CLI in a run, taken by Haskap from
#   the run that set them alone, started at their times on that run's project. Its own server, from a
#   task and as an entry point of its own, its page in the pinned Chrome.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from adapters._shared import skills
from adapters._shared.injail import plugin_hooks
from harness.entries import broker, manifest, packs, registry, support, upstream
from tests.entries.test_skill_packs import _codex_ready
from tests.support import pack_run
from tests.support.sources import assert_source

ID = "pm-claude-skills"
REPO = "https://github.com/mohitagw15856/pm-claude-skills"
PIN = "e0009a385c480fb0b5687e7412df67c7c64f7cee"


def test_one_entry_with_every_skill_of_its_library():
    e = registry.entries()[ID]
    m = e.manifest
    listed = set(registry.listed())
    assert ID in listed and not {"plan-critique", "explain-simply"} & listed
    assert [i for i in listed if registry.load_one(i).manifest.upstream.repo == REPO] == [ID]
    assert_source(e)
    assert packs.problems(e) == []
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag, m.upstream.licence) == (
        REPO, PIN, "v84.0.0", "MIT")
    # Every SKILL.md of skills/, under its folder's name, its own name too.
    found = sorted(p.parent.name for p in (e.source_dir / "skills").glob("*/SKILL.md"))
    assert [s.name for s in m.pack.skills] == found and len(found) == 1386
    assert all(s.path == f"skills/{s.name}" for s in m.pack.skills)
    assert {"red-team-review", "assumption-audit", "explain-simply"} <= set(found)
    # A skill that bundles a script runs it (R1); the rest are instructions (R0).
    for s in m.pack.skills:
        code = any(p.suffix in (".py", ".sh", ".js", ".mjs", ".ts", ".rb")
                   for p in (e.source_dir / s.path).rglob("*") if p.is_file())
        assert s.risk == ("R1" if code else "R0"), s.name
    assert m.kind == "skill-pack" and m.risk.tier == "R1" and m.network.search == "none"
    assert m.pack.hosts[0] == "claude-code" and "codex" in m.pack.hosts
    assert {p.id for p in m.entry_points} == {"work", "critique", "explain", "scheduled", "library"}
    skill = (e.source_dir / "skills" / "explain-simply" / "SKILL.md").read_text(encoding="utf-8")
    assert skill.startswith("---\nname: explain-simply\n")
    # What its command-line tool and its two servers read, kept (its playground whole but the
    # pictures of its site); nothing else of the repository.
    kept = upstream.read_record(e.source_dir)["paths"]
    web = {p for p in kept if p.startswith("web/")}
    assert {"web/index.html", "web/build-skills.mjs", "web/docs-assets/agent-demo.webp"} <= web
    assert not {"web/og", "web/docs-assets"} & web
    assert sorted(set(kept) - web) == sorted([
        "LICENSE", "agents", "announcements", "bin", "commands", "connectors", "data",
        "evals/cases.json", "evals/results.json", "exports", "hooks", "integrations/jev", "mcp", "missions", "org",
        "output-styles", "package.json", "pipelines", "plugins", "schemas",
        "skill-dupes-allow.json", "skill-sources.json", "skill-tiers.json", "skills",
        "skills-i18n", "templates", "workflows.json"])


def test_its_mcp_server_is_pinned_and_reads_only_its_library():
    e = registry.entries()[ID]
    m = e.manifest
    server = m.pack.mcp["pm-skills"]
    assert server.command == "node/bin/node" == m.install.program
    assert server.args == ("{source}/mcp/server.mjs",)
    assert set(server.tools) == {"check_contrast", "run_skill", "list_skills", "search_skills",
                                 "disambiguate_skill", "get_skill", "get_skill_contract",
                                 "get_skill_inputs", "list_workflows", "get_workflow"}
    text = (e.source_dir / "mcp" / "server.mjs").read_text(encoding="utf-8")
    # Every tool it lists is one it has, and it reaches no network and writes nothing.
    assert all(f"name: '{t}'" in text for t in server.tools)
    assert "fetch(" not in text and "writeFile" not in text
    assert m.network.web == "none"


# Its Claude Code setup, on every host: 4 sub-agents, 27 commands and every hook its settings
# example wires, with its two hand-off hooks; and its CLI's hosts, never a model provider's.
def test_its_agents_commands_hooks_and_cli_are_given(tmp_path):
    e = registry.entries()[ID]
    p = e.manifest.pack
    assert packs.plugin_problems(e) == [] and p.plugin.everywhere
    assert len([f for f in (e.source_dir / "agents").glob("*.md") if f.name != "README.md"]) == 4
    assert len(packs.plugin_commands(e.source_dir / "commands")) == 27
    got = skills.plugin_hooks(ID, tmp_path, Path(plugin_hooks.__file__).parent)
    assert set(got.events) == {"UserPromptSubmit", "PostToolUse", "Stop", "SessionStart",
                               "PreCompact", "SessionEnd"}
    assert set(p.adapter_tools) == {"pm-claude-skills", "npx"}
    assert not set(e.manifest.network.hosts) & set(manifest.MODEL_HOSTS)


def test_it_works_on_every_connection():
    m = registry.load_one(ID).manifest
    refused = {c: support.adapter_refusal(m, c, "local") for c in manifest.CONNECTIONS}
    assert len(refused) == len(manifest.CONNECTIONS) and {c: w for c, w in refused.items() if w} == {}
    assert not m.exceptions


def test_the_plan_critique_skills_are_critics_the_group_chat_can_invite():
    from harness.haskap_agents import groupchat

    for gid, skill in (("red-team", "red-team-review"), ("assumptions", "assumption-audit")):
        g = groupchat.find(gid)
        assert g is not None and (g.entry, g.skill) == (ID, skill)
        assert groupchat.skill_text(g).lstrip().startswith("---")
        assert groupchat.source_of(g)["repo"] == REPO
    assert groupchat.find("Red team") is groupchat.find("@red-team")


def test_its_explain_simply_is_explain_this_s_skill_and_no_guest():
    from harness.haskap_agents import groupchat
    from harness.host import needs_you

    assert groupchat.find("@Explainer") is None
    g = needs_you.skill_guest()
    assert (g.entry, g.skill) == (ID, "explain-simply")
    assert groupchat.skill_text(g).startswith("---\nname: explain-simply\n")
    assert groupchat.source_of(g)["licence"] == "MIT"
    assert groupchat.skill_text(g) in needs_you.instructions()


# Its MCP server runs from its installation (pinned Node), so a run needs it installed.
def _installed() -> bool:
    from harness.entries import install

    e = registry.get(ID)
    return e is not None and install.installed(e) is not None


@pytest.mark.skipif(not _codex_ready() or not _installed(),
                    reason="Codex or PM Claude Skills is not installed, or no sandbox")
@pytest.mark.parametrize("point, skill, wrote", [
    ("critique", "red-team-review", "review.md"), ("explain", "explain-simply", "explained.md")])
def test_codex_jailed_follows_a_pack_skill(tmp_path, point, skill, wrote):
    pack_id = ID
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    skills = '"$CODEX_HOME/skills"'
    # (Each given two minutes to finish: a jailed command on a busy Windows PC may take more
    # than Codex's default ten seconds to start.)
    wait = {"yield_time_ms": 120000}
    cmds = [f"head -3 {skills}/{skill}/SKILL.md",
            f"printf '# Done\\n\\nOne line.\\n' > {wrote} && echo wrote",
            f"touch {skills}/{skill}/x; echo rc=$?"]
    if sys.platform == "win32":
        # (Codex's shell on Windows is PowerShell 5.1: no head, printf, touch or &&, and its
        # `>` writes UTF-16, so the same three steps in its own words.)
        cmds = [f"Get-Content \"$env:CODEX_HOME\\skills\\{skill}\\SKILL.md\" -TotalCount 3",
                f"[IO.File]::WriteAllText(\"$PWD\\{wrote}\", \"# Done`n`nOne line.`n\"); 'wrote'",
                (f"try {{ [IO.File]::WriteAllText(\"$env:CODEX_HOME\\skills\\{skill}\\x\", 'x');"
                 " 'rc=0' } catch { 'rc=1 ' + $_.Exception.Message }")]
    steps = [*(call("exec_command", {"cmd": c, **wait}) for c in cmds), text("Done.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("Review this: we launch on Friday with no tests.\n")
    ptmp = Path(tempfile.mkdtemp(prefix="hx3-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            pack_id, point, proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=tmp_path / "ws",
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert all(s in json.dumps(stand.responses()[0]["body"]) for s in (skill, "pm-skills"))
    outputs = [str(i.get("output")) for r in stand.responses()
               for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert any(f"name: {skill}" in o for o in outputs), outputs
    assert any("Read-only file system" in o or "rc=1" in o for o in outputs)
    assert (tmp_path / "ws" / wrote).is_file()
    assert_source(registry.entries()[pack_id])


# Its CLI, jailed on Codex: it finds a skill, keeps your memory file in the folder kept for it, runs
# a skill and its council on the run's own routes (each provider's grant, no key), and reaches no
# host but its own; a task that begins with one of its commands starts with that command.
@pytest.mark.skipif(not pack_run.ready(ID), reason="the pack, Codex or bubblewrap is missing")
def test_jailed_its_cli_works_on_the_runs_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    asked: list[tuple[str, str]] = []

    # Its model calls, answered as each provider does.
    def other(path, body):
        asked.append((path, str(body.get("model"))))
        if path.endswith("/v1/messages"):
            return 200, {"content": [{"type": "text", "text": f"ANTHROPIC {len(asked)}"}]}
        return 200, {"choices": [{"message": {"content": f"OPENAI {len(asked)}"}}]}

    said, ws, outcome, _ = pack_run.commands(
        tmp_path, monkeypatch, ID, "work",
        ["npx pm-claude-skills find 'prep a QBR for an at-risk account'",
         "pm-claude-skills memory set --global 'I am a product manager' && cat $PM_SKILLS_HOME/*.md",
         "pm-claude-skills run prd-template --text 'a referral program' --out prd.md; cat prd.md",
         "pm-claude-skills council prd-template --text 'a referral program' --models anthropic,openai",
         "node -e 'fetch(\"https://example.org\").then(r=>console.log(r.status),e=>console.log(\"NO\"))'",
         "env | grep -c '^ANTHROPIC_API_KEY\\|^OPENAI_API_KEY\\|^GEMINI'"],
        other=other, task="/prd a referral program\n")
    assert "qbr-deck" in said[0], (outcome, said)
    assert "I am a product manager" in said[1]
    assert "ANTHROPIC 1" in said[2] and (ws / "prd.md").is_file()
    assert "ANTHROPIC 4" in said[3] and "openai critiqued" in said[3], said[3]
    assert {p for p, _m in asked} == {"/v1/messages", "/v1/chat/completions"}, asked
    assert "NO" in said[4] and "\n0" in said[5], said[4:]


# Gives the test a home and a runs folder of its own, with a run of the pack for each of ``runs``
#   ({its id: what harness.host.runs.describe says of it}).
def _world(tmp_path, monkeypatch, runs: dict):
    from harness import paths
    from harness.host import cli
    from harness.host import runs as host_runs_record

    root = tmp_path / "host-runs"
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(cli, "runs_root", lambda given="": root)
    (_home(tmp_path) / ".config/pm-skills").mkdir(parents=True)
    monkeypatch.setattr(host_runs_record, "describe", lambda d: runs.get(Path(d).name))
    for name in runs:
        host = root / name / "host"
        host.mkdir(parents=True)
        (host / "workflow.json").write_text(json.dumps({"nodes": [{"id": "a", "entry": ID}]}))


# Returns: The home Haskap keeps for it in that world.
def _home(tmp_path) -> Path:
    return tmp_path / "data" / "entry-homes" / ID


# Writes ``rows`` ({name: (cron line, folder, its CLI's arguments)}) as shim/schedules.mjs does.
def _table(tmp_path, rows: dict) -> None:
    (_home(tmp_path) / ".config/pm-skills/schedules.json").write_text(json.dumps(
        {n: {"cron": c, "cwd": str(f), "args": a} for n, (c, f, a) in rows.items()}))


# Returns: What describe says of a run on ``repo``, ended at ``at`` when it did.
def _state(state: str, repo, at: float | None = None) -> dict:
    from datetime import UTC, datetime

    return {"state": state, "repo": str(repo), "status": {
        "at": datetime.fromtimestamp(at, UTC).isoformat()} if at else {}}


NIGHT = ["nightwatch", "--once"]


# Its schedules are started at their times on the project they were set in, once each time, going on
# from the latest run; one turned off waits, one taken away is gone.
def test_haskap_starts_its_schedules_on_their_project(tmp_path, monkeypatch):
    import time

    from harness.entries import schedules, services, setup
    from harness.ui import host_runs

    # (Installed, whatever this computer has.)
    monkeypatch.setattr(setup, "_installed", lambda e: e.manifest.id == ID)
    now = [1_800_000_000.0]     # (a Friday)
    monkeypatch.setattr(time, "time", lambda: now[0])
    project = tmp_path / "project"
    project.mkdir()
    runs = {"host-a": _state("running", project)}
    _world(tmp_path, monkeypatch, runs)
    ws = tmp_path / "host-runs/host-a/host/workspace"
    every = {"nightwatch": ("30 5 * * *", ws, NIGHT), "sub-churn-analysis": (
        "0 6 * * 1", ws / "data dir", ["subscribe", "run", "churn-analysis", "--input", str(ws / "data dir/a.csv")])}
    _table(tmp_path, every)
    e = registry.get(ID)
    night, churn = schedules._jobs(e, _home(tmp_path))
    assert (night["schedule"], churn["schedule"]) == ("daily 05:30", "mon 06:00")
    assert "pm-claude-skills nightwatch --once" in night["run"]["task"]
    assert "cd 'data dir' && pm-claude-skills subscribe run churn-analysis --input a.csv" in churn["run"]["task"]
    assert 0 < night["next"] - time.time() <= 90000
    started = []
    monkeypatch.setattr(schedules, "_model_for", lambda state, i: "openai/gpt-5.4")
    monkeypatch.setattr(host_runs, "root_of", lambda state: tmp_path / "host-runs")
    monkeypatch.setattr(host_runs, "start", lambda state, i, body: (
        started.append(body), (202, {"run_id": "host-b"}))[1])
    monkeypatch.setattr(services, "_describe", lambda state, run: None)
    assert schedules.tick(None, time.time()) == []
    now[0] += 90000
    assert schedules.tick(None)[0][1] == "host-b"
    (body,) = started
    assert (body["entry_point"], body["purpose"], body["on"]) == ("scheduled", "scheduled", project)
    assert body["works_on"] == "project" and body["task"] == night["run"]["task"]
    # Started: its next time is a later one, and it goes on from the run just started.
    night = schedules._jobs(e, _home(tmp_path))[0]
    assert night["next"] > time.time() and night["run"]["from"] == "host-b" and night["last_run_at"]
    assert [j["when"] for j in schedules.jobs_view(None, e)["jobs"]] == ["daily 05:30", "mon 06:00"]
    assert schedules.turn_job(e, "nightwatch", False).startswith("Nightwatch")
    assert schedules._jobs(e, _home(tmp_path))[0]["enabled"] is False
    _table(tmp_path, {"sub-churn-analysis": every["sub-churn-analysis"]})
    assert [j["id"] for j in schedules._jobs(e, _home(tmp_path))] == ["sub-churn-analysis"]


# A run sets no schedule for another run's project: only one whose run was going since Haskap last
# looked is taken, and one that was not is never taken later. What is not a schedule of its CLI, or
# is read through a link, is none.
def test_a_run_sets_schedules_for_its_own_project_alone(tmp_path, monkeypatch):
    import time

    from adapters.pm_claude_skills_adapter import schedules

    now = time.time()
    runs = {"mine": _state("running", tmp_path), "other": _state("ended", tmp_path, now - 500)}
    _world(tmp_path, monkeypatch, runs)
    home, at = _home(tmp_path), tmp_path / "host-runs"
    _table(tmp_path, {})
    schedules.collect(home)      # (Haskap has looked.)
    _table(tmp_path, {"nightwatch": ("30 5 * * *", at / "other/host/workspace", NIGHT),
                      "sub-a": ("0 6 * * *", at / "mine/host/workspace", ["subscribe", "run", "a"]),
                      "sub-b": ("0 6 * * *", at / "mine/../other/host/workspace", ["x"]),
                      "sub-c": ("0 6 * * *", tmp_path / "elsewhere", ["x"]),
                      "sub-d": ("never", at / "mine/host/workspace", ["x"]),
                      "other": ("0 6 * * *", at / "mine/host/workspace", ["x"])})
    assert [j["id"] for j in schedules.jobs(home)] == ["sub-a"]
    runs["other"] = _state("running", tmp_path)
    assert [j["id"] for j in schedules.jobs(home)] == ["sub-a"]
    with pytest.raises(ValueError):
        schedules.turn(home, "nightwatch", True)
    table = home / schedules.TABLE
    table.rename(tmp_path / "real.json")
    table.symlink_to(tmp_path / "real.json")
    assert schedules.jobs(home) == []


# Its CLI sets, lists and takes away schedules, hands the night shift to the agent that starts it, and
# serves its playground, in the jail on a connection with no Anthropic model.
@pytest.mark.skipif(not pack_run.ready(ID), reason="the pack, Codex or bubblewrap is missing")
def test_jailed_its_cli_schedules_and_serves(tmp_path, monkeypatch):
    from adapters.pm_claude_skills_adapter import schedules
    from harness.entries import homes

    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    get = "curl -s http://127.0.0.1:8080"
    said, ws, outcome, _ = pack_run.commands(
        tmp_path, monkeypatch, ID, "work",
        [("pm-claude-skills nightwatch install --hour 4 --minute 5; "
         "pm-claude-skills subscribe churn-analysis --input a.csv --weekly friday; "
         "pm-claude-skills subscribe prd-template --input a.csv; "
         "pm-claude-skills subscribe unsubscribe prd-template; pm-claude-skills nightwatch status"),
         "pm-claude-skills nightwatch --once",
         ("(pm-claude-skills serve > serve.log 2>&1 &) ; for i in $(seq 60); do curl -sf "
         f"http://127.0.0.1:8080/v1 && break; sleep 0.5; done; {get}/v1/skills/house-style; "
         f"{get}/skills-index.json | head -c 40; {get}/nav.js | grep -c \"ANALYTICS_CODE = ''\"; "
         f"{get}/v1/sessions -d '{{\"title\": \"Referral PRD\"}}'")],
        files={"a.csv": "a\n1\n", "private-skills/house-style/SKILL.md":
               "---\nname: house-style\ndescription: Ours.\n---\nWrite short.\n",
               "brain/hypotheses.md": "- [hunch] churn is a pricing problem\n"})
    assert "Haskap, daily 04:05" in said[0] and "Scheduled: nightwatch, sub-churn-analysis" in said[0], (outcome, said)
    table = json.loads((homes.home(ID) / schedules.TABLE).read_text())
    assert table["sub-churn-analysis"] == {"cron": "0 6 * * 5", "cwd": str(ws), "args": [
        "subscribe", "run", "churn-analysis", "--input", "a.csv"]}
    assert "This shift is yours" in said[1] and "churn is a pricing problem" in said[1]
    assert "HOUSE RULES" in said[1] and "Shift complete" not in said[1]
    assert '"skills":1387' in said[2] and "Write short." in said[2] and '"source":"private"' in said[2], said[2]
    assert '"total":1386' in said[2]
    kept = list((homes.home(ID) / ".config/pm-skills/sessions").glob("*.json"))
    assert len(kept) == 1 and json.loads(kept[0].read_text())["title"] == "Referral PRD"
    assert_source(registry.entries()[ID])
