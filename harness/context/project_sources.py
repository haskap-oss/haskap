# harness/context/project_sources.py
# Purpose: Turns one conversation's or one run's records into project context items: short, redacted, source-linked facts with their kind and verification status.
# Used by: harness.context.project_index, harness.context.project_context.
# The unit of project context is an Item: one fact (a person's instruction, a confirmed
# acceptance criterion, a measured result, a reviewer's account, ...) with where it comes
# from (conversation, message, run, candidate, ticket version, artifact) and how far it is
# verified (STATUSES, LABELS). Items are read from Haskap's own records only: no model, no
# network and no git. A session is read from its file (harness.decide.spec_session.parse)
# and the ticket files it names; a run from its audit log (only the wanted events, by a
# substring prefilter), its revision journal, its research findings, its loop state
# decisions, its builder's account and its publication journal. Never read: billing
# records, request and proxy logs, authorisations, continuation and heartbeat records,
# hooks, SDK conversation state, protected loop inputs, worktrees, attachment originals and
# page text, and a session's planner and operation records.
# Every text passes through redact() (secret shapes, known secret values, credential
# assignments, the user part of URLs); an item whose text is empty after it is dropped.
# Status rules (no model decides them): a ticket version a run started from is confirmed by
# the person (starting a run accepts it); anything else Haskap wrote is proposed or
# an agent's account; a reviewer's account is never a verified result; a candidate is
# completed work only when it was approved or published. Supersession (Item.supersedes) is
# deterministic: a newer ticket version replaces the older one, and a later candidate's
# criterion evidence replaces an earlier candidate's (in the run and in the run it revises).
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
from datetime import UTC, datetime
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

# A person's message that states a decision (kind user_decision; the status stays user_said).
DECISION_CUE = re.compile(
    r"\b(?:we|i) (?:decided|chose|agreed)\b|\bfrom now on\b"
    r"|\b(?:always|never) (?:use|do|call|write)\b"
    r"|\b(?:use|keep|go with|switch to|stick with) \S+.* (?:instead of|rather than)\b"
    r"|\bdo not use\b|\bdon't use\b|\bstop using\b|\bmust (?:always|not|never)\b"
    r"|\bthe (?:interface|api|format|contract) (?:is|must be)\b", re.IGNORECASE)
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
SESSION_CAP = 80
RUN_CAP = 40
MEASUREMENTS = 10
CHECKS = 6
# The most of a ticket file or an audit log line that is read.
_TICKET_BYTES = 512 * 1024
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


# Returns: An ISO UTC time for a file's modification time, "" when it cannot be read.
def _mtime_iso(path: Path) -> str:
    try:
        return datetime.fromtimestamp(os.stat(path).st_mtime, UTC).isoformat(timespec="seconds")
    except OSError:
        return ""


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


# ------------------------------------------------------------------ sessions


# Returns: The resolved ticket paths a session's header names (current first).
def session_tickets(head: dict | None) -> list[str]:
    head = head or {}
    paths = [head.get("ticket_path")] + [v.get("path") for v in head.get("ticket_versions") or []
                                         if isinstance(v, dict)]
    return [resolved(str(p)) for p in paths if p]


# Reads a ticket file: (ticket, notes, "name@sha12", mtime iso) or None when it cannot be read
#   or parsed (harness.decide.ticket_doc.parse).
def _ticket(path: str):
    from harness.decide import ticket_doc

    p = Path(resolved(path))
    try:
        with open(p, "rb") as fh:
            raw = fh.read(_TICKET_BYTES)
        ticket, notes = ticket_doc.parse(raw.decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001 - a ticket that does not read gives no items
        return None
    return ticket, notes, f"{p.name}@{hashlib.sha256(raw).hexdigest()[:12]}", _mtime_iso(p)


# Returns: The items of one ticket version (locators problem, dod, ac<n>, c<n>, protected,
#   lim<n>, evaluator under s:<sid>:tk<v>:).
def _ticket_items(sid: str, version: int, path: str, *, confirmed: bool, repo: str,
                  ts: str = "") -> list[Item]:
    got = _ticket(path)
    if got is None:
        return []
    t, _notes, ref, mtime = got
    status = "user_confirmed" if confirmed else "proposed"
    when = ts or mtime
    base = f"s:{sid}:tk{version}:"
    tid = t.id

    # One item of this version.
    def mk(loc: str, kind: str, title: str, text: str, conditions: str = "") -> Item:
        return Item(key=base + loc, conversation_id=sid, source=f"session:{sid}", kind=kind,
                    status=status, title=_title(f"{title} of task {tid} v{version}"),
                    text=_para(text), ts=when, ticket=ref, repo=repo, conditions=conditions)

    out = [mk("problem", "goal", "Problem", t.problem)]
    if t.definition_of_done.strip():
        out.append(mk("dod", "requirement", "Definition of done", t.definition_of_done))
    out += [mk(f"ac{i}", "acceptance_criterion", f"AC{i}", f"AC{i}: {c}")
            for i, c in enumerate(t.acceptance_criteria, 1)]
    out += [mk(f"c{i}", "constraint", f"Constraint C{i}", f"C{i}: {c}")
            for i, c in enumerate(t.constraints, 1)]
    if t.protected_files:
        out.append(mk("protected", "constraint", "Protected files",
                      "Protected inputs (never changed): " + ", ".join(t.protected_files)))
    out += [mk(f"lim{i}", "constraint", f"Limitation {i}", c)
            for i, c in enumerate(t.limitations, 1)]
    if t.evaluator is not None:
        ev = t.evaluator
        out.append(mk("evaluator", "plan", "Evaluator",
                      f"Evaluator: command {ev.command}, metric {ev.metric}, "
                      f"{better(ev.direction)}, repeats {ev.repeats}",
                      conditions=_para(f"metric {ev.metric}, {better(ev.direction)}", 300)))
    return out


# Returns: The person's message texts whose kind is feedback: a message right after
#   Haskap's note that they asked to change the task or a candidate.
def _feedback_turns(session) -> set[int]:
    from harness.decide import spec_session

    out = set()
    for i, t in enumerate(session.turns):
        if spec_session.turn_kind(t) in ("change", "candidate_changes"):
            j = i + 1
            if j < len(session.turns) and session.turns[j].who == "human":
                out.add(j)
    return out


# Extracts a conversation's items (module description): its opening request, each of the
#   person's current messages (edited-away versions are not read), Haskap's
#   replies (its account, never a decision), each ticket version, the proposed setup, the
#   web sources its answers cited, the attachments named on messages (names only) and the
#   answers to a clarification.
# Inputs: run_tickets holds the resolved ticket paths runs started from (confirmation).
# Returns: (items, state): state "ok", "missing", "unsupported" (another format version) or
#   "damaged" (a file that does not read); no items unless "ok".
def extract_session(tickets_root: Path, sid: str, *,
                    run_tickets: set[str] | frozenset[str] | None = None) -> tuple[list[Item], str]:
    from harness.decide import spec_session

    try:
        path = spec_session.path_for(tickets_root, sid)
        text = path.read_text(encoding="utf-8", errors="replace")
    except spec_session.SessionError:
        return [], "damaged"
    except OSError:
        return [], "missing"
    try:
        s = spec_session.parse(text, session_id=sid)
    except spec_session.UnsupportedSession:
        return [], "unsupported"
    except (spec_session.SessionError, ValueError, TypeError):
        return [], "damaged"
    run_tickets = set(run_tickets or ())
    repo = repo_label(s.repo_path)
    src = f"session:{sid}"
    first: list[Item] = []
    people: list[Item] = []
    replies: list[Item] = []

    # One item of this session.
    def mk(loc: str, kind: str, status: str, title: str, text: str, ts: str, *, n: int = TEXT_MAX,
           **kw) -> Item:
        return Item(key=f"s:{sid}:{loc}", conversation_id=sid, source=src, kind=kind,
                    status=status, title=_title(title), text=_para(text, n), ts=ts, repo=repo, **kw)

    humans = [(i, t) for i, t in enumerate(s.turns) if t.who == "human"]
    opening = humans[0] if humans else None
    if s.objective.strip():
        first.append(mk("goal", "goal", "user_said", "Opening request", s.objective,
                        opening[1].ts if opening else s.created,
                        message_id=spec_session.message_id(opening[1], opening[0])
                        if opening else ""))
    answers = {" ".join(str(x.get("answer") or "").split())
               for x in (s.clarification or {}).get("exchanges") or [] if isinstance(x, dict)}
    feedback = _feedback_turns(s)
    last = len(s.turns) - 1
    for i, t in humans:
        if opening and i == opening[0] and " ".join(t.text.split()) == " ".join(s.objective.split()):
            continue
        if " ".join(t.text.split()) in answers:
            continue
        mid = spec_session.message_id(t, i)
        kind = ("user_decision" if DECISION_CUE.search(t.text)
                else "user_feedback" if i in feedback
                # The person's question nobody has answered yet.
                else "open_question" if i == last and "?" in t.text
                else "user_instruction")
        people.append(mk(f"m:{mid}", kind, "user_said", "Your message", t.text, t.ts,
                         message_id=mid))
    for i, t in enumerate(s.turns):
        if t.who != "spec":
            continue
        # An open question is Haskap's last question, still waiting for the person;
        # any other reply is kept only when it says something (a claim, a finding, a plan).
        ask = i == last and s.awaiting_human and "?" in t.text
        if not ask and not substantive(t.text):
            continue
        replies.append(mk(f"t{i}", "open_question" if ask else "model_suggestion", "model_claim",
                          "Haskap's question" if ask else "Haskap's reply",
                          t.text, t.ts, n=SPEC_TEXT, message_id=f"t{i}"))

    # Ticket versions, oldest first; the current one is the next number.
    tickets: list[Item] = []
    versions = sorted((v for v in s.ticket_versions if isinstance(v, dict) and v.get("path")),
                      key=lambda v: int(v.get("version") or 0))
    chain: list[tuple[int, str, str]] = []
    for v in versions:
        p = str(v["path"])
        if v.get("withdrawn") and resolved(p) not in run_tickets:
            continue  # withdrawn with the message it answered: never accepted
        chain.append((int(v.get("version") or 0), p, ""))
    if s.ticket_path:
        chain.append((spec_session.version_number(s), s.ticket_path, ""))
    previous: list[Item] = []
    for version, p, ts in chain:
        mine = _ticket_items(sid, version, p, confirmed=resolved(p) in run_tickets, repo=repo,
                             ts=ts)
        if previous and mine:
            old = {it.key.rsplit(":", 1)[1]: it.key for it in previous}
            matched = set()
            linked = []
            for it in mine:
                loc = it.key.rsplit(":", 1)[1]
                if loc in old:
                    matched.add(loc)
                    linked.append(Item(**{**asdict(it), "supersedes": (old[loc],)}))
                else:
                    linked.append(it)
            # The newer problem replaces every item of the older version it has no match for.
            rest = tuple(k for loc, k in old.items() if loc not in matched)
            linked = [Item(**{**asdict(it), "supersedes": it.supersedes + rest})
                      if it.key.endswith(":problem") else it for it in linked]
            mine = linked
        if mine:
            previous = mine
        tickets += mine
    # The current version first: when the cap cuts, the oldest versions go.
    tickets = sorted(tickets, key=lambda it: -int(re.search(r":tk(\d+):", it.key).group(1)))

    extra: list[Item] = []
    rec = s.recommendation if isinstance(s.recommendation, dict) else {}
    words = "; ".join(f"{k}: {v}" for k, v in rec.items()
                      if isinstance(v, str | int | float) and not isinstance(v, bool) and v != "")
    if words:
        extra.append(mk("setup", "plan", "proposed", "Proposed setup", words, s.updated))
    for n, w in enumerate(s.web_sources, 1):
        url = _URL_USER.sub(r"\1", str(w.get("url") or ""))
        extra.append(mk(f"web{n}", "artifact_ref", "unverified", "Web page Haskap cited",
                        f"{w.get('title') or url} ({url}); untrusted web page"
                        + (f"; found by searching: {w.get('query')}" if w.get("query") else ""),
                        s.updated, artifact=f"url:{redact(url)}"))
    extra += _attachment_items(tickets_root, s, mk)
    for n, x in enumerate((s.clarification or {}).get("exchanges") or [], 1):
        if isinstance(x, dict) and str(x.get("answer") or "").strip():
            extra.append(mk(f"clar{n}", "user_feedback", "user_said", "Your answer",
                            f"Asked: {x.get('question') or ''} Answered: {x.get('answer')}",
                            s.updated))
    people.reverse()
    replies.reverse()
    return _capped(first + tickets + people + extra + replies, SESSION_CAP), "ok"


# Returns: The artifact_ref items of the attachments named on the person's messages that are
#   bound to this conversation: name, kind and page count (their page text is never read).
def _attachment_items(tickets_root: Path, s, mk) -> list[Item]:
    from harness.decide import attachments

    out = []
    seen: set[str] = set()
    for t in s.turns:
        if t.who != "human":
            continue
        for att in t.attachments:
            if att in seen or not attachments.ID.fullmatch(att):
                continue
            seen.add(att)
            try:
                rec = attachments.load(tickets_root, att)
            except Exception:  # noqa: BLE001 - an attachment that does not read is not named
                rec = None
            if not isinstance(rec, dict) or rec.get("session_id") != s.session_id:
                continue
            out.append(mk(f"att:{att}", "artifact_ref", "user_said", "File you attached",
                          f"{rec.get('name') or att} ({str(rec.get('kind') or '').upper()}, "
                          f"{int(rec.get('page_count') or 0)} page(s))", t.ts,
                          artifact=f"att:{att}"))
    return out


# ------------------------------------------------------------------ runs

# The audit events a run's items are made from (prefilter: the quoted name on the line).
_RUN_EVENTS = ("run_start", "run_end", "run_failed", "ticket_outcome", "completeness", "build",
               "check_ended", "measurement", "candidate_selected", "verdict", "gate",
               "coordinator_concern", "plan", "working_copy", "scrub_verified",
               "candidate_taken_up", "revision_started", "spec_start", "escalated")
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
#   loop decisions. A run that is its own conversation (no session) also gives its task.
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
    start = next((e for e in rows if e.get("event") in ("run_start", "spec_start")), None)
    if start is None:
        return [], "missing" if not rows else "unsupported"
    if start.get("event") != "run_start" or start.get("schema_version", SCHEMA) != SCHEMA:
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


# Returns: The task of a run that is its own conversation (no session): its problem and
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
#   (harness.ui.conversation_list.listing): the conversation harness.ui.run_naming names when
#   that session is listed (heads), else the run itself. Left out: a conversation turn's
#   record (spec_turn_of), a run an unsupported version made, a run refused at its start,
#   and a run whose session or owner was deleted permanently (gone): never resurrected.
def owners_of(facts: dict[str, dict], heads: dict[str, dict], gone: set[str]) -> dict[str, str]:
    from harness.ui import run_naming

    names = run_naming.name_runs(facts, heads)
    out: dict[str, str] = {}
    for rid, f in facts.items():
        if f.get("spec_turn_of") or f.get("unsupported") or f.get("refused"):
            continue
        cid = (names.get(rid) or {}).get("conversation_id") or ""
        if f.get("session_id") in gone or (cid and cid in gone) or rid in gone:
            continue
        out[rid] = cid if cid in heads else rid
    return out


# Returns: {run id: {"root", "owner", "session_id", "parent", "started", "ticket" (resolved),
#   "dir"}} for every run of roots ([(label, path)], the live one first wins) that belongs to
#   a conversation (owners_of), read now from the run logs and session header lines.
def owners(tickets_root: Path, roots) -> dict[str, dict]:
    from harness.decide import conversation_trash
    from harness.record import run_dirs
    from harness.ui import conversation_list

    facts: dict[str, dict] = {}
    where: dict[str, tuple[str, Path]] = {}
    for label, d in run_dirs.run_dirs(list(roots)):
        f = conversation_list.run_facts(d)
        if f.get("start"):
            facts[d.name] = f
            where[d.name] = (label, d)
    heads = conversation_list.session_heads(Path(tickets_root))
    own = owners_of(facts, heads, conversation_trash.deleted_ids(Path(tickets_root)))
    return {rid: {"root": where[rid][0], "owner": cid, "dir": where[rid][1],
                  "session_id": facts[rid].get("session_id") or "",
                  "parent": facts[rid].get("revision_of") or facts[rid].get("resumed_from") or "",
                  "started": facts[rid].get("started") or "",
                  "ticket": resolved(str(facts[rid].get("ticket_path") or ""))}
            for rid, cid in own.items()}
