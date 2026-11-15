# harness/runtime/media_proxy.py
# Purpose: Handles media requests (images, video, voice, music) that catalog entries send through Haskap's proxy: grant, connection check, price and reservation before sending, the key added here, charge at what the provider reports, and one record per request.
# Used by: harness.runtime.proxy (_Handler routes a media grant's requests here: POST, GET, PUT).
# The same controls as a model request (harness.runtime.proxy), for the services declared in
# harness.providers.media:
# - the entry holds only a grant token (hx-...), presented the way its client presents a key
#   (Authorization: Bearer / Key / Token, x-api-key, xi-api-key); the provider's key is held
#   by the proxy and added here (Adapter.headers), and the client's own credential headers
#   are never passed on;
# - a grant reaches only its own service: a fal grant only fal's documented paths, an OpenAI
#   grant only /images/* and only when its entry is allowed image generation;
# - every request is decided by dispatch_gate (a connection turned off or disconnected, an
#   API connection with no approved spending limit: refused unsent) and sent under the
#   switch's lease, so one turned off while it waits is refused as its bytes go;
# - a billed request (a synchronous one, or a job's submission) is priced from the run's
#   pinned media prices (harness.record.prices.MediaPrice; today's table when the run pinned
#   none), counted against the run's request limit and reserved at its worst case with the
#   run's ledger before it is sent; one that does not fit, or whose cost cannot be bounded,
#   is refused unsent;
# - it is charged at what the provider reports (fal's X-Fal-Billable-Units, ElevenLabs'
#   character-cost, GPT Image's usage, Replicate's outputs or predict_time), else at what
#   the request fixed, else its reservation stands (recorded as usage unknown); a job's
#   reservation is held from submission until a poll or result shows it finished;
# - the URLs in an answer that would take the entry around the proxy (a job's status and
#   result URLs, output files) are rewritten to the proxy, and output files are downloaded
#   from the service's own file hosts only, with no key; a webhook (which would send output
#   outside Haskap) is refused;
# - every request, refused or not, is one row in proxy.jsonl with its provider and family.
# Jobs live in memory with their proxy: a poll for a job this proxy did not submit for the
# same grant is refused.

from __future__ import annotations

import contextlib
import functools
import json
import re
import secrets
import threading
import urllib.error
import urllib.request
import weakref
from dataclasses import dataclass
from typing import Any

from harness import providers
from harness.providers import media

# Upstream bases by proxy path prefix (harness.providers.media.Service.hosts); a dict so a
# test can point a service at a local stand-in. OpenAI Images use the model proxy's
# UPSTREAM["openai"], as OpenAI's model requests do.
UPSTREAM: dict[str, str] = {p: b for s in media.SERVICES.values() for p, b in s.hosts.items() if p}
# File hosts pointed at a local stand-in ({host: "http://127.0.0.1:PORT"}), for tests.
FILE_UPSTREAM: dict[str, str] = {}
# The largest request body read (an image edit's uploads included).
MAX_BODY = 50 * 1024 * 1024
# How long a billed request waits for requests in flight to free money before it is refused.
WAIT_SECONDS = 30.0
# How long one upstream request may take (a synchronous video can take minutes).
TIMEOUT = 600.0
# Client headers passed on, by service (each documents it for a request's behaviour, not
# its credential): Replicate's Prefer (wait) and Cancel-After; ElevenLabs' Accept.
CLIENT_HEADERS = {"replicate": ("Prefer", "Cancel-After"), "elevenlabs": ("Accept",)}
# Statuses a provider documents as refusing a request before any work: nothing is billed.
NOT_PROCESSED = frozenset({400, 401, 403, 404, 413, 422, 429})
_HOST = re.compile(r"^[A-Za-z0-9.\-\[\]:]{1,255}$")


# One billed request: the job its submission started (or the synchronous request itself),
# who it is for, what it was priced and reserved at, and whether it is settled.
@dataclass
class Job:
    service: str
    job_id: str
    grant_id: str
    call_id: str
    request_id: str
    role: str
    model: str
    price: Any
    quote: Any
    reserved: float | None
    settled: bool = False


_JOBS: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_LOCK = threading.Lock()


# Returns: The jobs a proxy state holds, by (service, job id).
def _jobs(state) -> dict[tuple[str, str], Job]:
    with _LOCK:
        return _JOBS.setdefault(state, {})


# Returns: The hx- grant token a media client presented: an Authorization header with any
#   scheme (Bearer, Key, Token) or none, x-api-key or xi-api-key; None when there is none.
def presented_token(headers) -> str | None:
    raw = headers.get("authorization") or ""
    parts = raw.split(None, 1)
    candidates = [parts[-1] if parts else "", headers.get("x-api-key") or "",
                  headers.get("xi-api-key") or ""]
    return next((v.strip() for v in candidates if v.strip().startswith("hx-")), None)


# Returns: Whether the handler's request is a media request this module answers: its grant
#   is on a media service, or on the OpenAI connection and the path is an image path.
def claims(handler) -> bool:
    token = presented_token(handler.headers)
    grant = handler.state.grant_for(token) if token else None
    if grant is None or not grant.adapter:
        return False
    a = providers.adapter(grant.adapter)
    if a is None:
        return False
    if a.kind == providers.MEDIA_KIND:
        return True
    return a.id == "openai" and handler.path.split("?", 1)[0] in media.OPENAI_IMAGES


# Answers one media request end to end (see the module header).
# Inputs: handler is the proxy's _Handler (its state, headers, path, rfile, wfile and its
#   _reject, _refused and _turned_off answers); method is the HTTP method.
# Side effects: Reserves, settles or refuses with the run's ledger; takes one of the run's
#   request-limit slots for a billed request; records one CallRecord; writes the answer.
def handle(handler, method: str) -> None:
    from harness.runtime import dispatch_gate, switchgate
    from harness.runtime.proxy import CallRecord

    state = handler.state
    token = presented_token(handler.headers)
    grant = state.grant_for(token) if token else None
    route = handler.path.split("?", 1)[0]
    call = CallRecord(grant_id=grant.grant_id if grant else "<none>",
                      role=grant.role if grant else "<unknown>",
                      builder_id=grant.builder_id if grant else None,
                      provider=(grant.adapter if grant and grant.adapter else "<unknown>"),
                      route=route, status=0)
    if grant is None:
        return handler._reject(403, "no valid grant presented", call)
    refusal = state.refusal_of(grant)
    if refusal:
        return handler._reject(403, refusal, call)
    a = providers.adapter(grant.adapter)
    if a is None or (a.kind != providers.MEDIA_KIND and a.id != "openai"):
        return handler._reject(403, f"route not permitted: {route}", call)
    try:
        op = media.operation(a.id, method, handler.path)
    except media.Refusal as exc:
        return handler._reject(exc.status, exc.reason, call)
    if op.service == "openai" and media.IMAGE_PERMISSION not in (grant.hosted_tools or ()):
        return handler._reject(403, "making images is not allowed for this grant; not sent",
                               call)
    if "fal_webhook" in handler.path.split("?", 1)[-1] and "?" in handler.path:
        return handler._reject(400, "a webhook would send the output outside Haskap; not sent",
                               call)
    try:
        decision = dispatch_gate.decide(a.id, purpose=dispatch_gate.MODEL, auth=grant.auth,
                                        mode="client")
    except switchgate.Unknown as exc:
        return handler._reject(503, f"{exc}; not sent", call)
    if not decision.ok:
        return handler._refused(a, grant, call, decision)
    if a.id in state.dropped:
        return handler._turned_off(a, grant, call, switchgate.DISCONNECTED)
    key = None
    if op.kind != media.FILE:
        key = state.upstream_key(a.id)
        if not key:
            return handler._reject(502, f"no upstream key for {a.id}", call)
    length = int(handler.headers.get("Content-Length") or 0)
    if length > MAX_BODY:
        return handler._reject(413, "the request is larger than Haskap forwards; not sent", call)
    body = handler.rfile.read(length) if length else b""
    call.call_id = grant.call_id

    job: Job | None = None
    if op.kind in (media.POLL, media.RESULT, media.CANCEL):
        job = _jobs(state).get((op.service, op.job))
        if job is None or job.grant_id != grant.grant_id:
            return handler._reject(404, "no job of this grant has that id; not sent", call)
        call.request_id, call.model = job.request_id, job.model
    elif op.kind in media.BILLED:
        job, why, status = _admit(handler, grant, op, body, call)
        if why:
            return handler._reject(status, why, call)

    url = _url(op, a)
    from harness.paths import is_loopback, local_only

    if local_only() and not is_loopback(url):
        _release(state, job, op)
        return handler._reject(403, "this instance only reaches local stand-ins; the request "
                                    "was not sent", call)
    try:
        status, out, headers = _send(handler, a, op, key, method, url, body, grant)
    except (switchgate.Refused, switchgate.Unknown) as exc:
        # Turned off between the decision and the bytes: not sent, released at nothing.
        _release(state, job, op)
        if isinstance(exc, switchgate.Unknown):
            return handler._reject(503, f"{exc}; not sent", call)
        return handler._refused(a, grant, call, exc.decision)
    except (urllib.error.URLError, OSError) as exc:
        # No answer: what the provider billed is unknown, so a billed request's
        # reservation stays counted.
        if job is not None and op.kind in media.BILLED:
            _settle(state, job, None, "none", None, call)
        return handler._reject(502, "the run ended before the provider answered"
                               if state.stopping else f"upstream unreachable: {exc}", call)
    call.status = status
    if op.kind == media.FILE:
        return _pass_file(handler, call, status, out, headers)
    doc = _json(out, headers)
    _account(state, op, job, status, headers, doc, call)
    if doc is not None:
        svc = media.SERVICES[op.service]
        bases = dict(UPSTREAM)
        new = media.rewrite(svc, doc, _proxy_base(handler), bases)
        if new != doc:
            out = json.dumps(new).encode("utf-8")
    state.record(call)
    with contextlib.suppress(OSError):
        handler.send_response(status)
        handler.send_header("Content-Type", _header(headers, "Content-Type")
                            or "application/octet-stream")
        handler.send_header("Content-Length", str(len(out)))
        handler.end_headers()
        handler.wfile.write(out)


# Prices, counts and reserves one billed request before it is sent.
# Returns: (the Job, "" and 0) when admitted; (None or the job, the refusal, its status)
#   when not: a body that cannot be read (400), a webhook (400), no model or no price for it
#   in the run's table (400), a cost that cannot be bounded (400), the run's request limit
#   (400), or the ledger's reservation refusal (400). Without a ledger nothing is reserved
#   and an unpriced model is forwarded unpriced (as a model request is).
# Side effects: A requests.jsonl row (record_sent); request_limit.take_one (and untake on a
#   later refusal); ledger.reserve_request or ledger.refuse.
def _admit(handler, grant, op, body: bytes, call):
    from harness.record import prices
    from harness.subscription import request_limit

    state = handler.state
    ctype = handler.headers.get("Content-Type") or ""
    try:
        doc, images = _read_body(body, ctype, op)
    except ValueError as exc:
        return None, f"the request could not be read: {exc}; not sent", 400
    if "webhook" in doc or "fal_webhook" in doc:
        return None, "a webhook would send the output outside Haskap; not sent", 400
    try:
        model = media.model_of(op, doc)
    except media.Refusal as exc:
        return None, exc.reason, exc.status
    call.model = model
    ledger = state.ledger
    price = prices.media_price_of(model, getattr(ledger, "prices", None))
    q = None
    refusal = ""
    if price is None and ledger is not None:
        refusal = (f"no price is known for {model} in this run's media price table, so the "
                   "request was not sent")
    elif price is not None:
        try:
            q = media.quote(op, doc, price, images)
        except media.Refusal as exc:
            refusal = exc.reason
    call.request_id = "req-" + secrets.token_hex(6)
    if not refusal:
        refusal = request_limit.take_one(call.request_id, note=grant.note) or ""
        taken = not refusal
    else:
        taken = False
    reserved = None
    if not refusal and ledger is not None:
        _limit, reserved, refusal, _waited = ledger.reserve_request(
            call_id=grant.call_id, request_id=call.request_id, input_usd=q.reserve_usd,
            output_rate=0.0, requested=1, minimum=1, wait=WAIT_SECONDS)
        if refusal:
            reserved = None
            ledger.refuse(grant.call_id, refusal)
    if refusal and taken:
        request_limit.untake(call.request_id)
    state.record_sent({
        "request_id": call.request_id, "call_id": grant.call_id, "grant_id": grant.grant_id,
        "role": grant.role, "provider": op.service, "model": model, "kind": "media",
        "operation": op.kind, "unit": q.unit if q else "", "quantity": q.quantity if q else None,
        "defaulted": q.defaulted if q else None, "tier": q.tier if q else "",
        "bound_usd": round(reserved, 6) if reserved is not None else None, "refused": refusal})
    call.reserved_usd = round(reserved, 6) if reserved is not None else None
    if refusal:
        return None, refusal, 400
    return Job(op.service, "", grant.grant_id, grant.call_id, call.request_id, grant.role,
               model, price, q, reserved), "", 0


# Reads a request body: JSON, or multipart form data (an OpenAI image edit's uploads).
# Returns: (the fields as a dict, the sizes of its input images for an OpenAI edit).
# Errors: ValueError for a body that is neither a JSON object nor readable form data
#   (one error type for every unreadable body, so the caller answers each the same way).
def _read_body(body: bytes, ctype: str, op) -> tuple[dict, list[tuple[int, int]]]:
    if "multipart/form-data" in ctype.lower():
        from email.parser import BytesParser
        from email.policy import HTTP

        msg = BytesParser(policy=HTTP).parsebytes(
            b"Content-Type: " + ctype.encode("latin-1") + b"\r\n\r\n" + body)
        if not msg.is_multipart():
            raise ValueError("the form data has no parts")
        doc: dict[str, Any] = {}
        images = []
        for part in msg.iter_parts():
            name = (part.get_param("name", header="content-disposition") or "").rstrip("[]")
            payload = part.get_payload(decode=True) or b""
            if part.get_filename() is not None:
                if name in ("image", "mask"):
                    images.append(media.raw_image_size(payload))
                continue
            text = payload.decode("utf-8", "replace")
            if name == "n":
                doc[name] = int(text) if text.strip().isdigit() else text
            elif name == "partial_images":
                doc[name] = int(text) if text.strip().isdigit() else 0
            elif name:
                doc[name] = text
        return doc, images
    try:
        doc = json.loads(body or b"{}")
    except ValueError:
        raise ValueError("it is not JSON") from None
    if not isinstance(doc, dict):
        raise ValueError("it is not a JSON object")  # noqa: TRY004 - one error for any unreadable body
    return doc, (media.json_images(doc) if op.service == "openai" else [])


# Returns: The upstream URL of an operation: the service's base for its prefix (UPSTREAM, or
#   the model proxy's for OpenAI), or https://<file host> for a download, plus its path.
def _url(op, a) -> str:
    if op.kind == media.FILE:
        return FILE_UPSTREAM.get(op.file_host, f"https://{op.file_host}") + op.path
    if op.service == "openai":
        from harness.runtime import proxy

        return (proxy.UPSTREAM.get("openai") or a.base_url).rstrip("/") + op.path
    return UPSTREAM[op.prefix].rstrip("/") + op.path


# Sends one media request under the lease on its connection's switch (as the model proxy
# sends a model request: proxy._forward). The key goes in the service's own header; no
# credential is sent to a file host; the client's own headers are dropped but for its
# Content-Type and the few CLIENT_HEADERS. A redirect is never followed.
# Returns: (status, body bytes, headers); for a download, (status, open response, headers).
# Errors: switchgate.Refused or Unknown before a byte is written; URLError or OSError when no
#   answer arrives.
def _send(handler, a, op, key: str | None, method: str, url: str, body: bytes, grant):
    from harness.providers import wire
    from harness.runtime import egress_guard, proxy
    from harness.runtime.provider_keys import fingerprint

    state = handler.state
    req = urllib.request.Request(url, data=body if method in ("POST", "PUT") else None,
                                 method=method)
    if op.kind == media.FILE:
        req.add_header("User-Agent", wire.user_agent())
    else:
        ctype = handler.headers.get("Content-Type")
        if ctype and "\n" not in ctype and "\r" not in ctype:
            req.add_header("Content-Type", ctype)
        for name in CLIENT_HEADERS.get(op.service, ()):
            v = handler.headers.get(name)
            if v and "\n" not in v and "\r" not in v:
                req.add_header(name, v)
        for name, value in a.headers(key or "", state.settings_of(a.id, key)).items():
            req.add_header(name, value)
    lease = functools.partial(proxy._dispatch_lease, a.id,
                              generation=state.generations.get(a.id),
                              fingerprint=fingerprint(key) if key else None,
                              purpose="model", auth=grant.auth, mode="client")
    try:
        resp = egress_guard.urlopen(req, timeout=TIMEOUT, redirects=False, handlers=(
            proxy._TrackedHTTP(state, lease), proxy._TrackedHTTPS(state, lease)))
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            exc.close()
            return 502, json.dumps({"error": {"message": (
                f"the provider answered with a redirect (HTTP {exc.code}); it was not "
                "followed")}}).encode(), None
        return exc.code, exc.read(), exc.headers
    except egress_guard.LocalOnlyRefused as exc:
        return 403, json.dumps({"error": {"message": str(exc.reason)}}).encode(), None
    if op.kind == media.FILE and resp.status == 200:
        return resp.status, resp, resp.headers
    with resp:
        return resp.status, resp.read(), resp.headers


# Passes a downloaded output file on as it arrives, then records the download (free).
def _pass_file(handler, call, status: int, resp, headers) -> None:
    state = handler.state
    try:
        if isinstance(resp, bytes):
            data = resp
            handler.send_response(status)
            handler.send_header("Content-Type", _header(headers, "Content-Type")
                                or "application/octet-stream")
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)
            return
        handler.send_response(status)
        handler.send_header("Content-Type", _header(headers, "Content-Type")
                            or "application/octet-stream")
        size = _header(headers, "Content-Length")
        if size.isdigit():
            handler.send_header("Content-Length", size)
        else:
            handler.close_connection = True
        handler.end_headers()
        while chunk := resp.read(64 * 1024):
            handler.wfile.write(chunk)
    except OSError:
        call.reason = "the entry went away before the file was passed on"
    finally:
        with contextlib.suppress(Exception):
            if not isinstance(resp, bytes):
                resp.close()
        state.record(call)


# Accounts for an answer: a synchronous request is settled at once; a submission is kept as
# a job (or settled at once when it already finished, or at nothing when refused); a poll
# or result that shows the job finished settles it (at what was reported when it succeeded,
# at nothing when it failed, a cancelled job at its reported hardware time or else its
# reservation).
def _account(state, op, job: Job | None, status: int, headers, doc, call) -> None:
    if job is None:
        return
    svc = op.service
    if op.kind in media.BILLED and status >= 400:
        # Refused before any work, or (fal) a server error, "never billed": nothing. Any
        # other error is not assumed free.
        free = status in NOT_PROCESSED or (svc == "fal" and status >= 500)
        return _settle(state, job, 0.0 if free else None, "error", None, call)
    if op.kind == media.SYNC:
        return _settle_done(state, job, headers, doc, call)
    if op.kind == media.SUBMIT:
        jid = media.job_id(svc, doc)
        if not jid:
            call.reason = "the provider named no job to follow; its reservation stands"
            return _settle(state, job, None, "none", None, call)
        job.job_id = jid
        with _LOCK:
            _JOBS.setdefault(state, {})[(svc, jid)] = job
        call.reason = "job submitted; its price is reserved until it finishes"
        if media.job_state(svc, op.kind, status, doc) == media.SUCCEEDED:
            _settle_done(state, job, headers, doc, call)
        return
    if op.kind == media.CANCEL:
        return
    st = media.job_state(svc, op.kind, status, doc)
    if st == media.SUCCEEDED:
        _settle_done(state, job, headers, doc, call)
    elif st == media.FAILED:
        # fal: "Server errors are never billed"; Replicate: "Failed runs of public or
        # official models aren't charged".
        _settle(state, job, 0.0, "failed", None, call)
    elif st == media.CANCELED:
        rep = media.reported(svc, job.price, job.quote, headers, doc) \
            if job.price is not None and job.price.unit == "gpu_second" else None
        if rep is not None and rep.quantity is not None and rep.basis == "reported":
            _settle(state, job, job.price.cost(rep.quantity, job.quote.tier), "reported",
                    rep.quantity, call)
        else:
            # "Canceled runs of official models may still be charged": the reservation stands.
            _settle(state, job, None, "canceled", None, call)


# Settles a finished, successful request at what the provider reported (media.reported).
def _settle_done(state, job: Job, headers, doc, call) -> None:
    if job.price is None:
        return _settle(state, job, None, "unpriced", None, call)
    rep = media.reported(job.service, job.price, job.quote, headers, doc)
    if job.price.unit == "token":
        if rep.basis != "reported":
            return _settle(state, job, None, "none", None, call)
        return _settle(state, job, job.price.token_cost(rep.tokens), "reported", None, call,
                       tokens=rep.tokens)
    if rep.quantity is None:
        return _settle(state, job, None, "none", None, call)
    return _settle(state, job, job.price.cost(rep.quantity, job.quote.tier), rep.basis,
                   rep.quantity, call)


# Ends a billed request once: tells the ledger its cost (None: unknown, its reservation
# stays counted) and fills in the record that settled it.
def _settle(state, job: Job, cost: float | None, basis: str, quantity: float | None, call,
            tokens: dict[str, int] | None = None) -> None:
    with _LOCK:
        if job.settled:
            return
        job.settled = True
    call.request_id, call.model = job.request_id, job.model
    call.reserved_usd = round(job.reserved, 6) if job.reserved is not None else None
    if tokens:
        call.usage = dict(tokens)
        call.tokens = sum(tokens.values())
    elif quantity is not None and job.quote is not None:
        call.usage = {job.quote.unit + "s": quantity}
    call.usage_unknown = cost is None
    if cost is not None:
        call.calculated_usd = round(cost, 6)
        call.exceeded = bool(job.reserved is not None and cost > job.reserved + 1e-9)
    note = {"reported": "charged at what the provider reported",
            "request": "charged at what the request fixed (the provider reports none)",
            "failed": "the job failed; not billed",
            "error": "refused by the provider" if cost == 0 else "an error answer; its "
                     "reservation stands",
            "canceled": "cancelled; its reservation stands"}.get(basis)
    if note and not call.reason:
        call.reason = note
    elif cost is None and not call.reason:
        call.reason = "the provider reported no usage; its reservation stands"
    if state.ledger is not None:
        state.ledger.request_done(job.call_id, job.request_id, cost, job.role, job.model)


# Releases a billed request that was not sent: its reservation at nothing and its
# request-limit slot.
def _release(state, job: Job | None, op) -> None:
    if job is None or op.kind not in media.BILLED:
        return
    from harness.subscription import request_limit

    request_limit.untake(job.request_id)
    with _LOCK:
        job.settled = True
    if state.ledger is not None and job.reserved is not None:
        state.ledger.request_done(job.call_id, job.request_id, 0.0)


# Returns: The answer as JSON when it says it is JSON (or parses as an object), else None.
def _json(out: bytes, headers) -> Any:
    kind = _header(headers, "Content-Type").lower()
    if "json" not in kind and not out[:1] in (b"{", b"["):
        return None
    try:
        return json.loads(out)
    except (ValueError, TypeError):
        return None


# Returns: A header's value or "" (headers may be None).
def _header(headers, name: str) -> str:
    if headers is None:
        return ""
    return str(headers.get(name) or "")


# Returns: The proxy's address as the entry reached it (its Host header, when well formed),
#   for the URLs rewritten in answers.
def _proxy_base(handler) -> str:
    host = handler.headers.get("Host") or ""
    if not _HOST.match(host):
        h, p = handler.server.server_address[:2]
        host = f"{h}:{p}"
    return f"http://{host}"
