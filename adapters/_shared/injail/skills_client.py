# adapters/_shared/injail/skills_client.py
# Purpose: Run inside an orchestrator's jail by the Claude Code wrapper Haskap wrote for it
#   (adapters/_shared/host_agents.py, ``rendered_skills``), just before each call: sends the
#   skills the orchestrator wrote into the call's folder (``folder`` under the current folder)
#   to Haskap's skill service (harness.entries.rendered_skills, at $HASKAP_SKILLS_SOCKET),
#   which checks and records them, and prints the plugin folder to give the call by
#   --plugin-dir. On a saved machine (the service answers with what it approved) it writes
#   exactly the approved bytes into a folder of the call's own under $HASKAP_SKILLS_DIR, made
#   read-only. Exits 64 with Haskap's reason when the skills are refused. Standard library only.
# Used by: the wrapper (`plugin=$(/usr/bin/python3 -I skills_client.py .claude/skills)`).

import base64
import hashlib
import json
import os
import socket
import stat
import sys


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
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
    for here, _dirs, names in os.walk(dest, topdown=False):
        for n in names:
            os.chmod(os.path.join(here, n), 0o444)
        os.chmod(here, 0o555)


def main():
    folder = sys.argv[1] if len(sys.argv) > 1 else ".claude/skills"
    try:
        skills = read(folder)
        remote = bool(os.environ.get("HASKAP_SKILLS_DIR"))
        req = {"cwd": os.getcwd(), "folder": folder, **({"skills": skills} if remote else {})}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(120)
            s.connect(os.environ["HASKAP_SKILLS_SOCKET"])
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
            print(got["plugin"])
            return 0
        dest = os.path.join(os.environ["HASKAP_SKILLS_DIR"], f"call-{int(got['call'])}")
        write(dest, skills, got["approved"])
        print(dest)
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Haskap did not offer this call's skills, so the agent was not started: {exc}",
              file=sys.stderr)
        return 64


if __name__ == "__main__":
    sys.exit(main())
