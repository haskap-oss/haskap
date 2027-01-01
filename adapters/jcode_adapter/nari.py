# adapters/jcode_adapter/nari.py
# Purpose: Turns what the person says while they hold the talk key (talk.py) into words, by Nari Labs
#   on their own account, as `jcode companion` does on a computer of its own
#   (crates/jcode-voice/src/nari.rs, whose session, words to listen for, corrections and limits these are).
#   Here because the recording is Haskap's: jcode's screen, in its jail, is only given the words.
#   Nothing of it is written down: no sound, no words, no key and nothing the service says.
# Used by: adapters/jcode_adapter/talk.py, tests/entries/test_jcode_talk.py.

from __future__ import annotations

import base64
import json
import queue
import re
import time

URL = "wss://api.narilabs.com/v1/realtime?intent=transcription"
# How long its beginning, and its last words after the key is let go, may take, in seconds.
BEGIN_S, LAST_S = 15, 20
# The longest answer taken, in bytes, the most turns of speech one has, and the most sound sent at once.
MAX_ANSWER, MAX_ITEMS, MAX_CHUNK = 1 << 20, 1024, 12800
END = "jcode_end"
# The names jcode has it listen for.
NAMES = ("Jcode", "Jcode Desktop", "Handterm", "Nari", "TypeSafe", "GPUI", "Wayland", "niri", "Copilot",
         "swarm", "hot reload", "Claude", "Claude Code", "Codex", "OpenAI", "Anthropic", "Gemini", "Cursor",
         "Opus", "Sonnet", "GPT", "Qwen", "Ollama", "MCP", "LLM", "API", "SDK", "CLI", "TUI", "subagent",
         "system prompt", "context window", "tool call", "GitHub", "PR", "repo", "Rust", "Cargo", "TypeScript",
         "JSON", "YAML", "OAuth", "tmux", "Neovim")
PROMPT = f"Vocabulary: {', '.join(NAMES)}."
_NAMED = tuple((re.compile(rf"\b{p}\b", re.IGNORECASE), name) for p, name in (
    (r"j[\s.-]?code", "Jcode"), (r"jay[\s-]?code", "Jcode"), (r"(?:jade|jake)[\s-]?code", "Jcode"),
    (r"jcode[\s-]?desktop", "Jcode Desktop")))
# How many of its words in a row tell that it only says what it was told to listen for.
ECHO = 5


# What went wrong, by its ``code``: "key" (it refuses the person's), "credits", "busy", "refused",
# "network" or "late".
class Failed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _named(text: str) -> str:
    for pattern, name in _NAMED:
        text = pattern.sub(name, text)
    return text


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.lower())


def _runs(words: list[str]) -> list[tuple[str, ...]]:
    return [tuple(words[i:i + ECHO]) for i in range(len(words) - ECHO + 1)]


_PROMPTED = frozenset(_runs(_words(_named(PROMPT))))


# Returns: ``text`` with the names it mishears put right; "" when it only repeats what it was told to
#   listen for, which it does on silence.
def corrected(text: str) -> str:
    text = _named(text)
    words = _words(text)
    told = {n for i, run in enumerate(_runs(words)) if run in _PROMPTED for n in range(i, i + ECHO)}
    return "" if words and len(told) * 5 >= len(words) * 3 else text


# What it has said so far: each turn of speech with its words, and which of them may still change.
class _Said:
    def __init__(self) -> None:
        self.items: dict[str, str] = {}
        self.open: set[str] = set()
        self.done: set[str] = set()
        self.ended = False

    # Returns: The whole of it.
    def text(self) -> str:
        return corrected(" ".join(t for t in (x.strip() for x in self.items.values()) if t))

    # Takes one message of the service's. Returns: Whether the words changed.
    # Errors: Failed for a refusal, or one that is none of its.
    def take(self, got: dict) -> bool:
        kind, item = got.get("type"), got.get("item_id", "default")
        if kind == "error":
            raise Failed(_refusal(got))
        if not isinstance(kind, str) or not isinstance(item, str) or len(item) > 256:
            raise Failed("refused")
        words = kind in ("transcript.partial", "transcript.completed")
        if words or kind == "input_audio_buffer.committed":
            self.items.setdefault(item, "")
            if len(self.items) > MAX_ITEMS:
                raise Failed("refused")
            if item not in self.done:
                self.open.add(item)
        if words:
            text = got.get("transcript")
            if not isinstance(text, str):
                raise Failed("refused")
            # (One that comes late changes no words that are final.)
            if kind == "transcript.completed" or item not in self.done:
                self.items[item] = text
            if sum(map(len, self.items.values())) > MAX_ANSWER:
                raise Failed("refused")
            if kind == "transcript.completed":
                self.open.discard(item)
                self.done.add(item)
        if kind in ("input_audio_buffer.committed", "input_audio_buffer.commit_empty") \
                and got.get("client_event_id") == END:
            self.ended = True
        return words


# Returns: What refusal ``got`` is (Failed.code).
def _refusal(got: dict) -> str:
    why = got.get("error")
    return {"UNAUTHORIZED": "key", "INVALID_API_KEY": "key", "INSUFFICIENT_CREDITS": "credits",
            "RATE_LIMITED": "busy"}.get(str(why.get("code")) if isinstance(why, dict) else "", "refused")


# Returns: What an ended connection says (Failed.code), from the exception it ended with.
def _ended(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    code = getattr(response, "status_code", None) or getattr(getattr(exc, "rcvd", None), "code", None)
    return {401: "key", 403: "key", 402: "credits", 429: "busy",
            4401: "key", 4403: "key", 4402: "credits", 4429: "busy"}.get(code, "network")


# Has the sound of ``pcm`` (pieces of 16 kHz mono 16-bit sound, None at its end) turned into words, with
# the person's ``key``; ``live`` is told them as they come; ``stopped`` says whether to leave it.
# Returns: The words, "" for none.
# Errors: Failed.
def words(key: str, pcm: queue.SimpleQueue, live=lambda text: None, stopped=lambda: False, url: str = URL,
          tls=None) -> str:
    from websockets.exceptions import WebSocketException
    from websockets.sync.client import connect

    if not key or len(key) > 1024 or not all(33 <= ord(c) <= 126 for c in key):
        raise Failed("key")
    try:
        with connect(url, additional_headers={"Authorization": f"Bearer {key}"}, open_timeout=BEGIN_S,
                     close_timeout=1, max_size=MAX_ANSWER, compression=None,
                     **({"ssl": tls} if tls is not None else {})) as ws:
            return _heard(ws, pcm, live, stopped)
    except (WebSocketException, OSError) as exc:
        raise Failed(_ended(exc)) from None


# words, over the open connection ``ws``.
def _heard(ws, pcm, live, stopped) -> str:
    # Returns: The next message, None when there is none within ``wait`` seconds.
    def next_one(wait: float) -> dict | None:
        try:
            got = json.loads(ws.recv(timeout=wait))
        except TimeoutError:
            return None
        except (ValueError, RecursionError):
            raise Failed("refused") from None
        if not isinstance(got, dict):
            raise Failed("refused")
        return got

    ws.send(json.dumps({"type": "session.configure", "session": {
        "model": "qwen3-asr-fast", "turn_detection": None, "language": "en", "prompt": PROMPT}}))
    end, ready = time.monotonic() + BEGIN_S, False
    while not ready:
        if stopped() or time.monotonic() > end:
            raise Failed("late")
        got = next_one(0.1)
        if got is not None and got.get("type") == "error":
            raise Failed(_refusal(got))
        ready = got is not None and got.get("type") == "session.configured"
    said, end = _Said(), None
    while True:
        if stopped():
            return ""
        # (All there is of the sound first: what was said while it began waits there.)
        while end is None and not pcm.empty():
            data = pcm.get()
            if data is None:
                ws.send(json.dumps({"type": "input_audio_buffer.commit", "event_id": END}))
                end = time.monotonic() + LAST_S
                break
            for at in range(0, len(data), MAX_CHUNK):
                ws.send(json.dumps({"type": "input_audio_buffer.append",
                                    "audio": base64.b64encode(data[at:at + MAX_CHUNK]).decode()}))
        got = next_one(0.05)
        if got is not None and said.take(got):
            live(said.text())
        if end is not None and said.ended and not said.open:
            return said.text()
        if end is not None and time.monotonic() > end:
            raise Failed("late")
