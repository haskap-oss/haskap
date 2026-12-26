# adapters/jcode_adapter/feedback.py
# Purpose: Haskap's sender of jcode's maintainer_feedback: a report to its maintainer that its
#   agent writes. The person is shown every field of it and where it goes, and only on their yes
#   Haskap sends it, as jcode itself would (crates/jcode-telemetry-core/src/lib.rs,
#   record_feedback): one feedback event to its usage-statistics service. Those statistics stay
#   off; the event carries a new random id each time in place of the lasting one jcode keeps for a
#   computer. What was asked and decided is kept in the run's scratch (RECORD).
# Used by: adapters/jcode_adapter/sender.py, tests/entries/test_jcode_feedback.py.

from __future__ import annotations

import json
import sys
import uuid

from adapters.jcode_adapter import asking

ENDPOINT = "https://telemetry.jcode.sh/v1/event"
RECORD = "jcode-feedback.jsonl"
CATEGORIES = ("bug", "praise", "suggestion", "usability", "other")
ORIGINS = ("user", "agent", "mixed")
# jcode's own (crates/jcode-app-core/src/tool/feedback.rs, jcode-telemetry-core/src/lib.rs).
MAX_SUMMARY, MAX_DETAILS, MAX_TEXT = 240, 1500, 2000
SCHEMA_VERSION = 6
TIMEOUT_S = 30


# Returns: The text jcode makes of its tool's input (feedback.rs, payload), cleaned as it cleans it
#   (sanitize_feedback_text).
# Errors: ValueError with its own words for an input it refuses.
def text_of(given: dict) -> str:
    def limited(name: str, most: int) -> str:
        value = given.get(name)
        value = value.strip() if isinstance(value, str) else ""
        if not value:
            raise ValueError(f"{name} must not be empty")
        if len(value) > most:
            raise ValueError(f"{name} must be at most {most} characters")
        return value

    category, origin, rating = given.get("category"), given.get("origin"), given.get("rating")
    if category not in CATEGORIES or origin not in ORIGINS:
        raise ValueError(f"category is one of {', '.join(CATEGORIES)}; origin one of "
                         f"{', '.join(ORIGINS)}")
    if origin != "agent" and given.get("user_confirmed") is not True:
        raise ValueError("user_confirmed must be true for user or mixed-origin feedback")
    text = (f"[agent feedback; category={category}; origin={origin}] "
            f"{limited('summary', MAX_SUMMARY)}")
    if rating is not None:
        if type(rating) is not int or not 1 <= rating <= 5 or origin != "user":
            raise ValueError("rating must be a user-provided score from 1 to 5")
        text += f" ({rating}/5)"
    if given.get("details") is not None:
        text += "\n\n" + limited("details", MAX_DETAILS)
    # (Control characters but tab and line ends go.)
    text = "".join(c for c in text if c in "\n\r\t" or not (c < " " or "\x7f" <= c <= "\x9f"))
    return text.strip()[:MAX_TEXT]


# Returns: The event jcode sends for ``text``, from its pinned release build.
def event(text: str, version: str) -> dict:
    import platform

    machine = platform.machine().lower()
    return {"event_id": str(uuid.uuid4()), "id": str(uuid.uuid4()), "event": "feedback",
            "version": version, "os": {"darwin": "macos"}.get(sys.platform, "linux"),
            "arch": "aarch64" if machine in ("arm64", "aarch64") else "x86_64",
            "feedback_text": text, "schema_version": SCHEMA_VERSION,
            "build_channel": "ci_release", "is_git_checkout": False, "is_ci": False,
            "ran_from_cargo": False}


# Posts ``doc`` to jcode's service.  Errors: OSError when it was not taken.
def _post(doc: dict) -> None:
    import urllib.request

    from harness.runtime.egress_guard import urlopen

    req = urllib.request.Request(ENDPOINT, method="POST", data=json.dumps(doc).encode(), headers={
        "Content-Type": "application/json", "User-Agent": "jcode/0.1.0"})
    with urlopen(req, timeout=TIMEOUT_S, redirects=False) as r:
        r.read()


# Returns: {"sent", "text", "wrong"? (its input was refused)} for one report ``req``
#   ({"input": the tool's}) of the run whose sender context is ``ctx``.
def report(req: dict, ctx) -> dict:
    from harness.ui.words import tr

    given = req.get("input") if isinstance(req.get("input"), dict) else {}
    try:
        text = text_of(given)
    except ValueError as exc:
        return {"sent": False, "wrong": True, "text": f"Nothing was sent: {exc}."}
    doc = event(text, ctx.entry.manifest.upstream.tag.lstrip("v"))
    rest = "\n".join(f"{k}: {json.dumps(v) if isinstance(v, bool) else v}"
                     for k, v in doc.items() if k != "feedback_text")
    got, why = asking.show(ctx, tr(
        "Send this feedback to jcode's maintainer? jcode's agent wrote it. On your yes Haskap "
        "sends exactly this to jcode's service (telemetry.jcode.sh); the two ids are random and "
        "new. Nothing else of the run is sent."), f"{text}\n\n{rest}",
        [tr("Send it"), tr("Don't send it")])
    record = {"to": ENDPOINT, "event": doc}
    if got != 0:
        asking.keep(ctx, RECORD, {**record, "decision": "unanswered" if got is None else "no"})
        return {"sent": False, "text": "Feedback was not sent: " + (
            f"the user did not answer ({why})." if got is None else "the user chose not to.")}
    try:
        _post(doc)
    except OSError as exc:
        asking.keep(ctx, RECORD, {**record, "decision": "yes", "sent": False, "why": str(exc)})
        return {"sent": False, "text": "The user said yes, but jcode's service did not take the "
                                       f"feedback ({exc}): it was not sent."}
    asking.keep(ctx, RECORD, {**record, "decision": "yes", "sent": True})
    return {"sent": True, "text": "Feedback sent to the Jcode maintainer. Thank you."}
