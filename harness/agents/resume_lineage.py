# harness/agents/resume_lineage.py
# Purpose: Finds the calls a resumed run's lineage finished, and decides when one may be taken up.
# Used by: harness.agents.roles, harness.agents.sdk_stages, harness.agents.answered_only,
#   harness.agents.resume_notes, harness.record.resume_identity,
#   harness.specialists.selector_fix, harness.subscription.plan_role,
#   harness.subscription.runtime_records.
#
# A call's conversation key is content-addressed on its identity (the task it was
# given) and its instructions (roles.conversation_key). A resume makes the same
# calls again and takes up each one that the run it continues, or an older run of
# its lineage (older_stores), finished under the same key; or, when every input
# the run has so far is its origin's, the call its origin finished at the same
# place (POSITION, BY_PLACE). Which run a call was found in, and anything said
# about how, is kept (note, notes_for) and shown on the resumed run's record
# (harness.agents.resume_notes). A run made by an earlier build is not resumed at
# all (harness.record.run_build). An answer is taken up only when this build can
# read it (recorded_answer: every required field present), it is of the call's
# own shape (answer_fits, foreign_answer) and it is a settled result
# (not_settled). The module-level maps are process-wide: a resumed run is one
# process; _LOCK guards them.

from __future__ import annotations

import contextvars as _cv
import json
import threading
import typing
from pathlib import Path

from pydantic import BaseModel, ValidationError

# Said of a finished call taken up and then gone on with in its own thread,
# because the caller's check of its answer was not met (``followup``).
CONTINUED_HEAD = ("taken up, then continued in its own thread for the caller's check of its "
                  "answer")
CONTINUED = CONTINUED_HEAD + " (the delegation correction)"


# Returns the CONTINUED note naming what the caller's check asked for (its said_for; "the
# delegation correction" when it has none).
def continued(followup) -> str:
    return f"{CONTINUED_HEAD} ({getattr(followup, 'said_for', '') or 'the delegation correction'})"


# Returns the note among notes saying the call was continued, or "".
def continued_note(notes) -> str:
    return next((n for n in notes or () if str(n).startswith(CONTINUED_HEAD)), "")

# (store, the call's current key) -> the origin conversation taken for it by its
# place: every later lookup of the same call (its activity, a retry's
# bookkeeping) finds the same conversation, outside the call too.
BY_PLACE: dict[tuple[str, str], str] = {}

# The call being made, when a resumed run may take the origin's finished
# call at the same place by its place (harness.agents.resume_notes.Watch.
# position): {store, hex, model, role, why}. Set around one call only.
POSITION: _cv.ContextVar = _cv.ContextVar("haskap_resume_position", default=None)

# (store, key hex) -> notes on the earlier text or answer shape it was found
# under. Process-wide: a resumed run is one process.
_NOTES: dict[tuple[str, str], list[str]] = {}
_LOCK = threading.Lock()

# ---------------------------------------------------------------- the lineage
# A call the run being resumed never reached (it stopped before that stage)
# may have been finished by a run before it: the take-up looks there too,
# nearest run first (``older_stores``), and reads it where it is
# (``located``), copying it into the resumed run's own store as every
# take-up does. (immediate origin's store) -> the older runs' stores, set by
# the resumed run (sdk_stages._persistence: sdk_stages.resume_lineage, runs
# folder or archive); unset, the runs folder beside it is read.
LINEAGE: dict[str, tuple[Path, ...]] = {}
# (immediate store, key hex) -> the older store the call was found in.
FOUND_IN: dict[tuple[str, str], Path] = {}


# Records the older runs' conversation stores for store's run, nearest first (set by
# sdk_stages for a resumed run). Does nothing when store is None.
def set_lineage(store: Path | None, older: list[Path] | tuple[Path, ...]) -> None:
    if store is not None:
        with _LOCK:
            LINEAGE[str(Path(store))] = tuple(Path(s) for s in older)


# Returns the conversation stores of the runs before store's run, nearest first: the ones
# set by set_lineage, else those harness.record.lineage.before resolves (beside the run,
# then in the archive), cached for later calls. () when store is None.
def older_stores(store: Path | None) -> tuple[Path, ...]:
    if store is None:
        return ()
    store = Path(store)
    with _LOCK:
        got = LINEAGE.get(str(store))
    if got is not None:
        return got
    from harness.record import lineage as _lineage

    # The one lineage resolver (harness.record.lineage): beside this run, then
    # in the archive, for a chain of any length.
    out = [run / store.name for run in _lineage.before(store.parent)]
    with _LOCK:
        LINEAGE[str(store)] = tuple(out)
    return tuple(out)


# Returns where the conversation key_hex found for the run being resumed (store) is: in
# store, else in the older run found_older recorded for it. None without a store.
def located(store: Path | None, key_hex: str) -> Path | None:
    if store is None:
        return None
    with _LOCK:
        older = FOUND_IN.get((str(Path(store)), key_hex))
    if older is not None and not (Path(store) / key_hex).exists():
        return older / key_hex
    return Path(store) / key_hex


# Records that key_hex was found in older, a run before store's, and notes it for the
# take-up's record.
def found_older(store: Path, key_hex: str, older: Path) -> None:
    with _LOCK:
        FOUND_IN[(str(Path(store)), key_hex)] = Path(older)
    note(store, key_hex, f"{LINEAGE_NOTE}{older.parent.name} (the run being resumed, "
         f"{Path(store).parent.name}, never reached this call)")


LINEAGE_NOTE = "found in an earlier run of the lineage: "


# Returns the run name an older-lineage take-up was read from (found_older), else "".
def taken_from(store: Path | None, key_hex: str) -> str:
    if store is None:
        return ""
    with _LOCK:
        older = FOUND_IN.get((str(Path(store)), key_hex))
    return older.parent.name if older is not None else ""


# Keeps what (once) as a note about how the call key_hex in store was found. Does nothing
# when store is None.
def note(store: Path | None, key_hex: str, what: str) -> None:
    if store is None:
        return
    with _LOCK:
        got = _NOTES.setdefault((str(Path(store)), key_hex), [])
        if what not in got:
            got.append(what)


# Returns a copy of the notes kept for key_hex in store ([] when store is None).
def notes_for(store: Path | None, key_hex: str) -> list[str]:
    if store is None:
        return []
    with _LOCK:
        return list(_NOTES.get((str(Path(store)), key_hex), ()))


# ---------------------------------------------------------------- answers

# Validates data (a dict or JSON text) as this build's model_cls, after dropping nulls the
# schema does not allow (subscription.schema.cleaned).
# Returns: the model, or None when it is not valid JSON or not this schema's answer (a
#   required field missing included).
def recorded_answer(model_cls: type[BaseModel], data) -> BaseModel | None:
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return None
    # Read as an answer is read when it arrives (subscription.schema.parse):
    # nulls the schema does not allow are dropped. An answer recovered from a
    # runtime's own record keeps the runtime's text, nulls and all.
    from harness.subscription.schema import cleaned

    if isinstance(data, dict):
        data = cleaned(model_cls, data)
    try:
        return model_cls.model_validate(data)
    except ValidationError:
        return None


# Tells whether the answer a conversation's plan record holds has only fields model_cls
# has. A call taken up by its place alone must be the same kind of call: otherwise a
# browser correction turn could be answered with the browser session's own answer.
# Returns: True also when there is no readable plan record or answer (an SDK conversation).
def answer_fits(conv: Path | None, model_cls: type[BaseModel]) -> bool:
    record = Path(conv) / "plan.json" if conv is not None else None
    if record is None or not record.is_file():
        return True
    try:
        answer = json.loads(record.read_text()).get("answer")
    except (OSError, ValueError, AttributeError):
        return True
    if isinstance(answer, str):
        try:
            answer = json.loads(answer)
        except ValueError:
            return True
    if not isinstance(answer, dict):
        return True
    return set(answer) <= set(model_cls.model_fields)


# Tells whether a plan record holds another call's answer: copied from a conversation under
# another key (recorded_key differs from key, a take-up by place) and with fields
# model_cls does not have. For example a browser correction turn replayed from the browser
# session's own answer (checks) would read as "no corrections".
def foreign_answer(rec: dict | None, model_cls: type[BaseModel]) -> bool:
    if not isinstance(rec, dict):
        return False
    was, key = str(rec.get("recorded_key") or ""), str(rec.get("key") or "")
    if not was or not key or was == key:
        return False
    answer = rec.get("answer")
    if isinstance(answer, str):
        try:
            answer = json.loads(answer)
        except ValueError:
            return False
    return isinstance(answer, dict) and not set(answer) <= set(model_cls.model_fields)


# Explains why a resume could not take up the finished call recorded under key_hex in
# store, using the same reading the resume applies (a plan record's answer through
# recorded_answer, foreign_answer and not_settled; an SDK conversation's last finish call
# as roles parses it).
# Returns: the reason, or "" when it can be taken up. Never raises for an unreadable record.
def unreadable(store: Path, key_hex: str, model_cls: type[BaseModel]) -> str:
    conv = Path(store) / key_hex
    record = conv / "plan.json"
    if record.is_file():
        try:
            rec = json.loads(record.read_text())
        except (OSError, ValueError):
            return "its plan record cannot be read"
        if rec.get("status") != "completed" or rec.get("answer") is None:
            return "it holds no finished answer"
        if foreign_answer(rec, model_cls):
            return "it holds another call's answer (taken by its place), not this call's"
        unsettled = not_settled(conv, model_cls, by_place=False)
        if unsettled:
            return unsettled_words(unsettled)
        answer = recorded_answer(model_cls, rec["answer"])
        return "" if answer is not None else (
            "its recorded answer cannot be read as this version's answer")
    if not conv.is_dir():
        return "no conversation is recorded under it"
    from openhands.sdk.conversation import EventLog
    from openhands.sdk.io import LocalFileStore

    from harness.agents import roles

    try:
        with roles._readable(conv) as view:
            got = roles._parse_events(roles.finish_tool_for(model_cls),
                                      EventLog(LocalFileStore(str(view))))
    except Exception:  # noqa: BLE001 - unreadable: said
        return "its recorded conversation cannot be read"
    return "" if got is not None else "its recorded answer cannot be read as this version's answer"


# ------------------------------------------------------------ settled answers
# A finished call is taken up by its place (``roles._origin_key_in``) only
# when its answer is a settled result. For example, a dependency check whose
# answer could not complete ("could not check live PyPI ...") is not kept
# merely because it sits at the same place: an answer this build does not
# treat as settled is asked again, and the record says why.
# (schema name) -> the answer's reason it is not settled, "" when it is.
_UNSETTLED: dict[str, typing.Callable[[BaseModel], str]] = {}


# Decorator factory: registers fn as the rule saying why an answer of schema_name is not
# settled.
# Returns: the decorator, which returns fn unchanged.
def unsettled_rule(schema_name: str):
    # Registers fn in _UNSETTLED under schema_name and returns it.
    def put(fn):
        _UNSETTLED[schema_name] = fn
        return fn
    return put


# The DependencyOut rule: why a dependency check's answer did not complete, or "".
# Returns: a sentence naming up to four packages it could not verify, or saying it rated
#   the risk without a finding; "" when the assessment is complete.
@unsettled_rule("DependencyOut")
def _dependency_unsettled(answer: BaseModel) -> str:
    from harness.agents.sdk_stages import dependency_assessment

    got = dependency_assessment(answer)
    if got is None or not got.incomplete:
        return ""
    # Each as it names the package ("python-slugify==9.1.3 (not verified ...)").
    names = [_clip(str(n).split(" (", 1)[0].strip()) for n in got.unknown_packages[:4]]
    if not names:                       # a risk it rated and showed nothing for
        return f"the dependency check could not complete: it rated the risk {got.risk} but showed no finding"
    return ("the dependency check could not complete: it could not verify "
            + "; ".join(names) + ("; ..." if len(got.unknown_packages) > 4 else ""))


# Returns text cut at a word before n characters, ending in an ellipsis when cut.
def _clip(text: str, n: int = 80) -> str:
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0].rstrip(" ,.;:") + " …"


# Returns why answer (of model_cls) is not a settled result, or "". "" also when no rule is
# registered for the schema, the answer does not validate, or the rule raises.
def unsettled_answer(model_cls: type[BaseModel], answer) -> str:
    rule = _UNSETTLED.get(getattr(model_cls, "__name__", ""))
    if rule is None or answer is None:
        return ""
    if not isinstance(answer, BaseModel):
        answer = recorded_answer(model_cls, answer)
        if answer is None:
            return ""
    try:
        return rule(answer)
    except Exception:  # noqa: BLE001 - a rule that cannot read it settles nothing
        return ""


# Returns (the recorded answer, its plan record) of conversation conv: a plan record's
# answer, else, for a schema with a settled rule, an SDK conversation's last finish call
# (record None). (None, None) when nothing can be read.
def _answer_at(conv: Path, model_cls: type[BaseModel]) -> tuple[object, dict | None]:
    record = Path(conv) / "plan.json"
    if record.is_file():
        try:
            rec = json.loads(record.read_text())
        except (OSError, ValueError):
            return None, None
        return (rec.get("answer") if isinstance(rec, dict) else None), (
            rec if isinstance(rec, dict) else None)
    if not Path(conv).is_dir() or model_cls.__name__ not in _UNSETTLED:
        return None, None
    from openhands.sdk.conversation import EventLog
    from openhands.sdk.io import LocalFileStore

    from harness.agents import roles

    try:
        with roles._readable(Path(conv)) as view:
            return roles._parse_events(roles.finish_tool_for(model_cls),
                                       EventLog(LocalFileStore(str(view)))), None
    except Exception:  # noqa: BLE001 - unreadable: nothing to say of it here
        return None, None


TAKEN_BY = "taken_by"   # on a plan record copied under another key: "place" | "text"
# What a resumed run's record and preview say of such a call.
UNSETTLED_WORDS = ("its answer is not a settled result ({why}); a call is taken up by its place "
                   "only when its answer is settled, so it is asked again")


# Returns what a resumed run's record and preview say of an unsettled call.
def unsettled_words(why: str) -> str:
    return UNSETTLED_WORDS.format(why=why)


# Explains why the finished call recorded at conv cannot be taken up as a settled result.
# Inputs: by_place is true when it would be taken by its place (no text finds it).
# Returns: the reason, or "". Found under the call's own key, an unsettled answer is refused
#   only when its record is a copy another key's call was taken into by its place
#   (recorded_key differs and TAKEN_BY is not "text").
def not_settled(conv: Path | None, model_cls: type[BaseModel], *, by_place: bool) -> str:
    if conv is None or model_cls.__name__ not in _UNSETTLED:
        return ""
    answer, rec = _answer_at(Path(conv), model_cls)
    why = unsettled_answer(model_cls, answer)
    if not why or by_place:
        return why
    if not isinstance(rec, dict):
        return ""
    was, key = str(rec.get("recorded_key") or ""), str(rec.get("key") or "")
    if not was or not key or was == key or rec.get(TAKEN_BY) == "text":
        return ""
    return why
