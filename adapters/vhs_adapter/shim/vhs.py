#!/usr/bin/python3
# adapters/vhs_adapter/shim/vhs.py
# Purpose: The `vhs` command VHS's host runs: VHS's own pinned program (VHS_PROGRAM, the pack's
#   env) with every argument as given, but for its publishing. `vhs publish <gif>` uploads a
#   recording to vhs.charm.sh, where anyone with its link can see it, so it is not done from
#   this jail, which has no network: it asks Haskap through the run's ask socket, which asks the
#   person and, on their yes, runs the same `vhs publish` from a jail of its own
#   (adapters/vhs_adapter/sender.py). `vhs <tape> --publish` (or VHS_PUBLISH=true) records the
#   tape, then asks for the GIF it wrote, as upstream publishes it. Prints the link as upstream
#   does; exits 1 when nothing was published.
# Used by: the VHS pack (manifest pack.adapter_tools, a link first on its host's PATH),
#   tests/entries/test_vhs_publish.py. Standard library alone.

import json
import os
import re
import socket
import subprocess
import sys

# How a tape names its GIF: Output, its path quoted or bare; the last one is the one written.
OUTPUT = re.compile(r"""^\s*Output\s+(?:"([^"\n]+\.gif)"|'([^'\n]+\.gif)'|`([^`\n]+\.gif)`|(\S+\.gif))""",
                    re.MULTILINE)


# Returns: (``args`` without its publish switch, whether it had one).
def without_publish(args: list[str]) -> tuple[list[str], bool]:
    out, asked = [], False
    for a in args:
        if a in ("--publish", "--publish=true", "-p"):
            asked = True
        elif re.fullmatch(r"-[pq]{2,}", a):
            asked = True
            out.append("-q")
        else:
            out.append(a)
    return out, asked


# Returns: The GIF recording ``tape`` writes, "" for one that writes none: the last --output
#   (or -o) of ``args`` that is a GIF, else its last Output.
def its_gif(args: list[str], tape: str) -> str:
    named = [a.partition("=")[2] if "=" in a else args[i + 1] for i, a in enumerate(args)
             if a.startswith(("--output=", "-o=")) or (a in ("-o", "--output") and i + 1 < len(args))]
    named = [n for n in named if n.endswith(".gif")]
    if named:
        return named[-1]
    found = [next(g for g in m if g) for m in OUTPUT.findall(tape)]
    return found[-1] if found else ""


# Asks Haskap to publish ``gif`` and prints what it says. Returns: The exit status.
def publish(gif: str) -> int:
    if not gif.endswith(".gif"):
        print("must pass a GIF file", file=sys.stderr)
        return 1
    if not os.path.isfile(gif):
        print(f"{gif} is not a file", file=sys.stderr)
        return 1
    ask = json.dumps({"op": "send", "sender": "vhs-publish", "file": os.path.realpath(gif)})
    got = b""
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(os.environ.get("HASKAP_ASK_SOCKET") or "/run/haskap-ask.sock")
            s.sendall(ask.encode() + b"\n")
            while b"\n" not in got and (chunk := s.recv(1 << 16)):
                got += chunk
        doc = json.loads(got.split(b"\n")[0] or b"{}")
    except (OSError, ValueError, AttributeError) as exc:
        print(f"Haskap could not be asked ({exc}); nothing was published.", file=sys.stderr)
        return 1
    said = str(doc.get("text") or doc.get("why") or "Haskap did not answer; nothing was published.")
    print(said, file=sys.stdout if doc.get("sent") else sys.stderr)
    return 0 if doc.get("sent") else 1


# Runs VHS's own program for ``args``, publishing by Haskap. Returns: The exit status.
def main(args: list[str]) -> int:
    program = os.environ["VHS_PROGRAM"]
    if sys.platform == "win32" and not program.endswith(".exe"):
        program += ".exe"
    words = [a for a in args if not a.startswith("-")]
    if words[:1] == ["publish"] and not {"-h", "--help"} & set(args):
        if len(words) != 2:
            print("vhs publish takes one GIF file", file=sys.stderr)
            return 1
        return publish(words[1])
    rest, asked = without_publish(args)
    env = dict(os.environ)
    asked = env.pop("VHS_PUBLISH", "") == "true" or asked
    if not asked:
        if sys.platform == "win32":
            return subprocess.run([program, *args], check=False).returncode
        os.execv(program, [program, *args])
    # (Upstream reads its tape from its input when it is given none, or "-".)
    given = sys.stdin.buffer.read() if not words or "-" in args else None
    if given is not None:
        tape = given.decode("utf-8", "replace")
    else:
        try:
            with open(words[0], encoding="utf-8", errors="replace") as f:
                tape = f.read()
        except OSError:
            tape = ""
    code = subprocess.run([program, *rest], check=False, input=given, env=env).returncode
    gif = its_gif(rest, tape)
    return publish(gif) if code == 0 and gif else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
