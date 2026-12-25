# harness/context/project_sources.py
# Purpose: Turns one host run's records into project context items: short, redacted, source-linked facts with their kind and verification status.
# Used by: harness.context.project_index, harness.context.project_context.
# The unit of project context is an Item: one fact (a person's decision, a confirmed goal or
# "done when", a check Haskap ran, a reviewer's account, what a step made, ...) with where it
# comes from (conversation, run, candidate, artifact) and how far it is verified (STATUSES,
# LABELS). Items are read from Haskap's own records only: no model, no network and no git. A
# run is a LangGraph host run (harness.host) of a conversation with Haskap: it is read from its
# audit log (only the wanted events, by a substring prefilter), how it was started
# (host/run.json), the workflow as run (host/workflow.json), where it stopped
# (host/status.json), its latest checked change (host/candidates/<id>/checks.json) and this
# window's record of its start and of the reasons the person typed with a decision
# (<host runs>/.ui/<run id>/started.json, decisions.jsonl). Which conversation a run belongs to
# is the conversation's own record of the runs its plan started (planner_runs). Never read:
# billing records, request and proxy logs, keys and grants, searches and pages fetched, the
# content of outputs, a step's working copy and page text.
# Every text passes through redact() (secret shapes, known secret values, credential
# assignments, the user part of URLs); an item whose text is empty after it is dropped.
# Status rules (no model decides them): what an agent wrote is its account; a reviewer's
# account (the review by another model family) is never a verified result; what a step made is
# not verified; a result is completed work only when it was approved (by the person, or the
# approval mode they set) or published. Supersession (Item.supersedes) is deterministic: a
# later run's task items (goal, "done when", when to stop, the steps) replace those of the
# conversation's earlier runs.
# A record this version cannot read yields no items and a source state ("unsupported",
# "missing"), never a converted record. Records of the deleted loop engine are not read.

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
# Chinese, Japanese, Korean or Hindi are kept. 4: host runs are read (the loop engine's records
# no longer are).
EXTRACTOR = 4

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
# The fewest words of an agent's own account (a step's closing words) that make it an item; any
# item needs at least MIN_ITEM_WORDS.
MIN_ACCOUNT_WORDS = 6
MIN_ITEM_WORDS = 2
# A chatter-led reply longer than this is kept (it says more than the courtesy).
_CHATTER_WORDS = 25
TITLE_MAX = 120
TEXT_MAX = 1600
SPEC_TEXT = 600
ACCOUNT_TEXT = 400
RUN_CAP = 40
_LINE_BYTES = 2 * 1024 * 1024


# One fact of a project's records with its provenance (see the module description).
# key is stable across rebuilds and restarts ("r:<run id>:<locator>");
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

    # Sign-in code redaction only on a line about signing in.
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


# ------------------------------------------------------------------ host runs

# Where this window keeps what it knows of a run's start, beside the run folders
# (harness.ui.host_runs UI_DIR): started.json (the conversation and plan it was started from)
# and decisions.jsonl (the reason the person typed with a decision).
UI_DIR = ".ui"
HOST = "host"
# The audit events a run's items are made from (prefilter: the quoted name on the line).
_RUN_EVENTS = ("run_start", "host_step", "host_paused", "host_ended", "host_result_check",
               "host_step_moved", "host_applied", "host_published", "adapter_finished",
               "adapter_question", "adapter_steering", "verdict")
_WANTED = tuple(f'"{e}"'.encode() for e in _RUN_EVENTS)
# The steps that make things; the rest are Haskap's checks, the person's decision and ends.
_MAKERS = ("entry", "agent", "extracted")
# How a host run's ending is said (harness.record.events.LoopOutcomeKind).
_END_WORDS = {"completed": "finished", "negative_result": "ended with a negative result",
              "target_unmet": "ended without what was asked for",
              "resources_exhausted": "stopped at its spending limit",
              "external_blocker": "could not go on",
              "storage_limit_reached": "stopped at the storage limit"}
# Haskap's general checks of a result (host_result_check), in words.
_CHECK_WORDS = {"review": "Review by another model family", "quotes": "Quotation check",
                "findings": "Scanner findings", "measure": "Measured again"}
_CHECK_STATUS = {"passed": "passed", "failed": "did not pass", "blocked": "blocked by the reviewer",
                 "not_reviewed": "not reviewed (no model of another family was connected)"}
# The most outputs of one step an item names.
STEP_OUTPUTS = 8
# The lines of an audit log read for its run_start (the first record a host run writes).
_START_LINES = 50
# The words a plan's step task gives the plan's "done when" (harness.haskap_agents.planner
# plan_to_workflow).
_DONE = re.compile(r"(?:^|\n\n)A finished result shows: (.+?)(?:\n\n|$)", re.DOTALL)
# What a conversation with Haskap's record holds of its runs, by file: (signature, id, run ids);
# a record is read whole up to PLANNER_BYTES (its messages make it long).
PLANNER_BYTES = 64 * 1024 * 1024
_PLANNERS: dict[str, tuple[str, str, list[str]]] = {}


# Returns: The JSON object at path, {} when it is missing, over limit bytes, a link or not an
#   object.
def _json_file(path: Path, limit: int = _LINE_BYTES) -> dict:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
            return {}
        v = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}
    return v if isinstance(v, dict) else {}


# Returns: The folder where this window keeps run_dir's start and the person's decisions.
def ui_dir(run_dir: Path) -> Path:
    run_dir = Path(run_dir)
    return run_dir.parent / UI_DIR / run_dir.name


# Returns: True when run_dir is a host run's folder (its host/run.json or host/workflow.json),
#   as harness.host.runs.describe tells one.
def is_host_run(run_dir: Path) -> bool:
    host = Path(run_dir) / HOST
    return (host / "run.json").is_file() or (host / "workflow.json").is_file()


# Returns: The files a host run's items are read from: its audit log, how it was started
#   (host/run.json), the workflow as run, where it stopped (host/status.json), its latest
#   checked change (host/candidate.json, written with that change's checks.json), and this
#   window's started.json and decisions.jsonl.
def run_files(run_dir: Path) -> list[Path]:
    run_dir = Path(run_dir)
    host, ui = run_dir / HOST, ui_dir(run_dir)
    return [run_dir / "audit.jsonl", host / "run.json", host / "workflow.json",
            host / "status.json", host / "candidate.json", ui / "started.json",
            ui / "decisions.jsonl"]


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


# Returns: The run_start record among the first lines of an audit log, or None.
def _first_start(audit: Path) -> dict | None:
    try:
        fh = open(audit, "rb")  # noqa: SIM115 - closed below
    except OSError:
        return None
    with fh:
        for n, raw in enumerate(fh):
            if n >= _START_LINES:
                break
            if b'"run_start"' not in raw or len(raw) > _LINE_BYTES:
                continue
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get("event") == "run_start":
                return e
    return None


# Returns: What a host run's records say it is, for discovery: {"start" (its run_start is
#   recorded), "goal", "started", "conversation" (the conversation with Haskap whose plan
#   started it, from started.json), "purpose" (what Haskap started it for in the background,
#   "" for a run the person started), "unsupported" (its run_start records another
#   schema_version)}; {} for a folder that is not a host run.
def run_facts(run_dir: Path) -> dict:
    from harness.record.events import SCHEMA

    run_dir = Path(run_dir)
    if not is_host_run(run_dir):
        return {}
    start = _first_start(run_dir / "audit.jsonl")
    if start is None:
        return {"start": False}
    settings = _json_file(run_dir / HOST / "run.json")
    started = _json_file(ui_dir(run_dir) / "started.json")
    plan = started.get("plan") if isinstance(started.get("plan"), dict) else {}
    return {"start": True, "goal": str(settings.get("goal") or start.get("objective") or ""),
            "started": str(settings.get("started") or start.get("ts") or ""),
            "conversation": str(plan.get("conversation") or ""),
            "purpose": str(started.get("purpose") or ""),
            "unsupported": start.get("schema_version", SCHEMA) != SCHEMA}


# Returns: {run id: conversation id} of the runs each conversation with Haskap records as
#   started from its plan (its record's "runs", harness.haskap_agents.planner.record_run);
#   each record is read again only when its file changed. folder is where those records are
#   (harness.haskap_agents.conversation.store: <config>/haskap-agents, by default).
def planner_runs(folder: Path | None = None) -> dict[str, str]:
    if folder is None:
        from harness.runtime import private_json

        folder = private_json.config_dir() / "haskap-agents"
    try:
        files = sorted(Path(folder).glob("planner-*.json"))
    except OSError:
        return {}
    out: dict[str, str] = {}
    for f in files:
        sig = file_sig(f)
        with _CACHE_LOCK:
            hit = _PLANNERS.get(str(f))
        if hit is None or hit[0] != sig:
            doc = _json_file(f, PLANNER_BYTES)
            runs = [str(r["run_id"]) for r in doc.get("runs") or []
                    if isinstance(r, dict) and r.get("run_id")] \
                if doc.get("kind") == "planner" else []
            hit = (sig, str(doc.get("id") or f.stem), runs)
            with _CACHE_LOCK:
                _PLANNERS[str(f)] = hit
        for rid in hit[2]:
            out.setdefault(rid, hit[1])
    return out


# Returns: The text of a step's task after "A finished result shows:", split into the plan's
#   "done when" (planner.plan_to_workflow joins them with "; "); [] when it has none.
def _done_when(task: str) -> list[str]:
    m = _DONE.search(str(task or ""))
    return [p.strip() for p in m.group(1).split("; ") if p.strip()] if m else []


# Returns: The latest checked change of a host run: its checks.json (host/candidates/<id>/),
#   {} when it has none.
def _latest_checks(host: Path) -> dict:
    best: tuple[float, dict] | None = None
    try:
        found = sorted((host / "candidates").glob("*/checks.json"))
    except OSError:
        return {}
    for f in found:
        doc = _json_file(f)
        if not doc:
            continue
        try:
            key = float(doc.get("checked_at") or 0) + f.stat().st_mtime / 1e12
        except (OSError, TypeError, ValueError):
            continue
        if best is None or key >= best[0]:
            best = (key, doc)
    return best[1] if best else {}


# Returns: One finding of a result check as a short line ("rule: x, file: y").
def _finding(i) -> str:
    if not isinstance(i, dict):
        return str(i)[:200]
    return ", ".join(f"{k} {v}" for k, v in i.items() if v)[:200]


# Extracts a host run's items (module description): its outcome; the task its plan gave it
#   (goal, what a finished result shows, when to stop, the steps), confirmed by the person who
#   started it; the person's decisions with the reason they typed, their answers to a step's
#   questions and their notes to a running step; the result's approval and publication;
#   Haskap's checks (of each result, of a code change: its tests and the gate), the reviews of
#   a change; what each step made, a step that failed, a step moved to another model, and a
#   step's own closing words.
# Inputs: owner_cid is the conversation the run belongs to (owners_of()); earlier are the ids
#   of that conversation's runs started before it, whose task items this run's replace.
# Returns: (items, state): "ok", "missing" (no audit log, or no run_start) or "unsupported"
#   (another schema version, or not a host run); no items unless "ok".
def extract_run(run_dir: Path, owner_cid: str, earlier: tuple[str, ...] | list[str] = ()
                ) -> tuple[list[Item], str]:
    from harness.host import deliverables
    from harness.record.events import SCHEMA

    run_dir = Path(run_dir)
    rid = run_dir.name
    if not (run_dir / "audit.jsonl").is_file():
        return [], "missing"
    if not is_host_run(run_dir):
        return [], "unsupported"
    rows = _jsonl(run_dir / "audit.jsonl", _WANTED)
    start = next((e for e in rows if e.get("event") == "run_start"), None)
    if start is None:
        return [], "missing" if not rows else "unsupported"
    if start.get("schema_version", SCHEMA) != SCHEMA:
        return [], "unsupported"
    host = run_dir / HOST
    settings = _json_file(host / "run.json")
    wf = _json_file(host / "workflow.json")
    status = _json_file(host / "status.json")
    started = _json_file(ui_dir(run_dir) / "started.json")
    goal = str(settings.get("goal") or start.get("objective") or wf.get("name") or "")
    name = " ".join(str(wf.get("name") or goal).split())
    task = f'"{name[:77].rstrip()}..."' if len(name) > 80 else f'"{name}"' if name else "the task"
    src = f"run:{rid}"
    where = str(settings.get("repo") or "")
    repo = repo_label(where) if where and started.get("works_on", "project") in ("project", "empty") \
        and not Path(where).is_relative_to(run_dir.parent) else ""
    nodes = {str(n.get("id")): n for n in wf.get("nodes") or [] if isinstance(n, dict)}

    # The words a step is called by: its label, else its id.
    def label(nid: str) -> str:
        return str((nodes.get(nid) or {}).get("label") or nid)

    # One item of this run.
    def mk(loc: str, kind: str, status: str, title: str, text: str, ts, *, n: int = TEXT_MAX,
           **kw) -> Item:
        return Item(key=f"r:{rid}:{loc}", conversation_id=owner_cid, source=src, kind=kind,
                    status=status, title=_title(title), text=_para(text, n), ts=str(ts or ""),
                    run_id=rid, repo=repo, **kw)

    def of(event: str) -> list[dict]:
        return [e for e in rows if e.get("event") == event]

    steps = of("host_step")
    person = [e for e in steps if e.get("node_type") == "person"]
    ended = (of("host_ended") or [None])[-1]
    items: list[Item] = []

    # The outcome.
    words = f"Run {rid} of {task}: {goal.rstrip('. ')}"
    if ended:
        kind = str(ended.get("kind") or "")
        words += f". Outcome: {_END_WORDS.get(kind, kind)}"
        if kind != "completed" and ended.get("detail"):
            words += f": {ended.get('detail')}"
    elif status.get("status") == "waiting":
        words += f". Waiting for your decision at {label(str(status.get('node') or ''))}"
    elif status.get("status") == "paused":
        words += f". Paused ({status.get('reason') or 'by you'})"
    else:
        words += ". Not finished when recorded"
    items.append(mk("summary", "run_summary", "haskap_verified", f"Run outcome of {task}",
                    words, (ended or (of("host_paused") or [start])[-1]).get("ts")))

    # The result's approval and publication.
    checks = _latest_checks(host)
    items += _result_items(rid, task, person, of("host_applied"), of("host_published"),
                           status, checks, mk, nodes)
    # The person's own words: decisions, answers to a step's questions, notes to a step.
    items += _person_items(run_dir, task, person, rows, mk, label)

    # The task its plan gave it, confirmed by the person who started it; it replaces the task
    # items of the conversation's earlier runs.
    def sup(loc: str) -> tuple[str, ...]:
        return tuple(f"r:{e}:{loc}" for e in earlier if e and e != rid)
    ts0 = start.get("ts")
    desc = str(wf.get("description") or goal)
    items.append(mk("tk:goal", "goal", "user_confirmed", f"Goal of {task}", desc, ts0,
                    supersedes=sup("tk:goal")))
    makers = [n for n in deliverables.order(wf) if n in nodes]
    done = next((d for d in (_done_when((nodes[n] or {}).get("task")) for n in makers) if d), [])
    for i, c in enumerate(done, 1):
        items.append(mk(f"tk:ac{i}", "acceptance_criterion", "user_confirmed",
                        f"What a finished result of {task} shows ({i})", c, ts0,
                        supersedes=sup(f"tk:ac{i}")))
    kills = [str(k) for n in nodes.values() if n.get("type") == "check"
             for k in n.get("kill_criteria") or [] if str(k).strip()]
    for i, c in enumerate(dict.fromkeys(kills), 1):
        items.append(mk(f"tk:c{i}", "constraint", "user_confirmed", f"When {task} stops ({i})",
                        f"Stop if: {c}", ts0, supersedes=sup(f"tk:c{i}")))
    if makers:
        plan = "; ".join(
            f"{k}. {label(n)}" + (f" ({nodes[n].get('entry') or nodes[n].get('agent')})"
                                  if nodes[n].get("entry") or nodes[n].get("agent") else "")
            for k, n in enumerate(makers, 1))
        items.append(mk("tk:plan", "plan", "user_confirmed", f"Steps of {task}",
                        f"Steps of {task}: {plan}", ts0, supersedes=sup("tk:plan")))

    items += _check_items(rid, task, rows, steps, checks, mk, label, nodes)
    items += _step_items(rid, task, steps, of("adapter_finished"), makers, mk, label, nodes)
    # (A model the person picked says nothing of the one before it.)
    for n, e in enumerate((e for e in of("host_step_moved") if e.get("act") != "picked"), 1):
        # (Why is in what Haskap said then: a usage limit is no refusal, and only some are for safety.)
        to, step = str(e.get("to_model") or ""), label(str(e.get("node") or ""))
        said = str(e.get("words") or "").strip() or f"{e.get('from_model')} did not do it" + (
            f"; it was moved to {to}." if to else ".")
        items.append(mk(f"moved:{n}", "known_issue", "haskap_verified",
                        f"Step {step} moved to another model" if to not in ("", e.get("from_model"))
                        else f"Step {step} needed your answer",
                        f"Step {step}: {said}"
                        + (f" ({e.get('reason')})" if e.get("reason") else ""), e.get("ts")))
    return _capped(items, RUN_CAP), "ok"


# Returns: The item of the run's result as the person decided it: completed work when approved
#   (by the person, or their approval mode) or published, a failed attempt when rejected or
#   still not accepted when the run ended, an unapproved candidate while it waits for them;
#   none for a run with no decision of the person's.
def _result_items(rid: str, task: str, person: list[dict], applied: list[dict],
                  published: list[dict], status: dict, checks: dict, mk,
                  nodes: dict) -> list[Item]:
    last = person[-1] if person else None
    waiting = status.get("status") == "waiting" \
        and (nodes.get(str(status.get("node") or "")) or {}).get("type") == "person"
    pr = next((str(p.get("url") or "") for p in reversed(published)
               if p.get("action") == "open_pr" and p.get("url")), "")
    merged = next((p for p in reversed(published) if p.get("action") == "merge"), None)
    branch = applied[-1] if applied else {}
    if published:
        kind, st = "completed_work", "published"
        words = "approved and published" + (" (merged)" if merged else "")
    elif waiting:
        kind, st, words = "unapproved_candidate", "not_approved", "waiting for your decision"
    elif last is not None and last.get("outcome") == "accept":
        kind, st = "completed_work", "approved"
        words = ("approved by you" if str(last.get("detail") or "").startswith("the person chose")
                 else f"approved ({last.get('detail') or 'by your approval mode'})")
    elif last is not None and last.get("outcome") == "reject":
        kind, st = "failed_attempt", "not_approved"
        words = "not approved: " + str(last.get("detail") or "rejected")
    elif last is not None and last.get("outcome") == "revise":
        kind, st, words = "failed_attempt", "not_approved", "changes asked for, not approved"
    else:
        return []
    commit = str(branch.get("commit") or "")
    files = [str(f) for f in checks.get("files_changed") or [] if isinstance(f, str)][:8]
    artifact = f"pr:{pr}" if pr else f"commit:{commit}" if commit else ""
    return [mk("result", kind, st, f"Result of {task}",
               f"The result of {task} (run {rid}): {words}"
               + (f"; branch {branch.get('branch')} at commit {commit[:12]}" if commit else "")
               + (f"; pull request {pr}" if pr else "")
               + (f"; merged ({merged.get('method')})" if merged and merged.get("method") else "")
               + (f"; files changed: {', '.join(files)}" if files else ""),
               (published[-1] if published else last or {}).get("ts")
               or status.get("ts") or "", artifact=artifact,
               conditions=_para(f"commit {commit[:12]} tree {str(branch.get('tree') or '')[:12]}",
                                200) if commit else "")]


# Returns: The person's own words in the run: each decision on its result (approve, reject, or
#   ask for changes, with the reason they typed: this window's decisions.jsonl, paired with
#   the host's record of the decision as harness.memory.harvest pairs them), each answer to a
#   question a step asked them (adapter_question answered) and each note they gave a running
#   step (adapter_steering by the person). A decision of the approval mode is not theirs.
def _person_items(run_dir: Path, task: str, person: list[dict], rows: list[dict], mk,
                  label) -> list[Item]:
    rid = Path(run_dir).name
    typed = _jsonl(ui_dir(run_dir) / "decisions.jsonl")
    out = []
    for e in person:
        detail = str(e.get("detail") or "")
        if not detail.startswith("the person chose "):
            continue
        chose = detail.split()[3].rstrip(";,.") if len(detail.split()) > 3 else ""
        if chose not in ("approve", "revise", "reject"):
            continue
        ts = str(e.get("ts") or "")
        note = ""
        for t in typed:
            if t.get("decision") == chose and str(t.get("ts") or "") <= ts \
                    and t.get("node") in ("", None, e.get("node")):
                note = str(t.get("note") or "").strip()
        loc = f"decision:{e.get('node')}:{e.get('visit') or 1}"
        if chose == "revise":
            out.append(mk(loc, "user_feedback", "user_said", f"Your change request on {task}",
                          f"You asked for changes to the result of {task} (run {rid})"
                          + (f": {note}" if note else ""), ts))
        else:
            word = "approved" if chose == "approve" else "rejected"
            out.append(mk(loc, "user_decision", "user_said", f"Your decision on {task}",
                          f"You {word} the result of {task} (run {rid})"
                          + (f": {note}" if note else ""), ts))
    asked = [e for e in rows if e.get("event") == "adapter_question"
             and e.get("status") == "answered" and str(e.get("answer") or "").strip()]
    for e in asked:
        out.append(mk(f"answer:{e.get('question_id')}", "user_decision", "user_said",
                      f"Your answer to step {label(str(e.get('state') or ''))}",
                      f"Step {label(str(e.get('state') or ''))} asked: {e.get('question') or ''} "
                      f"You answered: {e.get('answer')}", e.get("ts"), n=SPEC_TEXT))
    notes = [e for e in rows if e.get("event") == "adapter_steering" and e.get("by") == "person"
             and str(e.get("text") or "").strip()]
    for e in notes:
        out.append(mk(f"note:{e.get('note_id')}", "user_instruction", "user_said",
                      f"Your note to step {label(str(e.get('state') or ''))}",
                      f"Your note to step {label(str(e.get('state') or ''))}: {e.get('text')}",
                      e.get("ts"), n=SPEC_TEXT))
    return out


# Returns: Haskap's checks of the run: each check step's verdict (its latest), each general
#   check of a result (host_result_check, the latest of each; a review by another model family
#   is a reviewer's account, never a verified result), and for a code change its latest
#   candidate's tests and gate (checks.json) and the reviews of that candidate (verdict).
def _check_items(rid: str, task: str, rows: list[dict], steps: list[dict], checks: dict, mk,
                 label, nodes: dict) -> list[Item]:
    out = []
    latest_step: dict[str, dict] = {}
    for e in steps:
        if e.get("node_type") == "check":
            latest_step[str(e.get("node") or "")] = e
    for nid, e in latest_step.items():
        of = ", ".join(label(str(n)) for n in (nodes.get(nid) or {}).get("of") or []) \
            or "the result"
        ok = e.get("outcome") == "passed"
        out.append(mk(f"check:{nid}", "test_passed" if ok else "known_issue",
                      "haskap_verified", f"Haskap's checks of {task}: {'passed' if ok else 'not passed'}",
                      f"Haskap's checks of {of} {'passed' if ok else 'did not pass'}"
                      + (f": {e.get('detail')}" if e.get("detail") else ""), e.get("ts"),
                      n=SPEC_TEXT))
    latest: dict[tuple[str, str], dict] = {}
    for e in rows:
        if e.get("event") == "host_result_check":
            latest[(str(e.get("node") or ""), str(e.get("check") or ""))] = e
    for (nid, check), e in latest.items():
        st = str(e.get("status") or "")
        if check == "review":
            kind, status = (("test_passed", "reviewer_claim") if st == "passed" else
                            ("known_issue", "reviewer_claim") if st in ("failed", "blocked")
                            else ("known_issue", "unverified"))
        elif st == "passed":
            kind, status = (("measured_result", "haskap_measured") if check == "measure"
                            else ("test_passed", "haskap_verified"))
        else:
            kind, status = "test_failed", "failed"
        of = ", ".join(label(str(n)) for n in (nodes.get(nid) or {}).get("of") or []) \
            or "the result"
        words = _CHECK_WORDS.get(check, check)
        found = [_finding(i) for i in e.get("items") or []][:5] if st != "passed" or \
            check == "measure" else []
        out.append(mk(f"rcheck:{nid}:{check}", kind, status, f"{words} of {task}",
                      f"{words} of {of}: {_CHECK_STATUS.get(st, st)}"
                      + (f": {e.get('detail')}" if e.get("detail") else "")
                      + (f"; found: {'; '.join(found)}" if found else ""), e.get("ts"),
                      n=SPEC_TEXT, conditions=_para(f"reviewer {e.get('model')}", 200)
                      if e.get("model") else ""))
    if checks:
        ts = (latest_step.get(str(checks.get("node") or "")) or {}).get("ts") or ""
        cand = str(checks.get("id") or "")
        commit, tree = str(checks.get("commit") or ""), str(checks.get("tree") or "")
        tests = checks.get("tests") if isinstance(checks.get("tests"), dict) else {}
        cond = "; ".join(p for p in (f"command {tests.get('command')}" if tests.get("command")
                                     else "", f"commit {commit[:12]}" if commit else "",
                                     f"tree {tree[:12]}" if tree else "") if p)
        if tests and tests.get("collected_nothing"):
            out.append(mk(f"tests:{cand}", "known_issue", "unverified",
                          f"Tests of the change of {task}",
                          "The tests ran on the change and collected nothing", ts,
                          candidate_id=cand, conditions=_para(cond, 400)))
        elif tests:
            ok = tests.get("passed") is True
            fails = [str(t) for t in tests.get("failing_tests") or []][:10]
            out.append(mk(f"tests:{cand}", "test_passed" if ok else "test_failed",
                          "haskap_verified" if ok else "failed", f"Tests of the change of {task}",
                          f"The tests {'passed' if ok else 'did not pass'} on the change "
                          f"(commit {commit[:12]})"
                          + (f"; failing: {', '.join(fails)}" if fails else "")
                          + (f": {tests.get('summary')}" if tests.get("summary") and not ok
                             else ""), ts, candidate_id=cand, conditions=_para(cond, 400)))
        bad = [f"{f.get('check')} ({str(f.get('detail') or '')[:240]})"
               for f in checks.get("findings") or [] if isinstance(f, dict)
               and f.get("passed") is False and f.get("check") != "human_approval"]
        if bad:
            out.append(mk(f"gate:{cand}", "known_issue", "haskap_verified",
                          f"Haskap's checks of the change of {task}",
                          "Haskap's checks of the change did not pass: " + "; ".join(bad), ts,
                          candidate_id=cand, conditions=_para(cond, 400)))
        for v in [e for e in rows if e.get("event") == "verdict"
                  and str(e.get("candidate_id") or "") == cand][-4:]:
            block = v.get("verdict") == "block"
            findings = [str(f) for f in v.get("findings") or []][:6]
            out.append(mk(f"verdict:{v.get('role')}:{v.get('round')}",
                          "known_issue" if block else "plan", "reviewer_claim",
                          f"Review by {v.get('role')}: {v.get('verdict')}",
                          f"{v.get('role')} {v.get('verdict')}: {v.get('reasoning') or ''}"
                          + (f" Findings: {'; '.join(findings)}" if findings else ""),
                          v.get("ts"), n=SPEC_TEXT, candidate_id=cand))
    return out


# Returns: What each step that makes things did, from its latest run: what it made (its
#   outputs, kind and path, never their content; not verified by Haskap) or why it failed or
#   stopped, and the step's own closing words when they say something (an agent's account).
def _step_items(rid: str, task: str, steps: list[dict], finished: list[dict], makers: list[str],
                mk, label, nodes: dict) -> list[Item]:
    out = []
    latest: dict[str, dict] = {}
    for e in steps:
        if e.get("node_type") in _MAKERS:
            latest[str(e.get("node") or "")] = e
    closing: dict[str, dict] = {}
    for e in finished:
        closing[str(e.get("state") or "")] = e
    for nid in [*makers, *(n for n in latest if n not in makers)]:
        e = latest.get(nid)
        if e is None:
            continue
        node = nodes.get(nid) or {}
        who = str(node.get("entry") or node.get("agent") or "")
        step = f"Step {label(nid)}" + (f" ({who})" if who else "")
        outs = [o for o in e.get("outputs") or [] if isinstance(o, dict) and o.get("path")]
        if e.get("status") == "completed":
            made = [f"{Path(str(o['path'])).name} ({o.get('kind') or 'file'})"
                    for o in outs[:STEP_OUTPUTS]]
            out.append(mk(f"step:{nid}", "artifact_ref", "unverified", f"{step} of {task}",
                          f"{step} of {task} finished"
                          + (f" and made {', '.join(made)}" if made else "")
                          + (f" and {len(outs) - STEP_OUTPUTS} more" if len(outs) > STEP_OUTPUTS
                             else ""), e.get("ts"),
                          artifact=f"host:{rid}/{outs[0]['path']}" if outs else ""))
            said = str((closing.get(nid) or {}).get("detail") or "")
            if substantive(said):
                out.append(mk(f"account:{nid}", "model_suggestion", "model_claim",
                              f"{step}'s own account", f"{step}'s own account: {said}",
                              (closing.get(nid) or {}).get("ts"), n=ACCOUNT_TEXT))
        else:
            out.append(mk(f"step:{nid}", "failed_attempt", "failed", f"{step} of {task}",
                          f"{step} of {task} {e.get('status') or 'did not finish'}"
                          + (f": {e.get('detail')}" if e.get("detail") else ""), e.get("ts"),
                          n=SPEC_TEXT))
    return out


# ------------------------------------------------------------------ ownership

# Returns: {run id: owner conversation id}: a host run belongs to the conversation with Haskap
#   whose plan started it (planners: planner_runs(); else the conversation its started.json
#   names). Left out: a run of no conversation (started in the background, or by Haskap's own
#   agents), a run an unsupported version made, and a run whose conversation was deleted
#   permanently (gone): never resurrected.
def owners_of(facts: dict[str, dict], gone: set[str],
              planners: dict[str, str] | None = None) -> dict[str, str]:
    out = {}
    for rid, f in facts.items():
        cid = (planners or {}).get(rid) or str(f.get("conversation") or "")
        if cid and not f.get("unsupported") and not f.get("purpose") and cid not in gone \
                and rid not in gone:
            out[rid] = cid
    return out
