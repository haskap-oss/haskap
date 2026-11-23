# harness/ui/fix_hints.py
# Purpose: Known causes of a failed run step and what usually fixes them, given to Haskap with
#   Fix it and try again (harness/ui/page/run_cards.js rcFixRequest), so the changed plan it
#   proposes starts from a known remedy instead of a guess.
# Used by: harness.ui.run_finish.failure_of ("hints" of a run's failure).
#
# A hint source is a function (failure) -> list[str]: ``failure`` is failure_of's dict
# ({"step", "node", "reason", "title", "detail", "model"}); each string is one plain sentence
# naming the cause and the fix. Sources are platform-safe: one that does not apply returns [].
# A platform adds its own with ``register`` (for example harness.entries.windows_remedies).

from __future__ import annotations

import re
import sys
from collections.abc import Callable

Source = Callable[[dict], list[str]]
_SOURCES: list[Source] = []


# Adds hint source ``fn`` (once).
def register(fn: Source) -> Source:
    if fn not in _SOURCES:
        _SOURCES.append(fn)
    return fn


# Returns: Every registered source's hints for ``failure``, in order, without repeats; a source
#   that fails is skipped (a hint is help, never a reason the card cannot be drawn).
def hints(failure: dict) -> list[str]:
    out: list[str] = []
    for fn in _SOURCES:
        try:
            got = fn(failure) or []
        except Exception:  # noqa: BLE001, S112 - see above
            continue
        out += [h for h in got if isinstance(h, str) and h and h not in out]
    return out[:5]


def _text(f: dict) -> str:
    return " ".join(str(f.get(k) or "") for k in ("reason", "detail"))


@register
def _common(f: dict) -> list[str]:
    t = _text(f)
    out = []
    if re.search(r"Responses API, which this connection's model does not", t):
        openai = _connected_openai()
        out.append("Codex could not use this connection's model (Haskap translates Codex's "
                   "requests for every API key and plan its catalog entry lists, so this one "
                   "is not among them). "
                   + (f"Run that step on {', '.join(openai[:3])} (connected), or use Claude "
                      "Code for it to keep a Claude model."
                      if openai else
                      "Connect a ChatGPT plan or an OpenAI API key (Settings > Models), or "
                      "use Claude Code for that step to keep a Claude model."))
    if re.search(r"exited with status 127|command not found|No such file or directory", t):
        out.append("A program the step runs is missing: install it (Settings > System > Tools, "
                   "or the entry's install), or change the plan's test or build command.")
    if re.search(r"x509|certificate|CERTIFICATE_VERIFY_FAILED", t):
        out.append("The step could not verify a website's certificate: this is fixed in the "
                   "current Haskap build; update Haskap, then try again.")
    if re.search(r"not reachable through the entry's allow-list|not on its allow-list", t):
        out.append("The step needed a host its entry may not reach: choose an entry that lists "
                   "that host, or a step that works without it.")
    if re.search(r"needs a connected model from a different provider|not_reviewed|"
                 r"no model of another family", t, re.IGNORECASE):
        out.append("The review check needs a second connected model from another provider "
                   "than the one that made the change: connect one (for example Claude with "
                   "ChatGPT), or choose a plan without that review.")
    if re.search(r"no test command was given", t):
        out.append("No test command was given, so the change's tests were not run: give the "
                   "plan the project's test command (for example npm test, node --test or "
                   "pytest -q), adding a small test suite first when the project has none.")
    elif re.search(r"tests? failed|test command", t, re.IGNORECASE):
        out.append("The project's tests failed or its test command is wrong: fix the code, or "
                   "give the plan the project's own test command.")
    if re.search(r"source is not fetched yet|pinned source is missing", t):
        out.append("The entry's pinned source is not downloaded: install the entry from the "
                   "Catalog while online, then try again.")
    return out


# Native Windows adds the causes only it has (its sandbox's checks, refusals, launcher setup).
if sys.platform == "win32":
    from harness.entries import windows_remedies

    register(windows_remedies.hints)


# Returns: The connected models that speak OpenAI's Responses API (what Codex needs), by name;
#   [] when none is or the connections cannot be read.
def _connected_openai() -> list[str]:
    try:
        from harness import providers
        from harness.haskap_agents import hosting
        from harness.ui import step_details

        out = []
        for ref in hosting.connected_refs(paid=True):
            a = providers.adapter_of(ref)
            if a is not None and a.protocol_for("/responses"):
                out.append(step_details.model_name(ref))
        return list(dict.fromkeys(out))
    except Exception:  # noqa: BLE001 - connections that cannot be read: none named
        return []
