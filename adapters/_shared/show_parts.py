# adapters/_shared/show_parts.py
# Purpose: Asks the person about something of any length before an adapter's sender does it on their account
#   (harness.entries.senders): every word of it is shown, in parts where it is long.
# Used by: adapters/copilot_cli_adapter/sender.py, adapters/qwen_code_adapter/sender.py,
#   adapters/spec_kit_adapter/sender.py, adapters/bernstein_adapter/pull_request.py.

from __future__ import annotations

# How much of it one question shows (harness.entries.ask_person.MAX_QUESTION).
PART = 3400


# Returns: The person's answer (harness.entries.senders.Context.ask) to ``question`` about ``shown``, each
#   part of it asked with the way to the next; choice 0 is yes.
def asked(ctx, question: str, shown: str) -> dict:
    parts = [shown[i:i + PART] for i in range(0, len(shown), PART)] or [""]
    at = 0
    while True:
        where = f" (part {at + 1} of {len(parts)})" if len(parts) > 1 else ""
        got = ctx.ask(f"{question}{where}:\n\n{parts[at]}",
                      ["Do it", "Don't do it", *(["Show the next part"] if where else [])])
        if not got.get("answered") or got.get("choice") != 2:
            return got
        at = (at + 1) % len(parts)


# Returns: What the run is told when the person did not say yes in ``got``; "" when they did.
def refused(got: dict, where: str) -> str:
    if got.get("answered") and got.get("choice") == 0:
        return ""
    if got.get("answered"):
        return f"The person chose not to do this on {where}: nothing was sent."
    return f"The person did not answer ({got.get('why') or 'no answer came'}): nothing was sent."
