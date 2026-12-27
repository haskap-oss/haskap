# tests/entries/test_seen_packs_b.py
# Purpose: How the steps of these skill packs are seen while they run (their manifests' ``signals:``):
#   each step of each entry point says how, or why nothing shows it; no two steps of one graph are
#   begun at the same moment; and the steps seen by a command or a file, rather than by their host
#   agent's word, are seen by the project's own commands and files, and by nothing else.
# Used by: pytest (scripts/run_tests.py collects it). Offline: records only, no jail.

from __future__ import annotations

import pytest

from harness.entries import injection, registry, signals

PACKS = ("modern-web-guidance", "motion-canvas", "paper2all", "penpot", "playwright-test",
         "pm-claude-skills", "pm-skills", "ppt-master", "premortem", "rea", "rust-anything",
         "scientific-skills", "scientific-writer", "sentry-skills", "slidev", "steamcmd", "strudel",
         "superpowers", "text-to-cad", "trail-of-bits-skills", "typst", "ui-ux-pro-max", "unity-cli",
         "unreal-engine", "vhs")


def _map(entry: str, point: str) -> signals.StepMap:
    m = registry.load_one(entry).manifest
    return signals.StepMap(m.graph.flow(point), m.signals.for_point(point))


# Returns: The step the rules of ``entry``'s ``point`` name for signal ``ev``, "" for none.
def _names(entry: str, point: str, ev: dict) -> str:
    m = registry.load_one(entry).manifest
    return next((r.step for r in m.signals.for_point(point) if signals.matches(r, ev)), "")


@pytest.mark.parametrize("entry", PACKS)
def test_every_step_says_how_it_is_seen(entry):
    m = registry.load_one(entry).manifest
    assert signals.gaps(m) == {} and signals.problems(m) == [] and injection.problems(m) == []
    unseen = {r.step for p in m.entry_points for r in m.signals.for_point(p.id) if r.unseen}
    held = {b.after for b in m.injection.between}
    assert held and not held & unseen
    # (Its own page or terminal, with no host agent, is seen by its own lines: no gaps, above.)
    for p in (p for p in m.entry_points if p.uses):
        when = list(signals.told(m, p.id).values())
        assert when and len(set(when)) == len(when), p.id


def test_reas_server_is_seen_as_its_host_starts_it():
    for line, step in (("/i/node/bin/node /i/scripts/rea.mjs mcp", "server"),
                       ("cat /i/scripts/rea.mjs", ""), ("ls outputs", "")):
        assert _names("rea", "analyse", {"kind": "tool", "tool": "x", "command": line}) == step, line


# One `paper2all` command runs several of its programs in turn: each is seen as it starts, and
# reading one of them is not running it.
def test_paper2alls_programs_are_seen_as_they_start():
    for line, step in (
            ("/i/venv/bin/python pipeline_all.py --input-dir p --output_dir o", ""),
            ("/i/venv/bin/python PWAgent/pipeline_v3.py --paper_path p.pdf", "web"),
            ('cd o && python "$(paper2all --where)/Paper2Web/PWAgent/web_link_v3.py" --v0_dir v0', "web"),
            ("python3.11 -m PosterAgent.new_pipeline --poster_path p.pdf", "poster"),
            ("python pragent/run.py --input-dir p", "pr"),
            ("/i/envs/paper2video/bin/python pipeline_light.py --result_dir r", "video"),
            ("cat AutoPR/pragent/run.py", ""), ("python x.py; cat PWAgent/pipeline_v3.py", "")):
        assert _names("paper2all", "make", {"kind": "tool", "tool": "x", "command": line}) == step, line
    sm = _map("paper2all", "make")
    sm.take({"kind": "told", "step": "agent"})
    sm.take({"kind": "tool", "command": "python PWAgent/pipeline_v3.py"})
    sm.take({"kind": "tool", "command": "python pragent/run.py"})
    assert (sm.states["agent"], sm.states["web"], sm.states["pr"]) == ("completed", "completed", "working")
    sm.end("completed")
    assert (sm.states["docling"], sm.states["poster"]) == ("not_seen", "not_reached")


# Penpot's exporter writes its files once the agent has finished; a picture the agent keeps for
# itself is not one of them.
def test_penpots_exports_are_seen_by_their_files():
    sm = _map("penpot", "design")
    for s in ("overview", "designer", "look"):
        sm.take({"kind": "told", "step": s})
    assert sm.take({"kind": "file", "path": "workspace/logo.png"}) == "look"
    for name, step in (("Post.pdf", "pdf"), ("Post.png", "png"), ("Post.svg", "svg"),
                       ("Design.penpot", "file")):
        assert sm.take({"kind": "file", "path": f"outputs/designs/{name}"}) == step
    sm.end("completed")
    assert sm.states.pop("penpot") == "not_seen" and set(sm.states.values()) == {"completed"}


def test_strudels_render_is_seen_by_its_wav():
    sm = _map("strudel", "compose")
    sm.take({"kind": "told", "step": "composer"})
    assert sm.take({"kind": "file", "path": "workspace/pattern.js"}) == "composer"
    sm.take({"kind": "told", "step": "sounds"})
    assert sm.take({"kind": "file", "path": "workspace/my-samples/kick.wav"}) == "sounds"
    assert sm.take({"kind": "file", "path": "outputs/music.wav"}) == "wav"
    sm.end("completed")
    assert sm.states == {"composer": "completed", "sounds": "completed", "evaluate": "not_seen",
                         "wav": "completed"}


def test_sentry_skills_work_has_its_own_steps():
    g = registry.load_one("sentry-skills").manifest.graph
    assert g.flow("review").step_ids() == ["reader", "reviewer", "fixer"]
    assert g.flow("work").step_ids() == ["agent", "worker", "report"]
