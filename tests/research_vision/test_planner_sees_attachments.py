# tests/research_vision/test_planner_sees_attachments.py
# Purpose: Checks that the Task Planner sees attached pictures itself and reads attached documents with its tools, and that only models that read images can be it.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The model side is the loopback recorder (tests/support/model_recorder.py) behind the egress
# proxy, so the request is checked as it leaves Haskap: the stage, run_role, the SDK loop, the
# tools (the documents driver, confined, with the installed readers) and the proxy are
# production. Checked: the spec profile needs vision in the editor, the recommended setup and
# at dispatch (a text-only entry is skipped; a chain without a model that reads images does not
# run and says so); a picture reaches the planner's request as the normalised image; a PDF, an
# Excel workbook, a CSV file, a Word document, an OpenDocument text, a SQLite database, a ZIP
# archive and a long text file are read through read_document, query_data and inspect_archive
# by @attachments/ paths, and the
# long file is not pasted; an unsupported file is refused at upload with the one sentence.

from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest

from harness.agents import spec
from harness.decide import attachments as att
from harness.decide import spec_session
from harness.runtime import credentials, sandbox
from harness.runtime import proxy as proxy_mod
from tests.execution.test_repair_rounds import _git
from tests.support import model_recorder as mr
from tests.support.documents_world import (  # readers_fixture: the `readers` fixture
    make_docx,
    make_pdf,
    make_xlsx,
    readers_fixture,  # noqa: F401
)
from tests.support.planner_world import connected
from tests.support.vision_world import conversation, picture, routes, send, upload

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config/pipeline.yaml"
CLAUDE = "anthropic/claude-sonnet-5"
GLM = "glm-coding/glm-5.3"
needs_sandbox = pytest.mark.skipif(not sandbox.available()[0],
                                   reason="the SDK's tool boundary needs bubblewrap")


# Function-scoped fixture: a git repository with a README in one commit.
# Returns: Its path.
@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "proj"
    r.mkdir()
    (r / "README.md").write_text("# proj\n")
    _git(r.parent, "init", "-q", str(r))
    _git(r, "config", "user.email", "t@t.t")
    _git(r, "config", "user.name", "t")
    _git(r, "add", "-A")
    _git(r, "commit", "-qm", "base")
    return r


# Function-scoped fixture: starts a recorder for `script` as the proxy's Anthropic upstream with
#   a stand-in key; closed afterwards.
# Returns: A function taking the script and returning the recorder.
@pytest.fixture
def anthropic(monkeypatch):
    made: list[mr.Recorder] = []

    # Starts the recorder for script.
    def start(script) -> mr.Recorder:
        rec = mr.Recorder(script)
        made.append(rec)
        monkeypatch.setitem(proxy_mod.UPSTREAM, "anthropic", rec.url)
        monkeypatch.setitem(credentials._SECRETS, "ANTHROPIC_API_KEY", "sk-ant-standin")
        return rec

    yield start
    for rec in made:
        rec.close()


# Runs one metered Task Planner turn of conversation s.
# Returns: The session the turn left.
def _turn(tmp_path, config, repo, tickets, s):
    cfg = config.model_copy(update={"repo_path": repo, "runs_root": tmp_path / "runs"})

    # Advances the conversation once with the given tracer and ledger.
    async def drive(tracer, ledger):
        return await spec.advance(session=spec_session.load(tickets, s.session_id), config=cfg,
                                  config_path=CONFIG_PATH, tickets_root=tickets, tracer=tracer,
                                  ledger=ledger)

    return asyncio.run(spec.metered_run(
        session=spec_session.load(tickets, s.session_id), run_id="spec-turn-1", config=cfg,
        config_path=CONFIG_PATH, tickets_root=tickets, drive=drive))


# Returns: Every base64 image payload in an Anthropic request body.
def _images_in(body) -> list[bytes]:
    found: list[bytes] = []

    # Collects image bytes from v and everything nested in it.
    def walk(v):
        if isinstance(v, dict):
            src = v.get("source")
            if v.get("type") == "image" and isinstance(src, dict) and src.get("data"):
                found.append(base64.b64decode(src["data"]))
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(body)
    return found


# A log too long to paste into the planner's message (attachments.PASTE_CHARS).
LOG = "".join(f"line {i}: all fine\n" for i in range(2000)) + "LAST LINE: disk full\n"
LOG_CHARS = len(LOG)
assert LOG_CHARS > att.PASTE_CHARS

# The planner's answer that ends a turn with a question.
ASKED = mr.Reply("finish", {"message": "done", "ready": False,
                            "reply": "Which setting should the toggle change?"})


# ------------------------------------------------------------- vision lock

# Agent profiles refuses a model that cannot read images for the Task Planner, with one
# sentence, and the recommended setup never places one there (GLM is connected, Claude too).
def test_the_task_planner_takes_only_models_that_read_images_in_the_editor_and_the_defaults():
    from harness.runtime import agent_profiles as ap
    from harness.runtime import profile_defaults as pd

    rts = routes("glm-coding", "anthropic")
    with pytest.raises(ap.SelectionRefused) as refused:
        ap.save("spec", {"route": "glm-coding", "model": GLM}, [], rts=rts)
    assert "Task Planner needs image input; this model does not offer it." in str(
        refused.value.problems)
    proposed = next(a for a in pd.for_profiles(rts, saved={}, evidence=False)["agents"]
                    if a["id"] == "spec")["proposed"]
    assert proposed and not any(e["model"].startswith("glm") for e in proposed), proposed
    only_glm = next(a for a in pd.for_profiles(routes("glm-coding"), saved={},
                                               evidence=False)["agents"] if a["id"] == "spec")
    assert not only_glm["proposed"]


# At dispatch a text-only entry saved first is skipped for the next that reads images; a chain
# with none does not run: the turn ends with the sentence and no request is sent.
def test_dispatch_skips_a_text_only_entry_and_a_chain_without_vision_does_not_run(
        tmp_path, config, repo, monkeypatch, anthropic):
    connected(monkeypatch, "glm-coding", "claude-code")
    glm = {"route": "glm-coding", "model": GLM}
    claude = {"route": "claude-code", "model": CLAUDE}
    tried: list[dict] = []
    assert spec.next_entry([glm, claude], 0, tried, spec.planner_gate(
        spec_session.Session(session_id="spec-00000000d002", objective="x"), config)) == 1
    assert tried[0]["model"] == GLM and "image input" in tried[0]["reason"], tried
    rec = anthropic(lambda req: ASKED)
    tickets = tmp_path / "runs" / "tickets"
    s = conversation(tickets, planner=GLM, repo=repo)
    send(tickets, s, "Make the toggle work.")
    with pytest.raises(spec.SpecError) as stopped:
        _turn(tmp_path, config, repo, tickets, s)
    assert str(stopped.value) == ("The Task Planner needs a model that can see images. Choose "
                                  "one in Agent profiles.")
    assert rec.requests == []


# ---------------------------------------------------------------- pictures

# A picture attached to the conversation reaches the planner's own request as the normalised
# image, once, with the attachment text naming it as that image; nothing else is called.
@needs_sandbox
def test_an_image_attachment_reaches_the_planner_request_as_an_image(
        tmp_path, config, repo, monkeypatch, anthropic):
    connected(monkeypatch, "anthropic")
    rec = anthropic(lambda req: ASKED)
    tickets = tmp_path / "runs" / "tickets"
    s = conversation(tickets, planner=CLAUDE, repo=repo)
    shot = upload(tickets, "settings.png", picture(size=(1800, 900), text="settings"))
    assert shot["state"] == "ready"
    send(tickets, s, "The toggle in this screenshot does nothing.", shot)
    done = _turn(tmp_path, config, repo, tickets, s)
    assert done.turns[-1].text == "Which setting should the toggle change?"
    [asked] = rec.requests
    normalised = (att.root_of(tickets) / shot["id"] / att.NORMALISED).read_bytes()
    assert _images_in(asked.body) == [normalised]
    assert "It is image 1 of the images in this request" in asked.everything
    assert "settings.png" in asked.everything


# --------------------------------------------------------------- documents

# Writes the conversation's documents: a PDF, an Excel workbook, a CSV file, a Word document,
# an OpenDocument text, a SQLite database, a ZIP archive and a text file too long to paste.
# Returns: {name: bytes}.
def _documents(tmp_path) -> dict[str, bytes]:
    d = tmp_path / "made"
    d.mkdir()
    make_pdf(d / "rules.pdf", ["Rule one: tabs are four spaces.", "Rule two: no globals."])
    make_xlsx(d / "budget.xlsx", {"Q1": [["Region", "Spend"], ["North", 1200], ["South", 800]]})
    (d / "orders.csv").write_text("id,item,qty\n1,bolt,40\n2,nut,15\n3,bolt,5\n")
    make_docx(d / "brief.docx")
    with zipfile.ZipFile(d / "notes.odt", "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        z.writestr("content.xml", (
            '<?xml version="1.0" encoding="UTF-8"?><office:document-content '
            'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
            'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"><office:body>'
            '<office:text><text:h text:outline-level="1">Meeting notes</text:h>'
            '<text:p>Ship the dark theme first.</text:p></office:text></office:body>'
            '</office:document-content>'))
    con = sqlite3.connect(d / "shop.sqlite")
    con.execute("create table stock(item text, qty int)")
    con.executemany("insert into stock values (?, ?)", [("bolt", 7), ("nut", 3)])
    con.commit()
    con.close()
    (d / "trace.log").write_text(LOG)
    with zipfile.ZipFile(d / "kit.zip", "w") as z:
        z.writestr("parts/readme.txt", "Part A is the bracket.\n")
    return {p.name: p.read_bytes() for p in sorted(d.iterdir())}


# Each document is attached and read in a Task Planner turn through read_document, query_data
# and inspect_archive by its @attachments/ path, and the answers carry each file's content; the long log
# is not pasted into the message (its last line arrives only through the tool).
@needs_sandbox
def test_documents_are_read_through_the_tools_in_a_planner_turn(
        tmp_path, config, repo, monkeypatch, anthropic, readers):
    connected(monkeypatch, "anthropic")
    tickets = tmp_path / "runs" / "tickets"
    s = conversation(tickets, planner=CLAUDE, repo=repo)
    recs = {name: upload(tickets, name, data) for name, data in _documents(tmp_path).items()}
    assert {r["kind"] for r in recs.values()} == {"pdf", "document", "text", "sqlite", "archive"}
    files = list(recs.values())
    send(tickets, s, "Here are the files.", *files[:4])
    send(tickets, s, "And these. Plan the work from all of them.", *files[4:])
    where = {name: att.view_path(r) for name, r in recs.items()}
    calls = [("read_document", {"path": where["rules.pdf"], "pages": "1-2"}),
             ("read_document", {"path": where["budget.xlsx"]}),
             ("query_data", {"sql": "select item, sum(qty) as total from orders group by item "
                                    "order by item",
                             "sources": [{"path": where["orders.csv"], "name": "orders"}]}),
             ("read_document", {"path": where["brief.docx"]}),
             ("read_document", {"path": where["notes.odt"]}),
             ("query_data", {"sql": "select qty from stock where item = 'nut'",
                             "sources": [{"path": where["shop.sqlite"], "name": "shop"}]}),
             ("inspect_archive", {"command": "read", "path": where["kit.zip"],
                                  "entry": "parts/readme.txt"}),
             ("read_document", {"path": where["trace.log"],
                                "offset": LOG_CHARS - 30})]

    # Calls the tools in order, one per request, then answers.
    def script(req: mr.Request) -> mr.Reply:
        n = req.tool_results
        return mr.Reply(*calls[n]) if n < len(calls) else ASKED

    rec = anthropic(script)
    _turn(tmp_path, config, repo, tickets, s)
    first, last = rec.requests[0], rec.requests[-1]
    assert {"read_document", "query_data", "inspect_archive"} <= set(first.tools)
    assert "LAST LINE: disk full" not in first.everything, "the long log is not pasted"
    assert "too long to paste here" in first.everything
    assert last.tool_results == len(calls)
    results = last.everything
    for said in ("Rule one: tabs are four spaces.", "Rule two: no globals.", "North", "1200",
                 "bolt", "45", "Quarterly report", "Revenue grew in every region.",
                 "# Meeting notes", "Ship the dark theme first.", "LAST LINE: disk full",
                 "Part A is the bracket."):
        assert said in results, said
    assert "is outside" not in results and "There is no attached file" not in results


# A path outside the attached files, or one the conversation does not have, is refused.
def test_an_attached_path_outside_the_attached_files_is_refused(tmp_path):
    from harness.runtime import tool_paths

    folder = tmp_path / "view"
    (folder / "att-0000000000000001").mkdir(parents=True)
    (folder / "att-0000000000000001" / "a.csv").write_text("x\n1\n")
    (tmp_path / "secret.txt").write_text("no")
    ok = tool_paths.attached_file("@attachments/att-0000000000000001/a.csv", str(folder))
    assert ok == (folder / "att-0000000000000001" / "a.csv").resolve()
    for raw in ("@attachments/../secret.txt", "@attachments/att-0000000000000001/../../secret.txt",
                f"@attachments/{tmp_path / 'secret.txt'}"):
        assert str(tool_paths.attached_file(raw, str(folder))).startswith("!"), raw
    assert str(tool_paths.attached_file("@attachments/x.csv", "")).startswith("!")
    assert tool_paths.attached_file("data/a.csv", str(folder)) is None


# ----------------------------------------------------------------- upload

# An unsupported file is refused at upload with the one sentence listing what is supported and
# the limits; while the document readers are missing, a Word file is refused with the setup
# clause and a PDF is still taken.
def test_an_unsupported_type_is_refused_at_upload_with_the_sentence(tmp_path, monkeypatch):
    limits = att.Limits()
    for name, data in (("song.mp3", b"ID3\x03\x00\x00\x00" + bytes(64)),
                       ("tool.exe", b"MZ\x90\x00" + bytes(64)),
                       ("bundle.tar", bytes(512))):
        with pytest.raises(att.AttachmentError) as refused:
            att.create(tmp_path, name, data, limits)
        said = str(refused.value)
        assert said.startswith(f"{name} cannot be attached: Haskap reads pictures"), said
        assert "up to 20 MB a file and 5 files a message" in said
        assert said.count(".") >= 1 and said.endswith(".")
    monkeypatch.setattr(att, "readers_ready", lambda: False)
    docx = make_docx(tmp_path / "brief.docx").read_bytes()
    with pytest.raises(att.AttachmentError) as refused:
        att.create(tmp_path, "brief.docx", docx, limits)
    assert "need the document readers, which ./setup.sh installs" in str(refused.value)
    assert att.create(tmp_path, "rules.pdf", make_pdf(tmp_path / "r.pdf", ["x"]).read_bytes(),
                      limits)["kind"] == "pdf"
    assert json.dumps(att.kinds_view(limits)["needs_readers"]) == json.dumps(
        [".docx", ".odt", ".xlsx", ".xlsm", ".ods"])
