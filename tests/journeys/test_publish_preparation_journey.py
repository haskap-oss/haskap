# tests/journeys/test_publish_preparation_journey.py
# Purpose: The publishing preparation journey in Chrome, short of approving: the Approve tab's
#   pull request preview, approval summary and commit message drafts are bound to the
#   candidate the records name (commit, tree) and to the text shown (its digest); an edit moves
#   the binding with it; approval requests with stale text (also one consistent in itself, from a
#   tab that read the text before the edit), commit or tree are refused; a
#   revision's newer candidate leaves the older preparation unapprovable; and nothing is
#   written to the GitHub stand-in.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Real: the UI server and its routes, the sandboxed `harness run` and the revision run it
# starts, the target's own suite, the run records, the drafts record, the publication record,
# git (the run's working copy and the bare repository) and Chrome. Stand-ins: the models
# (tests/support/standin.py answers each role by script), GitHub (tests/support/github_world.py
# FakeGitHub over a bare repository on disk) and any drafting call's model. No real provider,
# GitHub or paid API is used. Nothing is approved: the approve button is never pressed, and
# every approval request the test sends is one the server must refuse.
# HASKAP_TEST_SHOTS names a directory for screenshots (publish-preparation/j17-*.png).

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from harness.runtime import confine, sandbox
from tests.support import signin
from tests.support.browser import CHROME
from tests.support.shots import shots_folder

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()
SHOTS = shots_folder("publish-preparation")
pytestmark = [pytest.mark.slow, pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]
# The person's feedback on the first candidate (the stand-in planner scripts a test-only
# revision for it).
FEEDBACK = "Only add a test for an empty list; do not change src/paginate.py."
# What the person types over the drafted pull request title and commit subject.
TITLE = "Count a partial last page in total_pages, reviewed by hand"
SUBJECT = "fix: count a partial last page (edited)"
# The HTTP methods that change something on GitHub.
WRITES = {"POST", "PUT", "PATCH", "DELETE"}

# Records every /git/preview and /git/authorize request the page sends and its answer.
RECORDER = """if (!window.__seen) { window.__seen = []; const real = window.fetch;
  window.fetch = async (u, o) => { const res = await real(u, o); const url = String(u);
    if (o && o.method === 'POST' && /\\/git\\/(preview|authorize)$/.test(url)) {
      let ans = null; try { ans = await res.clone().json(); } catch (e) { ans = null; }
      window.__seen.push({url, body: JSON.parse(o.body || '{}'), answer: ans}); }
    return res; }; }
  return 1"""

# What the Approve tab shows of the preparation: the candidate line, the summary rows, the
# technical details, the authorization text and the three texts.
SHOWN = """const q = s => document.querySelector(s), t = s => ((q(s) || {}).textContent || '').trim();
  const v = s => (q(s) || {}).value;
  const dts = [...document.querySelectorAll('[data-part=technical-details] dt')];
  const tech = k => { const d = dts.find(x => x.textContent === k); return d ? d.nextElementSibling.textContent.trim() : ''; };
  return {line: t('[data-part=approve-candidate] [data-part=cand-line]'),
    action: t('[data-part=sum-action]'), repository: t('[data-part=sum-repository]'),
    from: t('[data-part=sum-from]'), into: t('[data-part=sum-into]'), changes: t('[data-part=sum-changes]'),
    consequence: t('[data-part=sum-consequence]'), source: (q('[data-part=approve-summary]') || {dataset: {}}).dataset.source,
    commit: t('[data-part=tech-candidate]'), tree: t('[data-part=tech-tree]'), final: t('[data-part=tech-final]'),
    sentence: t('[data-part=approve-sentence]'), sentence_source: (q('[data-part=approve-sentence]') || {dataset: {}}).dataset.source,
    sentence_sha: tech('Authorization text SHA-256'), binding: t('[data-part=approve-binding]'),
    commit_message: v('#apv-commit-msg'), pr_title: v('#apv-pr-title'), pr_body: v('#apv-pr-body'),
    text_source: (q('[data-part=message-source]') || {dataset: {}}).dataset.source,
    approve: !!q('#approve'), approve_disabled: !!(q('#approve') || {}).disabled,
    panel: (document.getElementById('panel-approve') || {}).innerText || '',
    page: (document.getElementById('thread') || {}).innerText || ''}"""


# Returns: the audit rows of run_dir.
def _rows(run_dir: Path) -> list[dict]:
    return [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines() if x.strip()]


# Runs git in repo and returns its stripped output.
def _git(repo, *args) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


# Returns: every ref of the bare repository with the object it names.
def _refs(bare: Path) -> str:
    return _git(bare, "for-each-ref", "--format=%(refname) %(objectname)")


# Waits until pred() is true, or fails after timeout seconds naming what.
# Returns: pred()'s value.
def _wait(pred, what: str, timeout: float = 600.0):
    end = time.monotonic() + timeout
    while True:
        got = pred()
        if got:
            return got
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.3)


# The digest the product binds approved text with, computed here from its definition (sha256
# of the three fields as canonical JSON).
def _digest(t: dict) -> str:
    doc = {k: t[k] for k in ("commit_message", "pr_title", "pr_body")}
    raw = json.dumps(doc, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# Returns: the judged candidate of run_dir ({candidate_id, commit, tree, base_sha, round, ...})
#   and the run's working copy.
def _candidate(run_dir: Path) -> tuple[dict, Path]:
    from harness.record import taken_up_candidate

    rows = _rows(run_dir)
    [copy] = {e["path"] for e in rows if e.get("event") == "working_copy"}
    return taken_up_candidate.judged(rows), Path(copy)


# Waits for run_id's process to end, its outcome awaiting approval and its integrity
# validation to pass. Returns: its run directory.
def _ready(state, run_id: str) -> Path:
    from harness.ui import reader

    run_dir = state.runs_root / run_id
    _wait(lambda: (run_dir / "audit.jsonl").exists() and any(
        e.get("event") == "ticket_outcome" for e in _rows(run_dir)), "the run's outcome", 900)
    if run_id in state.started:
        state.started[run_id].process.wait(timeout=300)
    _wait(lambda: not reader.live_view(run_dir)["running"], "the run's end")
    outcomes = [e["status"] for e in _rows(run_dir) if e.get("event") == "ticket_outcome"]
    assert outcomes[-1:] == ["awaiting_approval"], outcomes
    got = _wait(lambda: (i := reader.integrity_of(run_dir))["state"] != "pending" and i,
                "the run's integrity validation", 300)
    assert got["state"] == "passed", got
    return run_dir


# Opens run_id's Approve tab and waits for the server's preview of the default action and a
# ready draft. Returns: what the tab shows (SHOWN).
def _open_approve(page, run_id: str) -> dict:
    page.js(f"location.hash = '#run/{run_id}';"
            " await until(() => document.querySelector('[data-part=run-summary][data-state=awaiting_approval]'), 60000);"
            " await until(() => document.getElementById('tab-approve'), 30000); return 1")
    page.click("#tab-approve")
    return _settled(page)


# Waits until the Approve tab shows the server's preview of the text in its fields and a draft
# no model is still writing. Returns: SHOWN.
def _settled(page, title: str | None = None) -> dict:
    want = json.dumps(title) if title is not None else "null"
    page.js("await until(() => { const s = document.querySelector('[data-part=approve-sentence][data-source=server]');"
            " const f = document.getElementById('apv-pr-title'), src = document.querySelector('[data-part=message-source]');"
            f" const want = {want};"
            " return s && f && src && src.dataset.drafting !== 'true'"
            "   && s.textContent.includes('titled \"' + (want === null ? f.value.trim() : want) + '\"'); }, 90000); return 1",
            timeout=120)
    return page.js(SHOWN)


# The page's last /git/preview request and the server's answer to it.
def _last_preview(page) -> dict:
    return page.js("return window.__seen.filter(x => x.url.endsWith('/git/preview') && x.answer && x.answer.ok).slice(-1)[0] || null")


# Posts body to run_id's /git/authorize through the page's own post(). Returns: the answer.
def _authorize(page, run_id: str, body: dict) -> dict:
    return page.js(f"return await post('/api/run/{run_id}/git/authorize', {json.dumps(body)})")


# Posts body to run_id's /git/preview through the page's own post() (records nothing).
# Returns: the answer.
def _preview(page, run_id: str, body: dict) -> dict:
    return page.js(f"return await post('/api/run/{run_id}/git/preview', {json.dumps(body)})")


# The body the approve button would send for the page's last preview: its request with the
# text digest the drafts record holds, and the preview's sentence, its digest, commit time and
# author echoed.
def _approval_body(seen: dict, text_sha: str) -> dict:
    a = seen["answer"]
    return {**seen["body"], "approved_text_sha256": text_sha, "sentence": a["sentence"],
            "sentence_sha256": a["sentence_sha256"], "commit_time": a["commit_time"],
            "commit_author": a["commit_author"]}


# Replaces the text of the field `sel` the way a person does: a click into it, everything
# selected, the new text typed.
def _retype(page, sel: str, text: str) -> None:
    page.click(sel)
    page.js(f"document.querySelector({json.dumps(sel)}).select(); return 1")
    page.type(text)


# Takes a desktop and a phone screenshot of the Approve tab (Technical details open) named
# `name` when HASKAP_TEST_SHOTS is set.
def _shot(page, name: str) -> None:
    if not SHOTS.name:
        return
    page.js("document.querySelectorAll('#panel-approve [data-part=technical-details]').forEach(d => d.open = true);"
            " document.querySelectorAll('#toasts > *').forEach(t => t.remove()); return 1")
    for w, h, tag in ((1280, 900, "desktop"), (390, 844, "phone")):
        page.size(w, h)
        page.js("document.getElementById('panel-approve').scrollIntoView();"
                " await new Promise(r => setTimeout(r, 350)); return 1")
        page.screenshot(SHOTS / f"{name}-{tag}-standin.png", width=w)
    page.size(1280, 900)


# The person prepares the publication of a reviewed candidate in the Approve tab without
# approving it: the preview, summary and drafts name the candidate the records name and the
# text the drafts record binds; an edit moves the binding; approval requests with the old text
# or an older commit or tree are refused; after Request changes the revision's newer candidate
# has its own preparation and the older one can no longer be approved; GitHub gets no write.
def test_publishing_preparation_is_bound_to_the_candidate_and_writes_nothing(journey, tmp_path):
    from harness.github import auth, drafts
    from harness.github import client as gh_client
    from harness.github.record import publication_state, read_publication
    from tests.support.browser import Page
    from tests.support.github_world import FULL, TOKEN

    sys.path.insert(0, str(ROOT / "scripts"))
    import demo_walkthrough

    state, bare, fake = journey["state"], journey["bare"], gh_client.urllib_transport
    # Every child the UI starts, by its argv.
    spawned: list[list[str]] = []
    real_spawn = state.spawn

    # Records the argv, then starts the child as the UI would.
    def spawn(argv, **kw):
        spawned.append([str(a) for a in argv])
        return real_spawn(argv, **kw)

    state.spawn = spawn
    auth.save_token(TOKEN)
    assert state.github_select(FULL)["ok"]
    refs_before = _refs(bare)
    conv = demo_walkthrough._conversation(state, "Count a partial last page in total_pages", "pub")
    run_id = demo_walkthrough._run(state, conv, "pub", builders=1)
    run_dir = _ready(state, run_id)
    cand, copy = _candidate(run_dir)
    assert cand["commit"] and cand["tree"] and cand["candidate_id"], cand
    scrubs = [e for e in _rows(run_dir) if e.get("event") == "scrub_verified"
              and e.get("round") == cand["round"]]
    files = _git(copy, "diff", "--name-only", cand["base_sha"], cand["commit"]).splitlines()

    page = Page(tmp_path / "chrome", width=1280, height=900)
    try:
        signin.open_signed_in(page, journey)
        page.js("await until(() => document.getElementById('thread'), 30000); return 1")
        page.js(RECORDER)
        first = _open_approve(page, run_id)
        draft0 = drafts.peek(run_id, cand["candidate_id"])
        _shot(page, "j17-approve-preview")

        # The edit: the person types a new pull request title and commit subject.
        body_kept = first["commit_message"].split("\n", 1)[1:] or [""]
        _retype(page, "#apv-pr-title", TITLE)
        _retype(page, "#apv-commit-msg", SUBJECT + ("\n" + body_kept[0] if body_kept[0] else ""))
        edited = _settled(page, TITLE)
        saved = _wait(lambda: (d := drafts.peek(run_id, cand["candidate_id"])) and d["pr_title"] == TITLE
                      and d["commit_message"].startswith(SUBJECT) and d, "the edit in the drafts record", 30)
        seen = _last_preview(page)
        _shot(page, "j17-approve-edited")

        # Approval requests with stale values, sent through the page's own post(): each refused.
        fresh = _approval_body(seen, saved["text_sha256"])
        control = _preview(page, run_id, fresh)
        old_text = {k: draft0[k] for k in ("commit_message", "pr_title", "pr_body")}
        stale = {
            "old text, new digest": {**fresh, **old_text},
            "old text, its own digest": {**fresh, **old_text, "approved_text_sha256": _digest(old_text)},
            "older commit": {**fresh, "candidate_commit": cand["base_sha"],
                             "candidate_tree": _git(copy, "rev-parse", cand["base_sha"] + "^{tree}")},
            "older tree": {**fresh, "candidate_tree": _git(copy, "rev-parse", cand["base_sha"] + "^{tree}")},
        }
        # A tab that read the drafts before the edit: the older text with its own digest and the
        # sentence, commit time and author the server previews for it (consistent in itself).
        old_seen = _preview(page, run_id, {**{k: v for k, v in fresh.items() if not k.startswith("sentence")},
                                           **old_text, "approved_text_sha256": _digest(old_text)})
        assert old_seen.get("ok") is True and old_seen["sentence"] != edited["sentence"], old_seen
        stale["a tab that read the older text"] = {
            **fresh, **old_text, "approved_text_sha256": _digest(old_text),
            "sentence": old_seen["sentence"], "sentence_sha256": old_seen["sentence_sha256"],
            "commit_time": old_seen["commit_time"], "commit_author": old_seen["commit_author"]}
        refused = {k: _authorize(page, run_id, b) for k, b in stale.items()}
        after_refusals = drafts.peek(run_id, cand["candidate_id"])
        # The fresh request would be accepted (preview, which records nothing); every stale
        # one is refused, and refused for what is stale.
        assert control.get("ok") is True and control["sentence"] == edited["sentence"], control
        for k, ans in refused.items():
            assert ans.get("started") is False, (k, ans)
        assert refused["old text, new digest"]["kind"] == "approval_mismatch", refused
        assert "digest differs" in refused["old text, new digest"]["error"], refused
        assert refused["old text, its own digest"]["kind"] == "approval_mismatch", refused
        assert "the sentence differs" in refused["old text, its own digest"]["error"], refused
        assert refused["older commit"]["kind"] == "candidate_changed", refused
        assert refused["older tree"]["kind"] == "candidate_changed", refused
        older = refused["a tab that read the older text"]
        assert older["kind"] == "text_changed", refused
        assert older["error"] == "This text was changed after you read it." and older["recovery"] == "Read it again.", older
        # The newer edit is kept as it was saved, unapproved.
        assert after_refusals == saved, (after_refusals, saved)
        assert [r for r in read_publication(run_id) if r.get("event") == "authorized"] == []

        # Request changes (a decision that is not an approval): the revision's newer candidate.
        page.click("#request-changes")
        _retype(page, "#rc-feedback", FEEDBACK)
        page.click("#rc-submit")
        view = _wait(lambda: (v := state.revision_view(run_id)) and v.get("phase") in (
            "ready", "failed", "stopped", "needs_budget") and v, "the revision", 900)
        assert view["phase"] == "ready", view
        child = view["child_run_id"]
        child_dir = _ready(state, child)
        cand2, _copy2 = _candidate(child_dir)
        newer = _open_approve(page, child)
        _shot(page, "j17-approve-revision")
        page.js(f"location.hash = '#run/{run_id}';"
                " (await until(() => document.getElementById('tab-approve'), 30000)).click();"
                " await until(() => document.querySelector('#panel-approve [data-part=approve-candidate]'), 30000);"
                " await new Promise(r => setTimeout(r, 500)); return 1")
        older_now = page.js(SHOWN)
        _shot(page, "j17-approve-older")
        old_again = _authorize(page, run_id, fresh)
        status1 = page.js(f"return await api('/api/run/{run_id}/git/status?live=0')")
        assert not page.errors, page.errors
    finally:
        page.close()

    # 1. What the tab shows names the candidate the records name: the commit every review
    # examined, its tree in git, the candidate line, the summary of what would be published.
    assert scrubs and {(e["commit"], e["tree"]) for e in scrubs} == {(cand["commit"], cand["tree"])}, scrubs
    assert _git(copy, "rev-parse", cand["commit"] + "^{tree}") == cand["tree"]
    assert (first["commit"], first["tree"]) == (cand["commit"], cand["tree"]), first
    assert first["line"].endswith("commit " + cand["commit"][:12]), first["line"]
    assert first["source"] == "server" and first["sentence_source"] == "server", first
    assert first["action"] == "Open draft pull request" and first["repository"] == FULL, first
    assert first["into"] == "main" and first["from"].endswith("(new branch)"), first
    assert first["changes"] == f"{len(files)} file" + ("s" if len(files) != 1 else ""), (first, files)
    assert "Nothing is merged." in first["consequence"], first
    branch = first["from"].removesuffix(" (new branch)")
    assert branch.startswith("haskap/"), branch
    sentence = first["sentence"]
    assert f"(tree {cand['tree'][:12]}, the tree of the reviewed candidate {cand['commit'][:12]})" in sentence, sentence
    assert f"to the new branch {branch} on {FULL}, based on main" in sentence, sentence
    assert f"titled \"{first['pr_title'].strip()}\"" in sentence and "Nothing is merged." in sentence, sentence
    assert f"commit {first['final'][:12]} " in sentence, (first["final"], sentence)
    assert first["sentence_sha"] == hashlib.sha256(sentence.encode()).hexdigest(), first
    assert "If any of them changes, Haskap refuses the approval." in first["binding"], first
    # The drafts shown are the drafts record's text for this candidate, and its digest.
    assert draft0 is not None and draft0["candidate_id"] == cand["candidate_id"], draft0
    assert draft0["commit"] == cand["commit"], draft0
    shown0 = {k: first[k] for k in ("commit_message", "pr_title", "pr_body")}
    assert shown0 == {k: draft0[k] for k in shown0}, (shown0, draft0)
    assert draft0["text_sha256"] == _digest(shown0) and first["text_source"] != "edited", draft0

    # 2. After the edit the binding follows the edited text: saved as typed, marked edited and
    # unapproved, and the preview's sentence and final commit are of the new text, on the same
    # candidate commit and tree.
    assert edited["text_source"] == "edited" and edited["pr_title"] == TITLE, edited
    assert saved["edited_by_user"] is True and saved["approved_text_sha256"] is None, saved
    assert {k: saved[k] for k in shown0} == {k: edited[k] for k in shown0}, (saved, edited)
    assert saved["text_sha256"] == _digest(edited) != draft0["text_sha256"]
    assert (edited["commit"], edited["tree"]) == (cand["commit"], cand["tree"]), edited
    assert f"titled \"{TITLE}\"" in edited["sentence"] and SUBJECT in edited["sentence"], edited["sentence"]
    assert edited["final"] != first["final"], "the final commit is of the new message"
    assert seen["body"]["pr_title"] == TITLE and seen["body"]["candidate_commit"] == cand["commit"], seen
    assert seen["body"]["candidate_tree"] == cand["tree"], seen
    assert seen["answer"]["sentence"] == edited["sentence"], seen

    # 3. A newer candidate (the revision's) has its own preparation: its commit, its tree and
    # its own draft; the older candidate's preparation can no longer be approved, also by
    # a request that was valid before.
    assert cand2["commit"] and cand2["commit"] != cand["commit"], (cand, cand2)
    assert (newer["commit"], newer["tree"]) == (cand2["commit"], cand2["tree"]), newer
    draft2 = drafts.peek(child, cand2["candidate_id"])
    assert draft2 is not None and draft2["commit"] == cand2["commit"], draft2
    assert newer["pr_title"] == draft2["pr_title"] != TITLE, (newer, draft2)
    assert status1["approval"]["state"] == "changes_requested", status1["approval"]
    assert status1["approval"]["can"]["approve"] is False, status1["approval"]
    assert not older_now["approve"] or older_now["approve_disabled"], older_now
    # Said once on the older run's page (its header), with the link to the revised run kept.
    assert older_now["page"].count("Changes requested") == 1, older_now["page"]
    assert "Review and approve the revised candidate in Run 2." in older_now["panel"], older_now["panel"]
    assert old_again.get("started") is False and old_again.get("kind") == "changes_requested", old_again
    assert f"it is revised in run {child}" in old_again["error"], old_again

    # 4. Nothing was approved or published, and GitHub got no write of any kind.
    for rid in (run_id, child):
        records = read_publication(rid)
        assert [r for r in records if r.get("event") == "authorized"] == [], (rid, records)
        assert publication_state(records)["state"] not in ("published", "pushed"), (rid, records)
        assert all(not (d or {}).get("approved_text_sha256") for d in (
            drafts.peek(rid, c) for c in (cand["candidate_id"], cand2["candidate_id"]))), rid
    assert not [a for a in spawned if "publish" in a], [a for a in spawned if "publish" in a]
    assert not state.publishing, state.publishing
    assert [c for c in fake.calls if c[0] in WRITES] == [], fake.calls
    assert fake.pulls == [] and fake.merges == []
    assert _refs(bare) == refs_before, "the bare repository's refs changed"
