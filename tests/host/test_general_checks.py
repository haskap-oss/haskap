# tests/host/test_general_checks.py
# Purpose: Checks Haskap's general checks of a result on their own (harness.checks): the
#   quote check for reports (quotations found where they cite, missing ones listed with
#   their claimed source, PaperQA's document keys, block quotes, quotes in code ignored);
#   a scanner's SARIF findings decided by a severity threshold (and a log that is not SARIF
#   failing); the review by another model family (choosing the reviewer, what it is shown
#   for text, pictures and files it cannot read, an evidence-backed verdict and the answers
#   that are not one, the request with its pictures, fail closed); re-measuring (the
#   evaluator read from the repository at the base and hash-checked, the measurement and
#   the claim); no special check declared by the kinds; a re-hosted
#   plan's turn given a request's pictures; lychee's broken links as SARIF.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import base64
import hashlib
import json
import struct
import subprocess
from pathlib import Path

import pytest

from harness.checks import findings, quotes, remeasure, review

PNG = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 3, 2)
       + b"\x08\x02\x00\x00\x00" + b"\x00" * 20)


# ------------------------------------------------------------------ quotes

def _sources(tmp_path: Path, files: dict[str, str]) -> dict:
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return quotes.sources_in(tmp_path)


def test_a_quotation_is_found_in_the_source_it_cites(tmp_path):
    src = _sources(tmp_path, {"docs/paper.md": "Recall rose by a wide margin on every bench-\n"
                                               "mark we tried, said the authors.",
                              "notes.txt": "Nothing of that here."})
    rep = ("The paper says “recall rose by a wide margin on every benchmark” [1], and "
           "\"nothing of that here at all\" [notes](notes.txt).\n\n"
           "## References\n\n[1] docs/paper.md\n")
    got = quotes.check(rep, src)
    assert got["quotes"] == 2 and not got["passed"]
    assert got["found"] == [{"quote": "recall rose by a wide margin on every benchmark",
                             "source": "docs/paper.md"}]
    assert got["missing"] == [{"quote": "nothing of that here at all", "source": "notes.txt",
                               "why": "not found in it"}]
    assert "(cited: notes.txt)" in quotes.words(got)[0]


def test_paperqa_keys_block_quotes_ellipses_and_code_are_read(tmp_path):
    src = _sources(tmp_path, {"smith.txt": "First we measured the flow. Then, after a long "
                                           "wait, the valve opened slowly."})
    rep = ("# Q\n\nAs (Smith2020 pages 1-2) put it, \"we measured the flow ... the valve "
           "opened slowly\" (Smith2020 pages 1-2).\n\n"
           "> Then, after a long wait, the valve opened\n> — smith.txt\n\n"
           "`\"this is code and never a quote\"`\n\n"
           "Short \"two words\" are terms.\n\n## Documents\n\n- Smith2020: smith.txt\n")
    got = quotes.check(rep, src)
    assert got["passed"] and got["quotes"] == 2, got
    assert {f["source"] for f in got["found"]} == {"smith.txt"}


# Code between fences is blanked however much there is of it, with a fence that never closes left as text.
def test_code_blocks_are_never_quotations_however_long_the_report(tmp_path):
    src = _sources(tmp_path, {"a.md": "The cat sat on the warm mat today."})
    code = "```py\nsay(\"this is code and never a quote\")\n```\n\n"
    rep = (code * 20_000 + "\"the cat sat on the warm mat\" (a.md).\n\n~~~\n"
           + "\"a dog ran into the cold sea\" (a.md).\n```\n" + "x\n" * 200_000)
    got = quotes.check(rep, src)
    assert got["quotes"] == 2 and len(got["found"]) == 1, got


def test_a_quotation_citing_a_web_page_or_an_unknown_source_or_nothing_fails(tmp_path):
    src = _sources(tmp_path, {"a.md": "The cat sat on the warm mat today."})
    rep = ("\"the cat sat on the warm mat\" ([site](https://example.org/x)).\n\n"
           "\"the cat sat on the warm mat\" [9].\n\n"
           "\"the cat sat on the warm mat today\".\n\n"
           "\"a dog ran into the cold sea\".\n\n[9] Some book, 1999\n")
    got = quotes.check(rep, src)
    whys = [(m["source"], m["why"]) for m in got["missing"]]
    # (No page was fetched by the run: a quotation citing one fails, saying so.)
    assert ("https://example.org/x",
            "it cites a web page this run did not fetch, and this check fetches none") in whys
    assert any(w == "it cites a source the report was not given" for _s, w in whys)
    assert ("(none named)", "it cites no source and is in none of the sources given") in whys
    assert got["found"] == [{"quote": "the cat sat on the warm mat today", "source": "a.md"}]


def test_front_matter_is_not_a_quotation_and_the_task_may_be_quoted(tmp_path):
    src = _sources(tmp_path, {"n.txt": "The plants survive winters down to about -46 C."})
    rep = ('---\nquery: "how cold-hardy is the berry, and when does it ripen"\n---\n'
           'You asked "when does it ripen, and how hardy".\n\nThe notes say they "survive '
           'winters down to about -46 C" ([n](n.txt)).\n')
    got = quotes.check(rep, src, task="When does it ripen, and how hardy is it?")
    assert got["passed"] and got["quotes"] == 2, got
    assert {f["source"] for f in got["found"]} == {quotes.TASK, "n.txt"}


def test_a_pdf_and_an_html_page_are_read_as_text(tmp_path):
    (tmp_path / "p.html").write_text("<html><body><p>Water boils at one hundred "
                                     "degrees</p><script>x='no'</script></body></html>", encoding="utf-8")
    assert "Water boils at one hundred degrees" in quotes.source_text(tmp_path / "p.html")
    assert quotes.source_text(tmp_path / "missing.pdf") == ""
    link = tmp_path / "l.md"
    link.symlink_to(tmp_path / "p.html")
    assert quotes.source_text(link) == ""


def test_quotes_are_compared_normalised():
    assert quotes.comparable("“Curly” — and **bold**") == '"curly" - and bold'


# ------------------------------------------------------------------ findings

def _sarif(tmp_path: Path, results: list, rules: list | None = None) -> Path:
    p = tmp_path / "f.sarif.json"
    p.write_text(json.dumps({"version": "2.1.0", "runs": [
        {"tool": {"driver": {"name": "t", "rules": rules or []}}, "results": results}]}), encoding="utf-8")
    return p


def test_findings_decide_by_the_threshold(tmp_path):
    p = _sarif(tmp_path, [
        {"ruleId": "a", "level": "note", "message": {"text": "minor"}},
        {"ruleId": "b", "message": {"text": "from its rule"},
         "locations": [{"physicalLocation": {"artifactLocation": {"uri": "x.py"},
                                             "region": {"startLine": 3}}}]},
        {"ruleId": "c", "message": {"text": "default"}}],
        rules=[{"id": "b", "defaultConfiguration": {"level": "error"}}])
    found, total = findings.read(p)
    assert total == 3 and [f["level"] for f in found] == ["note", "error", "warning"]
    assert found[1]["where"] == "x.py:3"
    assert not findings.decide(found)["passed"]
    assert [f["rule"] for f in findings.decide(found)["failing"]] == ["b", "c"]
    assert [f["rule"] for f in findings.decide(found, "error")["failing"]] == ["b"]
    assert findings.decide([found[0]], "warning")["passed"]
    assert not findings.decide([found[0]], "note")["passed"]
    assert not findings.decide([], "error", total=1)["passed"]


def test_a_log_that_is_not_sarif_fails(tmp_path):
    (tmp_path / "x.json").write_text('{"version": "1.0"}', encoding="utf-8")
    with pytest.raises(findings.FindingsError):
        findings.read(tmp_path / "x.json")


def test_lychee_writes_its_broken_links_as_sarif(tmp_path):
    from adapters.lychee_adapter import runner

    data = {"errors": 1, "error_map": {str(tmp_path / "README.md"): [
        {"url": f"file://{tmp_path.resolve()}/docs/missing.md", "status": {"text": "Not found"},
         "span": {"line": 4, "column": 1}}]}}
    log = runner.sarif(data, tmp_path)
    p = tmp_path / "out.json"
    p.write_text(json.dumps(log), encoding="utf-8")
    found, total = findings.read(p)
    assert total == 1 and found[0]["level"] == "error" and found[0]["where"] == "README.md:4"
    assert found[0]["message"] == "docs/missing.md: Not found"


def test_the_scanners_declare_they_can_act_as_checks():
    from harness.entries import registry

    for eid in ("gitleaks", "opengrep", "osv-scanner", "lychee"):
        e = registry.get(eid)
        point = e.manifest.entry_points[0]
        assert point.check is not None and point.check.findings == "findings", eid
        assert next(p for p in point.outputs if p.name == "findings").kind == "scan-findings"


def test_a_check_declaration_must_name_a_required_findings_output():
    from harness.entries.manifest import EntryPoint

    with pytest.raises(ValueError, match="scan-findings"):
        EntryPoint(id="x", argv=("x",), outputs=({"name": "r", "kind": "report"},),
                   check={"findings": "r"})


# ------------------------------------------------------------------ review

def test_the_reviewer_is_of_another_family_or_there_is_none():
    by = {"anthropic": "claude-code/claude-haiku-5-5"}
    assert review.choose(["claude-code/claude-haiku-5-5", "chatgpt/gpt-6-luna"], by) == (
        "chatgpt/gpt-6-luna", "")
    model, why = review.choose(["claude-code/claude-haiku-5-5", "mistral/x"], by)
    assert model == "" and "No model of another family" in why and "anthropic" in why
    assert review.choose(["claude-code/claude-haiku-5-5"], {})[0] == \
        "claude-code/claude-haiku-5-5"


def test_what_a_reviewer_is_shown(tmp_path):
    (tmp_path / "r.md").write_text("# Report\nThe answer is 42, by gpt-x.\n", encoding="utf-8")
    (tmp_path / "p.png").write_bytes(PNG)
    (tmp_path / "s.wav").write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
    items = [{"name": "report", "kind": "report", "node": "a", "path": str(tmp_path / "r.md")},
             {"name": "pic", "kind": "image", "node": "a", "path": str(tmp_path / "p.png")},
             {"name": "voice", "kind": "audio", "node": "a", "path": str(tmp_path / "s.wav")}]
    shown, text, images = review.material(items, True, ["gpt-x"])
    assert [s.label for s in shown] == ["output 1", "output 2", "output 3"]
    assert "[REDACTED]" in shown[0].text and "gpt-x" not in text
    assert images == [("image/png", PNG)] and shown[1].picture
    assert '"width": 3' in text and "cannot be shown to you" in text
    shown, text, images = review.material(items, False, [])
    assert images == [] and not shown[1].picture and "cannot be shown to you" in text
    pk = review.packet("Do it.", [], text)
    assert "(none were given)" in pk and "## The task\nDo it." in pk
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "notes.txt").write_text("Ripens in June.", encoding="utf-8")
    pk = review.packet("Do it.", [], text, review.sources_text([docs], []))
    assert "### document notes.txt\n<<<\nRipens in June." in pk


def _shown(text: str = "The answer is 42.") -> list:
    return [review.Shown("output 1", "report", "report", "a", "/x", text=text),
            review.Shown("output 2", "pic", "image", "a", "/y", picture=True)]


def test_only_an_evidence_backed_verdict_is_a_review():
    ok = {"verdict": "pass", "reasoning": "fine", "checked": ["the number"],
          "evidence": [{"output": "Output 1", "quote": "the answer is 42",
                        "observed": "it answers"}]}
    got, why = review.read_verdict("```json\n" + json.dumps(ok) + "\n```", _shown())
    assert why == [] and got["verdict"] == "pass" and got["evidence"][0]["output"] == "output 1"
    for bad, says in (
            ({**ok, "verdict": "maybe"}, "not pass or block"),
            ({**ok, "checked": []}, "what it checked"),
            ({**ok, "verdict": "block"}, "no finding"),
            ({**ok, "evidence": [{"output": "output 1", "quote": "the answer is 43",
                                  "observed": "x"}]}, "is not in it"),
            ({**ok, "evidence": [{"output": "output 9", "observed": "x"}]}, "not shown"),
            ({**ok, "evidence": [{"output": "output 1", "observed": "x"}]}, "quotes nothing")):
        got, why = review.read_verdict(json.dumps(bad), _shown())
        assert got is None and any(says in w for w in why), (bad, why)
    pic = {**ok, "evidence": [{"output": "output 2", "observed": "a red square"}]}
    assert review.read_verdict(json.dumps(pic), _shown())[0] is not None
    assert review.read_verdict("I think it is fine.", _shown())[0] is None


def test_the_request_carries_the_pictures_in_its_protocol():
    path, body = review.request("claude-code", "claude-haiku-5-5", "look", [("image/png", PNG)],
                                True)
    part = body["messages"][1]["content"][1]
    assert path == "/chat/completions" and part["type"] == "image_url"
    assert part["image_url"]["url"] == "data:image/png;base64," + base64.b64encode(PNG).decode()
    path, body = review.request("anthropic", "claude-haiku-5-5", "look", [("image/png", PNG)],
                                False)
    assert path == "/v1/messages" and body["system"] == review.INSTRUCTIONS
    assert body["messages"][0]["content"][1]["source"]["media_type"] == "image/png"


def test_a_review_fails_closed_and_asks_once_more_for_a_non_review(tmp_path):
    (tmp_path / "r.md").write_text("The answer is 42.\n", encoding="utf-8")
    items = [{"name": "report", "kind": "report", "node": "a", "path": str(tmp_path / "r.md")}]
    answers = iter(["not json", json.dumps(
        {"verdict": "block", "reasoning": "wrong", "checked": ["the sum"],
         "findings": ["42 is wrong"], "evidence": [{"output": "output 1",
                                                    "quote": "The answer is 42",
                                                    "observed": "it says 42"}]})])
    admitted, settled = [], []

    def fake_ask(**kw):
        return next(answers), {"model": kw["model"]}

    import harness.checks.review as rv
    old = rv.ask
    rv.ask = fake_ask
    try:
        out = rv.review(run=None, node="c", items=items, pool=["chatgpt/gpt-6-luna"],
                        by={"anthropic": "x"}, task="Add.", kill=["the sum is wrong"],
                        tokens=[], admit=lambda m: admitted.append(m) or f"c{len(admitted)}",
                        settle=settled.append)
        assert out["status"] == "blocked" and out["requests"] == 2
        assert out["findings"] == ["42 is wrong"] and settled == ["c1", "c2"]

        def failing(**kw):
            raise rv.ReviewError("the reviewer's request failed: status 502")

        rv.ask = failing
        out = rv.review(run=None, node="c", items=items, pool=["chatgpt/gpt-6-luna"],
                        by={"anthropic": "x"}, task="Add.", kill=[], tokens=[],
                        admit=lambda m: "c", settle=lambda c: None)
        assert out["status"] == "failed" and "never passed" in out["detail"]
        rv.ask = lambda **kw: ("still not json", {})
        out = rv.review(run=None, node="c", items=items, pool=["chatgpt/gpt-6-luna"],
                        by={"anthropic": "x"}, task="Add.", kill=[], tokens=[],
                        admit=lambda m: "c", settle=lambda c: None)
        assert out["status"] == "failed" and out["requests"] == 2
        out = rv.review(run=None, node="c", items=items, pool=["claude-code/x"],
                        by={"anthropic": "x"}, task="Add.", kill=[], tokens=[],
                        admit=lambda m: "c", settle=lambda c: None)
        assert out["status"] == "not_reviewed" and out["requests"] == 0
    finally:
        rv.ask = old


def test_ask_goes_through_the_proxy_on_a_grant_of_its_own():
    from types import SimpleNamespace

    minted, revoked = [], []
    call = SimpleNamespace(grant_id="g1", status=200, answered_model="gpt-6-luna",
                           request_id="req-1", reason="")
    state = SimpleNamespace(
        mint=lambda **kw: minted.append(kw) or ("hx-t", "g1"),
        revoke_grant=lambda gid: {"role": "result-reviewer", "requests": 1, "expired": False},
        calls=[call])
    sent = []

    def post(url, token, body, timeout):
        sent.append((url, token, body))
        return 200, {"choices": [{"message": {"content": "{}"}}]}

    text, meta = review.ask(state=state, base_url="http://127.0.0.1:1", model="chatgpt/gpt-6-luna",
                            call_id="review-c", user="u", images=[], agent="c",
                            on_revoked=revoked.append, post=post)
    assert text == "{}" and meta["request_id"] == "req-1"
    assert minted[0]["call_id"] == "review-c" and minted[0]["rehost"] == "chatgpt_sub"
    assert minted[0]["role"] == review.RUN_ROLE and sent[0][1] == "hx-t"
    assert revoked[0]["use"] == "review" and revoked[0]["reason"] == "finished"
    call.answered_model = "gpt-4o"
    with pytest.raises(review.ReviewError, match="answered by gpt-4o"):
        review.ask(state=state, base_url="http://127.0.0.1:1", model="chatgpt/gpt-6-luna",
                   call_id="c", user="u", images=[], agent="c", post=post)


# ------------------------------------------------------------------ remeasure

def test_the_measurement_and_the_claim_are_read():
    assert remeasure.measured("loading\n0.875\n") == 0.875
    assert remeasure.measured('{"metric": 3}') == 3.0
    assert remeasure.measured("score: 0.5") == 0.5
    with pytest.raises(remeasure.MeasureError):
        remeasure.measured("no number here")
    assert remeasure.claimed(0.9, {}, "") == 0.9
    assert remeasure.claimed({"pattern": r"scored ([0-9.]+)"}, {},
                             "its best scored 0.81 on") == 0.81
    assert remeasure.within(0.81, 0.8, 0.02) == (True, pytest.approx(0.01))
    assert not remeasure.within(0.7, 0.8, 0.05, relative=True)[0]


def test_the_evaluator_is_read_at_the_base_and_hash_checked(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    script = b"print(1)\n"
    (repo / "eval.py").write_bytes(script)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(repo)]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "b"], check=True)
    base = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.strip()
    sha = hashlib.sha256(script).hexdigest()
    assert remeasure.evaluator(repo, base, "eval.py", sha) == script
    (repo / "eval.py").write_text("print(2)\n", encoding="utf-8")   # changed later: the base's is read
    assert remeasure.evaluator(repo, base, "eval.py", sha) == script
    with pytest.raises(remeasure.MeasureError, match="not the one you named"):
        remeasure.evaluator(repo, base, "eval.py", "0" * 64)
    with pytest.raises(remeasure.MeasureError, match="not a path"):
        remeasure.evaluator(repo, base, "../x.py", sha)


# ------------------------------------------------------------------ kinds and re-hosting

def test_no_kind_declares_a_special_check_any_more():
    from harness.entries import kinds as artifacts

    assert not hasattr(artifacts.Kind, "check") or "check" not in artifacts.Kind.__dataclass_fields__
    assert {k.reviewer for k in artifacts.kinds().values()} <= {"", "code"}


def test_a_rehosted_turn_is_given_the_requests_pictures():
    from harness.entries import rehost

    url = "data:image/png;base64," + base64.b64encode(PNG).decode()
    req = rehost.parse(rehost.CHAT, {"model": "m", "messages": [
        {"role": "system", "content": "s"},
        {"role": "user", "content": [{"type": "text", "text": "look"},
                                     {"type": "image_url", "image_url": {"url": url}},
                                     {"type": "image_url",
                                      "image_url": {"url": "https://x.example/a.png"}}]}]})
    m = req.messages[0]
    assert m.images == [("image/png", PNG)]
    assert "[picture 1 is attached to this message]" in m.text
    assert "cannot be shown" in m.text      # the linked one is never fetched
    seen = {}

    class Session:
        def turn(self, *, text, images, **_kw):
            seen["images"] = [Path(i).read_bytes() for i in images]
            seen["paths"] = images
            return {"status": "completed", "text": "ok", "usage": {}}

        def close(self):
            pass

    conv = rehost.Conversation("claude_sub", "m",
                               open_session=lambda **kw: (Session(), {}))
    assert conv.answer(req).content == "ok"
    assert seen["images"] == [PNG] and not Path(seen["paths"][0]).exists()
