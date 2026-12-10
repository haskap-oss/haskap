# harness/crews/transport.py
# Purpose: How one Haskap reaches another for Crews: Iroh (IrohTransport), whose QUIC
#   connections are end-to-end encrypted with TLS 1.3 and authenticated by each side's key, so
#   the far end of a connection is known to hold its Crew ID; directly when the two can reach
#   each other (the same Wi-Fi, a hole punched through both routers), else through one of
#   Iroh's public relays, which forward packets they cannot read. And an in-process stand-in
#   for tests (MemoryTransport).
# Used by: harness.crews.node, tests/crews.
#
# Every connection, either way, carries requests: a frame and an optional body
# (harness.crews.wire), each on a stream of its own, answered by one frame. An incoming
# connection is asked about first (``authorize``): one from a Crew ID that is not one of your
# people, not in a crew with you and not adding you right now is closed before any stream is
# read. A body is
# written to a file in ``incoming`` as it arrives, its SHA-256 checked before the handler sees
# it, and removed after the handler returns (a handler keeps what it needs by moving it).
#
# Iroh's own discovery (n0's DNS, preset_n0) lets a Crew ID alone be reached: your Haskap
# publishes which relay it is at and how to reach it directly, signed with your key, and finds
# others' the same way. ``local``: no relay and no discovery, only addresses the caller gives
# (tests, on 127.0.0.1). The direct addresses a link or a hello gives (addr) are the public ones
# first (reachable_first): a computer on a VPN (Tailscale's 100.x, say) or with Docker's bridges
# has more than MOST_ADDRS, and a teammate who cannot reach the rest still has the relay.

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import logging
import os
import secrets
import shutil
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from harness.crews import store, wire

_log = logging.getLogger(__name__)
# How long a request may take when the caller gives no time (a body takes longer).
REQUEST_SECONDS = 30.0
# How long reaching a Haskap may take.
CONNECT_SECONDS = 20.0
# Requests handled at once.
WORKERS = 8
CHUNK = 256 * 1024
# Files arriving at once: from one Haskap, and in all; and the room a file must leave on disk.
BODIES_PER_PEER = 2
BODIES_MOST = 8
KEEP_FREE = 1024 * 1024 * 1024
# The most direct addresses a link or a hello gives.
MOST_ADDRS = 8

# authorize(crew_id) -> "trusted" | "crew" | "adding" | "" ; handler(crew_id, how, msg, body)
Authorize = Callable[[str], str]
Handler = Callable[[str, str, dict, "Path | None"], dict]


# The other Haskap could not be reached, or did not answer (in the person's words).
class Unreachable(RuntimeError):
    pass


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


# Returns: Direct addresses ``addrs`` ("ip:port", "[ip]:port") in the order a teammate can most
#   likely use them, at most MOST_ADDRS: public ones first, then private networks' (a LAN,
#   Docker's bridges, ZeroTier's), then the rest (a VPN's 100.64.0.0/10 such as Tailscale's or
#   NetBird's, link-local, anything unreadable); each group keeps the order given. Iroh lists
#   them by number, so a computer with a VPN and a few Docker bridges would otherwise cut off the
#   public address its relay found.
def reachable_first(addrs) -> list[str]:
    def rank(text: str) -> int:
        host = text.rsplit(":", 1)[0].strip("[]")
        try:
            ip = ipaddress.ip_address(host.split("%", 1)[0])
        except ValueError:
            return 3
        return 0 if ip.is_global else 1 if ip.is_private and not ip.is_link_local else 2

    return sorted((str(a) for a in addrs), key=rank)[:MOST_ADDRS]


# Returns: The answer a handler error gives: {"ok": False, "error": ..., "say"?}: a refusal's own words
#   (a message that is not well formed, not allowed, or not right), else only that it failed
#   there (an error's text can name this computer's files: it never leaves it).
def _refusal(exc: BaseException) -> dict:
    # (A PermissionError a handler raised has no errno; one from the disk has, and a path.)
    said = isinstance(exc, PermissionError) and exc.errno is None and exc.filename is None
    if said or (isinstance(exc, wire.BadMessage | ValueError | LookupError | store.CrewsError)
                and not isinstance(exc, OSError | UnicodeError)):
        out = {"t": "error", "ok": False, "error": str(exc)[:500] or type(exc).__name__}
        # (A crews refusal's saying too, so the asker's Haskap shows it in its person's words.)
        if isinstance(getattr(exc, "say", None), dict):
            out["say"] = exc.say
        return out
    return {"t": "error", "ok": False,
            "error": "it could not be done on their Haskap (an error there)"}


# The shared part: a handler run off the network thread, with a body's file.
class _Base:
    def __init__(self, incoming: Path, authorize: Authorize, handler: Handler):
        self.incoming = Path(incoming)
        self.authorize = authorize
        self.handler = handler
        self.pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="crews")
        self._bodies: dict[str, int] = {}
        self._bodies_mu = threading.Lock()

    # Takes a place for a file of ``size`` bytes from ``peer`` (released by _body_done).
    # Errors: BadMessage when too many are arriving, or the disk has too little room.
    def _body_start(self, peer: str, size: int) -> None:
        with self._bodies_mu:
            if self._bodies.get(peer, 0) >= BODIES_PER_PEER or \
                    sum(self._bodies.values()) >= BODIES_MOST:
                raise wire.BadMessage("too many files are arriving at once: send it again "
                                      "shortly")
            try:
                self.incoming.mkdir(parents=True, exist_ok=True)
                free = shutil.disk_usage(self.incoming).free
            except OSError:
                free = None
            if free is not None and free - size < KEEP_FREE:
                raise wire.BadMessage("their Haskap's disk has too little room for it")
            self._bodies[peer] = self._bodies.get(peer, 0) + 1

    def _body_done(self, peer: str) -> None:
        with self._bodies_mu:
            n = self._bodies.get(peer, 0) - 1
            if n > 0:
                self._bodies[peer] = n
            else:
                self._bodies.pop(peer, None)

    def _new_body_path(self) -> Path:
        self.incoming.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self.incoming, 0o700)
        return self.incoming / f"in-{secrets.token_hex(8)}"

    # Returns: The handler's answer to ``msg`` from ``peer`` (an error answer when it raised).
    def _handle(self, peer: str, how: str, msg: dict, body: Path | None) -> dict:
        try:
            if how == "adding" and not msg["t"].startswith("add."):
                raise wire.BadMessage("only adding is open to a Crew ID you have not added")
            out = self.handler(peer, how, msg, body)
            return out if isinstance(out, dict) else {"t": "ok", "ok": True}
        except Exception as exc:  # noqa: BLE001 - every failure is answered, never raised
            if not isinstance(exc, wire.BadMessage | PermissionError | ValueError | LookupError):
                _log.exception("crews: handling %s from %s failed", msg.get("t"), peer[:8])
            return _refusal(exc)
        finally:
            if body is not None:
                body.unlink(missing_ok=True)


# Iroh, run on an asyncio loop of its own in a daemon thread; send() is called from any thread.
class IrohTransport(_Base):
    def __init__(self, secret: bytes, incoming: Path, authorize: Authorize, handler: Handler, *,
                 relay: str = "", local: bool = False, bind: str = ""):
        super().__init__(incoming, authorize, handler)
        self.secret = secret
        self.relay = relay
        self.local = local
        self.bind_addr = bind or ("127.0.0.1:0" if local else "")
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.ep = None
        self.conns: dict[str, object] = {}
        self.hints: dict[str, tuple[str, list[str]]] = {}
        self._ready = threading.Event()
        self._error: BaseException | None = None
        self._stopping: asyncio.Event | None = None

    # Starts the endpoint. Errors: Unreachable when it could not bind.
    def start(self) -> None:
        self.thread = threading.Thread(target=self._run, name="crews-iroh", daemon=True)
        self.thread.start()
        if not self._ready.wait(30):
            raise Unreachable("Crews' connection did not start in time.")
        if self._error is not None:
            raise Unreachable(f"Crews' connection could not start: {self._error}")

    def _run(self) -> None:
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._main())
        except BaseException as exc:  # noqa: BLE001 - said by start()
            self._error = exc
        finally:
            self._ready.set()
            with contextlib.suppress(Exception):
                self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            with contextlib.suppress(Exception):
                self.loop.close()

    async def _main(self) -> None:
        self._stopping = asyncio.Event()
        await self._bind()
        self._ready.set()
        accepting = asyncio.ensure_future(self._accept_loop())
        await self._stopping.wait()
        for c in list(self.conns.values()):
            with contextlib.suppress(Exception):
                c.close(0, b"bye")
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.ep.close(), 5)
        accepting.cancel()
        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    async def _bind(self) -> None:
        import iroh

        if self.local:
            preset = iroh.preset_minimal()
            mode = iroh.RelayMode.disabled()
        else:
            preset = iroh.preset_n0()
            mode = iroh.RelayMode.custom_from_urls([self.relay]) if self.relay else None
        kw = {"preset": preset, "secret_key": self.secret, "alpns": [wire.ALPN]}
        if mode is not None:
            kw["relay_mode"] = mode
        if self.bind_addr:
            kw["bind_addr"] = self.bind_addr
        self.ep = await iroh.Endpoint.bind(iroh.EndpointOptions(**kw))

    # Returns: How others reach this Haskap now: {"id", "relay", "addrs"}.
    def addr(self) -> dict:
        a = self.ep.addr()
        return {"id": str(a.id()), "relay": a.relay_url() or "",
                "addrs": reachable_first(a.direct_addresses())}

    # Waits (at most ``seconds``) until this Haskap is at a relay; local: at once.
    def online(self, seconds: float = 10.0) -> bool:
        if self.local:
            return True
        try:
            self._call(self.ep.online(), seconds)
            return True
        except Exception:  # noqa: BLE001 - offline is an answer
            return False

    # Remembers how ``peer`` was last reached (from a link or their hello).
    def hint(self, peer: str, relay: str, addrs) -> None:
        self.hints[peer] = (str(relay or ""), [str(a) for a in addrs or []][:8])

    async def _accept_loop(self) -> None:
        while True:
            try:
                inc = await self.ep.accept_next()
            except Exception:  # noqa: BLE001 - a closed endpoint ends the loop
                return
            if inc is None:
                return
            asyncio.ensure_future(self._serve(inc))

    async def _serve(self, inc) -> None:
        conn = None
        try:
            conn = await (await inc.accept()).connect()
            peer = str(conn.remote_id())
            how = await self.loop.run_in_executor(self.pool, self.authorize, peer)
            if how not in ("trusted", "crew", "adding"):
                conn.close(1, b"not one of this Haskap's people")
                return
            while True:
                try:
                    bi = await conn.accept_bi()
                except Exception:  # noqa: BLE001 - the connection ended
                    return
                asyncio.ensure_future(self._serve_stream(peer, bi))
        except Exception as exc:  # noqa: BLE001 - one connection's failure ends only it
            _log.debug("crews: incoming connection ended: %s", exc)

    async def _serve_stream(self, peer: str, bi) -> None:
        recv, send = bi.recv(), bi.send()
        body = None
        try:
            # Asked again for every request: someone added, or removed, while the connection
            # stays open is taken as they are now.
            how = await self.loop.run_in_executor(self.pool, self.authorize, peer)
            if how not in ("trusted", "crew", "adding"):
                raise store.CrewRefused("not one of this Haskap's people")
            n = wire.frame_length(await recv.read_exact(4))
            msg = wire.parse(await recv.read_exact(n))
            size, sha = wire.body_of(msg)
            if size and how == "adding":
                raise wire.BadMessage("a body is only taken from your people and your crews")
            if size:
                self._body_start(peer, size)
                try:
                    body = self._new_body_path()
                    h, got = hashlib.sha256(), 0
                    fh = await asyncio.to_thread(open, body, "wb")
                    try:
                        while got < size:
                            chunk = await recv.read(min(CHUNK, size - got))
                            if not chunk:
                                break
                            await asyncio.to_thread(fh.write, chunk)
                            h.update(chunk)
                            got += len(chunk)
                    finally:
                        await asyncio.to_thread(fh.close)
                finally:
                    self._body_done(peer)
                if got != size or h.hexdigest() != sha:
                    raise wire.BadMessage("the body did not arrive whole")
            out = await self.loop.run_in_executor(self.pool, self._handle, peer, how, msg, body)
            body = None                         # _handle removed it
        except Exception as exc:  # noqa: BLE001 - answered
            out = _refusal(exc)
        finally:
            if body is not None:
                body.unlink(missing_ok=True)
        try:
            await send.write_all(wire.frame(out))
            await send.finish()
        except Exception as exc:  # noqa: BLE001 - the asker went away
            _log.debug("crews: an answer could not be sent: %s", exc)

    async def _conn(self, peer: str):
        import iroh

        c = self.conns.get(peer)
        if c is not None and c.close_reason() is None:
            return c
        relay, addrs = self.hints.get(peer, ("", []))
        addr = iroh.EndpointAddr(iroh.EndpointId.from_string(peer),
                                 None if self.local else (relay or None), addrs)
        c = await asyncio.wait_for(self.ep.connect(addr, wire.ALPN), CONNECT_SECONDS)
        self.conns[peer] = c
        return c

    async def _request(self, peer: str, msg: dict, body: Path | None) -> dict:
        last = None
        for attempt in range(2):
            try:
                conn = await self._conn(peer)
                bi = await conn.open_bi()
                send, recv = bi.send(), bi.recv()
                # (The answer is read while the file is still being written: a refusal can
                # come before the file is taken, and then the rest is not sent.)
                reader = asyncio.ensure_future(self._answer(recv))
                try:
                    await send.write_all(wire.frame(msg))
                    writer = asyncio.ensure_future(self._write_rest(send, body))
                    done, _ = await asyncio.wait({reader, writer},
                                                 return_when=asyncio.FIRST_COMPLETED)
                    if reader in done and not writer.done():
                        writer.cancel()
                        with contextlib.suppress(BaseException):
                            await writer
                        with contextlib.suppress(Exception):
                            await send.reset(0)
                    return await reader
                finally:
                    if not reader.done():
                        reader.cancel()
            except wire.BadMessage:
                raise
            except Exception as exc:  # noqa: BLE001 - one new connection, then unreachable
                last = exc
                self.conns.pop(peer, None)
                if attempt:
                    break
        raise Unreachable(f"Their Haskap could not be reached ({type(last).__name__}). It may "
                          "be off, or Crews may be off there.")

    @staticmethod
    async def _answer(recv) -> dict:
        n = wire.frame_length(await recv.read_exact(4))
        return wire.parse(await recv.read_exact(n))

    @staticmethod
    async def _write_rest(send, body: Path | None) -> None:
        if body is not None:
            fh = await asyncio.to_thread(open, body, "rb")
            try:
                while chunk := await asyncio.to_thread(fh.read, CHUNK):
                    await send.write_all(chunk)
            finally:
                await asyncio.to_thread(fh.close)
        await send.finish()

    def _call(self, coro, seconds: float):
        if self.loop is None or not self.loop.is_running():
            coro.close()
            raise Unreachable("Crews' connection is not running.")
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        try:
            return fut.result(seconds)
        except TimeoutError:
            fut.cancel()
            raise Unreachable("Their Haskap did not answer in time.") from None

    # Returns: ``peer``'s answer to ``msg`` (with the file ``body`` after it when given).
    # Errors: Unreachable; wire.BadMessage when the answer is not one.
    def send(self, peer: str, msg: dict, body: Path | None = None,
             seconds: float | None = None) -> dict:
        if body is not None:
            msg = {**msg, "body": body.stat().st_size, "sha256": _sha256(body)}
        wait = seconds or (REQUEST_SECONDS + (body.stat().st_size / 200_000 if body else 0))
        return self._call(self._request(peer, msg, body), wait)

    # Stops the endpoint (connections end; nothing is reachable until start()).
    def stop(self) -> None:
        if self.loop is not None and not self.loop.is_closed():
            with contextlib.suppress(RuntimeError):
                self.loop.call_soon_threadsafe(self._stopping.set)
        if self.thread is not None:
            self.thread.join(10)
        self.pool.shutdown(wait=False, cancel_futures=True)


# In-process stand-in: every MemoryTransport made with the same ``net`` (a dict) reaches the
# others by Crew ID; answers and bodies go through the same encoding and checks as on the wire.
class MemoryTransport(_Base):
    def __init__(self, me: str, net: dict, incoming: Path, authorize: Authorize,
                 handler: Handler):
        super().__init__(incoming, authorize, handler)
        self.me = me
        self.net = net
        self.up = False
        self.sent: list[tuple[str, dict]] = []

    def start(self) -> None:
        self.up = True
        self.net[self.me] = self

    def addr(self) -> dict:
        return {"id": self.me, "relay": "", "addrs": []}

    def online(self, seconds: float = 0.0) -> bool:
        return self.up

    def hint(self, peer: str, relay: str, addrs) -> None:
        pass

    def send(self, peer: str, msg: dict, body: Path | None = None,
             seconds: float | None = None) -> dict:
        other = self.net.get(peer)
        if not self.up or other is None or not other.up:
            raise Unreachable("Their Haskap could not be reached. It may be off, or Crews may "
                              "be off there.")
        if body is not None:
            msg = {**msg, "body": body.stat().st_size, "sha256": _sha256(body)}
        raw = wire.frame(msg)
        msg = wire.parse(raw[4:])
        self.sent.append((peer, msg))
        how = other.authorize(self.me)
        if how not in ("trusted", "crew", "adding"):
            raise Unreachable("Their Haskap could not be reached (it closed the connection).")
        copy = None
        if body is not None:
            if how == "adding":
                return _refusal(wire.BadMessage("a body is only taken from your people and "
                                                "your crews"))
            try:
                wire.body_of(msg)
                other._body_start(self.me, msg["body"])
            except wire.BadMessage as exc:
                return _refusal(exc)
            try:
                copy = other._new_body_path()
                shutil.copyfile(body, copy)
            finally:
                other._body_done(self.me)
            if _sha256(copy) != msg["sha256"]:
                copy.unlink(missing_ok=True)
                return _refusal(wire.BadMessage("the body did not arrive whole"))
        try:
            out = other.pool.submit(other._handle, self.me, how, msg, copy).result(
                seconds or REQUEST_SECONDS)
        except RuntimeError:            # it stopped meanwhile
            raise Unreachable("Their Haskap could not be reached.") from None
        return wire.parse(wire.frame(out)[4:])

    def stop(self) -> None:
        self.up = False
        if self.net.get(self.me) is self:
            del self.net[self.me]
        self.pool.shutdown(wait=False, cancel_futures=True)

