# tests/voice/test_voice_call_stage.py
# Purpose: Checks the voice call's stage (harness.voice.call, call_tools, stage): Haskap is its only presenter and a guest has no stage tools (it asks Haskap out loud, and Haskap shows it); ink is given by anchors, never coordinates; cue marks in Haskap's speech go with the sentence they precede and are neither said nor kept in the chat, and a barge-in leaves the ones not reached unfired; Haskap's caps on ink and slides; ink kept with its item and slide; decks and ink saved to the chat; the stage's tools installed from their pinned tarballs, only the files kept.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The same stand-ins as tests/voice/test_voice_call.py (its fixture and helpers): no model
# loads; the members' turns are the real planner and groupchat on fake host sessions.

from __future__ import annotations

import hashlib
import io
import tarfile
import threading
import time

import pytest

from harness.voice import call, call_tools, stage
from tests.haskap_agents.test_haskap_agents import _error
from tests.voice.test_voice_call import (  # noqa: F401 - quick is the fixture
    FakeEngine,
    _conversation,
    _messages,
    _post,
    _start,
    quick,
)

VERDICT = {"verdict": "concerns", "summary": "Hard to judge.", "points": []}
DECK = "# The login fix\n\n## Why\n- People cannot log in\nNote: start here\n\n## How\n[[embed plan]]\n"


def _lines(tmp_path, cid):
    return [m for m in _messages(tmp_path, cid) if m["who"] == "system"]


def test_a_guest_has_no_stage_tools_and_asks_haskap_to_show(tmp_path, acting_on):
    # Sessions in the order they open: the Critic's, then Haskap's reply to it.
    cid, op, made = _conversation(
        tmp_path,
        [[("names",), ("call", "give_verdict", VERDICT),
          ("text", "Haskap, can you bring up the options?")]],
        [[("call", "share_on_stage", {"what": "options"}),
          ("text", "Sure, here are the options.")]])
    c = _start(tmp_path, cid, op)
    c.invite("critic")
    c.route("Critic, what do you think?", spoken=True)
    critic = made[1]
    # Only its own tools: reading the catalog, claiming its topic and its verdict. Nothing of the
    # stage or the call.
    assert set(critic.listed) == {"list_entries", "read_entry", "claim_topic", "give_verdict"}
    assert "You only speak" in critic.texts[0] and "Haskap, can you bring up" in critic.texts[0]
    # It asked out loud; Haskap, as host, showed it.
    st = c.view()["call"]["stage"]
    assert (st["kind"], st["by"]) == ("options", "Haskap")
    said = [(m["who"], m.get("name", ""), m["text"]) for m in _messages(tmp_path, cid)]
    assert ("guest", "Critic", "Haskap, can you bring up the options?") in said
    assert ("system", "", "Haskap shared the options") in said
    assert said[-1] == ("planner", "", "Sure, here are the options.")


def test_ink_is_given_by_anchors_never_coordinates():
    assert stage.ink("circle", "node:gitleaks") == {"shape": "circle", "at": "node:gitleaks",
                                                   "label": ""}
    a = stage.ink("arrow", "node:superpowers", "node:gitleaks", "add art first")
    assert (a["at"], a["to"], a["label"]) == ("node:superpowers", "node:gitleaks", "add art first")
    assert stage.ink("underline", "lines:12-18")["at"] == "lines:12-18"
    assert stage.ink("box", "lines:harness/x.py:3-9")["at"] == "lines:harness/x.py:3-9"
    for bad in ("120,340", "x:10", "region:somewhere", "node:", "lines:9"):
        with pytest.raises(stage.StageError, match="never coordinates"):
            stage.ink("circle", bad)
    with pytest.raises(stage.StageError):
        stage.ink("arrow", "node:a")
    with pytest.raises(stage.StageError):
        stage.ink("scribble", "node:a")
    assert stage.cue("arrow from node:superpowers to node:gitleaks 'add art first'") == {
        "do": "ink", "shape": "arrow", "at": "node:superpowers", "to": "node:gitleaks",
        "label": "add art first"}
    assert stage.cue("draw circle node:2") == {"do": "ink", "shape": "circle", "at": "node:2",
                                                "label": ""}
    assert stage.cue("slide 3") == {"do": "slide", "slide": 3}
    assert stage.cue("clear") == {"do": "clear"}
    assert stage.cue("circle at 120,340") is None


def test_cues_go_with_their_sentence_and_are_not_said_or_kept(tmp_path):
    reply = ("Here is the plan. [[circle node:gitleaks]] Gitleaks checks it for secrets. "
             "[[arrow from node:superpowers to node:gitleaks \"art first\"]] Add the art step "
             "before it. [[clear]]")
    cid, op, _made = _conversation(tmp_path, [[("call", "share_on_stage", {"what": "plan"}),
                                               ("text", reply)]])
    eng = FakeEngine()
    c = _start(tmp_path, cid, op, eng)
    c.route("Walk me through it.", spoken=True)
    clips = [e for e in c.events if e["type"] == "clip"]
    assert [x["text"] for x in clips] == ["Here is the plan.", "Gitleaks checks it for secrets.",
                                          "Add the art step before it."]
    assert "cues" not in clips[0]
    assert clips[1]["cues"] == [{"do": "ink", "shape": "circle", "at": "node:gitleaks",
                                 "label": ""}]
    assert clips[2]["cues"][0]["shape"] == "arrow"
    after = next(e for e in c.events if e["type"] == "cue")
    assert after["cues"] == [{"do": "clear"}] and after["after"] == clips[2]["id"]
    # Never said, never kept in the chat.
    assert not any("[[" in t or "node:" in t for _v, t in eng.said)
    assert _messages(tmp_path, cid)[-1]["text"] == (
        "Here is the plan. Gitleaks checks it for secrets. Add the art step before it.")


def test_a_barge_in_leaves_the_cues_not_reached_unfired(tmp_path):
    reply = ("First the plan. [[slide 2]] Then the build. [[circle node:gitleaks]] Then the "
             "check. [[slide 3]] Then your decision.")
    cid, op, _made = _conversation(tmp_path, [[("text", reply)]])
    eng = FakeEngine()
    eng.gate = threading.Semaphore(0)
    c = _start(tmp_path, cid, op, eng)
    t = threading.Thread(target=c.route, args=("Go on.", True))
    t.start()
    assert eng.started.wait(10)
    eng.gate.release()
    eng.gate.release()                      # two sentences are made ...
    for _ in range(300):
        if len([e for e in c.events if e["type"] == "clip"]) == 2:
            break
        time.sleep(0.01)
    assert c.hear(b"SPEECH" + b"\0" * 64, playing=2)["barge"]     # ... then the person talks
    t.join(10)
    clips = [e for e in c.events if e["type"] == "clip"]
    assert len(clips) == 2 and clips[1]["cues"] == [{"do": "slide", "slide": 2}]
    barge = next(e for e in c.events if e["type"] == "barge")
    assert barge["clips"] == [x["id"] for x in clips]      # the page drops them (and their cues)
    # The cues after where it stopped were never offered.
    offered = [cu for e in c.events for cu in e.get("cues") or []]
    assert {"do": "slide", "slide": 3} not in offered
    assert not any(cu.get("at") == "node:gitleaks" for cu in offered)


def test_haskaps_caps_on_ink_and_slides(tmp_path):
    most, slides = stage.caps()
    assert (most, slides) == (12, 10)
    cid, op, made = _conversation(tmp_path, [[
        ("call", "share_on_stage", {"what": "plan"}),
        *[("call", "draw_on_stage", {"shape": "circle", "at": "node:1"})] * (most + 1),
        ("call", "present_deck", {"markdown": "# Too long\n\n" + "\n\n".join(
            f"## Slide {i}\n- point" for i in range(slides + 1))}),
        ("call", "draw_on_stage", {"shape": "circle", "at": "12,40"}),
        ("text", "Done [[circle node:2]].")]])
    c = _start(tmp_path, cid, op)
    c.route("Draw a lot.", spoken=True)
    res = made[1].results
    assert all(not _error(r)[0] for r in res[1:1 + most])
    assert _error(res[1 + most])[0] and "the most ink for one turn (12)" in _error(res[1 + most])[1]
    assert "at most 10 slides (this one has 11)" in _error(res[2 + most])[1]
    assert "never coordinates" in _error(res[3 + most])[1]
    assert len([e for e in c.events if e["type"] == "ink_op"]) == most
    # The cue past the cap is dropped too.
    assert not any(e.get("cues") for e in c.events if e["type"] == "clip")
    with pytest.raises(stage.StageError, match="title"):
        stage.deck("## No title\n- x")


def test_ink_stays_with_its_slide_and_item(tmp_path):
    cid, op, _made = _conversation(tmp_path, [[("call", "present_deck", {"markdown": DECK}),
                                               ("call", "draw_on_stage",
                                                {"shape": "underline", "at": "region:title"}),
                                               ("text", "Here is the deck.")]])
    c = _start(tmp_path, cid, op)
    c.route("Present it.", spoken=True)
    st = c.view()["call"]["stage"]
    assert (st["kind"], st["slides"], c.slide) == ("deck", 2, 1)
    one = f"deck:{st['deck']}:1"
    op1 = next(e for e in c.events if e["type"] == "ink_op")
    assert op1["key"] == one and op1["op"]["shape"] == "underline"
    c.set_ink(one, [{"id": "a", "type": "line"}])
    assert _post("/api/voice/call", {"op": "page", "c": cid, "slide": 2}) == (200, {"slide": 2})
    two = c.view()["call"]["key"]
    assert two == f"deck:{st['deck']}:2"
    c.set_ink(two, [{"id": "b", "type": "ellipse"}])
    c.page(1)
    v = c.view()["call"]
    assert v["key"] == one and v["inks"][one]["elements"] == [{"id": "a", "type": "line"}]
    assert v["inks"][two]["elements"] == [{"id": "b", "type": "ellipse"}]
    assert _post("/api/voice/call", {"op": "page", "c": cid, "slide": 9})[1] == {"slide": 2}
    # Another item has its own ink; the blank board too.
    c.share({"kind": "plan", "title": "the plan"})
    assert c.ink_key() == "plan"
    c.stop_share()
    assert c.ink_key() == "board"
    assert _post("/api/voice/call", {"op": "ink", "c": cid, "key": "../x", "elements": []})[0] \
        == 400


def test_a_slide_embeds_the_gist_the_real_card_or_the_plans_graph():
    md = ("# Detail\n\n## Gist\n[[embed plan]]\n\n## Card\n[[embed plan card]]\n\n## Graph\n"
          "[[embed plan graph]]\n\n## Change\n[[embed change card]]\n\n## Run\n[[embed run card]]")
    d = stage.deck(md)
    assert [s["markdown"].split("\n")[1] for s in d["slides"]] == [
        "[[embed plan]]", "[[embed plan card]]", "[[embed plan graph]]", "[[embed change card]]",
        "[[embed run card]]"]
    with pytest.raises(stage.StageError, match="only the plan has a graph"):
        stage.deck("# T\n\n## A\n[[embed change graph]]")
    with pytest.raises(stage.StageError, match=r"\[\[embed plan card\]\] the real card"):
        stage.deck("# T\n\n## A\n[[embed plan photo]]")
    with pytest.raises(stage.StageError, match="embeds one of"):
        stage.deck("# T\n\n## A\n[[embed notes card]]")
    # The tool and the skill say when to use which.
    assert "[[embed plan card]]" in call_tools.DECK_SCHEMA["properties"]["markdown"]["description"]
    from harness.paths import harness_root

    skill = (harness_root() / "harness" / "haskap_agents" / "skills" / "stage.md").read_text(encoding="utf-8")
    assert "[[embed plan card]]" in skill and "[[embed plan graph]]" in skill and "gist" in skill


def test_decks_and_ink_are_saved_to_the_chat(tmp_path):
    cid, op, _made = _conversation(tmp_path, [[("call", "present_deck", {"markdown": DECK}),
                                               ("text", "Here it is.")]])
    c = _start(tmp_path, cid, op)
    c.route("Present it.", spoken=True)
    deck = next(m for m in _messages(tmp_path, cid) if m.get("deck"))
    assert deck["text"] == "Haskap presented a deck: The login fix (2 slides)"
    card = deck["deck"]
    assert card["title"] == "The login fix" and card["slides"] == 2
    # Its Markdown presents again (outside a call, the chat's card does: page/new_planner.js).
    again = stage.deck(card["markdown"])
    assert [s["markdown"] for s in again["slides"]] == ["## Why\n- People cannot log in",
                                                       "## How\n[[embed plan]]"]
    assert again["slides"][0]["notes"] == "start here"
    key = c.ink_key()
    png = "data:image/png;base64,iVBORw0KGgo="
    c.set_ink(key, [{"id": "a", "type": "ellipse"}], png)
    c.leave()
    ink = next(m for m in _messages(tmp_path, cid) if m.get("ink"))
    assert ink["text"] == "Ink on The login fix, slide 1"
    assert (ink["ink"]["png"], ink["ink"]["count"], ink["ink"]["key"]) == (png, 1, key)
    # Each layer once.
    assert len([m for m in _messages(tmp_path, cid) if m.get("ink")]) == 1


def _tgz(files: dict[str, bytes], links: tuple[str, ...] = ()) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as t:
        for name, data in files.items():
            info = tarfile.TarInfo("package/" + name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
        for name in links:
            info = tarfile.TarInfo("package/" + name)
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            t.addfile(info)
    return out.getvalue()


def test_the_stage_tools_install_from_their_pinned_tarballs(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_TOOLCHAINS", str(tmp_path / "toolchains"))
    good = _tgz({"dist/app.js": b"js", "dist/assets/a.woff2": b"font", "dist/app.js.map": b"m",
                 "LICENSE": b"MIT", "extra.txt": b"not kept"})
    (tmp_path / "good.tgz").write_bytes(good)
    pins = {"packages": {"tool": {
        "name": "Tool 1", "licence": "MIT", "url": (tmp_path / "good.tgz").as_uri(),
        "size": len(good), "sha256": hashlib.sha256(good).hexdigest(),
        "keep": ["dist/app.js", "dist/assets/", "LICENSE"]}}}
    monkeypatch.setattr(stage, "declared", lambda: pins)
    stage._INSTALL.clear()
    assert stage.state()["state"] == "not_installed"
    stage.install()
    home = stage.find()
    got = sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if p.is_file())
    assert got == [".haskap-sha256", "runtime.json", "tool/LICENSE", "tool/dist/app.js",
                   "tool/dist/assets/a.woff2"]
    # A tarball that is not the pinned one, or holds a link, installs nothing.
    from harness.runtime.toolchain_install import InstallError

    bad = _tgz({"dist/app.js": b"js", "LICENSE": b"MIT"}, links=("dist/assets/x",))
    (tmp_path / "bad.tgz").write_bytes(bad)
    pins["packages"]["tool"].update(url=(tmp_path / "bad.tgz").as_uri(), size=len(bad),
                                    sha256=hashlib.sha256(bad).hexdigest())
    with pytest.raises(InstallError, match="not a plain file"):
        stage.install()
    pins["packages"]["tool"]["sha256"] = "0" * 64
    with pytest.raises(InstallError, match="not the pinned file"):
        stage.install()


def test_the_real_pins_name_the_projects_whose_sources_are_pinned():
    pkgs = stage.declared()["packages"]
    assert set(pkgs) == {"excalidraw", "react", "react-dom", "reveal"}
    assert all(p["licence"] == "MIT" and p["url"].startswith("https://registry.npmjs.org/")
               and len(p["sha256"]) == 64 for p in pkgs.values())
    from harness.entries import upstream
    from harness.paths import harness_root

    for sid, ver in (("excalidraw", "v0.17.6"), ("reveal-js", "6.0.2")):
        rec = upstream.read_record(harness_root() / "system_upstream" / sid)
        assert rec["licence"] == "MIT" and rec["tag"] == ver
    assert call_tools.specs  # (the tools module loads)
    assert call.get("planner-0000000000000000") is None


def test_the_stage_frames_serve_only_their_files(tmp_path, monkeypatch):
    from harness.ui import stage_view

    assert stage_view.frame_file("ink.html")[1].startswith("text/html")
    assert stage_view.frame_file("deck.js")[1] == "text/javascript"
    # Sandboxed (an opaque origin: no access to the page), and no request of their own: what a
    # slide shows of the chat is posted to them.
    assert "sandbox allow-scripts;" in stage_view.POLICY and "allow-same-origin" not in stage_view.POLICY
    assert "connect-src 'none'" in stage_view.POLICY and "default-src 'none'" in stage_view.POLICY
    assert "img-src 'self' data: blob:" in stage_view.POLICY and "worker-src 'none'" in stage_view.POLICY
    home = tmp_path / "stage"
    (home / "reveal" / "dist").mkdir(parents=True)
    (home / "reveal" / "dist" / "reveal.js").write_text("x", encoding="utf-8")
    (tmp_path / "secret.js").write_text("no", encoding="utf-8")
    monkeypatch.setattr(stage, "find", lambda: home)
    assert stage_view.frame_file("lib/reveal/dist/reveal.js") == (b"x", "text/javascript")
    for bad in ("lib/reveal/../../secret.js", "lib/other/x.js", "lib/reveal/dist/none.js",
                "../stage_view.py", "lib/reveal/dist/reveal.exe"):
        assert stage_view.frame_file(bad) is None, bad
    monkeypatch.setattr(stage, "find", lambda: None)
    assert stage_view.frame_file("lib/reveal/dist/reveal.js") is None
