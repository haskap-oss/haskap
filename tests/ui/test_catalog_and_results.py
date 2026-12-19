# tests/ui/test_catalog_and_results.py
# Purpose: Checks the catalog pages' API (the hand-picked shelves with their tab names, each
#   entry's page with its credit, support per connection and compute picker, its graph), the
#   run page's Results (each recorded result with its viewer, its file served only from inside
#   the run folder with its recorded digest and a policy that runs nothing, and a web build in a
#   sandboxed frame on a short-lived address), all on the real UI server signed in as the owner.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from harness.config import load_config
from harness.record import events
from harness.ui import result_view, server
from tests.support import audit_fixture as af
from tests.support import signin

ROOT = Path(__file__).resolve().parents[2]


# Makes entry ``entry_id`` load for this test as if its manifest had no graph: section, so the
# catalog's "not drawn yet" is checked whichever real entries have graphs drawn. Also used by
# tests/ui/test_catalog_pages_ui.py.
def without_graph(monkeypatch, entry_id: str) -> None:
    import dataclasses

    from harness.entries import registry

    real = registry.entries

    def entries(base=None):
        got = real(base)
        e = got[entry_id]
        got[entry_id] = dataclasses.replace(
            e, manifest=e.manifest.model_copy(update={"graph": None}))
        return got

    monkeypatch.setattr(registry, "entries", entries)


# The real UI server over tmp_path's runs and tickets, signed in. Stopped after the test.
@pytest.fixture
def ui(tmp_path):
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(update={
        "runs_root": tmp_path / "runs", "archive_root": tmp_path / "archive",
        "copy_root": tmp_path / "copies"})
    (tmp_path / "runs").mkdir()
    srv = server.serve(config=config, config_path=ROOT / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield {"base": base, "session": signin.owner_session(base), "tmp": tmp_path,
           "state": srv.RequestHandlerClass.state}
    srv.shutdown()
    srv.server_close()


# Sends a request. Returns (status, headers, raw body).
def raw(u, method, path, body=None, *, session=True):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(u["base"] + path, data=data, method=method)
    if session:
        req.add_header(signin.HEADER, u["session"])
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


# Sends a request and decodes its JSON answer. Returns (status, body).
def call(u, method, path, body=None, *, session=True):
    status, _h, data = raw(u, method, path, body, session=session)
    return status, json.loads(data or b"{}")


# ------------------------------------------------------------------ catalog

# Checks the catalog home: it is the owner's only, its shelves are the hand-picked ones in order,
# each listed entry on the shelf and group its manifest names (never guessed from its words or
# its risk tier), each group's entries by their stars, most first, and each card carries credit, risk tier, install state and support for every
# connection kind.
def test_the_catalog_lists_entries_on_their_shelves_with_credit_and_support(ui):
    from harness.entries import registry, shelves

    assert call(ui, "GET", "/api/catalog", session=False)[0] == 401
    status, cat = call(ui, "GET", "/api/catalog")
    assert status == 200
    assert [s["id"] for s in cat["shelves"]] == [s.id for s in shelves.SHELVES]
    sw = cat["shelves"][0]
    assert (sw["id"], sw["title"]) == ("software", "Build software")
    # Each shelf's tab on the Catalog page: a short name (its title on hover).
    assert [(s["short"], s["title"]) for s in cat["shelves"]] == [
        ("Software", "Build software"), ("Content", "Create content"),
        ("Games and 3D", "Games and 3D"), ("Research", "Research and science"),
        ("Documents", "Documents and data"), ("Security", "Secure it"),
        ("Review", "Review docs, pages and changes")]
    assert [g["title"] for g in sw["groups"]] == ["Coding agents", "Skills for your coding agent",
                                                 "Teams of agents", "Testing"]
    # Each group's cards: those that need nothing first, then those with a requirement (a
    # sign-in, account, licence or GPU: harness.ui.catalog_needs), each part by its GitHub
    # stars, most first (config/entry-stars.json), one whose stars were not read last.
    from harness.entries import stars

    assert {"claude-code", "codex"} <= set(sw["groups"][0]["entries"])
    needy = {c["id"]: bool(c["needs"]) for c in cat["entries"]}
    for s in cat["shelves"]:
        for g in s["groups"]:
            flags = [needy[i] for i in g["entries"]]
            assert flags == sorted(flags), (g["id"], g["entries"])
            for part in (False, True):
                counts = [stars.count(i) for i in g["entries"] if needy[i] == part]
                known = [n for n in counts if n is not None]
                assert counts[:len(known)] == known, (g["id"], counts)
                assert known == sorted(known, reverse=True), (g["id"], g["entries"])
    content = next(s for s in cat["shelves"] if s["id"] == "content")
    assert [g["title"] for g in content["groups"]][1] == "Voice, podcasts and music"
    secure = next(s for s in cat["shelves"] if s["id"] == "secure")
    assert [g["title"] for g in secure["groups"]] == ["Your code", "Dependencies",
                                                     "Running apps and binaries"]
    games = next(s for s in cat["shelves"] if s["id"] == "games")
    assert [g["title"] for g in games["groups"]] == ["Games", "3D models and parts"]
    # Every shelf is grouped: no entry sits outside a group.
    assert all(g["id"] for s in cat["shelves"] for g in s["groups"])
    for s in cat["shelves"]:
        assert s["entries"] == [i for g in s["groups"] for i in g["entries"]]
        assert s["count"] == len(s["entries"])
    # Every entry shown is a listed one (entries are being added while this runs: the catalog
    # is read once per process, the index on every call).
    shelved = {e for s in cat["shelves"] for e in s["entries"]}
    unread = {u["id"] for u in cat["unreadable"]}
    assert shelved | unread <= set(registry.listed()) and "mini-swe-agent" in shelved
    assert shelved == {e["id"] for e in cat["entries"]}
    by_id = {e["id"]: e for e in cat["entries"]}
    where = {i: (s["id"], g["id"]) for s in cat["shelves"] for g in s["groups"]
             for i in g["entries"]}
    # What the keyword guess got wrong: a web scanner and a pentest agent (R3) are security
    # entries, not games or real-world actions.
    assert where["zaproxy"] == ("secure", "apps") and where["strix"] == ("secure", "apps")
    assert by_id["strix"]["risk"]["tier"] == "R3"
    assert where["godogen"] == ("games", "games") and where["mini-swe-agent"] == (
        "software", "coding-agents")
    # Legal and Finance are features of Knowledge Work (its legal and finance plugins), never
    # entries of their own.
    assert not {"knowledge-work-finance", "knowledge-work-legal", "tradingagents",
                "zipline-reloaded"} & set(by_id)
    assert {"legal", "finance"} <= set(registry.get("knowledge-work").manifest.pack.plugins)
    assert {"review-contract", "reconciliation"} <= {
        s.name for s in registry.get("knowledge-work").manifest.pack.skills}
    mini = by_id["mini-swe-agent"]
    assert (mini["shelf"], mini["group"]) == ("software", "coding-agents")
    assert mini["credit"]["repo"] == "https://github.com/SWE-agent/mini-swe-agent"
    assert mini["credit"]["version"] == "v2.4.6" and mini["credit"]["licence"] == "MIT"
    assert mini["risk"]["tier"] == "R0" and isinstance(mini["installed"], bool)
    # The page says the risk in a word and a sentence that starts with it, never the code.
    assert mini["risk"]["name"] == "Low" and mini["risk"]["words"].startswith("Low: ")
    assert by_id["strix"]["risk"]["name"] == "Very high"
    assert by_id["strix"]["risk"]["words"].startswith("Very high: real-world actions")
    # Its View workflow's GitHub line links to the repository at the pinned tag, its Licence
    # row says the licence in short.
    assert mini["credit"]["pinned_url"] == "https://github.com/SWE-agent/mini-swe-agent/tree/v2.4.6"
    assert mini["credit"]["tag"] == "v2.4.6" and mini["credit"]["licence_short"] == "MIT"
    cc = by_id["claude-code"]["credit"]
    # Claude Code is a binary pinned by its hash: its version is not a tag of the repository.
    assert cc["pinned_url"] == "https://github.com/anthropics/claude-code"
    assert cc["licence_short"] == "Proprietary · non-free"
    gg = by_id["godogen"]["credit"]
    assert gg["pinned_url"] == "https://github.com/htdt/godogen/tree/" + gg["commit"]
    assert [s["id"] for s in mini["support"]][:2] == ["api_key", "openrouter"]
    # A local model is a connection it works on (through Haskap's proxy).
    local = next(s for s in mini["support"] if s["id"] == "local")
    if sys.platform == "win32":
        # mini-swe-agent's manifest names no Windows platform: no connection works here, and why.
        assert not local["works"] and local["why"] and local["name"] == "Local model", local
    else:
        assert local["works"] and not local["why"] and local["name"] == "Local model"
    # Every listed entry works on every connection: the card no longer counts them.
    assert "works_on" not in mini
    assert by_id["godogen"]["has_graph"] is True


# Checks an entry's graph: the owner's only; its own steps with Haskap's ring around them, as a
# preview graph.js draws; another entry point's own graph by ?entry_point=; and the refusals,
# among them an entry whose graph is not drawn (graphviz's, taken away for this test).
def test_an_entry_graph_is_its_own_steps_inside_haskaps_ring(ui, monkeypatch):
    without_graph(monkeypatch, "graphviz")
    assert call(ui, "GET", "/api/catalog/godogen/graph", session=False)[0] == 401
    status, g = call(ui, "GET", "/api/catalog/godogen/graph")
    assert status == 200 and g["run"]["preview"] is True and g["entry_point"] == "make-game"
    rows = [r["id"] for r in g["rows"]]
    assert rows[0] == "row:uses" and rows[-3:] == ["row:checks", "row:approve", "row:produces"]
    nodes = {n["id"]: n for n in g["nodes"]}
    assert nodes["own:builder"]["kind"] == "agent" and nodes["own:export"]["label"] == "Web export"
    assert nodes["haskap:approve"]["kind"] == "human" and nodes["haskap:approve"]["conditional"]
    assert g["loops"][0]["rows"] == ["row:own-build", "row:own-gate", "row:own-look"]
    assert any(e["kind"] == "revision" and e["to"] == "own:builder" and e["label"]
               for e in g["edges"])
    points = {p["id"]: p["own"] for p in g["entry_points"]}
    assert points["make-game"] is False and points["make-game-bevy"] is True
    status, bevy = call(ui, "GET", "/api/catalog/godogen/graph?entry_point=make-game-bevy")
    assert status == 200 and bevy["entry_point"] == "make-game-bevy"
    labels = {n["label"] for n in bevy["nodes"]}
    assert "Cargo build check" in labels and "Web export" not in labels
    status, bad = call(ui, "GET", "/api/catalog/godogen/graph?entry_point=nope")
    assert status == 400 and "no entry point" in bad["error"]
    status, none = call(ui, "GET", "/api/catalog/graphviz/graph")
    assert status == 404 and none["error"] == "Its graph is not drawn yet."
    assert call(ui, "GET", "/api/catalog/no-such-entry/graph")[0] == 404
    assert call(ui, "GET", "/api/catalog/tradingagents/graph")[0] == 404
    assert call(ui, "GET", "/api/catalog/..%2Fetc/graph")[0] == 404


# Checks one entry's page: its entry points, controls in words, the steps of a run, and the
# compute picker (This PC available, a machine with the support rules' reason, a GPU host
# not built yet); an unknown
# entry is 404.
def test_an_entry_page_has_its_graph_controls_and_an_honest_compute_picker(ui):
    status, e = call(ui, "GET", "/api/catalog/mini-swe-agent")
    assert status == 200
    assert e["entry_points"][0]["id"] == "solve"
    assert {c["id"] for c in e["controls"]} >= {"risky_commands", "approval", "credit"}
    assert all(c["how"] for c in e["controls"])
    assert [n["id"] for n in e["graph"]] == ["task", "sandbox", "commands", "models", "checks",
                                              "approval", "credit"]
    kinds = {c["kind"]: c for c in e["compute"]}
    if sys.platform == "win32":
        # mini-swe-agent's manifest names no Windows platform: this PC is not offered, and why.
        assert not kinds["this_pc"]["available"] and kinds["this_pc"]["why"], kinds["this_pc"]
    else:
        assert kinds["this_pc"]["available"]
    # A machine: whatever the support rules say (here none is saved), never "works".
    assert not kinds["machine"]["available"] and kinds["machine"]["why"]
    assert "gpu_host" not in kinds        # a GPU is a machine's own, not a place of its own
    assert call(ui, "GET", "/api/catalog/no-such-entry")[0] == 404
    assert call(ui, "GET", "/api/catalog/..%2Fetc")[0] == 404
    # An entry that makes no images says nothing of them.
    assert e["images"] is None


# An entry that makes images says which connection pays for them, or what to connect: with no
# OpenAI key here, what to connect, never silently off.
def test_an_entry_that_makes_images_says_who_pays_or_what_to_connect(ui):
    from harness.runtime import images

    status, e = call(ui, "GET", "/api/catalog/impeccable")
    assert status == 200
    assert e["images"] == {"works": False, "how": images.CONNECT}
    # Its own account: signed out here, its sign-in a command for the person's own terminal.
    assert e["signin"]["name"] == "Impeccable account" and e["signin"]["signed_in"] is False


# ------------------------------------------------------------------ results

# Writes a finished run "run-r1" under runs whose entry recorded: a report, an image, a SARIF
# log, a web build folder, a file changed since it was recorded, and a path that climbs out of
# the run (to a file beside runs). Returns: the run directory.
def results_run(runs: Path):
    run_dir = Path(runs) / "run-r1"
    out = run_dir / "entries" / "e1" / "outputs"
    (out / "site").mkdir(parents=True)
    files = {"report.md": b"# Findings\n\nAll good.\n", "pic.png": b"\x89PNG\r\n\x1a\nxx",
             "findings.sarif.json": json.dumps({"runs": [{"results": [{
                 "ruleId": "R1", "level": "error", "message": {"text": "bad"},
                 "locations": [{"physicalLocation": {"artifactLocation": {"uri": "a.py"},
                                                     "region": {"startLine": 3}}}]}]}]}).encode(),
             "site/index.html": b"<!doctype html><script src=game.js></script>",
             "site/game.js": b"document.title='game'", "changed.txt": b"original"}
    for name, data in files.items():
        (out / name).write_bytes(data)
    sha = {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}
    (out / "changed.txt").write_bytes(b"tampered")
    (Path(runs).parent / "secret.txt").write_text("outside", encoding="utf-8")
    rel = "entries/e1/outputs/"
    outputs = [{"name": "report", "kind": "report", "path": rel + "report.md", "sha256": sha["report.md"]},
               {"name": "picture", "kind": "figure", "path": rel + "pic.png", "sha256": sha["pic.png"]},
               {"name": "findings", "kind": "data", "path": rel + "findings.sarif.json",
                "sha256": sha["findings.sarif.json"]},
               {"name": "game", "kind": "files", "path": rel + "site", "sha256": ""},
               {"name": "notes", "kind": "document", "path": rel + "changed.txt",
                "sha256": sha["changed.txt"]},
               {"name": "escape", "kind": "document", "path": "../secret.txt", "sha256": ""}]
    af.write(run_dir, af.run_start(objective="make things"),
             events.AdapterFinished(ticket_id="T-1", state="build", entry_id="demo",
                                    entry_point="make", status="completed", outputs=outputs,
                                    problems=[], grant_id="g1"))
    return run_dir


# Checks the Results list: each recorded result with its viewer, whether it is there and
# intact; and that a file is served only from the run folder, only with its recorded digest,
# with a policy that runs nothing.
def test_results_are_listed_by_viewer_and_served_only_intact_and_inside(ui):
    results_run(ui["tmp"] / "runs")
    status, out = call(ui, "GET", "/api/run/run-r1/results")
    assert status == 200
    rs = out["results"]
    assert [r["viewer"] for r in rs] == ["markdown", "image", "findings", "web", "text",
                                         "markdown"]
    assert [r["intact"] for r in rs[:3]] == [True, True, True]
    assert rs[4]["intact"] is False and rs[5]["present"] is False
    status, headers, body = raw(ui, "GET", "/api/run/run-r1/result?n=0")
    assert status == 200 and body.startswith(b"# Findings")
    assert headers["Content-Security-Policy"].startswith("sandbox")
    assert headers["X-Content-Type-Options"] == "nosniff"
    status, headers, _ = raw(ui, "GET", "/api/run/run-r1/result?n=1")
    assert status == 200 and headers["Content-Type"] == "image/png"
    assert raw(ui, "GET", "/api/run/run-r1/result?n=4")[0] == 409
    assert raw(ui, "GET", "/api/run/run-r1/result?n=5")[0] == 404
    assert raw(ui, "GET", "/api/run/run-r1/result?n=3")[0] == 404
    assert raw(ui, "GET", "/api/run/run-r1/result?n=99")[0] == 404
    assert raw(ui, "GET", "/api/run/run-r1/result?n=0", session=False)[0] == 401
    assert call(ui, "GET", "/api/run/run-zz/results")[0] == 404
    assert result_view.sarif_rows(json.loads((ui["tmp"] / "runs/run-r1/entries/e1/outputs/"
                                              "findings.sarif.json").read_text(encoding="utf-8"))) == [
        {"rule": "R1", "level": "error", "message": "bad", "where": "a.py:3"}]


# Checks a web build's frame: an address only a signed-in request makes, for a build only,
# serving the build's own files with a sandboxing policy and nothing outside its folder; an
# unknown token is 404.
def test_a_web_build_opens_in_a_sandboxed_frame_only(ui):
    results_run(ui["tmp"] / "runs")
    assert call(ui, "POST", "/api/run/run-r1/result-frame", {"n": 3}, session=False)[0] == 401
    assert call(ui, "POST", "/api/run/run-r1/result-frame", {"n": 0})[0] == 409
    status, out = call(ui, "POST", "/api/run/run-r1/result-frame", {"n": 3})
    assert status == 200 and out["url"].startswith("/result-frame/")
    status, headers, body = raw(ui, "GET", out["url"], session=False)
    assert status == 200 and body.startswith(b"<!doctype html>")
    policy = headers["Content-Security-Policy"]
    # Requests only to its own folder (a game engine fetches its .wasm and data files).
    own = f"connect-src {ui['base'].split('//')[1]}{out['url'].rsplit('/', 1)[0]}/;"
    assert policy.startswith("sandbox allow-scripts;") and own in policy
    assert "allow-same-origin" not in policy and "frame-ancestors 'self'" in policy
    base = out["url"].rsplit("/", 1)[0]
    assert raw(ui, "GET", base + "/game.js", session=False)[0] == 200
    for bad in ("/../report.md", "/../../../../secret.txt", "/%2e%2e/report.md"):
        assert raw(ui, "GET", base + bad, session=False)[0] == 404, bad
    assert raw(ui, "GET", "/result-frame/not-a-token/index.html", session=False)[0] == 404


# Checks that a scanner's SARIF output, of kind scan-findings, is shown as a findings table.
def test_scan_findings_use_the_findings_table(tmp_path):
    p = tmp_path / "out.json"
    p.write_text("{}", encoding="utf-8")
    assert result_view.viewer_of(p, "scan-findings") == "findings"
    assert result_view.viewer_of(tmp_path / "x.sarif.json", "data") == "findings"


# Checks that the page's policy lets audio and video play only from the page's own blobs.
def test_the_page_policy_allows_media_from_blobs_only():
    assert "media-src blob:;" in server.PAGE_POLICY
    assert "default-src 'none'" in server.PAGE_POLICY


# Whether voice input is ready is read with a GET (a page being drawn sends nothing else), the
# owner's only.
def test_voice_status_is_a_read(ui):
    assert call(ui, "GET", "/api/voice/status", session=False)[0] == 401
    status, body = call(ui, "GET", "/api/voice/status")
    assert status == 200 and body["state"] and body["local"] is True


# An MCP account's sign-in comes back as a browser redirect with no owner session: the callback
# is reached without one (its one-time state is its proof), a bad state is refused (400, not
# 401), and a state works once.
def test_the_mcp_oauth_callback_needs_no_session_but_a_good_state(ui, monkeypatch):
    from harness.entries import mcp_oauth

    path = "/api/entry-accounts/oauth/callback"
    status, _h, body = raw(ui, "GET", path + "?code=c&state=nope", session=False)
    assert status == 400 and b"not one Haskap started" in body
    mcp_oauth._PENDING["good"] = {"at": __import__("time").time(), "account": "x"}
    monkeypatch.setattr(mcp_oauth, "_post", lambda *a, **k: {"access_token": "t"})
    monkeypatch.setattr(mcp_oauth, "_keep", lambda *a, **k: None)
    mcp_oauth._PENDING["good"].update({"token_endpoint": "https://e/t", "redirect_uri": "r",
                                       "client_id": "c", "verifier": "v", "resource": "r",
                                       "client_secret": ""})
    monkeypatch.setattr(mcp_oauth, "_PENDING", mcp_oauth._PENDING)
    from harness.entries import accounts
    monkeypatch.setitem(accounts.ACCOUNTS, "x", type("A", (), {"name": "Stand-in"})())
    status, _h, body = raw(ui, "GET", path + "?code=c&state=good", session=False)
    assert status == 200 and b"Signed in to Stand-in" in body
    assert raw(ui, "GET", path + "?code=c&state=good", session=False)[0] == 400
