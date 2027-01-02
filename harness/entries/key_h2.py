# harness/entries/key_h2.py
# Purpose: HTTP/2 through the KeyGate (harness.entries.intercept), for a service whose client
#   speaks it (gRPC: Modal, AlphaGenome, MotherDuck; Service.h2): the jail's client's connection
#   (TLS ended here, "h2" agreed) and the service's (TLS checked here, "h2" agreed) each an
#   h2.connection.H2Connection (the h2 library, pinned in requirements.lock). Each stream the
#   client opens is opened at the service with its headers given the account's key where the
#   gate puts it on HTTP/1.1 (a header that carries a credential, its :path's documented query
#   parameters and prefixes); its data, trailers (gRPC's status), ends and resets are carried
#   both ways as they come, each side's flow control kept (data waits for its window). A
#   request whose body takes a key (its service's JSON or form fields: Service.body; not a gRPC
#   message) is read whole first, the key put in as on HTTP/1.1, its content-length made again,
#   then sent. Server push is off.
# Used by: harness.entries.intercept (KeyGate._stand_in), tests/entries/test_machine_keys.py.

from __future__ import annotations

import contextlib
import re
import select

# The most of a request body read whole to put a key in it (as intercept.MAX_BODY).
MAX_BODY = 64 * 1024 * 1024


_FIELD = re.compile(rb"[!#$%&'*+.^_`|~0-9a-z-]+")
_PSEUDO = (b":method", b":scheme", b":authority", b":path", b":protocol")


# Returns: ``fields`` of a request (or its trailers), which every service reads alike: names in small letters, each pseudo field
#   once and in no trailers, and no line end in a value. (h2 checks a length only under its own name, and a proxy before the
#   service may write them as HTTP/1, where such a one ends the request elsewhere.)
# Errors: EOFError for any other.
def _sound(fields, trailers: bool = False):
    first = [k for k, _v in fields if k in _PSEUDO]
    if (trailers and first) or len(set(first)) < len(first) or any(
            (k not in _PSEUDO and not _FIELD.fullmatch(k)) or re.search(rb"[\0\r\n]", v) for k, v in fields):
        raise EOFError
    return fields


# Carries HTTP/2 between ``cli`` (the jail's client, TLS ended here) and ``srv`` (the service)
# until either ends, each request's keys put in (``target`` and ``header``: the gate's own rules,
# given a header's name and value and the list ``used`` notes into; ``body``: given a request's
# body, its content type, the swaps, ``used`` and its path, for a request whose body takes a key);
# ``record(method, path, used)`` is called for each stream a key was put in, as it is sent on; the
# record it returns (None when no key was) is given its "status" once the stream is answered.
# ``answer``, given an answer's (or its trailers') headers, gives them with the keys taken out
# (intercept._scrub_fn); None leaves them as they are. (Its data, a gRPC message, as it is.)
def relay(cli, srv, swaps, target, header, record, body=None, answer=None) -> None:
    import h2.config
    import h2.connection
    import h2.events as ev
    import h2.exceptions
    import h2.settings

    down = h2.connection.H2Connection(h2.config.H2Configuration(
        client_side=False, header_encoding=None, validate_inbound_headers=False,
        normalize_inbound_headers=False))
    up = h2.connection.H2Connection(h2.config.H2Configuration(
        client_side=True, header_encoding=None, validate_inbound_headers=False,
        normalize_inbound_headers=False))
    down.initiate_connection()
    up.local_settings = h2.settings.Settings(client=True, initial_values={
        h2.settings.SettingCodes.ENABLE_PUSH: 0})
    up.initiate_connection()
    to_up: dict[int, int] = {}
    to_down: dict[int, int] = {}
    # What waits to be sent on each side's stream: ("data", bytes) | ("trailers", headers) |
    # ("end",).
    queues: dict[tuple[str, int], list] = {}
    seen: dict[int, dict] = {}
    # Requests read whole before they are sent (their body takes a key): client stream id ->
    # {"headers", "data", "used", "ctype", "trailers"}.
    held: dict[int, dict] = {}
    in_body = [x for x in swaps if x.service.body or getattr(x, "kind", "") == "nostr"]

    def release(sid: int) -> None:
        r = held.pop(sid)
        data = bytes(r["data"])
        if body is not None:
            data = body(data, r["ctype"], swaps, r["used"], r["seen"]["path"])
        out = [(k, str(len(data)).encode() if k.lower() == b"content-length" else v)
               for k, v in r["headers"]]
        uid = up.get_next_available_stream_id()
        to_up[sid], to_down[uid] = uid, sid
        seen[uid] = r["seen"]
        seen[uid]["record"] = record(r["seen"]["method"], r["seen"]["path"], r["used"])
        up.send_headers(uid, out, end_stream=not data and not r["trailers"])
        if data:
            put("up", up, uid, ("data", data))
        if r["trailers"]:
            put("up", up, uid, ("trailers", r["trailers"]))
        elif data:
            put("up", up, uid, ("end",))

    def flush(side: str, conn, sid: int) -> None:
        q = queues.get((side, sid))
        while q:
            kind = q[0][0]
            try:
                if kind == "data":
                    data = q[0][1]
                    room = min(conn.local_flow_control_window(sid), conn.max_outbound_frame_size)
                    if room <= 0 and data:
                        return
                    conn.send_data(sid, data[:room])
                    if len(data) > room:
                        q[0] = ("data", data[room:])
                        continue
                elif kind == "trailers":
                    conn.send_headers(sid, q[0][1], end_stream=True)
                else:
                    conn.end_stream(sid)
            except (h2.exceptions.StreamClosedError, h2.exceptions.ProtocolError, KeyError):
                q.clear()
                return
            q.pop(0)

    def put(side: str, conn, sid: int, item) -> None:
        queues.setdefault((side, sid), []).append(item)
        flush(side, conn, sid)

    def from_client(events) -> None:
        for e in events:
            if isinstance(e, ev.RequestReceived):
                used: list = []
                out = []
                for k, v in _sound(e.headers):
                    name, value = k.decode("latin-1"), v.decode("latin-1")
                    if name == ":path":
                        value = target(value, swaps, used)
                    elif not name.startswith(":"):
                        value = header(name, value, swaps, used)
                    out.append((k, value.encode("latin-1")))
                h = dict(e.headers)
                info = {"method": h.get(b":method", b"").decode("latin-1"),
                        "path": h.get(b":path", b"").decode("latin-1"), "used": used}
                ctype = h.get(b"content-type", b"").decode("latin-1")
                if in_body and body is not None and e.stream_ended is None \
                        and not ctype.startswith("application/grpc"):
                    held[e.stream_id] = {"headers": out, "data": bytearray(), "used": used,
                                         "ctype": ctype, "trailers": None, "seen": info}
                    continue
                uid = up.get_next_available_stream_id()
                to_up[e.stream_id], to_down[uid] = uid, e.stream_id
                seen[uid] = info
                info["record"] = record(info["method"], info["path"], used)
                up.send_headers(uid, out, end_stream=e.stream_ended is not None)
            elif isinstance(e, ev.DataReceived):
                down.acknowledge_received_data(e.flow_controlled_length, e.stream_id)
                if e.stream_id in held:
                    held[e.stream_id]["data"] += e.data
                    if len(held[e.stream_id]["data"]) > MAX_BODY:
                        raise EOFError
                elif e.stream_id in to_up:
                    put("up", up, to_up[e.stream_id], ("data", e.data))
            elif isinstance(e, ev.TrailersReceived) and e.stream_id in held:
                held[e.stream_id]["trailers"] = _sound(e.headers, True)
                release(e.stream_id)
            elif isinstance(e, ev.TrailersReceived) and e.stream_id in to_up:
                put("up", up, to_up[e.stream_id], ("trailers", _sound(e.headers, True)))
            elif isinstance(e, ev.StreamEnded) and e.stream_id in held:
                release(e.stream_id)
            elif isinstance(e, ev.StreamEnded) and e.stream_id in to_up:
                q = queues.get(("up", to_up[e.stream_id])) or []
                if not (q and q[-1][0] == "trailers"):
                    put("up", up, to_up[e.stream_id], ("end",))
            elif isinstance(e, ev.StreamReset) and e.stream_id in to_up:
                with contextlib.suppress(h2.exceptions.StreamClosedError,
                                         h2.exceptions.ProtocolError):
                    up.reset_stream(to_up[e.stream_id], e.error_code)
            elif isinstance(e, ev.WindowUpdated):
                for (side, sid) in list(queues):
                    if side == "down" and (e.stream_id in (0, sid)):
                        flush("down", down, sid)
            elif isinstance(e, ev.ConnectionTerminated):
                raise EOFError

    def from_service(events) -> None:
        for e in events:
            cid = to_down.get(getattr(e, "stream_id", 0) or 0)
            if isinstance(e, ev.ResponseReceived) and cid:
                info = seen.get(e.stream_id) or {}
                status = int(dict(e.headers).get(b":status", b"0") or 0)
                if info.get("record") is not None:
                    info["record"]["status"] = status
                down.send_headers(cid, answer(e.headers) if answer else e.headers,
                                  end_stream=e.stream_ended is not None)
            elif isinstance(e, ev.DataReceived):
                up.acknowledge_received_data(e.flow_controlled_length, e.stream_id)
                if cid:
                    put("down", down, cid, ("data", e.data))
            elif isinstance(e, ev.TrailersReceived) and cid:
                put("down", down, cid, ("trailers", answer(e.headers) if answer else e.headers))
            elif isinstance(e, ev.StreamEnded) and cid:
                q = queues.get(("down", cid)) or []
                if not (q and q[-1][0] == "trailers"):
                    put("down", down, cid, ("end",))
            elif isinstance(e, ev.StreamReset) and cid:
                with contextlib.suppress(h2.exceptions.StreamClosedError,
                                         h2.exceptions.ProtocolError):
                    down.reset_stream(cid, e.error_code)
            elif isinstance(e, ev.WindowUpdated):
                for (side, sid) in list(queues):
                    if side == "up" and (e.stream_id in (0, sid)):
                        flush("up", up, sid)
            elif isinstance(e, ev.ConnectionTerminated):
                raise EOFError

    def send() -> None:
        for conn, sock in ((down, cli), (up, srv)):
            data = conn.data_to_send()
            if data:
                sock.sendall(data)

    try:
        send()
        while True:
            ready = [s for s in (cli, srv) if s.pending()]
            if not ready:
                ready, _, _ = select.select([cli, srv], [], [], 300)
                if not ready:
                    return
            for sock in ready:
                data = sock.recv(65536)
                if not data:
                    return
                if sock is cli:
                    from_client(down.receive_data(data))
                else:
                    from_service(up.receive_data(data))
            send()
    except (EOFError, OSError, h2.exceptions.ProtocolError):
        with contextlib.suppress(Exception):
            send()
