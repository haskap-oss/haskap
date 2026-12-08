# harness/context/project_context.py
# Purpose: Chooses what a conversation may use from the other conversations of its project (eligibility read at each request), searches and ranks the indexed items, and builds the project knowledge view.
# Used by: harness.ui.project_context_view; tests.
# Runs on the host only (the UI server). Eligibility is read fresh at every call from
# conversations.json (membership, the
# project's "share_context", the conversation's "use_context", Trash) and the deletion
# journal, so a move, Trash, restore, permanent deletion or a settings change acts at once
# with no index write. The derived index (harness.context.project_index) is only searched
# inside that eligible set: an item of another project, of Ungrouped, of a conversation in
# Trash or deleted is never a candidate. The person's own knowledge decisions
# (harness.context.project_knowledge) are applied on every answer. Ranking is relevance x
# kind x verification x recency x task context, with superseded items ranked down and shown
# only beside what replaced them. Everything returned is redacted again with the current
# known secrets. No model, no provider request, no network and no git are used here.

from __future__ import annotations

import contextlib
import hashlib
import re
from pathlib import Path

# How many characters of an item's text a search answer gives (a read gives DETAIL_CHARS).
ITEM_CHARS = 400
DETAIL_CHARS = 1600
MAX_TERMS = 24
CANDIDATES = 200
SEARCH_LIMIT = 5
SCAN_BUDGET_S = 1.5
KIND_W = {"user_decision": 1.5, "requirement": 1.5, "constraint": 1.5,
          "acceptance_criterion": 1.4, "goal": 1.1, "user_instruction": 1.2,
          "user_feedback": 1.3, "measured_result": 1.3, "test_passed": 1.2, "test_failed": 1.2,
          "completed_work": 1.3, "known_issue": 1.2, "research_finding": 1.1,
          "research_hypothesis": 0.8, "plan": 0.9, "run_summary": 0.9, "artifact_ref": 0.7,
          "failed_attempt": 0.9, "open_question": 0.9, "model_suggestion": 0.6,
          "unapproved_candidate": 0.6}
VERIFY_W = {"user_confirmed": 1.3, "approved": 1.3, "published": 1.3, "haskap_verified": 1.3,
            "haskap_measured": 1.3, "user_said": 1.1, "failed": 1.0, "reviewer_claim": 0.9,
            "proposed": 0.8, "unverified": 0.8, "model_claim": 0.7, "not_approved": 0.7}
# The person's own words: what a later "instead of X" of theirs can replace.
_USER_STATUSES = ("user_said", "user_confirmed")
_USER_KINDS = ("goal", "user_instruction", "user_decision", "user_feedback", "requirement",
               "constraint", "acceptance_criterion")
# Word endings left out when the request's words are matched (_stem).
_ENDINGS = ("ings", "ing", "ers", "er", "ed", "es", "e", "s")
GROUPS = ("goals", "confirmed_decisions", "requirements", "completed_work", "research",
          "known_issues", "open_questions", "current_direction")
GROUP_LABELS = {"goals": "Goals", "confirmed_decisions": "Confirmed decisions",
                "requirements": "Requirements", "completed_work": "Completed work",
                "research": "Research findings", "known_issues": "Known issues",
                "open_questions": "Open questions",
                "current_direction": "Current direction"}
_GROUP_KINDS = {
    "goals": ("goal",),
    "confirmed_decisions": ("user_decision", "requirement", "constraint",
                            "acceptance_criterion"),
    "requirements": ("requirement", "constraint", "acceptance_criterion"),
    "completed_work": ("completed_work", "test_passed"),
    "research": ("research_finding", "research_hypothesis"),
    "known_issues": ("known_issue", "test_failed"),
    "open_questions": ("open_question",),
    "current_direction": ("goal", "user_decision"),
}
KNOWLEDGE_SCAN = 500

_STOP = frozenset((
    "the", "and", "for", "are", "but", "not", "you", "your", "yours", "with", "this", "that",
    "these", "those", "from", "have", "has", "had", "was", "were", "will", "would", "should",
    "could", "can", "cannot", "into", "onto", "over", "under", "than", "then", "them", "they",
    "their", "there", "here", "what", "when", "where", "which", "while", "who", "whom", "why",
    "how", "all", "any", "each", "every", "both", "few", "more", "most", "other", "some", "such",
    "only", "own", "same", "too", "very", "just", "also", "its", "it's", "our", "ours", "out",
    "off", "one", "two", "use", "using", "used", "make", "made", "please", "want", "need", "like",
    "get", "got", "let", "lets", "now", "new", "old", "add", "added", "about", "after", "before",
    "again", "does", "did", "done", "doing", "being", "been", "because", "until", "upon", "via",
    "per", "yes", "yeah", "okay", "thanks", "thank", "hello", "hi", "hey", "still", "really",
    "much", "many", "way", "well", "sure", "able", "shall", "may", "might", "must"))
_WORD = re.compile(r"[^\W_]{3,}", re.UNICODE)
_PREFIX = re.compile(r"(?i)\b(human|spec|system|ticket|environment|project context|assistant|"
                     r"user|tool)(\s*\([^)\n]{0,40}\))?\s*:")
# A reference id in square brackets, as the block writes one (spaces inside allowed).
_FORGED_REF = re.compile(r"\[\s*(K[0-9A-Fa-f]{6,64})\s*\]")
_CUT_OLD = re.compile(r"(?i)\s+(?:to|with|for|and|by|in|on|because|so|but|as|now)\b.*$")
_ARTICLE = re.compile(r"(?i)^(?:the|a|an|using|our|my|that|this)\s+")


# Returns: text with every secret the established filters know removed (at output, with the
#   known secrets as they are now).
def _redact(text: object) -> str:
    from harness.context import project_sources

    return project_sources.redact(str(text or ""))


# Returns: text as one line of at most limit characters, every other character as written:
#   whitespace collapsed, a reference id in square brackets ("[K1a2b3c]", the form the block
#   cites) made round so the text can never add a citable reference, and transcript-like
#   prefixes ("HUMAN:", "SPEC:", "SYSTEM:", "TICKET") neutralised. render_block escapes double
#   quotes where it quotes the text.
def _line(text: object, limit: int) -> str:
    flat = " ".join(str(text or "").split())
    flat = _FORGED_REF.sub(r"(\1)", flat)
    flat = _PREFIX.sub(lambda m: m.group(1).lower() + (m.group(2) or "") + " -", flat)
    if len(flat) > limit:
        flat = flat[:limit - 3].rstrip() + "..."
    return flat


# Returns: The stable short reference of an item key: "K" + the first 6 hex digits of its
#   sha256 (longer when taken already in taken).
def ref_of(key: str, taken: dict[str, str] | None = None) -> str:
    h = hashlib.sha256(key.encode("utf-8")).hexdigest()
    n = 6
    while taken is not None and taken.get("K" + h[:n], key) != key and n < 64:
        n += 1
    return "K" + h[:n]


# Opens the derived index unless one is given.
# Yields: The index.
@contextlib.contextmanager
def _opened(tickets_root, index):
    if index is not None:
        yield index
        return
    from harness.context import project_index

    ix = project_index.Index.open(tickets_root)
    try:
        yield ix
    finally:
        with contextlib.suppress(Exception):
            ix.close()


# ---------------------------------------------------------------------------------------
# Eligibility
# ---------------------------------------------------------------------------------------


# Puts the person's correction o in item c in place of its text (kept as "original", never
#   supplied); the status is theirs (user_confirmed).
def _correct(c: dict, o: dict) -> None:
    c.update(original=c.get("text") or "", text=o["text"], status="user_confirmed",
             override="corrected", corrected_at=o["at"])


# Returns: A title for a conversation that has none yet (no title of its own, none indexed):
#   the request title of its opening request when c is that, else its id.
def _fallback_title(c: dict, cid: str) -> str:
    from harness.record import conversations as conv

    if c.get("kind") == "goal":
        return conv.request_title(c.get("original") or c.get("text") or "") or cid
    return cid


# Returns: The title of c's conversation as supplied: for a corrected item whose conversation
#   is titled with the original words (an opening request), a title made from the correction.
def _title_of(c: dict, title: str) -> str:
    from harness.record import conversations as conv

    orig = " ".join(str(c.get("original") or "").split()).lower()
    flat = " ".join(str(title or "").split()).lower().rstrip(".…")
    if c.get("override") == "corrected" and orig and flat and (
            orig.startswith(flat[:40]) or flat.startswith(orig[:40])):
        return conv.request_title(c.get("text") or "") or "a conversation"
    return title


# ---------------------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------------------


# ---------------------------------------------------------------------------------------
# Pack items and rendering
# ---------------------------------------------------------------------------------------

# Returns: The labels of a kind and a status (harness.context.project_sources); a correction
#   reads "corrected by you <date>".
def _labels(c: dict) -> tuple[str, str]:
    from harness.context import project_sources

    kind = getattr(project_sources, "KIND_LABELS", {}).get(c.get("kind"), str(c.get("kind") or "")
                                                           .replace("_", " "))
    if c.get("override") == "corrected":
        return kind, f"corrected by you {str(c.get('corrected_at') or '')[:10]}".strip()
    return kind, project_sources.LABELS.get(c.get("status"), str(c.get("status") or ""))


# Returns: The {"ready", "indexed", "known"} part of the index's state.
def _index_state(ix) -> dict:
    try:
        st = ix.state() or {}
    except Exception:  # noqa: BLE001 - a readiness label
        st = {}
    return {"ready": bool(st.get("ready")), "indexed": int(st.get("indexed") or 0),
            "known": int(st.get("known") or 0)}


# ---------------------------------------------------------------------------------------
# Knowledge view
# ---------------------------------------------------------------------------------------

# Returns: The current, non-trashed, not deleted conversations of project_id {cid: record},
#   the project record (None when unknown) and the store's problem.
def _members(tickets_root, project_id: str) -> tuple[dict, dict | None, str]:
    from harness.record import conversation_trash
    from harness.record import conversations as conv

    store = conv.read_all(tickets_root)
    project = store["projects"].get(project_id)
    if store["problem"] or project is None:
        return {}, project, store["problem"]
    deleted = conversation_trash.deleted_ids(Path(tickets_root))
    return ({cid: r for cid, r in store["conversations"].items()
             if r["project_id"] == project_id and not r["trashed_at"] and cid not in deleted},
            project, "")


# Returns: True when item key belongs to a conversation of project_id now (a current member,
#   not in Trash, not deleted).
def key_in_project(tickets_root: Path | str, roots, project_id: str, key: str, *,
                   index=None) -> bool:
    members, project, _ = _members(tickets_root, project_id)
    if project is None or not isinstance(key, str):
        return False
    try:
        with _opened(tickets_root, index) as ix:
            it = ix.item(key)
    except Exception:  # noqa: BLE001 - not known
        return False
    return bool(it) and it.get("conversation_id") in members


# Returns: The knowledge entry of index item it (see knowledge()).
def _entry(it: dict, member: dict, titles: dict, override: dict | None) -> dict:
    c = {**it}
    action = (override or {}).get("action", "")
    if action == "correct":
        _correct(c, override)
    kind_label, status_label = _labels(c)
    cid = it.get("conversation_id") or ""
    kind = member.get("kind") or "planner"
    rid = it.get("run_id") or ""
    # The conversation with Haskap the run was started from (its run's panel opens there).
    link = f"#planner/{cid}" if cid.startswith("planner-") else ""
    return {"key": it["key"], "ref": ref_of(it["key"]),
            "text": _line(_redact(c.get("text")), DETAIL_CHARS),
            "original": _line(_redact(it.get("text")), DETAIL_CHARS) if action == "correct" else "",
            "kind": c.get("kind") or "", "kind_label": kind_label,
            "status": c.get("status") or "", "status_label": status_label,
            "current": not it.get("superseded_by") and action != "outdated",
            "superseded_by": it.get("superseded_by") or "",
            "override": {"correct": "corrected", "exclude": "excluded", "outdated": "outdated",
                         "remove": "removed"}.get(action, ""),
            "override_at": (override or {}).get("at", ""),
            "source": {"conversation_id": cid, "conversation_kind": kind,
                       "title": _line(_redact(_title_of(
                           c, member.get("title") or titles.get(cid)
                           or _fallback_title(c, cid))), 120),
                       "run_id": rid, "message_id": it.get("message_id") or "",
                       "candidate_id": it.get("candidate_id") or "",
                       "artifact": _line(_redact(it.get("artifact")), 300),
                       "ts": it.get("ts") or "", "link": link},
            **({"tests_passed": it["tests_passed"]} if "tests_passed" in it else {})}


# Builds the project's knowledge view from the indexed items of its conversations (Trash and
#   deleted ones left out; a conversation's "Use project context" does not matter here).
# Inputs: group, one of GROUPS (else every group); offset and limit page a group; removed
#   shows the items the person removed.
# Returns: {"project_id", "project_name", "share_context", "index", "groups": {name:
#   {"label", "items": [entry], "total", "offset"}}, "problem"}; each entry {key, ref, text,
#   kind, kind_label, status, status_label, current, superseded_by, override, source:
#   {conversation_id, conversation_kind, title, run_id, message_id, candidate_id, artifact,
#   ts, link}}. Never raises: a problem is said in "problem".
def knowledge(tickets_root: Path | str, roots, project_id: str, *, group: str | None = None,
              offset: int = 0, limit: int = 30, removed: bool = False, index=None) -> dict:
    from harness.context import project_knowledge

    members, project, problem = _members(tickets_root, project_id)
    out = {"project_id": project_id, "project_name": (project or {}).get("name", ""),
           "share_context": bool((project or {}).get("share_context", False)),
           "index": {"ready": False, "indexed": 0, "known": 0}, "groups": {},
           "problem": problem or ("" if project else "That project does not exist any more.")}
    if out["problem"]:
        return out
    names = [group] if group in GROUPS else list(GROUPS)
    offset, limit = max(0, int(offset or 0)), max(1, min(100, int(limit or 30)))
    try:
        overrides = project_knowledge.read(tickets_root)["overrides"]
        with _opened(tickets_root, index) as ix:
            out["index"] = _index_state(ix)
            ids = set(members)
            titles = ix.titles(ids) or {} if ids else {}
            for name in names:
                rows = _group_rows(ix, ids, name, overrides, removed) if ids else []
                out["groups"][name] = {
                    "label": GROUP_LABELS[name], "total": len(rows), "offset": offset,
                    "items": [_entry(it, members.get(it.get("conversation_id"), {}), titles,
                                     overrides.get(it["key"]))
                              for it in rows[offset:offset + limit]]}
    except Exception as exc:  # noqa: BLE001 - the view says it
        out["problem"] = f"The project knowledge could not be read: {type(exc).__name__}"
    return out


# Returns: The index items of one knowledge group, newest first (see knowledge()).
def _group_rows(ix, ids: set, name: str, overrides: dict, removed: bool) -> list[dict]:
    rows = ix.items_of(ids, kinds=list(_GROUP_KINDS[name]), limit=KNOWLEDGE_SCAN) or []
    rows = [it for it in rows if removed
            or (overrides.get(it["key"]) or {}).get("action") != "remove"]

    def current(it):
        return not it.get("superseded_by") \
            and (overrides.get(it["key"]) or {}).get("action") != "outdated"

    def confirmed(it):
        o = overrides.get(it["key"]) or {}
        return it.get("status") == "user_confirmed" or o.get("action") == "correct"
    if name == "goals":
        seen, out = set(), []
        for it in rows:
            if it.get("conversation_id") not in seen:
                seen.add(it.get("conversation_id"))
                out.append(it)
        return out
    if name == "confirmed_decisions":
        return [it for it in rows if current(it)
                and (it.get("kind") == "user_decision" or confirmed(it))]
    if name == "requirements":
        return [it for it in rows if current(it)]
    if name == "completed_work":
        done = [it for it in rows if it.get("kind") == "completed_work"]
        passed: dict[str, int] = {}
        for it in rows:
            if it.get("kind") == "test_passed" and it.get("run_id"):
                passed[it["run_id"]] = passed.get(it["run_id"], 0) + 1
        return [{**it, "tests_passed": passed.get(it.get("run_id") or "", 0)} for it in done]
    if name == "known_issues":
        # Only each conversation's newest run: older issues were followed
        # by later work.
        newest: dict[str, tuple[str, str]] = {}
        for it in rows:
            rid, cid = it.get("run_id") or "", it.get("conversation_id") or ""
            if rid and (cid not in newest or (it.get("ts") or "") > newest[cid][1]):
                newest[cid] = (rid, it.get("ts") or "")
        return [it for it in rows if current(it) and (
            not it.get("run_id") or newest.get(it.get("conversation_id"), ("",))[0]
            == it["run_id"])]
    if name == "open_questions":
        return [it for it in rows if current(it)]
    if name == "current_direction":
        goal = next((it for it in rows if it.get("kind") == "goal" and confirmed(it)
                     and current(it)), None)
        decisions = [it for it in rows if it.get("kind") == "user_decision" and current(it)][:5]
        return ([goal] if goal else []) + decisions
    return rows
