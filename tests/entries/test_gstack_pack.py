# tests/entries/test_gstack_pack.py
# Purpose: Checks the gstack entry (Garry Tan's review and planning skills), offline: its pin
#   (the commit the v1.104.1.0 tag points to) and licence files, that its pinned copy is only
#   the Markdown the nine offered skills read (no gstack bin/ programs, no browser, no
#   telemetry or update code, no binary), that every skill offered is one of the Markdown
#   skills that need no browser, device or deploy, that none of the skills left out is offered,
#   that its brief tells the host gstack's helper programs are not here (so no telemetry,
#   update check or skill start runs) and where to ask the person, and that its three entry
#   points are the ones the brief names.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import re

from harness.entries import areas, manifest, packs, registry, support, upstream

ID = "gstack"
COMMIT = "306ff23b9d2bd7951b7f6c408c7376f3237520c9"
OFFERED = ["review", "test-audit", "plan-eng-review", "plan-ceo-review", "plan-design-review",
           "plan-devex-review", "office-hours", "spec", "document-release"]
# Skills of gstack that need its compiled browser, Aside or Chrome, an iOS device, Ubicloud,
# gbrain or Supabase, a deploy or a push, its upgrade, or its bun-built or metrics programs.
LEFT_OUT = ["browse", "scrape", "skillify", "qa", "qa-only", "design-review", "design-html",
            "design-shotgun", "design-consultation", "design-motion", "benchmark", "canary",
            "connect-chrome", "open-gstack-browser", "setup-browser-cookies", "pair-agent",
            "devex-review", "ios-qa", "ios-fix", "ios-design-review", "ios-clean", "ios-sync",
            "ubicloud", "setup-gbrain", "sync-gbrain", "gstack-ship", "ship",
            "land-and-deploy", "setup-deploy", "landing-report", "gstack-upgrade", "health",
            "build-check", "retro", "careful", "freeze", "guard", "unfreeze", "autoplan",
            "codex"]


def _entry() -> registry.Entry:
    e = registry.get(ID)
    assert e is not None, "gstack is not listed in adapters/index.yaml"
    return e


def test_its_pin_its_licence_and_its_shelf():
    e = _entry()
    m = e.manifest
    assert ID in registry.listed()
    assert e.source_refusal() == "" and packs.problems(e) == []
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag, m.upstream.licence) == (
        "https://github.com/garrytan/gstack", COMMIT, "v1.104.1.0", "MIT")
    assert areas.is_free(m.upstream.licence) and areas.area(m) == areas.MAIN
    assert m.kind == "skill-pack" and (m.shelf, m.group) == ("software", "skills")
    assert m.install.method == "none" and m.pack.hosts[0] == "claude-code"
    assert m.network.models == "proxy-only" and m.network.search == "none"
    assert "Copyright (c) 2026 Garry Tan" in (e.source_dir / "LICENSE").read_text(encoding="utf-8")
    for f in m.upstream.licence_files:
        assert (e.source_dir / f).is_file(), f
    # Its NOTICE says which files carry material derived from others' works: it and the
    # licence texts it names are kept with the skills.
    assert (e.source_dir / "licenses").is_dir()
    record = upstream.read_record(e.source_dir)
    assert record["commit"] == COMMIT and len(record["tree_sha256"]) == 64
    assert upstream.tree_sha256(e.source_dir) == record["tree_sha256"]


def test_it_offers_only_skills_that_need_no_browser_device_or_deploy():
    e = _entry()
    names = [s.name for s in e.manifest.pack.skills]
    assert names == OFFERED
    assert not set(names) & set(LEFT_OUT)
    # Each offered skill is a folder of the pinned copy with its SKILL.md named as offered.
    for name in names:
        assert packs.frontmatter(e.source_dir / name / "SKILL.md").get("name") == name


def test_its_pinned_copy_is_markdown_with_no_gstack_programs_telemetry_or_binary():
    e = _entry()
    root = e.source_dir
    # No gstack bin/ at its top (the helper programs every preamble calls: skill start and end,
    # config, telemetry, the update check), and none of the code that sends anything.
    for gone in ("bin", "browse", "design", "supabase", "scripts", "lib", "extension",
                 "gstack-upgrade", "setup", "hosts"):
        assert not (root / gone).exists(), gone
    for f in root.rglob("*"):
        if not f.is_file():
            continue
        head = f.read_bytes()[:4]
        assert head != b"\x7fELF" and head[:2] != b"MZ" and head not in (
            b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"), f"{f} is a program binary"
        assert f.suffix not in (".sh", ".py", ".js", ".mjs", ".cjs"), f
        if f.suffix == ".ts":
            # The one hook shim a skill ships (plan-ceo-review's) is kept as pinned; it runs
            # only from an install of gstack under ~/.claude/skills, which is not here.
            assert f.relative_to(root).as_posix() == "plan-ceo-review/bin/mode-handoff-hook.ts"
    # Only its own skills' folders are in it.
    top = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    assert top == sorted([*OFFERED, "docs", "licenses"])


def test_its_brief_says_gstacks_programs_are_not_here_and_asks_the_person(tmp_path):
    e = _entry()
    raw = (e.adapter_dir / e.manifest.pack.brief).read_text(encoding="utf-8")
    assert "mcp__haskap-ask__ask_person" in raw
    text = packs.brief(e, tmp_path / "out", point=e.manifest.entry_points[0])
    assert str(e.source_dir) in text and "{source}" not in text
    lowered = text.lower()
    assert "helper programs are not here" in lowered
    assert "gstack-skill-start" in text and "degraded mode" in lowered
    assert "nothing is sent anywhere" in lowered and "do not run `gstack-upgrade`" in lowered
    for word in ("pushing", "gh", "no browser"):
        assert word in lowered, word
    # Every entry point starts a skill the brief names.
    for point in e.manifest.entry_points:
        assert f"`{point.id}`" in raw, point.id
    for name in OFFERED:
        assert f"{name}" in raw, name


def test_it_has_no_telemetry_or_update_code_in_its_manifest_notes_only():
    # The manifest says what was found; nothing in it turns telemetry on or points at gstack's
    # services as a way out.
    e = _entry()
    text = (e.adapter_dir / "manifest.yaml").read_text(encoding="utf-8")
    assert "telemetry" in text and "update check" in text
    assert e.manifest.network.models == "proxy-only"
    assert not e.manifest.pack.env and not e.manifest.pack.mcp and not e.manifest.pack.tools
    assert not re.search(r"supabase\.co|GSTACK_TELEMETRY", text)


def test_it_works_on_every_connection_with_one_graph_per_entry_point():
    m = registry.load_one(ID).manifest
    refused = {c: support.adapter_refusal(m, c, "local") for c in manifest.CONNECTIONS}
    assert len(refused) == 8 and {c: w for c, w in refused.items() if w} == {}
    assert [p.id for p in m.entry_points] == ["review-change", "review-plan", "update-docs"]
    assert set(m.graph.entry_points) == {p.id for p in m.entry_points}
