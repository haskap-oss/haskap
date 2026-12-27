# adapters/vhs_adapter/sender.py
# Purpose: Haskap's sender of VHS's `vhs publish` (a GIF uploaded to vhs.charm.sh, Charm's
#   service, for a link anyone can open), on this computer (harness.entries.senders). The `vhs`
#   command in the host's jail only names the GIF (shim/vhs.py). Here the GIF is copied out of
#   the run's own folders (Context.file: never a file of the person's elsewhere), the person is
#   asked with its name, its size and where it goes, and only on their yes VHS's own pinned
#   `vhs publish` sends that copy, from a jail of its own whose one way out reaches
#   ghost.charm.sh on port 22 alone (publish.go: ghostHost, ghostPort; manifest
#   network.sender_ports). The key VHS makes for itself and the server's key it saw first are
#   kept in the entry's home, outside every run. The link is told to the host, and kept with
#   what was asked and decided in the run's scratch (senders/publish.jsonl).
# Used by: harness.entries.senders (SENDERS, for runs that use VHS),
#   tests/entries/test_vhs_publish.py.

from __future__ import annotations

import json
import re

HOST, PORT = "ghost.charm.sh", 22
RECORD = "publish.jsonl"
# As long as a large recording may take to upload, in seconds.
UPLOAD_S = 600
LINK = re.compile(r"https://\S+")


# Returns: {"sent", "text"} for `vhs publish` of the GIF ``req`` names ({"file"}), in the run
#   whose sender context is ``ctx`` (harness.entries.senders.Context).
def publish(req: dict, ctx) -> dict:
    from harness.entries import homes, install, senders
    from harness.ui.words import tr

    # Keeps what was asked and decided. Returns: The answer to the host.
    def said(sent: bool, text: str, **more) -> dict:
        ctx.folder.mkdir(parents=True, exist_ok=True)
        with (ctx.folder / RECORD).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"file": str(req.get("file") or ""), "sent": sent, "said": text,
                                 **more}, ensure_ascii=False) + "\n")
        return {"sent": sent, "text": text}

    installed = install.installed(ctx.entry)
    if installed is None:
        return said(False, tr("VHS is not installed as pinned here: nothing was published."))
    work = ctx.work("publish")
    try:
        try:
            gif = ctx.file(str(req.get("file") or ""), work / "recording.gif")
        except ValueError as exc:
            return said(False, tr("Nothing was published: {why}", why=str(exc)))
        with gif.open("rb") as fh:
            if fh.read(6) not in (b"GIF87a", b"GIF89a"):
                return said(False, tr("Nothing was published: {why}", why="must pass a GIF file"))
        name = re.sub(r"[^\w .-]", "_", str(req["file"]).replace("\\", "/").rpartition("/")[2])
        size = f"{gif.stat().st_size / 1e6:.1f} MB"
        got = ctx.ask(tr("Publish the recording {name} ({size}) on vhs.charm.sh? It is uploaded "
                         "to Charm, the makers of VHS, and anyone with its link can see it. "
                         "Haskap cannot take it down again.", name=name, size=size),
                      [tr("Publish it"), tr("Don't publish it")])
        if not got.get("answered") or got.get("choice") != 0:
            if got.get("answered"):
                return said(False, tr("The person chose not to publish it: nothing was sent."),
                            decision="declined")
            return said(False, tr("The person did not answer: nothing was published."),
                        decision="unanswered", why=got.get("why") or "")
        from pathlib import Path

        kept = homes.home(ctx.entry.id) / "publish"
        kept.mkdir(parents=True, exist_ok=True)
        rel = Path("vhs.exe" if install.platform_key().startswith("windows") else "vhs")
        last, reached = ctx.jailed(
            [str(installed / rel), "publish", str(gif)],
            env={"HOME": str(kept), "XDG_DATA_HOME": str(kept), "LOCALAPPDATA": str(kept),
                 "TMPDIR": str(work), "LANG": "C.UTF-8", "TERM": "dumb"},
            ro=[installed], rw=[work, kept], chdir=work, ports={HOST: (PORT,)},
            timeout_s=UPLOAD_S)
        out = str(last.get("output") or last.get("reason") or "").strip()
        link = LINK.search(out)
        if last.get("returncode") == 0 and link:
            return said(True, link.group(0), decision="yes", reached=reached)
        return said(False, tr("The person said yes, but VHS could not publish it: {why}",
                              why=out[-300:] or "no reason given"), decision="yes",
                    reached=reached)
    finally:
        senders.done(work)


SENDERS = {"vhs-publish": publish}
