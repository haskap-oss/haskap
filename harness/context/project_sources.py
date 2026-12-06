# harness/context/project_sources.py
# Purpose: Turns one run's records into project context items: short, redacted, source-linked facts with their kind and verification status.
# Used by: harness.context.project_index, harness.context.project_context.
# The unit of project context is an Item: one fact (a person's instruction, a confirmed
# acceptance criterion, a measured result, a reviewer's account, ...) with where it comes
# from (conversation, message, run, candidate, ticket version, artifact) and how far it is
# verified (STATUSES, LABELS). Items are read from Haskap's own records only: no model, no
# network and no git. A run is read from its audit log (only the wanted events, by a
# substring prefilter), its revision journal, its research findings, its loop state
# decisions, its builder's account and its publication journal. Never read: billing
# records, request and proxy logs, authorisations, continuation and heartbeat records,
# hooks, SDK conversation state, protected loop inputs, worktrees, attachment originals and
# page text.
# Every text passes through redact() (secret shapes, known secret values, credential
# assignments, the user part of URLs); an item whose text is empty after it is dropped.
# Status rules (no model decides them): what an agent wrote is proposed or its account; a
# reviewer's account is never a verified result; a candidate is completed work only when it
# was approved or published. Supersession (Item.supersedes) is deterministic: a later
# candidate's criterion evidence replaces an earlier candidate's (in the run and in the run it
# revises).
# A record this version cannot read yields no items and a source state ("unsupported",
# "damaged", "missing"), never a converted record.

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

# The extractor version: a change of what items are made bumps it, and every source is
# extracted again (harness.context.project_index). 3: words of any script count, so items in
# Chinese, Japanese, Korean or Hindi are kept.
EXTRACTOR = 3

KINDS = ("goal", "user_instruction", "user_decision", "user_feedback", "requirement",
         "constraint", "acceptance_criterion", "plan", "model_suggestion", "open_question",
         "research_finding", "research_hypothesis", "measured_result", "test_passed",
         "test_failed", "failed_attempt", "completed_work", "unapproved_candidate",
         "known_issue", "run_summary", "artifact_ref")
STATUSES = ("user_said", "user_confirmed", "proposed", "haskap_verified", "haskap_measured",
            "reviewer_claim", "model_claim", "unverified", "failed", "approved", "published",
            "not_approved")
# How a status is said to a model and to the person (one table for prompt, page and tests).
LABELS = {"user_said": "your words", "user_confirmed": "confirmed by you",
          "proposed": "proposed by Haskap, not accepted",
          "haskap_verified": "checked by Haskap", "haskap_measured": "measured by Haskap",
          "reviewer_claim": "a reviewer's account, not checked",
          "model_claim": "an agent's account, not checked", "unverified": "not verified",
          "failed": "failed", "approved": "approved by you", "published": "published",
          "not_approved": "not approved"}
# How a kind is said.
KIND_LABELS = {"goal": "goal", "user_instruction": "your instruction",
               "user_decision": "your decision", "user_feedback": "your feedback",
               "requirement": "requirement", "constraint": "constraint",
               "acceptance_criterion": "acceptance criterion", "plan": "plan",
               "model_suggestion": "Haskap's or agent's words",
               "open_question": "open question", "research_finding": "research finding",
               "research_hypothesis": "research hypothesis",
               "measured_result": "measured result", "test_passed": "passing test result",
               "test_failed": "failing test result", "failed_attempt": "failed attempt",
               "completed_work": "completed work",
               "unapproved_candidate": "unapproved candidate", "known_issue": "known issue",
               "run_summary": "run outcome", "artifact_ref": "reference"}

# A person's message that replaces something named earlier ("old" is what it replaces);
# applied at query time inside one project (harness.context.project_context).
REPLACE_CUE = re.compile(
    r"(?:instead of|rather than|replace|replaces|replacing|switch from|move away from|"
    r"no longer use|stop using|drop)\s+(?P<old>[\w./+-]+(?:\s+[\w./+-]+){0,3})",
    re.IGNORECASE)

# Haskap reply that opens with an acknowledgement or a stated intention ("Noted.",
# "I will use ...") and says little else is conversation, not project knowledge.
_CHATTER = re.compile(
    r"^\W*(?:ok(?:ay)?|sure|thanks?(?: you)?|got it|understood|noted|great|done|alright|"
    r"measured|right|i will|i'll|i am going to|i'm going to|let me|i can|i would|i'd|"
    r"we will|we'll|will do)\b", re.IGNORECASE)
# The same in the other languages Haskap answers in (its agents answer in the person's language:
# harness.runtime.language): Latin-letter openings end at a word's end; Chinese, Japanese, Korean
# and Hindi ones are matched as they are written.
_CHATTER_OTHER = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|klar|alles klar|danke|verstanden|notiert|erledigt|ich werde|ich kann|"
    r"lass mich|wir werden|mach ich|d'accord|d’accord|merci|compris|noté|très bien|parfait|"
    r"je vais|je peux|laissez-moi|nous allons|vale|de acuerdo|gracias|entendido|anotado|perfecto|"
    r"hecho|voy a|puedo|déjame|vamos a|certo|obrigad[oa]|perfeito|feito|vou|posso|deixe-me|"
    r"vamos)(?=\W|$)|はい|了解|わかりました|分かりました|承知しました|かしこまりました|"
    r"ありがとう|好的|明白|收到|了解|谢谢|没问题|我会|我将|我来|让我|네|알겠습니다|좋습니다|좋아요|"
    r"감사합니다|확인했습니다|ठीक है|ज़रूर|धन्यवाद|समझ गया|समझ गई|मैं करूँगा|मैं करूंगा)",
    re.IGNORECASE)
# The fewest words of an agent's own account (a reply, a concern, a builder's account) that make
# it an item; any item needs at least MIN_ITEM_WORDS.
MIN_ACCOUNT_WORDS = 6
MIN_ITEM_WORDS = 2
# A coordinator's concern names a defect in few words ("Slow on big files.").
MIN_CONCERN_WORDS = 3
# A chatter-led reply longer than this is kept (it says more than the courtesy).
_CHATTER_WORDS = 25
TITLE_MAX = 120
TEXT_MAX = 1600
SPEC_TEXT = 600
ACCOUNT_TEXT = 400
RUN_CAP = 40
MEASUREMENTS = 10
CHECKS = 6
_LINE_BYTES = 2 * 1024 * 1024


# One fact of a project's records with its provenance (see the module description).
# key is stable across rebuilds and restarts ("s:<sid>:<locator>", "r:<rid>:<locator>");
# conversation_id is the list entry that owns the source; supersedes names the keys it
# replaces.
@dataclass(frozen=True)
class Item:
    key: str
    conversation_id: str
    source: str
    kind: str
    status: str
    title: str
    text: str
    ts: str
    run_id: str = ""
    candidate_id: str = ""
    message_id: str = ""
    ticket: str = ""
    artifact: str = ""
    repo: str = ""
    conditions: str = ""
    supersedes: tuple[str, ...] = ()

    # Returns: The item as a dict (supersedes as a list).
    def as_dict(self) -> dict:
        d = asdict(self)
        d["supersedes"] = list(self.supersedes)
        return d


# ------------------------------------------------------------------ redaction

# The user part of a URL ("https://user:pw@host").
_URL_USER = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@")
# A credential written as a plain assignment in prose ("password=hunter2", "token: abcd"),
# which the record redaction leaves when the name is lower case and the value unquoted.
_BARE_SECRET = re.compile(
    r"(?i)\b(password|passwd|passphrase|secret|client[_-]?secret|api[_-]?key|apikey|"
    r"access[_-]?token|auth[_-]?token|refresh[_-]?token|token)(\s*[:=]\s*)"
    r"(?!\[redacted)([^\s\"',;]{4,})")
# The redactor and when it was made: known secret values are read again after _FRESH seconds,
# so a key saved after indexing started is still removed.
_FRESH = 30.0
_CACHE: dict[str, tuple[float, object]] = {}
_CACHE_LOCK = threading.Lock()


# Returns: A record redactor (harness.record.redaction) holding the installation's known
#   secret values; digit groups count as sign-in codes only on lines about signing in, as
#   the run records tool treats records full of numbers.
def _redactor():
    now = time.monotonic()
    with _CACHE_LOCK:
        hit = _CACHE.get("r")
        if hit and now - hit[0] < _FRESH:
            return hit[1]
    from harness.record import redaction
    from harness.record.redaction import SIGN_IN_LINE as _SIGN_IN_LINE

    # Sign-in code redaction only on a line about signing in (records_tool._redactor).
    class _Records(redaction.Redactor):
        # Applies the base class's sign-in code redaction only on a sign-in or mail line.
        def _sign_in_codes(self, original: str, text: str) -> str:
            if not (_SIGN_IN_LINE.search(original) or redaction._MAIL_CUE.search(original)):
                return text
            return super()._sign_in_codes(original, text)

    try:
        known = redaction.known_secrets()
    except Exception:  # noqa: BLE001 - a store that cannot be read adds no values
        known = ()
    r = _Records(known)
    with _CACHE_LOCK:
        _CACHE["r"] = (now, r)
    return r


# Drops the cached redactor (tests that add a known secret).
def reset_redactor() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


# Returns: text with secrets removed: known secret values and secret shapes (line by line,
#   harness.record.redaction), credential assignments and the user part of every URL.
def redact(text: str) -> str:
    text = str(text or "")
    if not text:
        return ""
    r = _redactor()
    out = "\n".join(r.text(line) for line in text.split("\n"))
    out = _URL_USER.sub(r"\1", out)
    return _BARE_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted credential]", out)


# Returns: text as one paragraph (whitespace collapsed), redacted, cut to n characters.
def _para(text, n: int = TEXT_MAX) -> str:
    flat = " ".join(redact(str(text or "")).split())
    return flat if len(flat) <= n else flat[:n - 13].rstrip() + " [shortened]"


# Returns: A title line cut to TITLE_MAX characters.
def _title(text: str) -> str:
    flat = " ".join(redact(str(text or "")).split())
    return flat if len(flat) <= TITLE_MAX else flat[:TITLE_MAX - 3].rstrip() + "..."


# ------------------------------------------------------------------ helpers

# Returns: path as it resolves now (a recorded path mapped to where it is, harness.paths).
def resolved(path: str) -> str:
    from harness import paths as _paths

    if not path:
        return ""
    try:
        return str(Path(_paths.recorded_file(path)).resolve())
    except (OSError, ValueError):
        return str(path)


# Returns: The repository label of a working folder: "owner/name" for a Haskap clone
#   (<clones>/<owner>/<name>), else the folder as recorded; "" for none. No git is asked.
def repo_label(path: str) -> str:
    from harness import paths as _paths

    if not path:
        return ""
    try:
        rel = Path(path).resolve().relative_to(_paths.clones_root().resolve())
        if len(rel.parts) >= 2:
            return "/".join(rel.parts[:2])
    except (OSError, ValueError):
        pass
    return str(path)


# Returns: How a metric direction reads: "lower is better" (min), "higher is better" (max).
def better(direction: str) -> str:
    return {"min": "lower is better", "max": "higher is better"}.get(direction, f"{direction} is better")


# Returns: The signature of a file: "ino:size:mtime_ns", or "-" when it is missing.
def file_sig(path: Path) -> str:
    try:
        st = os.stat(path)
    except OSError:
        return "-"
    return f"{st.st_ino}:{st.st_size}:{st.st_mtime_ns}"


# Returns: A short digest of the parts (a source fingerprint).
def digest(*parts) -> str:
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()[:32]


# Returns: How many words (letters and digits) text has, in any language: a word of ASCII letters
#   as before ("don't", "a.py" one each); a word with letters of another script as
#   harness.runtime.text_words counts it (Chinese, Japanese and Korean one for every two
#   characters), so a conversation in the person's language is indexed too.
def _word_count(text: str) -> int:
    from harness.runtime import text_words

    return sum(len(re.findall(r"[A-Za-z0-9]+(?:['./-][A-Za-z0-9]+)*", tok)) if tok.isascii()
               else text_words.word_count(tok) for tok in str(text or "").split())


# Returns: True when an agent's own words carry substance: at least min_words words, and not a
#   short acknowledgement or stated intention (_CHATTER, _CHATTER_OTHER: in any of the
#   languages Haskap answers in).
def substantive(text: str, min_words: int = MIN_ACCOUNT_WORDS) -> bool:
    n = _word_count(text)
    chatter = _CHATTER.search(str(text)) or _CHATTER_OTHER.search(str(text))
    return n >= min_words and not (chatter and n < _CHATTER_WORDS)


# Keeps items in order, without a key twice and without a text of fewer than MIN_ITEM_WORDS
#   words, at most cap.
def _capped(items: list[Item], cap: int) -> list[Item]:
    seen: set[str] = set()
    out = []
    for it in items:
        if it.key in seen or _word_count(it.text) < MIN_ITEM_WORDS:
            continue
        seen.add(it.key)
        out.append(it)
        if len(out) >= cap:
            break
    return out


# ------------------------------------------------------------------ runs

# The audit events a run's items are made from (prefilter: the quoted name on the line).
_RUN_EVENTS = ("run_start", "run_end", "run_failed", "ticket_outcome", "completeness", "build",
               "check_ended", "measurement", "candidate_selected", "verdict", "gate",
               "coordinator_concern", "plan", "working_copy", "scrub_verified",
               "candidate_taken_up", "revision_started", "escalated")
_WANTED = tuple(f'"{e}"'.encode() for e in _RUN_EVENTS)


# Returns: The files a run's items are read from: its audit log, revision journal, research
#   record, loop state index and publication journal (outside the run folder).
def run_files(run_dir: Path) -> list[Path]:
    run_dir = Path(run_dir)
    out = [run_dir / "audit.jsonl", run_dir / "revision.jsonl", run_dir / "research.jsonl",
           run_dir / "state" / "index.jsonl"]
    try:
        from harness.github import record as gh_record

        out.append(gh_record.record_dir(run_dir.name) / gh_record.PUBLICATION)
    except (ValueError, OSError):
        pass
    return out


# Returns: The JSON records of a JSON Lines file whose lines name one of wanted (bytes), read
#   line by line; [] when it cannot be read. A line that is not JSON is skipped.
def _jsonl(path: Path, wanted: tuple[bytes, ...] | None = None) -> list[dict]:
    out = []
    try:
        fh = open(path, "rb")  # noqa: SIM115 - closed below
    except OSError:
        return []
    with fh:
        for raw in fh:
            if len(raw) > _LINE_BYTES or (wanted and not any(w in raw for w in wanted)):
                continue
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if isinstance(e, dict):
                out.append(e)
    return out


# Returns: The candidate id of the newest completeness record in a run's audit log, "".
def _latest_completeness_candidate(run_dir: Path) -> str:
    rows = [e for e in _jsonl(Path(run_dir) / "audit.jsonl", (b'"completeness"',))
            if e.get("event") == "completeness"]
    return str(rows[-1].get("candidate_id") or "") if rows else ""


# Returns: The builder's own account of the selected candidate (its last answer's
#   what_changed in spans.jsonl, as harness.record.revision reads it for Haskap).
def _builder_account(run_dir: Path) -> str:
    said = ""
    for sp in _jsonl(Path(run_dir) / "spans.jsonl", (b"what_changed",)):
        if sp.get("role") != "builder":
            continue
        try:
            out = json.loads(sp.get("response") or "null")
        except (TypeError, ValueError):
            continue
        if isinstance(out, dict) and out.get("what_changed"):
            said = str(out["what_changed"]) + (
                f" Test added: {out['test_added']}" if out.get("test_added") else "")
    return said


# Returns: The criterion row's evidence state (harness.decide.completeness.evidence_state):
#   the recorded one, else computed from its status, basis and evidence.
def _criterion_state(row: dict) -> str:
    if row.get("state"):
        return str(row["state"])
    try:
        from harness.decide import completeness

        return completeness.evidence_state(str(row.get("status") or ""),
                                           str(row.get("basis") or ""),
                                           row.get("evidence") or [])[0]
    except Exception:  # noqa: BLE001 - a row that does not read is unverified
        return "unverified"


# Returns: The provenance of a check as conditions words: command, candidate commit and tree.
def _conditions_of(prov: dict) -> str:
    if not isinstance(prov, dict) or not prov:
        return ""
    cand = prov.get("candidate") if isinstance(prov.get("candidate"), dict) else {}
    parts = []
    if prov.get("command"):
        parts.append(f"command {prov['command']}")
    if cand.get("commit"):
        parts.append(f"commit {str(cand['commit'])[:12]}")
    if cand.get("tree"):
        parts.append(f"tree {str(cand['tree'])[:12]}")
    if prov.get("source"):
        parts.append(f"source {prov['source']}")
    return _para("; ".join(parts), 400)


# Extracts a run's items (module description): its outcome, the selected candidate's
#   criterion evidence, test results, checks, measurements with their conditions, the
#   candidate and the person's approval decision, reviews, gate failures, coordinator
#   concerns, the builder's account, the person's change requests, research findings and
#   loop decisions. A run that is its own conversation also gives its task.
# Inputs: owner_cid is the conversation the run belongs to (owners()).
# Returns: (items, state): "ok", "missing" (no audit log) or "unsupported" (another schema
#   version, or not a run); no items unless "ok".
def extract_run(run_dir: Path, owner_cid: str) -> tuple[list[Item], str]:
    from harness.record.events import SCHEMA

    run_dir = Path(run_dir)
    rid = run_dir.name
    if not (run_dir / "audit.jsonl").is_file():
        return [], "missing"
    rows = _jsonl(run_dir / "audit.jsonl", _WANTED)
    start = next((e for e in rows if e.get("event") == "run_start"), None)
    if start is None:
        return [], "missing" if not rows else "unsupported"
    if start.get("schema_version", SCHEMA) != SCHEMA:
        return [], "unsupported"
    src = f"run:{rid}"
    copy = next((e for e in rows if e.get("event") == "working_copy"), {})
    repo = repo_label(str(copy.get("origin") or ""))
    tpath = str(start.get("ticket_path") or "")
    tsha = str(start.get("ticket_sha256") or "")
    ticket_ref = f"{Path(tpath).name}@{tsha[:12]}" if tpath else ""
    plan = next((e for e in reversed(rows) if e.get("event") == "plan"), {})
    ptk = ((plan.get("tickets") or [{}])[0]) if plan else {}
    ptk = ptk if isinstance(ptk, dict) else {}
    tid = str(ptk.get("id") or "")
    evaluator = ptk.get("evaluator") if isinstance(ptk.get("evaluator"), dict) else {}

    # One item of this run.
    def mk(loc: str, kind: str, status: str, title: str, text: str, ts: str, *, n: int = TEXT_MAX,
           **kw) -> Item:
        kw.setdefault("ticket", ticket_ref)
        return Item(key=f"r:{rid}:{loc}", conversation_id=owner_cid, source=src, kind=kind,
                    status=status, title=_title(title), text=_para(text, n), ts=str(ts or ""),
                    run_id=rid, repo=repo, **kw)

    items: list[Item] = []
    task = f"task {tid}" if tid else "the task"
    # The outcome.
    outcome = next((e for e in reversed(rows) if e.get("event") == "ticket_outcome"), None)
    failed = next((e for e in reversed(rows) if e.get("event") == "run_failed"), None)
    ended = next((e for e in reversed(rows) if e.get("event") == "run_end"), None)
    words = f"Run {rid} of {task}: {start.get('objective') or ''}".strip()
    if outcome:
        words += f". Outcome: {outcome.get('status')}"
    elif failed:
        words += f". Stopped: {failed.get('outcome')} {failed.get('detail') or ''}"
    elif not ended:
        words += ". Not finished when recorded"
    items.append(mk("summary", "run_summary", "haskap_verified", f"Run outcome of {task}", words,
                    (outcome or failed or ended or start).get("ts")))

    # The candidate the last gate judged.
    try:
        from harness.record import taken_up_candidate

        judged = taken_up_candidate.judged(rows)
    except Exception:  # noqa: BLE001 - no candidate from records that do not read
        judged = {}
    branch = str(judged.get("branch") or "")
    cid = str(judged.get("candidate_id") or "")
    builds = [e for e in rows if e.get("event") == "build"]
    mine = [e for e in builds if e.get("branch") == branch] if branch else builds[-1:]

    # Criterion evidence: the newest completeness record of each candidate; a later
    # candidate's replaces an earlier one's, and the revised run's newest.
    done: dict[str, dict] = {}
    for e in rows:
        if e.get("event") == "completeness":
            done.pop(str(e.get("candidate_id") or ""), None)
            done[str(e.get("candidate_id") or "")] = e
    parent = ""
    rev_start = next((e for e in rows if e.get("event") == "revision_started"), None)
    if rev_start:
        parent = str(rev_start.get("parent_run_id") or "")
    parent_cand = _latest_completeness_candidate(run_dir.parent / parent) \
        if parent and (run_dir.parent / parent).is_dir() else ""
    earlier: list[str] = [f"r:{parent}:cmp:{parent_cand}:" if parent_cand else ""]
    for cand, e in done.items():
        prov = e.get("test_run") if isinstance(e.get("test_run"), dict) else {}
        for row in e.get("criteria") or []:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            ac = str(row["id"])
            st = _criterion_state(row)
            status_word = str(row.get("status") or "")
            if st == "not_applicable" or status_word == "not_applicable":
                continue
            if st in ("verified_by_check", "supported_by_execution"):
                kind, status = "test_passed", "haskap_verified"
            elif st == "failed" or status_word == "failing":
                kind, status = "test_failed", "failed"
            elif st == "reviewer_only" or status_word == "review_only":
                kind, status = "known_issue", "reviewer_claim"
            else:
                kind, status = "known_issue", "unverified"
            sup = tuple(f"{p}{ac}" for p in earlier if p)
            items.append(mk(f"cmp:{cand}:{ac}", kind, status, f"{ac} of {task}, candidate {cand}",
                            f"{ac}: {row.get('text') or ''} | evidence: {st}"
                            + (f" ({row.get('basis')})" if row.get("basis") else "")
                            + (f"; {row.get('reason')}" if row.get("reason") else ""),
                            e.get("ts"), candidate_id=cand, conditions=_conditions_of(prov),
                            supersedes=sup))
        earlier.append(f"r:{rid}:cmp:{cand}:")

    # The selected branch's builds: the suite's result per round.
    for b in mine[-3:]:
        ok = bool(b.get("tests_passed"))
        fails = [str(x) for x in b.get("failing_tests") or []][:10]
        items.append(mk(f"build:{b.get('round')}", "test_passed" if ok else "test_failed",
                        "haskap_verified" if ok else "failed",
                        f"Test suite on candidate {b.get('candidate_id')}",
                        f"The test suite {'passed' if ok else 'did not pass'} on candidate "
                        f"{b.get('candidate_id')} (round {b.get('round')})"
                        + (f"; failing: {', '.join(fails)}" if fails else "")
                        + (f"; regression check {b.get('efficacy_outcome')}"
                           if b.get("efficacy_outcome") else "")
                        + (f"; files changed: {', '.join(map(str, (b.get('files') or [])[:8]))}"
                           if b.get("files") else ""),
                        b.get("ts"), candidate_id=str(b.get("candidate_id") or ""),
                        conditions=_para(f"base {b.get('base_ref') or ''}", 200)))

    # Checks Haskap executed (or parsed), newest last; a claim stays a claim.
    checks = [e for e in rows if e.get("event") == "check_ended"
              and isinstance(e.get("provenance"), dict) and e["provenance"]]
    for n, e in list(enumerate(checks, 1))[-CHECKS:]:
        prov = e["provenance"]
        state = str(prov.get("state") or "")
        if state not in ("passed", "failed"):
            continue
        source = str(prov.get("source") or "")
        if source in ("model_claim", "reviewer_claim"):
            status = source
        else:
            status = "haskap_verified" if state == "passed" else "failed"
        counts = prov.get("counts") if isinstance(prov.get("counts"), dict) else {}
        items.append(mk(f"check:{n}", "test_passed" if state == "passed" else "test_failed",
                        status, f"Check {e.get('check')} {state}",
                        f"Check {e.get('check')} {state}"
                        + (f" ({', '.join(f'{k} {v}' for k, v in counts.items())})"
                           if counts else "")
                        + (f": {e.get('detail')}" if e.get("detail") else ""),
                        e.get("ts"), candidate_id=str(e.get("candidate_id") or ""),
                        conditions=_conditions_of(prov)))

    # Measurements, newest MEASUREMENTS of the kinds that say a result.
    direction = ""
    if evaluator.get("metric"):
        direction = f"{evaluator.get('metric')}: {better(str(evaluator.get('direction') or ''))}"
    meas = [e for e in rows if e.get("event") == "measurement"
            and e.get("purpose") in ("baseline", "candidate", "replication", "verification")]
    for e in meas[-MEASUREMENTS:]:
        metrics = e.get("metrics") if isinstance(e.get("metrics"), dict) else {}
        if not metrics:
            continue
        cond = [f"command {e.get('command_id')}", f"commit {str(e.get('commit') or '')[:12]}"]
        if e.get("seed") is not None:
            cond.append(f"seed {e.get('seed')}")
        cond += [f"env {str(e.get('env_sha256') or '')[:12]}",
                 f"protected {str(e.get('protected_sha256') or '')[:12]}",
                 f"exit {e.get('exit_code')}"]
        if direction:
            cond.append(direction)
        raw = str(e.get("raw_ref") or "")
        items.append(mk(f"meas:{e.get('measurement_id')}", "measured_result",
                        "unverified" if e.get("exploratory") else "haskap_measured",
                        f"Measurement ({e.get('purpose')}) of {task}",
                        f"{e.get('purpose')} measurement: "
                        + ", ".join(f"{k} {v:g}" if isinstance(v, int | float) else f"{k} {v}"
                                    for k, v in metrics.items()),
                        e.get("ts"), candidate_id=str(e.get("candidate_id") or ""),
                        conditions=_para("; ".join(cond), 400),
                        artifact=f"rec:{rid}/{raw}" if raw else ""))

    # The selected candidate and the person's decision about it.
    if cid:
        items += _candidate_items(rid, judged, mine, mk, task)

    # Reviews of the selected branch.
    for v in [e for e in rows if e.get("event") == "verdict" and e.get("branch") == branch][-6:]:
        block = v.get("verdict") == "block"
        findings = [str(f) for f in v.get("findings") or []][:6]
        items.append(mk(f"verdict:{v.get('role')}:{v.get('round')}",
                        "known_issue" if block else "plan", "reviewer_claim",
                        f"Review by {v.get('role')}: {v.get('verdict')}",
                        f"{v.get('role')} {v.get('verdict')}: {v.get('reasoning') or ''}"
                        + (f" Findings: {'; '.join(findings)}" if findings else ""),
                        v.get("ts"), n=SPEC_TEXT, candidate_id=str(v.get("candidate_id") or "")))
    gate = next((e for e in reversed(rows) if e.get("event") == "gate"), None)
    if gate:
        fails = [str(f) for f in gate.get("failures") or [] if f != "human_approval"]
        if fails:
            items.append(mk("gate", "known_issue", "haskap_verified", "Gate failures",
                            "Haskap's gate did not pass: " + "; ".join(fails), gate.get("ts")))
    concerns = [e for e in rows if e.get("event") == "coordinator_concern"
                and (not branch or e.get("branch") == branch)]
    for n, c in enumerate(concerns[-4:], 1):
        if not substantive(str(c.get("concern") or ""), MIN_CONCERN_WORDS):
            continue
        items.append(mk(f"concern:{n}", "known_issue", "model_claim", "Coordinator's concern",
                        str(c.get("concern") or ""), c.get("ts"), n=SPEC_TEXT,
                        candidate_id=str(c.get("candidate_id") or "")))
    if mine:
        said = _builder_account(run_dir)
        if substantive(said):
            items.append(mk(f"account:{mine[-1].get('round')}", "model_suggestion", "model_claim",
                            "Builder's account", "Builder's account: " + said,
                            mine[-1].get("ts"), n=ACCOUNT_TEXT,
                            candidate_id=str(mine[-1].get("candidate_id") or "")))

    items += _revision_items(run_dir, mk)
    items += _research_items(run_dir, mk)
    items += _decision_items(run_dir, mk)
    if owner_cid == rid and ptk:
        items += _run_task_items(ptk, mk, start.get("ts"))
    return _capped(items, RUN_CAP), "ok"


# Returns: The candidate item: completed work when approved or published, a failed attempt
#   when rejected, else an unapproved candidate (harness.github.record.approval_state).
def _candidate_items(rid: str, judged: dict, mine: list[dict], mk, task: str) -> list[Item]:
    cid = str(judged.get("candidate_id") or "")
    state, pr = "awaiting_approval", ""
    try:
        from harness.github import record as gh_record

        recs = gh_record.read_publication(rid)
        if recs:
            pub = gh_record.publication_state(recs)
            state = str((pub.get("approval") or {}).get("state") or "awaiting_approval")
            pr = str(pub.get("pr_url") or "")
    except Exception:  # noqa: BLE001 - an unreadable journal approves nothing
        state = "awaiting_approval"
    if state in ("approved", "publishing", "approved_locally"):
        kind, status = "completed_work", "approved"
    elif state == "published":
        kind, status = "completed_work", "published"
    elif state == "rejected":
        kind, status = "failed_attempt", "not_approved"
    else:
        kind, status = "unapproved_candidate", "not_approved"
    commit, tree = str(judged.get("commit") or ""), str(judged.get("tree") or "")
    files = [str(f) for f in ((mine[-1].get("files") or []) if mine else [])][:8]
    artifact = f"pr:{pr}" if pr else f"commit:{commit}" if commit else f"tree:{tree}" if tree else ""
    words = {"approved": "approved by you", "published": "published",
             "not_approved": "rejected by you" if state == "rejected"
             else "changes requested by you" if state == "changes_requested"
             else "not approved"}[status]
    return [mk(f"cand:{cid}", kind, status, f"Candidate {cid} of {task}",
               f"Candidate {cid} of {task}: {words}"
               + (f"; commit {commit[:12]}" if commit else "")
               + (f"; pull request {pr}" if pr else "")
               + (f"; files changed: {', '.join(files)}" if files else ""),
               (mine[-1].get("ts") if mine else ""), candidate_id=cid, artifact=artifact,
               conditions=_para(f"commit {commit[:12]} tree {tree[:12]}", 200)
               if commit or tree else "")]


# Returns: The person's change requests on the run and their answers to a clarification
#   (the revision journal, harness.record.revision).
def _revision_items(run_dir: Path, mk) -> list[Item]:
    out = []
    rows = _jsonl(Path(run_dir) / "revision.jsonl",
                  (b'"revision_requested"', b'"revision_clarified"'))
    by_request: dict[str, int] = {}
    for r in rows:
        ev = r.get("event")
        rq = str(r.get("request_id") or "")
        if ev == "revision_requested" and str(r.get("feedback") or "").strip():
            n = int(r.get("revision") or 2) if str(r.get("revision") or "").isdigit() else 2
            by_request[rq] = n
            out.append(mk(f"rev{n}:feedback", "user_feedback", "user_said",
                          "Your change request", str(r.get("feedback")), r.get("ts")))
        elif ev == "revision_clarified" and str(r.get("answer") or "").strip():
            n = by_request.get(rq, 0)
            k = sum(1 for it in out if it.key.startswith(f"r:{Path(run_dir).name}:rev{n}:clar")) + 1
            out.append(mk(f"rev{n}:clar{k}", "user_feedback", "user_said",
                          "Your answer about the change", str(r.get("answer")), r.get("ts")))
    return out


# Returns: The research findings of the run's writers (research.jsonl "finding" rows; an
#   independent agent's own research is not read): a finding when it rests on a source and
#   its uncertainty is not high, else a hypothesis; never verified by Haskap.
def _research_items(run_dir: Path, mk) -> list[Item]:
    rows = _jsonl(Path(run_dir) / "research.jsonl", (b'"finding"', b'"source"'))
    urls = {str(r.get("id")): str(r.get("final_url") or r.get("requested_url") or "")
            for r in rows if r.get("kind") == "source"}
    out = []
    n = 0
    for r in rows:
        if r.get("kind") != "finding" or r.get("independent"):
            continue
        n += 1
        ids = [str(x) for x in r.get("source_ids") or []]
        high = str(r.get("uncertainty") or "").strip().lower().startswith("high")
        kind = "research_finding" if ids and not high else "research_hypothesis"
        first = _URL_USER.sub(r"\1", next((urls[i] for i in ids if urls.get(i)), ""))
        alts = [str(a) for a in r.get("alternatives") or []][:3]
        out.append(mk(f"find:{n}", kind, "unverified", "Research finding",
                      f"{r.get('question') or ''}: {r.get('finding') or ''}"
                      + (f" Alternatives: {'; '.join(alts)}" if alts else ""),
                      r.get("at"),
                      conditions=_para(f"sources {', '.join(ids) or 'none'}; uncertainty "
                                       f"{r.get('uncertainty') or 'not stated'}", 300),
                      artifact=f"url:{redact(first)}" if first else ""))
    return out[-8:]


# Returns: The loop state's decisions (newest version, harness.loop.state): Haskap's own are
#   checked by Haskap, any other an agent's account.
def _decision_items(run_dir: Path, mk) -> list[Item]:
    if not (Path(run_dir) / "state" / "index.jsonl").is_file():
        return []
    try:
        from harness.loop import state as loop_state

        doc = loop_state.latest(Path(run_dir)) or {}
    except Exception:  # noqa: BLE001 - a state that does not verify gives no decisions
        return []
    out = []
    for d in (doc.get("decisions") or [])[-6:]:
        if not isinstance(d, dict) or not d.get("id"):
            continue
        out.append(mk(f"dec:{d['id']}", "plan",
                      "haskap_verified" if d.get("by") == "haskap" else "model_claim",
                      "Loop decision", f"{d.get('what') or ''}"
                      + (f" (why: {d.get('why')})" if d.get("why") else ""), doc.get("updated", "")))
    return out


# Returns: The task of a run that is its own conversation: its problem and
#   criteria, confirmed by the person who started the run.
def _run_task_items(ptk: dict, mk, ts) -> list[Item]:
    tid = str(ptk.get("id") or "")
    out = [mk("tk:problem", "goal", "user_confirmed", f"Problem of task {tid}",
              str(ptk.get("problem") or ""), ts)]
    out += [mk(f"tk:ac{i}", "acceptance_criterion", "user_confirmed", f"AC{i} of task {tid}",
               f"AC{i}: {c}", ts) for i, c in enumerate(ptk.get("acceptance_criteria") or [], 1)]
    out += [mk(f"tk:c{i}", "constraint", "user_confirmed", f"Constraint C{i} of task {tid}",
               f"C{i}: {c}", ts) for i, c in enumerate(ptk.get("constraints") or [], 1)]
    return [it for it in out if it.text]


# ------------------------------------------------------------------ ownership

# Returns: {run id: owner conversation id} by the sidebar's rule
#   (harness.ui.conversation_list.listing): every run is its own entry. Left out: a run an
#   unsupported version made, a run refused at its start, and a run deleted permanently
#   (gone): never resurrected.
def owners_of(facts: dict[str, dict], gone: set[str]) -> dict[str, str]:
    return {rid: rid for rid, f in facts.items()
            if not f.get("unsupported") and not f.get("refused") and rid not in gone}


# Returns: {run id: {"root", "owner", "parent", "started", "ticket" (resolved), "dir"}} for
#   every run of roots ([(label, path)], the live one first wins) that is listed (owners_of),
#   read now from the run logs.
def owners(tickets_root: Path, roots) -> dict[str, dict]:
    from harness.record import conversation_trash, run_dirs
    from harness.ui import conversation_list

    facts: dict[str, dict] = {}
    where: dict[str, tuple[str, Path]] = {}
    for label, d in run_dirs.run_dirs(list(roots)):
        f = conversation_list.run_facts(d)
        if f.get("start"):
            facts[d.name] = f
            where[d.name] = (label, d)
    own = owners_of(facts, conversation_trash.deleted_ids(Path(tickets_root)))
    return {rid: {"root": where[rid][0], "owner": cid, "dir": where[rid][1],
                  "parent": facts[rid].get("revision_of") or facts[rid].get("resumed_from") or "",
                  "started": facts[rid].get("started") or "",
                  "ticket": resolved(str(facts[rid].get("ticket_path") or ""))}
            for rid, cid in own.items()}
