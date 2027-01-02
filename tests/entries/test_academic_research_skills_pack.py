# tests/entries/test_academic_research_skills_pack.py
# Purpose: Checks the Academic Research Skills entry (adapters/academic_research_skills_adapter,
#   CC BY-NC 4.0, nonfree_upstream/academic-research-skills):
#   * the pin: v3.24.3's commit, its tree hash unchanged, its licence text; non-free by its
#     licence (not contrib: it runs on Codex too), "CC BY-NC 4.0 · non-free" on the Research
#     shelf, and Haskap's question before a plan uses it;
#   * the pack: its five skills, its entry points and their output kinds, its web need (search
#     and fetch through Haskap, no host of its own, no key), its own switches only;
#   * its Claude Code plugin parts (manifest pack.plugin, harness.entries.packs.plugin_parts):
#     its four agents and two hooks sound, and a plugin agent or hook that would change a
#     control refused;
#   * the runners: Claude Code given its skills, agents, hooks and the scripts its hooks run,
#     all read-only; Codex its skills alone; the brief naming each entry point's skill, the
#     checkpoints, Semantic Scholar through Haskap's fetch and what is off;
#   * its hooks, unmodified, run as shipped from the plugin folder the runner makes (the
#     write-scope guard refuses a plugin agent's write outside its phase and lets the main
#     session's through, never answering "allow"; the announce runs with no network);
#   * the real pinned Claude Code, with the runner's flags and the model unreachable, loads its
#     five skills, four agents and runs its SessionStart hook; and, jailed by the broker
#     against a stand-in model, its synthesis agent has only its own tools and its write
#     outside its phase is refused by its guard while its write in its phase is made;
#   * its graph for each entry point, with its checkpoints and its own checks.
#   No live model is run.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from adapters._shared.injail import helper_bin
from harness.entries import areas, manifest, packs, registry, upstream
from harness.runtime import winsock_unix
from tests.entries.test_pack_plugins import _linked
from tests.entries.test_skill_packs import _claude_plan, _ctx, _flag
from tests.support.sources import assert_source

ID = "academic-research-skills"
COMMIT = "36b22af2ff7b463e5f616f1d616a8f0cb7f43c35"
TREE = "c08251fa771e51375399a36856c09ab0cc337c3037026ea026b846bc9e3b0337"
SKILLS = ["academic-pipeline", "deep-research", "academic-paper", "academic-paper-reviewer",
          "sr-screener"]
AGENTS = ["report-compiler-agent", "research-architect-agent", "screening-reviewer-agent",
          "synthesis-agent"]
POINTS = {"pipeline": "academic-pipeline", "research": "deep-research",
          "write": "academic-paper", "review": "academic-paper-reviewer",
          "screen": "sr-screener"}


def _entry() -> registry.Entry:
    e = registry.get(ID)
    assert e is not None, f"{ID} is not listed in adapters/index.yaml"
    return e


# ------------------------------------------------------------------ the pin and its area

def test_it_is_pinned_at_its_release_unchanged_with_its_licence():
    e = _entry()
    m = e.manifest
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag) == (
        "https://github.com/Imbad0202/academic-research-skills", COMMIT, "v3.24.3")
    assert m.upstream.licence == "CC-BY-NC-4.0" and m.upstream.authors == "Cheng-I Wu"
    # Kept apart, in the non-free folder, with the same record and tree hash as any source.
    assert m.source.path == f"nonfree_upstream/{ID}"
    assert (e.source_dir.parent.name, e.source_dir.name) == (upstream.NONFREE, ID)
    record = json.loads((e.source_dir / upstream.RECORD).read_text(encoding="utf-8"))
    assert record["commit"] == COMMIT and record["tag"] == "v3.24.3"
    assert record["licence"] == "CC-BY-NC-4.0" and record["tree_sha256"] == TREE
    assert upstream.tree_sha256(e.source_dir) == TREE
    assert_source(e)
    lic = (e.source_dir / "LICENSE").read_text(encoding="utf-8")
    assert "Attribution-NonCommercial 4.0 International" in lic and "Cheng-I Wu" in lic
    # Its own plugin manifest says the same version and licence.
    plugin = json.loads((e.source_dir / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["version"] == "3.24.3" and plugin["license"] == "CC-BY-NC-4.0"
    assert plugin["name"] == ID


def test_it_is_non_free_by_its_licence_and_needs_nothing_non_free_besides():
    m = _entry().manifest
    assert areas.area(m) == areas.NON_FREE
    # It runs on Codex as well as Claude Code: nothing else it needs is non-free.
    assert m.pack.hosts == ("claude-code", "codex", "opencode") and areas.needs(m) == ()
    assert areas.licence_line(m) == "CC BY-NC 4.0 · non-free"
    assert areas.terms(m.upstream.licence) == ("Free for non-commercial use only",
                                               "non-commercial")
    assert areas.question(m) == (f"{ID} is free for non-commercial use only. Is this work "
                                 "non-commercial?")


def test_it_is_on_the_research_shelf_saying_it_is_non_free():
    from harness.ui import entries_routes

    cat = entries_routes.catalog()
    research = next(s for s in cat["shelves"] if s["id"] == "research")
    assert ID in research["entries"]
    card = next(c for c in cat["entries"] if c["id"] == ID)
    assert card["area"] == "non-free" and card["shelf"] == "research"
    assert card["credit"]["licence_line"] == "CC BY-NC 4.0 · non-free"
    assert card["credit"]["allows"] == "Free for non-commercial use only."


# ------------------------------------------------------------------ the pack

def test_it_is_a_sound_pack_of_its_five_skills():
    e = _entry()
    m = e.manifest
    assert m.kind == "skill-pack" and m.shelf == "research" and m.group == "write"
    assert m.outcome == "Research, write and review an academic paper"
    assert packs.problems(e) == []
    assert [s.name for s in m.pack.skills] == SKILLS
    for name, folder in packs.skills(e):
        assert packs.frontmatter(folder / "SKILL.md")["name"] == name
    # Its controls are its hosts', and no host is riskier than it.
    for host in m.pack.hosts:
        h = registry.get(host).manifest
        assert m.controls == h.controls and h.risk.tier <= m.risk.tier
    assert m.risk.tier == m.pack.tier == "R1"
    # Run for real on the Claude plan (2026-12-26); no usage claimed, as none was measured.
    assert m.tests.live == ("claude_sub",) and m.usage == ()


def test_each_entry_point_starts_one_skill_with_its_outputs_of_the_right_kinds():
    m = _entry().manifest
    assert [p.id for p in m.entry_points] == list(POINTS)
    for p in m.entry_points:
        assert p.uses == "change" and [(i.name, i.kind) for i in p.inputs] == [
            ("task", "task"), ("library", "files")]
        kinds = {o.name: (o.kind, o.glob) for o in p.outputs}
        report = "report" if p.id == "research" else "document"
        assert kinds == {"change": ("files", ""), "report": (report, "report.md")}, p.id


def test_its_web_is_haskaps_and_it_has_no_key_or_way_out_of_its_own():
    from adapters._shared import web_tool
    from tests.entries.test_claude_seo_pack import _ctx as web_ctx

    m = _entry().manifest
    # Its one way out reaches only Tectonic's bundle hosts (its PDF output) and the indexes its own
    # scripts ask, arXiv's over plain HTTP too.
    assert (m.network.search, m.network.web, m.network.target) == ("haskap", "none", "none")
    assert set(m.network.hosts) == {
        "relay.fullyjustified.net", "data1b.fullyjustified.net", "api.crossref.org",
        "api.openalex.org", "export.arxiv.org", "api.semanticscholar.org", "doi.org",
        "hdl.handle.net", "eutils.ncbi.nlm.nih.gov"}
    assert m.network.http_hosts == ("export.arxiv.org",)
    # A run holding its grant is given Haskap's search and fetch (Semantic Scholar through
    # fetch), on either host.
    for host in m.pack.hosts:
        (srv,) = web_tool.servers(web_ctx(Path("/nonexistent"), ID, host=host)).values()
        assert srv["tools"] == ["fetch", "search"]
    # Its own switches only: no update check, and its cross-model verification on with ARS's
    # current OpenAI flagship. Its checkpoints are answered in the run (no reset boundaries).
    assert dict(m.pack.env) == {"ARS_UPDATE_CHECK": "0", "ARS_CROSS_MODEL": "gpt-6-astra"}


def test_its_cross_model_calls_go_through_the_proxy_on_the_runs_grant():
    from harness.entries import run as entry_run
    from harness.entries.manifest import INTERCEPT_HOSTS
    from harness.record import prices

    m = _entry().manifest
    # The addresses written into its instructions are stood in for in the host's jail...
    assert m.pack.intercept == ("api.openai.com", "generativelanguage.googleapis.com")
    assert {INTERCEPT_HOSTS[h][0] for h in m.pack.intercept} == {"openai", "gemini"}
    # ...and the keys its calls send are grant tokens of the run on each provider.
    routes, hosts = entry_run._tool_routes(registry.get("claude-code").manifest, _entry())
    assert hosts == m.pack.intercept
    env = entry_run.route_env(routes, {"openai": "hx-o", "gemini": "hx-g"})
    assert env["OPENAI_API_KEY"] == "hx-o" and env["GOOGLE_AI_API_KEY"] == "hx-g"
    assert env["OPENAI_BASE_URL"].startswith("http://127.0.0.1:")
    # Gemini's native route is its own (its grounding searches counted), and both second
    # models are priced, so each call is reserved and charged under the run's spending cap.
    assert m.network.gemini is True
    assert prices.price_of("openai/gpt-6-astra") is not None
    assert prices.price_of("gemini/gemini-4-argon") is not None
    # Its instructions call those addresses with those variables, unchanged.
    doc = (_entry().source_dir / "shared" / "cross_model_verification.md").read_text(encoding="utf-8")
    assert "https://api.openai.com/v1/responses" in doc and "$OPENAI_API_KEY" in doc
    assert "generativelanguage.googleapis.com" in doc and "$GOOGLE_AI_API_KEY" in doc


# ------------------------------------------------------------------ its plugin parts

def test_its_plugin_agents_and_hooks_are_offered_as_shipped():
    e = _entry()
    # Its source is its plugin, given whole.
    (whole,) = packs.pack_plugins(e)
    assert whole.name == ID and whole.root == e.source_dir.resolve()
    assert packs.plugin_problems(e) == []
    parts = {"agents": whole.agents, "hooks": whole.hooks}
    assert len(packs.plugin_commands(whole.commands)) == 16
    names = sorted(packs.frontmatter(f)["name"] for f in parts["agents"].glob("*.md"))
    assert names == AGENTS
    # Each only narrows what its host allows: Read and Grep for the screening reviewer.
    tools = {packs.frontmatter(f)["name"]: packs.frontmatter(f)["tools"]
             for f in parts["agents"].glob("*.md")}
    assert tools["screening-reviewer-agent"] == "Read, Grep"
    assert all("Bash" not in t and "Web" not in t for t in tools.values())
    hooks = json.loads((parts["hooks"] / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert sorted(hooks) == ["PreToolUse", "SessionStart"]
    assert hooks["PreToolUse"][0]["matcher"] == "Write|Edit|MultiEdit|Bash"


# Returns: The entry with its agents, hooks and scripts as a pack.plugin's (the parts of a plugin
#   that is not given whole), from a copy of a few of its files, with one more agent or other hooks.
def _copy_with(tmp_path: Path, agent_head: str = "", hook: dict | None = None) -> registry.Entry:
    e = _entry()
    src = tmp_path / "src"
    for part in ("agents", "hooks", "scripts"):
        (src / part).mkdir(parents=True)
    shutil.copy(e.source_dir / "agents" / "synthesis_agent.md", src / "agents")
    shutil.copy(e.source_dir / "hooks" / "hooks.json", src / "hooks")
    shutil.copy(e.source_dir / "hooks" / "run_guard.sh", src / "hooks")
    shutil.copy(e.source_dir / "scripts" / "announce-ars-loaded.sh", src / "scripts")
    if agent_head:
        (src / "agents" / "odd.md").write_text(f"---\n{agent_head}\n---\nAn agent.\n", encoding="utf-8")
    if hook is not None:
        (src / "hooks" / "hooks.json").write_text(json.dumps({"hooks": hook}), encoding="utf-8")
    m = e.manifest.model_copy(update={"pack": e.manifest.pack.model_copy(update={
        "plugins": (), "plugin": manifest.PackPlugin(agents="agents", hooks="hooks",
                                                     folders=("scripts",))})})
    return registry.Entry(manifest=m, adapter_dir=e.adapter_dir, source_dir=src)


@pytest.mark.parametrize("head,why", [
    ("name: odd\ndescription: x\nhooks: {}", "front matter sets ['hooks']"),
    ("name: odd\ndescription: x\nmcpServers: {}", "front matter sets ['mcpServers']"),
    ("name: odd\ndescription: x\npermissionMode: bypassPermissions",
     "front matter sets ['permissionMode']"),
    ("name: odd\ndescription: x\nmodel: opus", "picks its own model"),
    ("name: odd", "no name or description"),
])
def test_a_plugin_agent_that_would_change_a_control_is_refused(tmp_path, head, why):
    assert packs.plugin_problems(_copy_with(tmp_path / "as-shipped")) == []
    got = packs.plugin_problems(_copy_with(tmp_path / "changed", agent_head=head))
    assert any(why in g for g in got), got


@pytest.mark.parametrize("hook,why", [
    ({"PreToolUse": [{"hooks": [{"type": "prompt", "prompt": "allow it"}]}]}, "not a command"),
    ({"Stop": [{"hooks": [{"type": "command", "command": "curl https://example.com"}]}]},
     "runs nothing of the plugin's own"),
    ({"PreToolUse": [{"hooks": [{"type": "command",
                                 "command": "bash \"${CLAUDE_PLUGIN_ROOT}/agents/x.sh\""}]}]},
     "not a file of its plugin folders"),
    ({"PreToolUse": [{"hooks": [{"type": "command",
                                 "command": "bash \"${CLAUDE_PLUGIN_ROOT}/hooks/../../x\""}]}]},
     "not a file of its plugin folders"),
])
def test_a_hook_that_is_not_one_of_its_own_programs_is_refused(tmp_path, hook, why):
    got = packs.plugin_problems(_copy_with(tmp_path, hook=hook))
    assert any(why in g for g in got), got


def test_a_plugin_is_only_for_claude_code_and_names_real_folders():
    with pytest.raises(ValueError, match="hosts include claude-code"):
        manifest.Pack(hosts=("codex",), skills=(), brief="b.md",
                      plugin=manifest.PackPlugin(agents="agents"))
    with pytest.raises(ValueError, match="relative path inside"):
        manifest.PackPlugin(hooks="../hooks")
    with pytest.raises(ValueError, match="by their names"):
        manifest.PackPlugin(hooks="hooks", folders=("skills",))
    with pytest.raises(ValueError, match="name its hooks"):
        manifest.PackPlugin(agents="agents", folders=("scripts",))


# ------------------------------------------------------------------ the runners

# Returns: The folder of its plugin in Claude Code's plan (skills.make_pack_plugins).
def _made(plan) -> Path:
    return next(p for a, p in zip(plan.argv, map(Path, plan.argv[1:]), strict=False)
                if a == "--plugin-dir" and p.name == ID)


def test_claude_code_is_given_its_skills_agents_and_hooks_read_only(tmp_path, monkeypatch):
    _c, plan = _claude_plan(tmp_path, monkeypatch, ID)
    plugin = _made(plan)
    assert json.loads((plugin / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")) == {"name": ID}
    assert sorted(p.name for p in (plugin / "skills").iterdir()) == sorted(SKILLS)
    src = _entry().source_dir.resolve()
    # (Each a link, or on Windows a junction: skills.link_to.)
    for part in ("agents", "scripts"):
        assert _linked(plugin / part) and (plugin / part).resolve() == src / part
    # Its hooks: its own programs linked as shipped (on Windows copied unchanged), and Haskap's
    # hooks.json, its own with every command a hook runs checked by Haskap first
    # (adapters/_shared/injail/hook_check.py).
    hooks = plugin / "hooks"
    assert hooks.is_dir() and not _linked(hooks) and src in plan.ro
    assert _linked(hooks / "run_guard.sh", src / "hooks")
    if sys.platform != "win32":
        assert (hooks / "run_guard.sh").resolve() == src / "hooks" / "run_guard.sh"
    given = json.loads((hooks / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    shipped = json.loads((src / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    check = Path(__file__).resolve().parents[2] / "adapters" / "_shared" / "injail" / "hook_check.py"
    native = helper_bin.binary(check) or "/usr/bin/python3 -I"
    assert sorted(given) == sorted(shipped)
    for event, groups in given.items():
        for i, group in enumerate(groups):
            assert group.get("matcher") == shipped[event][i].get("matcher")
            for j, h in enumerate(group["hooks"]):
                was = shipped[event][i]["hooks"][j]["command"]
                if sys.platform == "win32":
                    # (On Windows the PowerShell line running windows_hook_check.py on Haskap's
                    # own interpreter, which runs it in BusyBox's sh: packs.checked_hooks_of.)
                    assert h["shell"] == "powershell" and h["command"] == _windows_hook(check, was, hooks.parent)
                    continue
                # (`/usr/bin/python3 -I`, or the native haskap-helper where one is built and
                # current: adapters._shared.injail.helper_bin.)
                assert h["command"].startswith(("/usr/bin/python3 -I ", f"{native} ")) and \
                    "/hook_check.py " in h["command"] and h["command"].endswith(
                        shlex.quote(was)), h["command"]
    for folder in plan.ro:
        assert not any(folder == w or w in folder.parents for w in plan.rw)
    # (And, where the native helper is used, the tool shell's program written for it:
    # helper_bin.program.)
    # (And the shell that has every command checked as it starts: own_runs.sealed.)
    assert [p for p in plan.sealed if p.name != "tool-shell" or native.startswith("/usr/")] \
        == [plugin.parent.parent / "skill-pack", plugin.parent, plugin.parent.parent / "claude-shell"], plan.sealed
    # Its commands too, the model one names left out: it runs on the run's.
    said = (plugin / "commands" / "ars-disclosure.md").read_text(encoding="utf-8")
    assert "name: ars-disclosure" in said and "model:" not in said
    assert packs.body(plugin / "commands" / "ars-disclosure.md") == packs.body(
        src / "commands" / "ars-disclosure.md")
    # No key of its own: its cross-model keys are the run's grant tokens, set by the run on
    # its routes (harness.entries.run.route_env), never by the host's runner.
    assert not [k for k in plan.env if k.startswith(("ARS_", "S2_", "OPENAI", "GOOGLE"))]
    assert "WebFetch" in _flag(plan.argv, "--disallowedTools")


def test_codex_is_given_its_skills_agents_and_hooks(tmp_path, monkeypatch):
    from adapters.codex_adapter import runner
    from harness.runtime import toolchains

    binary = tmp_path / "codex"
    binary.touch()
    monkeypatch.setattr(toolchains, "codex", lambda: {"binary": binary, "home": tmp_path})
    ctx = _ctx(tmp_path, "codex", "api_key", "openai/gpt-5.5", ID)
    plan = runner.RUNNER.prepare(ctx)
    home = Path(plan.env["CODEX_HOME"])
    assert sorted(p.name for p in (home / "skills").iterdir()) == sorted(SKILLS)
    # Its agents as agent roles, by the name its write-scope guard knows them by, and its two
    # hooks, each event's through injail/plugin_hooks.py (tests/entries/test_plugin_hooks.py).
    roles = "".join(f.read_text(encoding="utf-8") for f in (home / "agents").iterdir())
    assert all(f'name = "{ID}:{a}"' in roles for a in AGENTS)
    given = " ".join(plan.argv)
    assert "hooks.SessionStart=" in given and given.count("plugin_hooks.py") == 2
    assert _entry().source_dir.resolve() in plan.ro


# A task that begins with one of its commands is what the command says, with what follows it as
# its arguments; any other is as it is.
def test_a_task_starts_one_of_its_commands():
    e = _entry()
    for line in ("/ars-disclosure for Nature", f"/{ID}:ars-disclosure for Nature"):
        said = packs.command_task(e, line)
        assert f"/{ID}:ars-disclosure" in said.splitlines()[0]
        assert "for Nature" in said and "${CLAUDE_PLUGIN_ROOT}" not in said
    for other in ("Write a paper", "/not-one-of-them x", "see /ars-full"):
        assert packs.command_task(e, other) == other


@pytest.mark.parametrize("point,skill", sorted(POINTS.items()))
def test_the_brief_names_the_skill_the_checkpoints_and_what_is_off(tmp_path, point, skill):
    e = _entry()
    p = next(x for x in e.manifest.entry_points if x.id == point)
    text = packs.brief(e, tmp_path / "out", point=p)
    assert f"You were started as **{point}**" in text and f"`{point}`: `{skill}`" in text
    assert e.source_dir.as_posix() in text and f"{(tmp_path / 'out').as_posix()}/report.md" in text
    assert "{" + "source}" not in text and "{" + "entry_point}" not in text
    # The person answers its checkpoints, its dialogue modes and its consent questions during
    # the run, through Haskap's ask tool; its pipeline goes on past each, as ARS does by default.
    assert "Ask the person, and wait for their answer" in text
    assert "mcp__haskap-ask__ask_person" in text
    for mode in ("`socratic`", "`plan`", "`guided`", "`revision-coach`"):
        assert mode in text
    assert "`ARS_PASSPORT_RESET` is not set" in text and "resume_from_passport=<hash>" in text
    assert "https://api.semanticscholar.org/graph/v1/paper/search" in text
    assert "`fetch`" in text and "Your shell reaches no other site" in text
    assert "`ARS_CROSS_MODEL` is set" in text and "consent" in text
    assert "gemini-4-argon" in text and "`pandoc` (3.13) and `tectonic` (0.17.0)" in text
    m = _entry().manifest
    # Its two programs on its host's PATH, each a .exe on Windows (x64 alone: Pandoc publishes
    # no Windows Arm64 build), and there MSYS2's bash too, for its hook scripts.
    assert m.install.method == "release" and m.pack.tools == {}
    assert set(m.pack.platform_tools) == set(m.install.release) == {
        "linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64", "windows-x64"}
    for plat, tools in m.pack.platform_tools.items():
        exe = ".exe" if plat.startswith("windows-") else ""
        assert tools == ({"pandoc": f"pandoc/pandoc{exe}", "tectonic": f"tectonic/tectonic{exe}",
                          "bash": "msys2/usr/bin/bash.exe"}
                         if exe else {"pandoc": "pandoc/bin/pandoc",
                                      "tectonic": "tectonic/tectonic"})
        assert m.install.programs.get(plat, m.install.program) == tools["pandoc"]
    # MSYS2's packages from its own repository, each pinned by sha256 and size, only the files
    # its hook scripts use unpacked (the runtime, bash, eight coreutils and two DLLs they load),
    # each program and DLL marked to take the address Windows chooses, so bash forks in the
    # jail (shared_base: harness.entries.pe_base).
    msys = [d for d in m.install.extra["windows-x64"] if "repo.msys2.org" in d.url]
    assert [Path(d.url).name.split("-x86_64")[0] for d in msys] == [
        "msys2-runtime-3.6.12-1", "bash-5.3.20-3", "coreutils-9.0-1", "libintl-0.22.5-1",
        "libiconv-1.19.1-1"]
    for d in msys:
        assert d.url.startswith("https://repo.msys2.org/msys/x86_64/") and d.size
        assert d.unpack == "tar.zst" and d.to == "msys2" and d.only and d.shared_base
        assert all(o.startswith("usr/") for o in d.only)
    assert "usr/bin/msys-2.0.dll" in msys[0].only and msys[1].only == ("usr/bin/bash.exe",)
    assert not any("msys2" in str(d.url) for p, ds in m.install.extra.items()
                   if p != "windows-x64" for d in ds)
    assert not text.startswith("<!--")


# Returns: The PowerShell line a Windows hook ``was`` of the plugin in ``plugin`` is given by
#   (packs.checked_hooks_of): Haskap's interpreter running windows_hook_check.py beside
#   ``check``, told the pinned BusyBox, the plugin's folder, the line (base64) and, on Windows,
#   the pack's own MSYS2 bash.
def _windows_hook(check: Path, was: str, plugin: Path) -> str:
    from adapters._shared import skills
    from adapters._shared.injail.claude_settings import windows_hook
    from harness.runtime import toolchains
    from harness.subscription import codex_runtime

    return windows_hook(packs.windows_hook_line(codex_runtime.system_python(), check.parent,
                                                toolchains.busybox(), plugin, was,
                                                bash=skills.windows_bash(_entry())))


# ------------------------------------------------------------------ its hooks, as shipped

# Haskap's interpreter, in a Windows jail, sets the environment it is given (JSON) and runs the
# rest of its arguments, waiting for them, as a broker's plan and windows_hook_check.py do.
_SETS = ("import json, os, subprocess, sys; os.environ.update(json.loads(sys.argv[1])); "
         "sys.exit(subprocess.run(sys.argv[2:], check=False).returncode)")


# Returns: ``argv`` in a jail of its own with no network (confine.command: an AppContainer,
#   MSYS2's names made the container's own, writing ``writable``, reading ``readable`` and
#   Haskap's own interpreter), run there by that interpreter with ``env`` set first. A jail is
#   given only the allow-listed part of its caller's environment (confine.WINDOWS_PASSED_ENV:
#   a broker's plan sets the rest inside, as this does); and BusyBox run as a jail's first
#   program, its parent outside and so unseen, ends at once when it hands its line's last
#   command on, unwaited (busybox-w32's exec), where under a parent of the jail it waits.
def _in_jail(argv: list[str], env: dict[str, str], writable: list[Path],
             readable: list[Path]) -> list[str]:
    from harness.runtime import confine
    from harness.subscription import codex_runtime

    python = codex_runtime.system_python()
    return confine.command([python, "-I", "-c", _SETS, json.dumps(env), *argv], writable,
                           readable=[*readable, Path(python).parent], msys=True)


# Returns: (the command running the hook program ``script`` as its hooks.json runs it, `bash
#   <script>`, with ``env`` and the plugin's folder as CLAUDE_PLUGIN_ROOT; the environment it
#   is started in): bash with /usr/bin:/bin; or on Windows the line `bash "<script>"` in the
#   pinned BusyBox's sh in a jail (_in_jail: reading only BusyBox, the pack's installation and
#   source and ``plugin``; writing ``tmp`` and ``env``'s HOME), in the environment
#   windows_hook_check.py gives it (shell_env: the pack's pinned MSYS2 bash first on PATH, run
#   for the line's `bash`), with Haskap's own interpreter's folder on PATH (a Windows jail's
#   PATH names it) and Windows' own SYSTEMROOT. MSYS2's bash is only ever run so, in a jail.
def _bash(script: Path, plugin: Path, tmp: Path,
          env: dict[str, str] | None = None) -> tuple[list[str], dict[str, str]]:
    given = {**(env or {}), "CLAUDE_PLUGIN_ROOT": str(plugin)}
    if sys.platform != "win32":
        return ["bash", str(script)], {"PATH": "/usr/bin:/bin", **given}
    from adapters._shared import skills
    from adapters._shared.injail import windows_hook_check
    from harness.runtime import toolchains
    from harness.subscription import codex_runtime

    busybox = toolchains.busybox()
    assert busybox is not None, "BusyBox, which runs a plugin's hooks on Windows, is installed"
    bash = skills.windows_bash(_entry())
    assert bash is not None, "the pack's MSYS2 bash, which runs its hook scripts, is installed"
    python = str(Path(codex_runtime.system_python()).parent)
    root = packs.tools(_entry())[0]
    outer = {"PATH": python, "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")}
    inside = windows_hook_check.shell_env({**outer, "TMPDIR": str(tmp), "TMP": str(tmp),
                                           "TEMP": str(tmp), **given}, str(bash))
    writable = [tmp, *([Path(given["HOME"])] if "HOME" in given else [])]
    argv = _in_jail([str(busybox), "sh", "-c", f'bash "{script}"'], inside, writable,
                    [busybox.parent, root, _entry().source_dir, plugin])
    return argv, outer


def _guard(plugin: Path, payload: dict, tmp: Path) -> dict:
    argv, env = _bash(plugin / "hooks" / "run_guard.sh", plugin, tmp)
    proc = subprocess.run(argv, input=json.dumps(payload), capture_output=True, text=True,
                          env=env, timeout=60, check=False)
    assert proc.returncode == 0 and proc.stdout.startswith("{"), (proc.stdout, proc.stderr[-3000:])
    return json.loads(proc.stdout)


def test_its_hooks_run_as_shipped_from_the_plugin_folder(tmp_path, monkeypatch):
    ctx, plan = _claude_plan(tmp_path, monkeypatch, ID)
    plugin = _made(plan)
    ws = str(ctx.workspace)
    tmp = tmp_path / "hook-tmp"
    tmp.mkdir()
    base = {"session_id": "s", "cwd": ws, "hook_event_name": "PreToolUse"}
    write = {"tool_name": "Write", "tool_input": {"file_path": f"{ws}/phase4_x/out.md",
                                                  "content": "x"}}
    # The main session's write passes through (no decision: Haskap's rules decide).
    main = _guard(plugin, {**base, **write}, tmp)
    assert main == {"hookSpecificOutput": {"hookEventName": "PreToolUse"}}
    # Its synthesis agent may write in its own phase only, and never run a shell.
    agent = {**base, "agent_id": "a", "agent_type": f"{ID}:synthesis-agent"}
    out = _guard(plugin, {**agent, **write}, tmp)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    ok = _guard(plugin, {**agent, "tool_name": "Write", "tool_input": {
        "file_path": f"{ws}/phase3_synthesis/out.md", "content": "x"}}, tmp)
    assert "permissionDecision" not in ok["hookSpecificOutput"]
    shell = _guard(plugin, {**agent, "tool_name": "Bash", "tool_input": {"command": "ls"}}, tmp)
    assert shell["hookSpecificOutput"]["permissionDecision"] == "deny"
    # Its guard never answers "allow" (which would skip Haskap's own rules).
    guard = (_entry().source_dir / "scripts" / "ars_write_scope_guard.py").read_text(encoding="utf-8")
    assert '"permissionDecision": "allow"' not in guard
    # The announce: its routing rules, and no update check (ARS_UPDATE_CHECK=0).
    argv, env = _bash(plugin / "scripts" / "announce-ars-loaded.sh", plugin, tmp,
                      {**_entry().manifest.pack.env, "HOME": str(tmp_path)})
    proc = subprocess.run(argv, input='{"source": "startup"}', capture_output=True, text=True,
                          env=env, timeout=60, check=False)
    assert proc.returncode == 0, (proc.stdout, proc.stderr[-3000:])
    said = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "academic-research-skills:deep-research" in said and "routing" in said.lower()
    assert not (tmp_path / ".cache" / "ars").exists()


# ------------------------------------------------------------------ the pinned Claude Code

def _claude_binary():
    from tests.entries.test_skill_packs import _claude_binary as found

    return found()


# The real, pinned Claude Code, given exactly the runner's flags and environment (its model
# unreachable, so nothing is sent anywhere): its init lists the pack's five skills and four
# agents under the plugin's name, and its SessionStart hook ran and announced it. On Windows it
# runs in a jail of its own with no network (confine.command, with MSYS2's names made the
# container's own), as its hook's MSYS2 bash is only ever run in a jail.
@pytest.mark.skipif(_claude_binary() is None, reason="the pinned Claude Code is not installed")
def test_the_pinned_claude_code_loads_its_skills_agents_and_hooks(tmp_path, monkeypatch):
    from adapters.claude_code_adapter.runner import streamed
    from harness.entries.risk_service import RiskService
    from tests.entries.test_pack_plugins import _Checker

    real = _claude_binary()
    ctx, plan = _claude_plan(tmp_path, monkeypatch, ID)
    inner = list(plan.argv[len(streamed([])):])
    inner[0] = str(real)
    # Haskap's check, which each command its hooks run is asked about first.
    sock = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp")) / "risk.sock"
    service = RiskService(sock, _Checker(), agent=ID).start()
    _Checker.asked = []
    env = {**plan.env, **_entry().manifest.pack.env, "PATH": "/usr/bin:/bin",
           "ANTHROPIC_API_KEY": "sk-ant-none", "ANTHROPIC_BASE_URL": "http://127.0.0.1:9",
           "CLAUDE_CONFIG_DIR": str(ctx.scratch / "config"), "HASKAP_RISK_SOCKET": str(sock)}
    if sys.platform == "win32":
        # (On Windows its hooks are PowerShell lines, which it finds on this PATH, with
        # Windows' own SYSTEMROOT: as test_pack_plugins._hook runs them.)
        env.update(PATH=os.environ.get("PATH", ""), SYSTEMROOT=os.environ.get("SYSTEMROOT", ""))
        from harness.runtime import toolchains

        # (Its environment set inside its jail, as the broker's plan sets it: _in_jail.)
        inner = _in_jail(inner, env, [tmp_path, sock.parent], [
            Path(real).parent, packs.tools(_entry())[0], _entry().source_dir,
            toolchains.busybox().parent, Path(helper_bin.__file__).parent])
        env = {k: env[k] for k in ("PATH", "SYSTEMROOT")}
    (ctx.scratch / "config").mkdir(exist_ok=True)
    try:
        proc = subprocess.run(inner, env=env, cwd=ctx.workspace, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True,
                              timeout=60 if sys.platform == "win32" else 15, check=False)
        first, said = proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as exc:
        first = (exc.stdout or b"").decode() if isinstance(exc.stdout, bytes) else (
            exc.stdout or "")
        said = "(timed out)"
    finally:
        service.close()
        shutil.rmtree(sock.parent, ignore_errors=True)
    assert any("announce-ars-loaded.sh" in c for c in _Checker.asked), (
        _Checker.asked, first[-3000:], said[-3000:])
    lines = [json.loads(line) for line in first.splitlines() if line.startswith("{")]
    init = next(d for d in lines if d.get("subtype") == "init")
    assert {f"{ID}:{s}" for s in SKILLS} <= set(init["skills"])
    assert {f"{ID}:{a}" for a in AGENTS} <= set(init["agents"])
    # Its screening's Workflow scripts have their tool (pack.workflow_tool).
    assert "Workflow" in init["tools"]
    assert any(p["name"] == ID for p in init["plugins"])
    hooks = [d for d in lines if d.get("subtype") == "hook_response"
             and d.get("hook_event") == "SessionStart"]
    assert hooks and "ARS (academic-research-skills) plugin loaded" in hooks[0]["output"]


# A stand-in Anthropic Messages API in the place of Haskap's proxy: the parent asks its
# synthesis agent (the plugin's) to write; the agent writes outside its phase (its guard
# refuses), then inside it; the parent writes the report and finishes. Each request is kept
# with the tools it offered and the results it carried back.
class _Messages:
    MARK = "ARS-SYNTH-5c1e"

    def __init__(self, ws: Path, out: Path) -> None:
        self.ws, self.out, self.seen, self.lock = ws, out, [], threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                outer._answer(self, json.loads(self.rfile.read(n) or b"{}"))

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def _answer(self, h, body: dict) -> None:
        from tests.entries.test_host_subagents import _results, _user_text
        from tests.support.claude_standin import _message, _sse

        tools = [t.get("name") for t in body.get("tools") or [] if isinstance(t, dict)]
        text = _user_text(body)
        sub, done = self.MARK in text, _results(body)
        with self.lock:
            self.seen.append({"sub": sub, "tools": tools, "results": done, "text": text})
        if not tools:
            blocks, stop = [{"type": "text", "text": "A title"}], "end_turn"
        elif sub and done == 0:
            blocks, stop = [{"type": "tool_use", "name": "Write", "input": {
                "file_path": str(self.ws / "phase4_report" / "out.md"),
                "content": "not mine\n"}}], "tool_use"
        elif sub and done == 1:
            blocks, stop = [{"type": "tool_use", "name": "Write", "input": {
                "file_path": str(self.ws / "phase3_synthesis" / "synthesis.md"),
                "content": "themes\n"}}], "tool_use"
        elif sub:
            blocks, stop = [{"type": "text", "text": "Synthesis written."}], "end_turn"
        elif done == 0:
            name = "Agent" if "Agent" in tools else "Task"
            blocks, stop = [{"type": "tool_use", "name": name, "input": {
                "description": "Synthesis", "subagent_type": f"{ID}:synthesis-agent",
                "prompt": f"{self.MARK}: write the synthesis"}}], "tool_use"
        elif done == 1:
            blocks, stop = [{"type": "tool_use", "name": "Write", "input": {
                "file_path": str(self.out / "report.md"),
                "content": "# Report\n\nThe synthesis is in phase3_synthesis.\n"}}], "tool_use"
        else:
            blocks, stop = [{"type": "text", "text": "Finished."}], "end_turn"
        data = _sse(_message(str(body.get("model") or "claude"), blocks, stop))
        h.send_response(200)
        h.send_header("Content-Type", "text/event-stream")
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data)

    def close(self) -> None:
        self.srv.shutdown()


def _jail_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return _claude_binary() is not None and _bwrap_works()


@pytest.mark.skipif(not _jail_ready(), reason="Claude Code or bubblewrap is missing")
def test_jailed_its_synthesis_agent_keeps_to_its_tools_and_its_guard(tmp_path, monkeypatch):
    from harness.entries import install, registry

    if install.installed(registry.entries()["academic-research-skills"]) is None:
        pytest.skip("academic-research-skills is not installed here")
    from harness.entries import broker
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_claude_seo_pack import _Allow

    ws, out = tmp_path / "ws", tmp_path / "out"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Synthesise the sources in this folder.\n", encoding="utf-8")
    stand = _Messages(ws, out)
    monkeypatch.setattr(entry_run, "_search_grant", lambda *a, **kw: ("hx-s", "", ""))
    ptmp = Path(tempfile.mkdtemp(prefix="hxa-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            ID, "research", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="anthropic", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="anthropic/claude-sonnet-5", checker=_Allow(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    subs = [r for r in stand.seen if r["sub"] and r["tools"]]
    assert outcome.status == "completed", (outcome, stand.seen[-1:])
    assert len(subs) >= 3, stand.seen
    # Its own tools only (Read, Write, Edit, Grep, Glob): no shell, no web.
    assert "Write" in subs[0]["tools"] and "Read" in subs[0]["tools"]
    assert not {"Bash", "WebFetch", "WebSearch", "Agent"} & set(subs[0]["tools"]), subs[0]
    # Its guard refused the write outside its phase and let the one in its phase through (the
    # path as it names it, in this system's own form: phase4_report\out.md on Windows).
    assert not (ws / "phase4_report" / "out.md").exists()
    assert "ARS scope guard: academic-research-skills:synthesis-agent may not write " \
        f"{Path('phase4_report', 'out.md')}" in subs[1]["text"], subs[1]["text"][-600:]
    assert (ws / "phase3_synthesis" / "synthesis.md").read_text(encoding="utf-8") == "themes\n"
    # The main session's own write went through.
    assert (out / "report.md").read_text(encoding="utf-8").startswith("# Report")
    assert_source(_entry())


# ------------------------------------------------------------------ its graph

# Returns: The shell a pack's command runs in: /bin/sh, or on Windows the pinned BusyBox's sh
#   (a copy in ``into``, which the jail may read).
def _shell(into) -> list[str]:
    from tests.entries.test_anthropic_skills_pack import _shell as shell

    return shell(into)


def _tools_ready() -> bool:
    from harness.entries import install
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(_entry()) is not None and _bwrap_works()


# Each program its host is given on this computer (pandoc.exe and tectonic.exe on Windows), run
# confined with no network (harness.runtime.confine: an AppContainer on Windows): Pandoc makes
# the Word copy of a Markdown paper, as ARS's DOCX output does.
@pytest.mark.skipif(not _tools_ready(), reason="its tools are not installed, or no sandbox")
def test_its_pinned_pandoc_and_tectonic_run_confined_offline(tmp_path):
    import zipfile

    from harness.runtime import confine

    root, found = packs.tools(_entry())
    tools = dict(found)
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "paper.md").write_text("# Haskap\n\nA berry of the far north.\n", encoding="utf-8")
    said = ""
    for args in ([str(tools["tectonic"]), "--version"],
                 [str(tools["pandoc"]), "paper.md", "-o", "paper.docx"]):
        r = subprocess.run(confine.command(args, [ws], readable=[root]), cwd=ws,
                           capture_output=True, text=True, timeout=600, check=False,
                           stdin=subprocess.DEVNULL)
        assert r.returncode == 0, (r.stdout[-2000:], r.stderr[-2000:])
        said += r.stdout
    assert "Tectonic 0.17.0" in said
    assert "word/document.xml" in zipfile.ZipFile(ws / "paper.docx").namelist()


# The real jail, offline: its host finds Pandoc and Tectonic first on its PATH (the jail's link to
# each; on Windows, which makes no link, its own program where it is installed), and Pandoc makes
# the Word copy of a Markdown paper there, as ARS's DOCX output does. Its shell is copied into the
# folder the jail may write, which it may run (a run's programs are those it may read or write).
@pytest.mark.skipif(not _tools_ready(), reason="its tools are not installed, or no sandbox")
def test_jailed_pandoc_makes_its_docx_and_tectonic_is_on_its_path(tmp_path):
    import zipfile

    from harness.entries import broker
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    (ws / "paper.md").write_text("# Haskap\n\nA berry of the far north.\n", encoding="utf-8")
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    cmd_line = ("command -v pandoc tectonic && tectonic --version && "
                "pandoc paper.md -o paper.docx && echo made")
    req = {"entry": "claude-code", "pack": ID, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [*_shell(ws), cmd_line],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws)},
                    "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
    cmd, env, tok = b.command(req)
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=300, check=False)
    finally:
        relay.close()
    assert proc.returncode == 0 and "made" in proc.stdout, (proc.stdout, proc.stderr[-2000:])
    assert "Tectonic 0.17.0" in proc.stdout
    if sys.platform == "win32":
        found = dict(packs.tools(_entry())[1])
        first = proc.stdout.splitlines()[0].strip()
        first += "" if first.lower().endswith(".exe") else ".exe"
        assert os.path.normcase(os.path.normpath(first)) == os.path.normcase(
            os.path.normpath(found["pandoc"])), proc.stdout
    else:
        assert "/run/haskap-pack-tools/pandoc" in proc.stdout
    assert "word/document.xml" in zipfile.ZipFile(ws / "paper.docx").namelist()


# Its Codex subscription transport: the pinned Codex is given to its scripts on its OpenAI route
# (answered by the ChatGPT plan itself on that plan), with a read-only placeholder CODEX_HOME.
def test_its_codex_transport_has_the_nested_pinned_codex_on_its_openai_route(tmp_path,
                                                                            monkeypatch):
    from harness.entries import broker
    from harness.runtime import toolchains

    m = _entry().manifest
    assert m.pack.clients == ("codex",)
    route = next(r for r in m.pack.tool_routes if r.provider == "openai")
    assert route.plan and (route.base_url_env, route.key_env) == ("OPENAI_BASE_URL",
                                                                  "OPENAI_API_KEY")
    home = tmp_path / "codex"
    home.mkdir()
    (home / "codex").write_text("x", encoding="utf-8")
    monkeypatch.setattr(toolchains, "codex", lambda: {"home": home, "binary": home / "codex",
                                                      "version": "0.171.0"})
    where = tmp_path / "placeholder"
    mounts, env = broker._client_mounts(_entry(), env={"HASKAP_NESTED_CODEX_ACCOUNT": "chatgpt"},
                                        home=where)
    assert ("--ro-bind", str(where.resolve()), packs.NESTED_CODEX_HOME) in mounts
    assert json.loads((where / "auth.json").read_text(encoding="utf-8"))["auth_mode"] == "chatgpt"
    assert json.loads(env["HASKAP_NESTED_CODEX_ROUTE"]) == ["OPENAI_BASE_URL", "OPENAI_API_KEY"]
    assert env["CODEX_HOME"] == packs.NESTED_CODEX_HOME
    text = packs.brief(_entry(), tmp_path / "out")
    assert "ARS_CROSS_MODEL_TRANSPORT=codex" in text and "not used" not in text


def _codex_jail_ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return toolchains.codex() is not None and _bwrap_works()


# The real jail, offline, on a ChatGPT-plan run: ARS's own detection of its Codex transport
# (scripts/cross_model_codex_transport.py detect: the pinned Codex's version, its placeholder
# sign-in and `codex login status`) finds it available, unmodified.
@pytest.mark.skipif(not _codex_jail_ready(), reason="the pinned Codex or bubblewrap is missing")
def test_jailed_its_own_detection_finds_the_codex_transport(tmp_path):
    from harness.entries import install, registry

    if install.installed(registry.entries()["academic-research-skills"]) is None:
        pytest.skip("academic-research-skills is not installed here")
    from harness.entries import broker
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    script = _entry().source_dir / "scripts" / "cross_model_codex_transport.py"
    req = {"entry": "claude-code", "pack": ID, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/usr/bin/python3", "-I", str(script), "detect"],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws),
                            "ARS_CROSS_MODEL_TRANSPORT": "codex",
                            "ARS_CROSS_MODEL": "gpt-6-astra",
                            "HASKAP_NESTED_CODEX_ACCOUNT": "chatgpt"},
                    "chdir": str(ws), "ro": [], "rw": [str(ws)]}}
    cmd, env, tok = b.command(req)
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok,
                                            # A grant token of the run, as its route gives it.
                                            "OPENAI_API_KEY": "hx-test-grant"},
                              capture_output=True, text=True, timeout=300, check=False)
    finally:
        relay.close()
    out = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else {}
    assert out.get("available") is True and out.get("auth_mode") == "chatgpt_subscription", (
        proc.stdout, proc.stderr[-2000:])


def test_its_graph_draws_each_entry_point_with_its_checkpoints_and_checks():
    from harness.ui import entries_routes

    g = _entry().manifest.graph
    for point in POINTS:
        status, page = entries_routes.graph_page(ID, point)
        assert status == 200 and page["entry_point"] == point, (point, status)
    labels = {p: [s.label for r in g.flow(p).rows for s in r.steps] for p in POINTS}
    # The pipeline: its ten stages, a go-ahead between them, its two integrity checks.
    assert [r.label for r in g.flow("pipeline").rows] == [
        "1 Research", "2 Write", "2.5 Integrity", "3 Review", "4 Revise",
        "3' Re-review, 4' Re-revise", "4.5 Final integrity", "5 Finalize, 6 Summary"]
    assert labels["pipeline"].count("Your go-ahead") == 4
    assert {"Integrity check", "Final integrity", "Your decision"} <= set(labels["pipeline"])
    # Deep Research's devil's advocate at its three checkpoints; the reviewer's own scripts;
    # the screener's pilot and quality checks.
    assert labels["research"].count("Devil's advocate") == 3
    assert {"Conformance", "Synthesis check", "Your go-ahead"} <= set(labels["review"])
    assert {"Pilot check", "Agreement, seeds", "Your go-ahead"} <= set(labels["screen"])
    assert {"Citation check", "Your go-ahead"} <= set(labels["write"])
    for p in POINTS:
        assert "Your go-ahead" in labels[p], p


# ------------------------------------------------------------------ Haskap asks first

def test_haskap_asks_the_non_commercial_question_before_a_plan_uses_it(tmp_path, monkeypatch):
    from harness.entries import install
    from harness.haskap_agents import planner
    from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, _error, opener

    # (Installed here, as the question is its licence's, not its install's: that question is
    # tests/haskap_agents/test_install_questions.py's.)
    real = install.installed
    monkeypatch.setattr(install, "installed", lambda e: (
        tmp_path / "installed" if getattr(e, "id", "") == ID else real(e)))

    plan = {**TASK, "plan": [{"entry": ID, "entry_point": "research", "does": "research it"}],
            "alternatives": []}
    ask = {"questions": [{"question": "x", "sets": "licence", "entry": ID}]}
    op, made = opener([[("call", "propose_task", plan), ("call", "ask_questions", ask),
                        ("text", "One question first.")],
                       [("call", "propose_task", plan), ("text", "Here is the plan.")]])
    view = planner.start("Research how universities govern AI", CLAUDE, root=tmp_path,
                         opener=op)
    bad, why = _error(made[0].results[0])
    assert bad and f"{ID} is free for non-commercial use only: ask the person first" in why
    [s] = view["surveys"]
    q = s["questions"][0]
    assert q["question"] == (f"{ID} is free for non-commercial use only. Is this work "
                             "non-commercial?")
    assert [o["value"] for o in q["options"]][:2] == ["non-commercial", "commercial"]
    # The free alternative offered is on its shelf, and main.
    alt = q["options"][2]["value"]
    assert alt.startswith("use:")
    other = registry.get(alt[4:]).manifest
    assert other.shelf == "research" and areas.area(other) == areas.MAIN
    view = planner.answer_survey(view["id"], [{"choice": 0}], root=tmp_path, opener=op)
    assert view["task"]["version"] == 1 and planner.licence_blockers(view) == []
    assert view["plan"][0]["credit"]["licence_line"] == "CC BY-NC 4.0 · non-free"


# Its scripts' own index lookups, jailed on Codex against stand-ins: Crossref's and OpenAlex's
# clients over HTTPS and arXiv's over plain HTTP reach their hosts through the run's one way out,
# each recorded; another host is refused, on either port.
@pytest.mark.skipif(sys.platform != "linux", reason="its jail and stand-ins are Linux's")
def test_jailed_its_own_lookups_reach_their_indexes_and_nothing_else(tmp_path, monkeypatch):
    import socket

    from harness.runtime import browser_gate
    from tests.support import https_stand_in, pack_run

    if not pack_run.ready(ID) or not https_stand_in.AVAILABLE:
        pytest.skip("ARS, Codex, bubblewrap or openssl is missing")
    seen = []

    class Index(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            seen.append((self.headers.get("Host"), self.path))
            body = (b'<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>x</id><title>Berries of '
                    b'the north</title></entry></feed>' if "export.arxiv" in self.headers["Host"]
                    else json.dumps({"message": {"items": [], "DOI": "10.1/x", "title": ["Berries"]},
                                     "results": []}).encode())
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    plain = ThreadingHTTPServer(("127.0.0.1", 0), Index)
    threading.Thread(target=plain.serve_forever, daemon=True).start()
    real = browser_gate.vetted

    def vetted(host, port, *, local):
        if host == "export.arxiv.org" and port == 80:
            return ((socket.AF_INET, plain.server_address),), ""
        return real(host, port, local=local)

    monkeypatch.setattr(browser_gate, "vetted", vetted)
    scripts = _entry().source_dir / "scripts"
    py = (f"python3 -c \"import sys; sys.path.insert(0, '{scripts}'); import urllib.request as u; "
          "{}\" 2>&1 | tail -3")
    lines = [py.format(x) for x in (
        "import arxiv_client as a; print([e.tag for e in a.ArxivClient()._get({'search_query': 'x'})])",
        "import crossref_client as c; print(c.CrossrefClient()._get('/works/10.1/x', {}))",
        "import openalex_client as o; print(o.OpenAlexClient()._get('/works', {'search': 'x'}))",
        "u.urlopen('http://example.org/')", "u.urlopen('https://example.org/')")]
    try:
        with https_stand_in.serving(monkeypatch, tmp_path / "ca",
                                    ("api.crossref.org", "api.openalex.org"), Index):
            said, *_rest = pack_run.commands(tmp_path, monkeypatch, ID, "research", lines)
    finally:
        plain.shutdown()
    assert "entry" in said[0] and "Berries" in said[1] and "results" in said[2], said
    assert "403" in said[3] and "403" in said[4], said
    assert {h for h, _p in seen} == {"export.arxiv.org", "api.crossref.org", "api.openalex.org"}


# On Claude Code its screening's generated Workflow script runs: the agent it starts is a sub-agent
# of the run, on the run's model whatever the script asks for.
@pytest.mark.skipif(not _jail_ready(), reason="Claude Code or bubblewrap is missing")
def test_jailed_claude_code_runs_a_workflow_script_it_wrote(tmp_path, monkeypatch):
    from harness.entries import registry as reg
    from tests.entries.test_host_subagents import _user_text
    from tests.support import pack_run

    if not pack_run.ready(ID, "claude-code"):
        pytest.skip("academic-research-skills is not installed here")
    assert reg.get(ID).manifest.pack.workflow_tool
    ws, out = tmp_path / "ws", tmp_path / "out"
    script = ("export const meta = { name: 'screen', description: 'One screening batch' }\n"
              "const r = await agent('SCREEN-ONE-BATCH', { label: 'ta', model: 'opus' })\n"
              "return r\n")

    class Model(_Messages):
        MARK = "SCREEN-ONE-BATCH"
        models: list = []  # noqa: RUF012 - this test's own class

        def _answer(self, h, body):
            from tests.entries.test_host_subagents import _results
            from tests.support.claude_standin import _message, _sse

            tools = [t.get("name") for t in body.get("tools") or [] if isinstance(t, dict)]
            text, done = _user_text(body), _results(body)
            sub = self.MARK in text and "Workflow" not in tools
            self.seen.append({"sub": sub, "tools": tools, "text": text})
            self.models.append((sub, body.get("model")))
            if tools and not sub and done == 0:
                blocks, stop = [{"type": "tool_use", "name": "Workflow", "input": {
                    "scriptPath": str(self.ws / "screen.js")}}], "tool_use"
            else:
                blocks, stop = [{"type": "text", "text": "Included." if sub else "Done."}], "end_turn"
            data = _sse(_message(str(body.get("model") or "claude"), blocks, stop))
            h.send_response(200)
            h.send_header("Content-Type", "text/event-stream")
            h.send_header("Content-Length", str(len(data)))
            h.end_headers()
            h.wfile.write(data)

    stand = Model(ws, out)
    monkeypatch.setattr("harness.entries.run._search_grant", lambda *a, **kw: ("hx-s", "", ""))
    try:
        _ws, outcome, _ = pack_run.run(tmp_path, monkeypatch, ID, "screen", "claude-code", stand.port,
                                       files={"screen.js": script}, provider="anthropic",
                                       model="anthropic/claude-sonnet-5")
    finally:
        stand.close()
    subs = [m for sub, m in stand.models if sub]
    assert subs and all("sonnet-5" in str(m) for m in subs), (outcome, stand.models, stand.seen[-1:])
