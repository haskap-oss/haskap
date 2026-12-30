# adapters/docling_adapter/shim/haskap_docling_service.py
# Purpose: Documents converted on the person's own Docling Serve server, by Docling's own client
#   (docling.service_client.DoclingServiceClient, unmodified), in two halves that never meet:
#   * in the run's jail, Relay is that client with its requests handed to Haskap's sender
#     (adapters/docling_adapter/sender.py) through the run's ask socket: the sender asks the person,
#     and what the server answered comes back in a folder of the run, from which Docling's client
#     builds its results as it builds any other. That jail has neither the server's key nor a way to
#     it. `docling convert-remote` in a run is upstream's own command with this client
#     (haskap_docling_command.py), as is the entry point service (haskap_docling_convert.py);
#   * in the sender's jail (`python -m haskap_docling_service WORK SHA256`), which has them and reaches that
#     server alone, the client itself sends exactly the files the person said yes to (each one's
#     bytes, and the request itself, checked against the sums taken before they were asked, since the
#     run can write where they wait) and keeps each answer.
# Used by: shim/haskap_docling_command.py, shim/haskap_docling_convert.py, sender.py;
#   tests/entries/test_docling_serve.py.
#
# WORK/request.json (of that SHA256): {"sources": [{"file", "name", "sha256"} | {"url"}], "options",
#   "timeout", "concurrency", "watcher"}; WORK/out/<n>.json: each source's ConvertDocumentResponse, in
#   their order; WORK/out/error.txt: why none could be made.

from __future__ import annotations

import hashlib
import json
import os
import socket
import sys
from io import BytesIO
from pathlib import Path

from docling.service_client import DoclingServiceClient, StatusWatcherKind

SENDER = "docling-serve"


# Returns: What Haskap answers the request ``doc`` ({"sent", "text"}).
def _ask(doc: dict) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(os.environ.get("HASKAP_ASK_SOCKET") or "/run/haskap-ask.sock")
        s.sendall(json.dumps(doc).encode() + b"\n")
        with s.makefile("rb") as f:
            return json.loads(f.readline() or b"{}")


# Docling's client, its documents sent by Haskap's sender.
class Relay(DoclingServiceClient):

    def __init__(self, url: str = "", api_key: str = "", **settings) -> None:
        # (Neither the address nor a key is here: the sender has the person's own.)
        super().__init__(url="http://docling-serve", api_key="", **settings)

    # Its server's state is known once the person has said yes: nothing is sent before.
    def health(self):
        return None

    # Returns: Docling's results of ``sources``, in their order, as its own client makes them.
    # Errors: RuntimeError saying why nothing was sent, or why the server made none.
    def _iterate_convert_all_sync(self, sources, headers, resolved, submit_options, in_flight):
        from docling.datamodel.base_models import ConversionStatus
        from docling.datamodel.service.responses import ConvertDocumentResponse

        described, sending, early = [], [], {}
        for source in sources:
            n = len(described)
            described.append(self._describe_source(source))
            limit = self._preflight_limits(descriptor=described[n], limits=resolved.limits)
            if limit is not None:
                early[n] = limit
            else:
                sending.append((n, {"url": source} if isinstance(source, str) else
                                {"file": str(Path(source).resolve())}))
        answered = {}
        if sending:
            print(f"Haskap: sending {len(sending)} documents to your Docling Serve server",
                  file=sys.stderr, flush=True)
            got = _ask({"op": "send", "sender": SENDER, "sources": [s for _n, s in sending],
                        "options": submit_options.model_dump(mode="json", exclude_unset=True),
                        "timeout": self._job_timeout, "concurrency": in_flight,
                        "watcher": self._status_watcher_kind.value})
            if not got.get("sent"):
                raise RuntimeError(got.get("text") or "Haskap could not send them")
            folder = Path(json.loads(got["text"])["folder"])
            answered = {n: folder / f"{i}.json" for i, (n, _s) in enumerate(sending)}
        for n, descriptor in enumerate(described):
            if n in early:
                yield early[n]
                continue
            at = answered[n]
            if not at.is_file():
                yield self._build_failed_conversion_result(
                    descriptor=descriptor, limits=resolved.limits, status=ConversionStatus.FAILURE,
                    error_message="the server gave no answer for it")
                continue
            payload = ConvertDocumentResponse.model_validate_json(at.read_bytes())
            yield self._build_conversion_result(payload, descriptor, resolved.limits)


# Sends what WORK/request.json, whose sum is ``sha256``, names to the server DOCLING_SERVICE_URL names, and keeps each answer.
# Returns: 0, or 1 when the server could not be used at all.
def send(work: Path, sha256: str) -> int:
    from docling.datamodel.base_models import DocumentStream
    from docling.datamodel.service.options import ConvertDocumentsOptions

    out = work / "out"
    out.mkdir(exist_ok=True)
    request = (work / "request.json").read_bytes()
    if hashlib.sha256(request).hexdigest() != sha256:
        (out / "error.txt").write_text("what to send changed after you were asked", encoding="utf-8")
        return 1
    asked = json.loads(request)
    sources = []
    for s in asked["sources"]:
        if "url" in s:
            sources.append(s["url"])
            continue
        data = Path(s["file"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != s["sha256"]:
            (out / "error.txt").write_text(f"{s['name']} changed after you were asked",
                                           encoding="utf-8")
            return 1
        sources.append(DocumentStream(name=s["name"], stream=BytesIO(data)))
    storage = os.environ.get("DOCLING_SERVICE_STORAGE_URL") or ""
    try:
        with DoclingServiceClient(
                url=os.environ["DOCLING_SERVICE_URL"],
                api_key=os.environ.get("DOCLING_SERVICE_API_KEY") or "",
                status_watcher=StatusWatcherKind(asked["watcher"]), job_timeout=asked["timeout"],
                max_concurrency=asked["concurrency"],
                artifact_url_allowlist=[storage] if storage else None) as client:
            client.health()
            options = ConvertDocumentsOptions.model_validate(asked["options"])
            for n, res in enumerate(client.convert_all(source=sources, options=options)):
                # As the server's own answer is written (ConvertDocumentResponse).
                (out / f"{n}.json").write_text(json.dumps({
                    "document": {"filename": str(res.input.file),
                                 "json_content": res.document.export_to_dict()},
                    "status": res.status.value, "processing_time": 0.0,
                    "errors": [e.model_dump(mode="json") for e in res.errors],
                    "timings": {k: v.model_dump(mode="json") for k, v in res.timings.items()},
                    "confidence": res.confidence.model_dump(mode="json")}), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 - said to the person and to the run
        (out / "error.txt").write_text(f"{type(exc).__name__}: {exc}"[:600], encoding="utf-8")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(send(Path(sys.argv[1]), sys.argv[2]))
