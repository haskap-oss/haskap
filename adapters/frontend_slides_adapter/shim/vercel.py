#!/usr/bin/env python3
# adapters/frontend_slides_adapter/shim/vercel.py
# Purpose: `vercel` for Frontend Slides' own scripts/deploy.sh in a run: what that script asks of
#   Vercel's CLI (--version, whoami, login, deploy <folder> --yes --prod), done by Haskap outside
#   the jail, which asks the person first (../sender.py). It hands over the deck's files through
#   the run's ask socket, leaving out what Vercel's CLI leaves out and every .env file, and
#   prints the deck's address last, as the CLI does. Exits 0 when it is online, 1 when not.
# Used by: the frontend-slides entry's runs (manifest pack.adapter_tools), npx.py beside it.

import base64
import json
import os
import re
import secrets
import socket
import sys
from pathlib import Path

SOCKET = os.environ.get("HASKAP_ASK_SOCKET", "/run/haskap-ask.sock")
# A request of the socket's is at most 64 KB, a third of base64's.
PIECE = 45_000
# What Vercel's CLI never uploads (its built-in ignore list), and any .env file.
LEFT_OUT = re.compile(
    r"^(\.hg|\.git|\.gitmodules|\.svn|\.cache|\.next|\.now|\.vercel|\.npmignore|\.dockerignore|"
    r"\.gitignore|\..*\.swp|\.DS_Store|\.env.*|\.venv|npm-debug\.log|node_modules|__pycache__|"
    r"venv|CVS)$")


# Asks Haskap's sender for ``what``. Returns: {"sent", "text"}.
def ask(**what):
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(SOCKET)
            s.sendall(json.dumps({"op": "send", "sender": "frontend-slides-vercel",
                                  **what}).encode() + b"\n")
            with s.makefile("rb") as f:
                return json.loads(f.readline() or b"{}")
    except (OSError, ValueError) as exc:
        return {"sent": False, "text": f"Haskap could not be asked ({exc}): nothing was sent."}


# Ends with ``got``'s words: 0 when it was done, else 1.
def end(got):
    print(got.get("text") or "", file=sys.stdout if got.get("sent") else sys.stderr)
    raise SystemExit(0 if got.get("sent") else 1)


# Returns: The files of folder ``root`` that go online: plain files, by their place in it.
def files(root):
    out = []
    for at, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not LEFT_OUT.match(d)
                         and not os.path.islink(os.path.join(at, d)))
        for n in sorted(names):
            p = Path(at, n)
            if not LEFT_OUT.match(n) and p.is_file() and not p.is_symlink():
                out.append((p.relative_to(root).as_posix(), p))
    return out


def deploy(folder):
    root = Path(folder).resolve()
    if not root.is_dir():
        end({"text": f"{folder} is not a folder: nothing was sent."})
    name = re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9._-]", "-", root.name.lower())).strip("-._")
    deck = secrets.token_hex(16)
    for place, path in files(root):
        data = path.read_bytes()
        for at in range(0, max(1, len(data)), PIECE):
            got = ask(do="file", deck=deck, path=place,
                      data=base64.b64encode(data[at:at + PIECE]).decode())
            if not got.get("sent"):
                end(got)
    print("Haskap asks the person on the run's page before this goes online...", flush=True)
    end(ask(do="deploy", deck=deck, name=name[:100]))


def main(args):
    words = [a for a in args if not a.startswith("-")]
    if "--version" in args or "-v" in args:
        print("Vercel through Haskap")
    elif words[:1] in (["whoami"], ["login"]):
        end(ask(do="whoami"))
    elif words[:1] == ["deploy"]:
        deploy(words[1] if len(words) > 1 else ".")
    else:
        end({"text": "Here `vercel` does --version, whoami and deploy <folder>. The rest is done at "
                     "https://vercel.com/dashboard by the person."})


if __name__ == "__main__":
    main(sys.argv[1:])
