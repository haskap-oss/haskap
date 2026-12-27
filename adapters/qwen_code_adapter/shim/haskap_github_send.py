# adapters/qwen_code_adapter/shim/haskap_github_send.py
# Purpose: One request of gh's or git's to GitHub, in the jail of its own that Haskap's sender gives it
#   (adapters/qwen_code_adapter/sender.py), and what a push holds, for the person to see first:
#   HASKAP_GITHUB_REQUEST holds the request ({"method", "url", "headers", "api", "body" or None}: in no
#   file, as the run could change one after the person said yes); a body too large for it is in the run's
#   ``file``, taken only as it was then ("sha256").
#   * ``send <folder>``: sends it with the person's token where the sender gave one (GH_TOKEN), and keeps its answer in the folder: `body` as it came,
#     then `head.json` ({"status", "headers"}). A redirect is an answer: whoever asked follows it;
#   * ``describe``: prints what a push (git's own protocol) changes: each branch or tag, and
#     the commits it brings. It has no way out.
# Used by: adapters/qwen_code_adapter/sender.py. Standard library only.

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import shutil
import ssl
import sys
import urllib.parse
import zlib
from pathlib import Path

NONE = "0" * 40
# What a commit is in a pack, and an object given as its difference from another (by place, by name).
COMMIT, BY_PLACE, BY_NAME = 1, 6, 7
KINDS = {2: "folder", 3: "file", 4: "tag"}
# The most of a push that is printed (what the broker hands back of a jail's output is its end).
SHOWN = 3000


# Returns: The body of request ``ask``, None for one that has none.
# Errors: ValueError when its file is not what it was.
def body_of(ask: dict) -> bytes | None:
    if not ask.get("file"):
        return None if ask.get("body") is None else base64.b64decode(ask["body"])
    data = Path(ask["file"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != ask["sha256"]:
        raise ValueError("what was to be sent changed meanwhile")
    return data


# Sends request ``ask``; its answer's files are written in ``folder``.
def send(folder: Path, ask: dict) -> None:
    body = body_of(ask)
    if ask.get("as_read"):
        body = json.dumps(json.loads(body or b"null")).encode()
    at = urllib.parse.urlsplit(ask["url"])
    trust = ssl.create_default_context()
    if os.environ.get("HASKAP_GITHUB_CA"):
        trust.load_verify_locations(cadata=os.environ["HASKAP_GITHUB_CA"])
    way = urllib.parse.urlsplit(os.environ["HTTPS_PROXY"])
    link = http.client.HTTPSConnection(way.hostname, way.port, context=trust, timeout=600)
    link.set_tunnel(at.hostname, at.port or 443)
    headers = dict(ask["headers"])
    token = os.environ.get("GH_TOKEN")
    if token:
        # (git's own way takes a token as a password.)
        headers["Authorization"] = f"token {token}" if ask.get("api") else \
            "Basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()
    if body is not None:
        headers["Content-Length"] = str(len(body))
    link.putrequest(ask["method"], at.path + (f"?{at.query}" if at.query else ""), skip_accept_encoding=True)
    for k, v in headers.items():
        link.putheader(k, v)
    link.endheaders(body)
    got = link.getresponse()
    with (folder / "body").open("wb") as f:
        shutil.copyfileobj(got, f)
    if 300 <= got.status < 400 and got.getheader("Location"):
        # (For the sender, by the way the run cannot write.)
        print("LOCATION " + urllib.parse.urljoin(ask["url"], got.getheader("Location")))
    (folder / "head.json").write_text(json.dumps({"status": got.status, "headers": got.getheaders()}),
                                      encoding="utf-8")


# Returns: ([(the commit a branch or tag was at, the one it becomes, its name)], where the pack begins).
def updates(data: bytes) -> tuple[list[tuple[str, str, str]], int]:
    out, at = [], 0
    while at + 4 <= len(data):
        size = int(data[at:at + 4], 16)
        if size == 0:
            return out, at + 4
        line = data[at + 4:at + size].split(b"\0")[0].decode("utf-8", "replace").strip()
        words = line.split(" ", 2)
        if len(words) == 3 and re.fullmatch(r"[0-9a-f]{40,64}", words[0]):
            out.append((words[0], words[1], words[2]))
        at += max(size, 4)
    return out, at


# Returns: ({a commit: (its parents, who made it and its first line)}, {a kind: how many}) of the pack at
#   ``at`` of ``data``. An object given as a difference is counted alone.
def pack(data: bytes, at: int) -> tuple[dict, dict]:
    commits, counts = {}, {}
    if data[at:at + 4] != b"PACK":
        return commits, counts
    total, at = int.from_bytes(data[at + 8:at + 12], "big"), at + 12
    for _ in range(total):
        byte = data[at]
        kind, at = (byte >> 4) & 7, at + 1
        while byte & 0x80:
            byte, at = data[at], at + 1
        if kind == BY_NAME:
            at += 20
        elif kind == BY_PLACE:
            while data[at] & 0x80:
                at += 1
            at += 1
        z, kept = zlib.decompressobj(), []
        chunk = data[at:at + 65536]
        at += len(chunk)
        while not z.eof:
            part = z.decompress(chunk, 1 << 20)
            if kind == COMMIT:
                kept.append(part)
            chunk = z.unconsumed_tail
            if not chunk and not z.eof:
                chunk = data[at:at + 65536]
                at += len(chunk)
                if not chunk and not part:
                    raise ValueError("the push ends too early")
        at -= len(z.unused_data)
        if kind == COMMIT:
            text = b"".join(kept)
            name = hashlib.sha1(b"commit %d\0" % len(text) + text, usedforsecurity=False).hexdigest()
            head, _, words = text.decode("utf-8", "replace").partition("\n\n")
            who = next((x[7:].split(" <")[0] for x in head.splitlines() if x.startswith("author ")), "")
            commits[name] = ([x[7:] for x in head.splitlines() if x.startswith("parent ")],
                             f"{who}: {words.strip().splitlines()[0] if words.strip() else '(no words)'}")
        else:
            label = KINDS.get(kind, "change")
            counts[label] = counts.get(label, 0) + 1
    return commits, counts


# Returns: ``n`` of ``what`` in words.
def many(n: int, what: str) -> str:
    return f"{n} {what}{'' if n == 1 else 's'}"


# Returns: What the push in ``data`` does, in words.
def describe(data: bytes) -> str:
    refs, at = updates(data)
    commits, counts = pack(data, at)
    out = []
    for old, new, name in refs:
        what = name.removeprefix("refs/heads/")
        what = f"the branch {what}" if what != name else name
        if set(new) == {"0"}:
            out.append(f"Deletes {what} (now {old[:10]}).")
            continue
        # The new commits that lead to it; whether they go on from what is there.
        seen, todo, goes_on = [], [new], False
        while todo:
            c = todo.pop(0)
            goes_on |= c == old
            if c in commits and c not in seen:
                seen.append(c)
                todo += commits[c][0]
        if set(old) == {"0"}:
            out.append(f"Makes {what}, at {new[:10]}, with {many(len(seen), "new commit")}:")
        elif goes_on:
            out.append(f"Adds {many(len(seen), "commit")} to {what} ({old[:10]} to {new[:10]}):")
        else:
            out.append(f"Moves {what} from {old[:10]} to {new[:10]}: commits it has now may be lost. "
                       f"{many(len(seen), 'new commit')}:")
        out += [f"  {c[:10]} {commits[c][1]}" for c in seen]
    if counts:
        out.append("With " + ", ".join(many(n, k) for k, n in counts.items()) + ".")
    text = "\n".join(out)
    return text if len(text) <= SHOWN else text[:SHOWN] + "\n(and more)"


def main(argv: list[str]) -> int:
    ask = json.loads(os.environ["HASKAP_GITHUB_REQUEST"])
    if argv[0] == "describe":
        print(describe(body_of(ask) or b""))
    else:
        send(Path(argv[1]), ask)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
