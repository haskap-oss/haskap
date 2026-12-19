# adapters/_shared/injail/skills_client.py
# Purpose: Run inside an orchestrator's jail by the Claude Code wrapper Haskap wrote for it
#   (adapters/_shared/host_agents.py, ``rendered_skills``), just before each call: sends the
#   skills the orchestrator wrote into the call's folder (``folder`` under the current folder)
#   to Haskap's skill service (harness.entries.rendered_skills, at $HASKAP_SKILLS_SOCKET),
#   which checks and records them, and prints the plugin folder to give the call by
#   --plugin-dir. On a machine (the service answers with what it approved) it writes
#   exactly the approved bytes into a folder of the call's own under $HASKAP_SKILLS_DIR, made
#   read-only. In a container an orchestrator started on Haskap's container daemon
#   (HASKAP_SKILLS_SEND=1: its call folder is the container's own /workspace) it sends the
#   skills' files too, and Haskap checks and writes the copy it offers from exactly those.
#   Exits 64 with Haskap's reason when the skills are refused. Standard library only.
#   With --for codex it prints the folder to give Codex as its home (<copy>.codex: its .agents/skills are the
#   checked skills); with --for opencode, the configuration (JSON) to give OpenCode for the
#   call: the checked skills' folder, and each of them allowed by name; with --for pi, the
#   checked skills' folder (the wrapper gives pi one --skill each); with --for gemini, the
#   checked skills' folder (the wrapper puts it where Gemini CLI reads a project's skills).
# Used by: the wrapper (`plugin=$(/usr/bin/python3 -I skills_client.py .claude/skills)`,
#   `.codex/skills --for codex`, `.opencode/skills --for opencode`).

import base64
import hashlib
import json
import os
import stat
import sys

# Haskap's sockets through socket.AF_UNIX, or Winsock's on Windows (unix_client.py).
try:
    from . import unix_client
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))     # python -I leaves it out
    import unix_client


def read(folder):
    out = {}
    if not os.path.isdir(folder) or os.path.islink(folder):
        return out
    for name in sorted(os.listdir(folder)):
        root = os.path.join(folder, name)
        if os.path.islink(root) or not os.path.isdir(root):
            raise ValueError(f"{name} in the skills folder is not a plain folder")
        files = {}
        for here, dirs, names in os.walk(root, followlinks=False):
            for d in dirs:
                if os.path.islink(os.path.join(here, d)):
                    raise ValueError(f"a link in the skill {name}")
            for n in names:
                p = os.path.join(here, n)
                if not stat.S_ISREG(os.lstat(p).st_mode):
                    raise ValueError(f"a link or special file in the skill {name}")
                with open(p, "rb") as f:
                    files[os.path.relpath(p, root)] = base64.b64encode(f.read()).decode()
        out[name] = files
    return out


def write(dest, skills, approved):
    os.makedirs(os.path.join(dest, ".claude-plugin"), exist_ok=True)
    with open(os.path.join(dest, ".claude-plugin", "plugin.json"), "w") as f:
        json.dump({"name": "rendered"}, f)
    for name, files in approved.items():
        for rel, sha in files.items():
            data = base64.b64decode(skills[name][rel])
            if hashlib.sha256(data).hexdigest() != sha or ".." in rel.split("/"):
                raise ValueError(f"{name}/{rel} is not what Haskap approved")
            target = os.path.join(dest, "skills", name, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
    # The same skills in Codex's home of their own beside it (<dest>.codex/.agents/skills):
    # not inside the plugin folder, under whose manifest Codex would name them "rendered:...".
    home = dest + ".codex"
    for name, files in approved.items():
        for rel in files:
            target = os.path.join(home, ".agents", "skills", name, rel)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(base64.b64decode(skills[name][rel]))
    os.makedirs(os.path.join(home, ".agents", "skills"), exist_ok=True)
    for top in (dest, home):
        for here, _dirs, names in os.walk(top, topdown=False):
            for n in names:
                if not os.path.islink(os.path.join(here, n)):
                    os.chmod(os.path.join(here, n), 0o444)
            os.chmod(here, 0o555)


# Returns: What the wrapper is given for host ``host`` from the checked copy at ``dest``: for pi
#   the folder of the checked skills (one --skill each).
def answer(host, dest):
    if host in ("pi", "gemini"):
        return os.path.join(dest, "skills")
    if host == "codex":
        # Its home of its own beside the checked copy (its .agents/skills).
        return dest + ".codex"
    if host != "opencode":
        return dest
    skills = os.path.join(dest, "skills")
    names = sorted(n for n in os.listdir(skills)) if os.path.isdir(skills) else []
    return json.dumps({"skills": [skills],
                       "permissions": [{"action": "skill", "resource": n, "effect": "allow"}
                                       for n in names]})


def main():
    args = sys.argv[1:]
    host = "claude"
    if "--for" in args:
        i = args.index("--for")
        host = args[i + 1] if i + 1 < len(args) else ""
        del args[i:i + 2]
    if host not in ("claude", "codex", "opencode", "pi", "gemini"):
        print("Haskap did not offer this call's skills: no such host", file=sys.stderr)
        return 64
    folder = args[0] if args else ".claude/skills"
    try:
        skills = read(folder)
        remote = bool(os.environ.get("HASKAP_SKILLS_DIR"))
        # In a container of the run (HASKAP_SKILLS_SEND), whose call folder is not a path
        # Haskap's side has, the skills are sent too; the checked copy is still Haskap's.
        send = remote or os.environ.get("HASKAP_SKILLS_SEND") == "1"
        req = {"cwd": os.getcwd(), "folder": folder, **({"skills": skills} if send else {})}
        with unix_client.connect(os.environ["HASKAP_SKILLS_SOCKET"], 120) as s:
            s.sendall(json.dumps(req).encode() + b"\n")
            data = b""
            while b"\n" not in data:
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
        got = json.loads(data or b"{}")
        if got.get("refused") or not (got.get("plugin") or "approved" in got):
            raise ValueError(got.get("refused") or "Haskap's skill check did not answer")
        if got.get("plugin"):
            print(answer(host, got["plugin"]))
            return 0
        dest = os.path.join(os.environ["HASKAP_SKILLS_DIR"], f"call-{int(got['call'])}")
        write(dest, skills, got["approved"])
        print(answer(host, dest))
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Haskap did not offer this call's skills, so the agent was not started: {exc}",
              file=sys.stderr)
        return 64


if __name__ == "__main__":
    sys.exit(main())
