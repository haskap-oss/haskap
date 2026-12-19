# adapters/gstack_adapter/sender.py
# Purpose: gstack-upgrade's upgrade, done by Haskap on this computer with the person's approval
#   (harness.entries.senders). Upstream's gstack-upgrade replaces its install folder with
#   gstack's newest release from GitHub; a run's gstack is Haskap's pinned installation, read-only
#   in its jail. So, at its upgrade step (gstack's brief), the run's agent runs
#   `gstack-upgrade-request` (shim/gstack-upgrade-request), which only asks Haskap through the
#   run's ask socket; here, outside every jail the model drives, Haskap reads gstack's newest
#   release from its repository itself (adapters/gstack_adapter/upgrade.py latest), asks the
#   person with what it would install, and on their yes starts installing it as this computer's
#   own pin of gstack (harness.entries.local_pins), in a process of its own that outlives the
#   run. The run keeps the version it started with; the next runs use the new one once it is
#   installed, and gstack's Setup says how it goes and offers going back to Haskap's version.
# Used by: harness.entries.senders (SENDERS, for runs that use gstack),
#   tests/entries/test_gstack_upgrade.py.

from __future__ import annotations


# Returns: {"sent": whether an upgrade was started, "text": what to tell the agent}, for request
#   ``req`` ({"op": "send", "sender": "gstack-upgrade"}) of a run whose gstack is ctx.entry.
def upgrade(req: dict, ctx) -> dict:
    from adapters.gstack_adapter import upgrade as up
    from harness.entries import local_pins
    from harness.ui.words import tr

    entry = ctx.entry
    now = {"tag": entry.manifest.upstream.tag, "commit": entry.manifest.upstream.commit}
    rec = local_pins.read(entry.id)
    if rec and rec.get("state") in ("approved", "installing") and local_pins._locked(entry.id):
        return {"sent": False, "text": tr("gstack {tag} is being installed already; the next "
                                          "runs use it once it is.", tag=rec.get("tag") or "")}
    try:
        target = up.latest()
    except Exception as exc:  # noqa: BLE001 - said to the agent, nothing changed
        return {"sent": False, "text": tr("Haskap could not read gstack's newest release from "
                                          "GitHub ({error}); nothing was changed.",
                                          error=str(exc)[:200])}
    if not up.newer(target, now):
        return {"sent": False, "text": tr("You're on gstack {tag}, its newest release.",
                                          tag=now["tag"])}
    question = tr(
        "Upgrade gstack from {old} to {new}, its newest release? Haskap fetches that release "
        "from GitHub at its exact commit, with what it needs that {old} does not (a newer Bun "
        "by the sha256 gstack records, a newer Chrome for its browser, its sha256 recorded "
        "when Haskap first fetches it), and builds it on this computer from gstack's own "
        "lockfile. This run stays on {old}; the next runs use {new} once it is installed. "
        "Skills it adds ask you every time until Haskap reviews them. gstack's Setup can take "
        "you back to {shipped}, the version this Haskap ships.",
        old=now["tag"], new=target["tag"], shipped=local_pins.shipped_pin(entry)["tag"])
    yes, no = tr("Upgrade"), tr("Not now")
    got = ctx.ask(question, [yes, no])
    if not got.get("answered") or got.get("choice") != 0:
        return {"sent": False, "text": tr("The person did not approve the upgrade; gstack stays "
                                          "on {tag}.", tag=now["tag"])}
    try:
        local_pins.approve(entry, target, run=str(req.get("run") or ""))
        local_pins.start(entry.id)
    except (OSError, ValueError) as exc:
        return {"sent": False, "text": tr("The upgrade could not start ({error}); gstack stays "
                                          "on {tag}.", error=str(exc)[:200], tag=now["tag"])}
    return {"sent": True, "text": tr(
        "Approved: Haskap is installing gstack {new} on this computer. This run stays on {old}; "
        "the next runs use {new} once it is installed (gstack's Setup says how it goes).",
        new=target["tag"], old=now["tag"])}


SENDERS = {"gstack-upgrade": upgrade}
