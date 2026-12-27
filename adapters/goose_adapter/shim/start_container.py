# adapters/goose_adapter/shim/start_container.py
# Purpose: Starts the container goose's extensions run in (adapters/goose_adapter/container.py) on
#   Haskap's container daemon, then becomes goose's own launch. Asked of the daemon's Docker API
#   ($DOCKER_HOST), so no command of the run starts it. It is gone with the daemon when the run ends.
# Used by: adapters/goose_adapter/container.py, inside goose's jail. Standard library only.
#
#   python3 start_container.py -- PROGRAM ARGS...      (HASKAP_GOOSE_CONTAINER: what to start)

import http.client
import json
import os
import socket
import sys
from urllib.parse import quote

SPEC_ENV = "HASKAP_GOOSE_CONTAINER"
# How long the daemon may take to answer; a pull is as long as the run lets it be.
ANSWER_S = 120.0


# Asks the daemon ``method`` ``path``. Returns: (its status, its answer read whole).
def ask(method, path, body=None, wait=ANSWER_S):
    conn = http.client.HTTPConnection("localhost", timeout=wait)
    conn.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.sock.settimeout(wait)
    conn.sock.connect(os.environ["DOCKER_HOST"].removeprefix("unix://"))
    try:
        conn.request(method, path, None if body is None else json.dumps(body),
                     {"Content-Type": "application/json"} if body is not None else {})
        got = conn.getresponse()
        return got.status, got.read()
    finally:
        conn.close()


# Returns: What the daemon says went wrong in ``raw``, the last line of it that says so.
def why(raw):
    for line in reversed(raw.decode("utf-8", "replace").strip().splitlines()):
        try:
            said = json.loads(line)
        except ValueError:
            continue
        if isinstance(said, dict) and (said.get("error") or said.get("message")):
            return str(said.get("error") or said["message"])[:500]
    return raw.decode("utf-8", "replace")[-300:]


# Starts ``spec``'s container, its image pulled first when the daemon has none. Errors: RuntimeError.
def start(spec):
    image = spec["image"]
    if ask("GET", f"/images/{quote(image, safe='')}/json")[0] != 200:
        sys.stderr.write(f"Getting the image {image}...\n")
        sys.stderr.flush()
        status, raw = ask("POST", f"/images/create?fromImage={quote(image, safe='')}", wait=None)
        if status != 200 or b'"error"' in raw:
            raise RuntimeError(f"the image {image} could not be fetched: {why(raw)}")
    status, raw = ask("POST", f"/containers/create?name={quote(spec['name'])}", {
        "Image": image, "WorkingDir": spec["folder"], "Tty": False,
        "Entrypoint": ["/bin/sh", "-c", "while :; do sleep 3600; done"], "Cmd": [],
        "HostConfig": {"Binds": spec["binds"], "Init": False}})
    if status != 201:
        raise RuntimeError(f"no container of {image} could be made: {why(raw)}")
    status, raw = ask("POST", f"/containers/{quote(spec['name'])}/start")
    if status not in (204, 304):
        raise RuntimeError(f"the container of {image} did not start: {why(raw)}")


def main(argv):
    if argv[:1] != ["--"] or len(argv) < 2:
        sys.stderr.write("start_container.py -- PROGRAM ARGS...\n")
        return 2
    try:
        start(json.loads(os.environ.pop(SPEC_ENV)))
    except (RuntimeError, OSError, KeyError, ValueError) as exc:
        sys.stderr.write(f"Haskap: goose's --container: {exc}\n")
        return 1
    os.execv(argv[1], argv[1:])
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
