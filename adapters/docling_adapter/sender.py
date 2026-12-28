# adapters/docling_adapter/sender.py
# Purpose: Haskap's sender of documents to the person's own Docling Serve server, on this computer
#   (harness.entries.senders), for Docling's entry point service and its agent mode's `docling
#   convert-remote`. The run's jail only names the documents, web addresses and settings
#   (shim/haskap_docling_service.py: Relay). Here each document is copied out of the run's own folders
#   (Context.file: never a file of the person's elsewhere), the person is asked with the server, every
#   name and size, the addresses the server would fetch and every setting it would be given, and only
#   on their yes Docling's own client sends them, from a jail of its own whose one way out reaches that
#   server (and the file storage it hands results out from, when the account names one) alone. The
#   address and key are the person's docling-serve account's, and are in no other jail
#   (accounts.yaml, network.sender_account_ports). What came back is left in the run's scratch, where
#   the run reads it; what was asked and decided is kept there too (senders/docling-serve.jsonl).
# Used by: harness.entries.senders (SENDERS), tests/entries/test_docling_serve.py.

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
RECORD = "docling-serve.jsonl"
# The longest the server may work on one request, in seconds: as long as an entry point that reads many
# documents may take.
LIMIT_S = 7200
# How many documents and addresses the question lists by name (the rest counted), and how long its
# settings may be to be shown whole.
SHOWN, SETTINGS = 40, 1500
WATCHERS = ("websocket", "polling")


# Returns: ``n`` bytes as a person reads them.
def _size(n: int) -> str:
    return f"{n / 1_000_000:.1f} MB" if n >= 1_000_000 else f"{max(1, round(n / 1000))} KB"


# Returns: {host: ports} of the server at ``url`` and the file ``storage`` it may have, as the sender's
#   way out takes them, and the server as the person reads it (its scheme, host and port).
# Errors: ValueError for an address Docling's client cannot use.
def server(url: str, storage: str = "") -> tuple[dict[str, tuple[int, ...]], str]:
    ports: dict[str, set[int]] = {}
    for at in (url, *((storage,) if storage else ())):
        try:
            u = urlsplit(at.strip())
            host, port = (u.hostname or "").lower(), u.port
        except ValueError:
            u, host, port = None, "", None
        if u is None or u.scheme not in ("http", "https") or not host or "@" in u.netloc:
            raise ValueError("an address of its account is not one Docling's client can use "
                             "(http://host:port or https://host:port, with no login in it)")
        ports.setdefault("127.0.0.1" if host == "localhost" else host, set()).add(
            port or (443 if u.scheme == "https" else 80))
    u = urlsplit(url.strip())
    return {h: tuple(sorted(p)) for h, p in ports.items()}, f"{u.scheme}://{u.netloc}"


# Returns: What the person is asked to say yes to: ``files`` ([(name, bytes)]) and ``urls`` sent to the
#   server at ``where`` with ``settings``.
def question(where: str, files: list[tuple[str, int]], urls: list[str], settings: dict) -> str:
    from harness.ui.words import tr

    lines = [f"- {n} ({_size(s)})" for n, s in files] + [f"- {u}" for u in urls]
    more = len(lines) - SHOWN
    said = tr("Send these to your Docling Serve server at {where}? It converts them there and sends "
              "back what they say.", where=where) + "\n\n" + "\n".join(lines[:SHOWN])
    if more > 0:
        said += "\n" + tr("and {n} more", n=more)
    if settings:
        said += "\n\n" + tr("With these settings:") + " " + ", ".join(
            f"{k}: {json.dumps(v, ensure_ascii=False)}" for k, v in settings.items())
    return said


# Returns: {"sent", "text"} for the documents ``req`` names ({"sources": [{"file"} | {"url"}],
#   "options", "timeout", "concurrency", "watcher"}) in the run whose sender context is ``ctx``
#   (harness.entries.senders.Context): "text" says, as JSON, the folder their answers are in, or why
#   nothing was sent.
def convert(req: dict, ctx) -> dict:
    from harness.entries import accounts, install, senders
    from harness.ui.words import tr

    # Keeps what was asked and decided. Returns: The answer to the run.
    def said(sent: bool, text: str, **more) -> dict:
        ctx.folder.mkdir(parents=True, exist_ok=True)
        with (ctx.folder / RECORD).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"sent": sent, "said": text, **more}, ensure_ascii=False) + "\n")
        return {"sent": sent, "text": text}

    saved = accounts.env_for(ctx.entry.manifest)
    url = saved.get("DOCLING_SERVICE_URL", "").strip()
    if not url:
        return said(False, tr("Connect your Docling Serve server on Docling's page first: nothing "
                              "was sent."))
    installed = install.installed(ctx.entry)
    if installed is None:
        return said(False, tr("Docling is not installed as pinned here: nothing was sent."))
    storage = saved.get("DOCLING_SERVICE_STORAGE_URL", "").strip()
    work = ctx.work("docling")
    try:
        ports, where = server(url, storage)
        sources, files, urls = [], [], []
        for s in req.get("sources") or ():
            if s.get("url"):
                address = str(s["url"])
                if not address.startswith(("http://", "https://")) or not address.isprintable():
                    raise ValueError(f"{address[:80]!r} is not a web address")
                urls.append(address)
                sources.append({"url": address})
                continue
            # (Each under a folder of its own: two of one name are two documents.)
            folder = work / "in" / str(len(sources))
            folder.mkdir(parents=True)
            name = str(s.get("file") or "").replace("\\", "/").rpartition("/")[2]
            if not name.isprintable():
                raise ValueError(f"{name!r} is not a name that can be shown")
            at = ctx.file(str(s.get("file") or ""), folder / name)
            with at.open("rb") as fh:
                sha = hashlib.file_digest(fh, "sha256").hexdigest()
            files.append((name, at.stat().st_size))
            sources.append({"file": str(at), "name": name, "sha256": sha})
        if not sources:
            raise ValueError("no document was named")
        settings = dict(req.get("options") or {})
        if len(json.dumps(settings)) > SETTINGS:
            raise ValueError("its settings are too long to show")
        watcher = str(req.get("watcher") or WATCHERS[0])
        request = json.dumps({
            "sources": sources, "options": settings, "timeout": float(req.get("timeout") or 300),
            "concurrency": int(req.get("concurrency") or 8),
            "watcher": watcher if watcher in WATCHERS else WATCHERS[0]}).encode()
    except (ValueError, OSError) as exc:
        senders.done(work)
        return said(False, tr("Nothing was sent: {why}", why=str(exc)))
    # (The JSON its client reads is always asked for: no setting of the person's to weigh.)
    shown = {k: v for k, v in settings.items() if k != "to_formats"}
    got = ctx.ask(question(where, files, urls, shown), [tr("Send them"), tr("Don't send them")])
    if not got.get("answered") or got.get("choice") != 0:
        senders.done(work)
        if got.get("answered"):
            return said(False, tr("The person chose not to send them: nothing was sent."),
                        decision="declined")
        return said(False, tr("The person did not answer: nothing was sent."),
                    decision="unanswered", why=got.get("why") or "")
    (work / "request.json").write_bytes(request)
    ca = accounts.files_for(ctx.entry.manifest).get("DOCLING_SERVICE_CA_FILE")
    env = {"HOME": str(work), "TMPDIR": str(work), "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(HERE / "shim"),
           "HF_HUB_OFFLINE": "1", "DO_NOT_TRACK": "1",
           **{k: saved[k] for k in ("DOCLING_SERVICE_URL", "DOCLING_SERVICE_API_KEY",
                                    "DOCLING_SERVICE_STORAGE_URL") if saved.get(k)}}
    if ca:
        (work / "ca.pem").write_text(ca, encoding="utf-8")
        env["SSL_CERT_FILE"] = str(work / "ca.pem")
    interpreter = install.interpreter_root(installed)
    last, reached = ctx.jailed(
        [str(install.venv_python(installed / "venv")), "-m", "haskap_docling_service", str(work),
         hashlib.sha256(request).hexdigest()],
        env=env, ro=[installed, HERE / "shim", *((interpreter,) if interpreter else ())], rw=[work],
        chdir=work, ports=ports, timeout_s=LIMIT_S)
    shutil.rmtree(work / "in", ignore_errors=True)
    out = work / "out"
    if last.get("returncode") == 0:
        return said(True, json.dumps({"folder": str(out)}), decision="yes", server=where,
                    documents=len(sources), reached=reached)
    try:
        why = (out / "error.txt").read_text(encoding="utf-8")
    except OSError:
        why = str(last.get("output") or last.get("reason") or "").strip()[-300:]
    senders.done(work)
    return said(False, tr("The person said yes, but your Docling Serve server could not convert "
                          "them: {why}", why=why or "no reason given"), decision="yes",
                server=where, reached=reached)


SENDERS = {"docling-serve": convert}
