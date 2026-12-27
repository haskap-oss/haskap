# tests/support/nari_standin.py
# Purpose: Nari Labs' transcription service standing in, on this computer's loopback: a WebSocket that
#   takes 16 kHz sound as jcode sends it and answers with words, as the real one's events say them
#   (crates/jcode-voice/src/nari.rs). What it hears is not listened to: each piece of speech said to
#   it is answered with the next of ``said``, silence with nothing.
# Used by: tests/entries/test_jcode_voice.py.

from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading


# Returns: The next frame of ``f`` as text ("" for an empty one), or None once it is closed.
def _frame(f) -> str | None:
    h = f.read(2)
    if len(h) < 2 or h[0] & 15 == 8:
        return None
    n = h[1] & 127
    if n == 126:
        n = struct.unpack("!H", f.read(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", f.read(8))[0]
    mask = f.read(4) if h[1] & 128 else bytes(4)
    data = f.read(n)
    return bytes(c ^ mask[i % 4] for i, c in enumerate(data)).decode() if h[0] & 15 == 1 else ""


# The service: ``said`` its answers in turn, ``heard`` the sound of each connection, ``keys`` the key
# each brought.
class Nari:

    def __init__(self, said: list[str]) -> None:
        self.said, self.heard, self.keys = list(said), [], []
        self.listener = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=self._accept, daemon=True).start()

    # Returns: A connection to it, in place of voice._nari's.
    def connect(self) -> socket.socket:
        return socket.create_connection(self.listener.getsockname())

    def close(self) -> None:
        self.listener.close()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        f = conn.makefile("rb")
        head = {}
        while (line := f.readline().decode().strip()):
            name, _, value = line.partition(": ")
            head[name.lower()] = value
        self.keys.append(head.get("authorization"))
        accept = base64.b64encode(hashlib.sha1(
            (head["sec-websocket-key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
        conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                     b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        sound = bytearray()
        self.heard.append(sound)

        def say(doc: dict) -> None:
            data = json.dumps(doc).encode()
            conn.sendall(b"\x81" + (bytes([len(data)]) if len(data) < 126 else
                                    b"\x7e" + struct.pack("!H", len(data))) + data)

        try:
            while (text := _frame(f)) is not None:
                doc = json.loads(text or "{}")
                if doc.get("type") == "session.configure":
                    say({"type": "session.configured"})
                elif doc.get("type") == "input_audio_buffer.append":
                    if not sound:
                        say({"type": "transcript.partial", "item_id": "a", "transcript": "Hear"})
                    sound += base64.b64decode(doc["audio"])
                elif doc.get("type") == "input_audio_buffer.commit":
                    say({"type": "input_audio_buffer.committed", "item_id": "a",
                         "client_event_id": doc.get("event_id")})
                    say({"type": "transcript.completed", "item_id": "a",
                         "transcript": self.said.pop(0) if self.said and sound.strip(b"\0")
                         else ""})
        except OSError:
            pass
