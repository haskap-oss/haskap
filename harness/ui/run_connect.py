# harness/ui/run_connect.py
# Purpose: What a run needs connected that is not: the Connect a run's page offers in place when
#   a run stopped or was refused because something was not connected. Two kinds:
#   * an entry's own account (harness.entries.accounts, declared in its manifest's ``accounts``)
#     whose name its run's failure names (a step refused for it, what its process printed);
#   * a connection in Model providers that Haskap's proxy refused a request of the run for: no
#     key that makes images (harness.runtime.images.CONNECT: an OpenAI or an OpenRouter key), no
#     Gemini key (harness.runtime.gemini.CONNECT, harness.runtime.cloud_tts.CONNECT), no OpenAI
#     key for speech (harness.runtime.speech.CONNECT), or no key for a provider at all ("no
#     upstream key for <id>"), as its proxy log (proxy.jsonl) records each refusal.
#   Only what is still not connected is listed, so a Connect disappears once it is done; the page
#   then offers Resume (harness.ui.host_runs.resume) for a run that can resume.
# Used by: harness.ui.host_runs.view ("connect"), tests/ui/test_run_connect.py.

from __future__ import annotations

import json
import re
from pathlib import Path

MAX_LINES = 5000
_NO_KEY = re.compile(r"no upstream key for ([a-z0-9-]+)")


# Returns: {provider id: True} for the providers whose refusal ``reason`` names.
def _providers_named(reason: str) -> list[str]:
    from harness.runtime import cloud_tts, gemini, images, speech

    out = []
    if images.CONNECT in reason:
        out += list(images.PAYERS)
    if gemini.CONNECT in reason or cloud_tts.CONNECT in reason:
        out.append("gemini")
    if speech.CONNECT in reason:
        out.append("openai")
    m = _NO_KEY.search(reason)
    if m:
        out.append(m.group(1))
    return out


# Returns: The reasons of the requests the run's proxy refused (its proxy.jsonl), newest last.
def _refusals(folder: Path | None) -> list[str]:
    if folder is None:
        return []
    try:
        lines = (Path(folder) / "proxy.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for ln in lines[-MAX_LINES:]:
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("reason") and int(row.get("status") or 0) >= 400:
            out.append(str(row["reason"]))
    return out


# Returns: Whether provider route ``pid`` is connected now (its key or sign-in saved).
def _connected(pid: str) -> bool:
    try:
        from harness.providers import accounts

        r = accounts.routes().get(pid)
    except Exception:  # noqa: BLE001 - a connection whose state cannot be read is offered
        return False
    return bool(r is not None and r.connected)


# Returns: The provider's name as Settings shows it.
def _provider_name(pid: str) -> str:
    from harness import providers

    a = providers.adapter(pid)
    return a.name if a is not None else pid


# Returns: What run ``folder`` (None for a run that did not start) of entry ``entry_id`` needs
#   connected that is not: [{"kind": "account", "account": accounts.status row} | {"kind":
#   "provider", "id", "name"}], in the order found, each once. ``texts`` are its words of why
#   it stopped (its status detail, what its process printed).
def needed(folder: Path | None, entry_id: str, texts: list[str]) -> list[dict]:
    out: list[dict] = []
    words = "\n".join(t for t in texts if t)
    refused = _refusals(folder)
    seen: set[str] = set()
    for reason in refused + [words]:
        for pid in _providers_named(reason):
            if pid in seen:
                continue
            seen.add(pid)
            if not _connected(pid):
                out.append({"kind": "provider", "id": pid, "name": _provider_name(pid)})
    if entry_id:
        from harness.entries import accounts, named_servers, registry

        try:
            m = registry.get(str(entry_id)).manifest
        except (ValueError, AttributeError):
            m = None
        ids = [*(getattr(m, "accounts", ()) or ()), *named_servers.of(str(entry_id))]
        said = (words + "\n" + "\n".join(refused)).lower()
        # (Matched by its English name, then shown in the person's language. How one stands is asked only of those
        # named, mostly none: telling which entries can use it reads the whole catalog.)
        named = [i for i in ids if (a := accounts.ACCOUNTS.get(i)) is not None
                 and (a.name.lower() in said or f"{a.id} account" in said)]
        for row in accounts.status(named) if named else []:
            if not row["connected"]:
                out.append({"kind": "account", "account": accounts.shown([row])[0]})
    return out
