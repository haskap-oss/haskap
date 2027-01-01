# adapters/openhands_adapter/own_runs.py
# Purpose: What OpenHands keeps between runs for its Tom agent ("tools: tom"), in the folder it takes for
#   its user's own (its OH_PERSISTENCE_DIR), which here is each project's own
#   (adapters/_shared/own_sessions.py): the project's conversations, which its sleeptime_compute reads, and
#   what it wrote of each. What it learned from them of the person themselves (its user_profile) is
#   every project's: given to each run, and what a run changed in it to every other (``person``).
#   OpenHands' own notes there (its "User memory") are each project's too: they are in its prompt from the
#   start, so what a run on one project wrote there would guide those on every other.
# Used by: adapters/openhands_adapter/runner.py; tests/entries/test_openhands_adapter.py,
#   tests/entries/test_projects_apart.py.

from __future__ import annotations

import json
from pathlib import Path

from adapters._shared import own_sessions, passed_on
from harness.runtime import anchored

HOME_DIR = "openhands"
CONVERSATIONS = f"{HOME_DIR}/conversations"
# What its Tom agent keeps (tom_swe/memory/locations.py): of each conversation, by its id; which it has
# read; and its user model, where SUMMARIES says in a line or two what each conversation was.
MODELS = f"{HOME_DIR}/usermodeling"
OF_EACH = ("cleaned_sessions", "session_models")
READ, MODEL = f"{MODELS}/processed_sessions_timestamps.json", f"{MODELS}/overall_user_model.json"
SUMMARIES = "session_summaries"
# What a run is given of that folder to write in: these of its Tom agent's, and OpenHands' own notes.
TOM_KEEPS, MEMORY = ("usermodeling", "conversations"), "memory"
# In the project's own folder, where no run writes: what was known of the person when that was last looked at.
GIVEN = "person.json"


# Returns: Its user's folder for the run at ``at``, made: its project's, with what is known of the person now.
def folder(at: own_sessions.Place) -> Path:
    mine = own_sessions.own(at, _bring)
    anchored.folder(mine, CONVERSATIONS)
    person(at)
    return mine / HOME_DIR


# Copies to ``making`` the project's conversations of those kept together, and what was made of them.
def _bring(at: own_sessions.Place, making: Path) -> None:
    ids = []
    for state in sorted((at.home / CONVERSATIONS).glob("*/base_state.json")):
        sid = state.parent.name
        where = _doc(at.home, f"{CONVERSATIONS}/{sid}/base_state.json").get("workspace")
        if isinstance(where, dict) and own_sessions.worked_in(at, str(where.get("working_dir") or "")):
            ids.append(sid)
            for rel in (f"{CONVERSATIONS}/{sid}", *(f"{MODELS}/{d}/{sid}.json" for d in OF_EACH)):
                own_sessions.brought(at.home, rel, making)
    read = {k: v for k, v in _doc(at.home, READ).items() if k in ids}
    if read:
        own_sessions.put(making, READ, json.dumps(read, indent=2))
    model = own_sessions.remembered(at.home, MODEL, _fits)
    if model:
        own_sessions.put(making, MODEL, json.dumps({**model, SUMMARIES: [
            s for s in _summaries(model) if isinstance(s, dict) and s.get("session_id") in ids]}, indent=2))


def _doc(home: Path, rel: str) -> dict:
    try:
        doc = json.loads(own_sessions.text(home, rel, own_sessions.REMEMBERED) or "null")
    except (ValueError, RecursionError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _summaries(model: dict) -> list:
    got = model.get(SUMMARIES)
    return got if isinstance(got, list) else []


# Returns: Whether what its Tom agent knows by ``doc`` can be written again: one may be read deeper than that.
def _fits(doc: dict) -> bool:
    try:
        return bool(json.dumps(doc, indent=2))
    except RecursionError:
        return False


# Gives every project's runs what this one's changed in what its Tom agent knows of the person, and this
#   one's what the others' did (own_sessions.merged). What each conversation was stays its project's.
def person(at: own_sessions.Place) -> None:
    mine = own_sessions.own_folder(at)
    what = "What OpenHands' Tom agent knows of you"
    model = own_sessions.remembering(at.home, MODEL, _fits)
    knows = passed_on.Words(what, lambda room: passed_on.texts(
        {k: v for k, v in model().items() if k != SUMMARIES}, room))
    with own_sessions.alone(at), passed_on.around(at, knows):
        read = [own_sessions.remembered(home, MODEL, _fits) for home in (at.home, mine)]
        if read[0] is None:
            passed_on.note(at, f"{what} was not given to this run: Haskap cannot read it, or it is too much. It stays kept.")
        if read[1] is None:
            passed_on.note(at, f"{what} was not taken over from this run: Haskap cannot read it, or it is too much.")
        theirs, ours = (doc or {} for doc in read)
        if not (theirs or ours):
            return
        a, b = ({k: v for k, v in doc.items() if k != SUMMARIES} for doc in (theirs, ours))
        try:
            known = own_sessions.merged(_doc(mine, GIVEN), b, a) if theirs and ours else a or b
            texts = [json.dumps(new, indent=2) if (new := {**known, SUMMARIES: _summaries(doc)}) != doc else ""
                     for doc in (theirs, ours)]
        except RecursionError:      # (Nothing it writes is that deep.)
            passed_on.note(at, f"{what} was not taken over from this run: Haskap cannot read it, or it is too much.")
            return
        if not all(own_sessions.readable(text.encode()) for text in texts):
            # (Neither of them, nor GIVEN: what the one has not would be taken for what its run took away.)
            passed_on.note(at, f"{what} from this project stays with this project: with what was known already it is too "
                               "much.")
            return
        for home, had, text in zip((at.home, mine), read, texts, strict=True):
            if text:
                (own_sessions.put_beside if had is None else own_sessions.put)(home, MODEL, text)
        own_sessions.put(mine, GIVEN, json.dumps(known))
