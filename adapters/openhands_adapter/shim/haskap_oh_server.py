# adapters/openhands_adapter/shim/haskap_oh_server.py
# Purpose: Runs the task on OpenHands' own agent server (openhands.agent_server, unmodified), so
#   its start_child_conversation tool works: the tool asks that server to start a conversation
#   beside the one it is used in, with an agent and a history of its own, in a git worktree of
#   its own where the project has one.
#   The server runs in this process, on the jail's loopback, and answers only who gives the key
#   the run made for it: a held variable like the grant's, taken out of every program's
#   environment again once the server has written it there, so no command can ask the server
#   for anything. Its settings are given here, never read from the project's folder; what it
#   writes down of an agent is encrypted under that key. The conversations are ordinary ones
#   of this process, so each has what haskap_openhands.py gives every conversation (watch):
#   Haskap's check before each command, its steps on the run's page, the run's browser.
#   The task's conversation is started and followed by the SDK's own client; the run ends when
#   it and every conversation started from it have ended. What each of those answered, and
#   what it changed in a worktree of its own (as a patch), are files in CHILDREN; the worktree is then
#   taken away (its branch stays in the project's repository).
# Used by: adapters/openhands_adapter/shim/haskap_openhands.py (for a task whose "tools:" line
#   names start_child_conversation).

from __future__ import annotations

import contextlib
import os
import re
import socket
import subprocess
import threading
import time
from pathlib import Path

KEY_ENV = "OH_SESSION_API_KEYS_0"
# The statuses a conversation is still at work in.
AT_WORK = ("idle", "running")
# How long a conversation just made may be idle before its first step.
IDLE_S = 60


# Starts the server, its files in ``folder``, its conversations in ``state``.
# Returns: (the server, its thread, its address, its key).
# Errors: RuntimeError when it does not start, or answers without its key.
def start(folder: Path, state: Path):
    import httpx
    import uvicorn

    key = os.environ[KEY_ENV]
    # (Its settings file is looked for in the working copy otherwise.)
    os.environ["OPENHANDS_AGENT_SERVER_CONFIG_PATH"] = str(folder / "no-config.json")
    from openhands.agent_server import config as server_config

    config = server_config.Config(
        session_api_keys=[key], conversations_path=state, workspace_path=Path.cwd(),
        conversation_worktree_root=folder / "worktrees", bash_events_dir=folder / "bash-events",
        enable_vscode=False, preload_tools=False)
    server_config._default_config = config
    from openhands.agent_server.api import create_app

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    os.environ["OH_INTERNAL_SERVER_URL"] = url
    server = uvicorn.Server(uvicorn.Config(create_app(config), host="127.0.0.1", port=port,
                                           log_level="warning", ws="wsproto", loop="asyncio"))
    thread = threading.Thread(target=server.run, daemon=True, name="agent-server")
    thread.start()
    until = time.monotonic() + 120
    while not server.started:
        if not thread.is_alive() or time.monotonic() > until:
            raise RuntimeError("OpenHands' agent server did not start")
        time.sleep(0.05)
    # (It puts its key in the environment for its own tools, which read it from here; every
    # program this process starts would have it too.)
    with contextlib.suppress(KeyError):
        del os.environ[KEY_ENV]
    if os.environ.get(KEY_ENV) != key:
        raise RuntimeError("the agent server's key is not held")
    if httpx.get(f"{url}/api/conversations/count").status_code != 401:
        raise RuntimeError("OpenHands' agent server answers without its key")
    return server, thread, url, key


# Runs ``task`` with ``agent`` on the server until it and its child conversations have ended,
#   ``say`` told of the wait; what the children answered and changed goes in folder ``children``.
def run(agent, task: str, state: Path, iterations: int, children: Path, say) -> None:
    import httpx
    from openhands.sdk import RemoteConversation, RemoteWorkspace
    from openhands.sdk.conversation.request import StartConversationRequest
    from openhands.sdk.workspace import LocalWorkspace

    folder = Path(os.environ["HASKAP_OH_SERVER"])
    folder.mkdir(parents=True, exist_ok=True)
    server, thread, url, key = start(folder, state)
    client = httpx.Client(base_url=url, headers={"X-Session-API-Key": key}, timeout=60)
    try:
        # (No title is asked of the model: nobody would see it.)
        conversation = RemoteConversation.create(
            RemoteWorkspace(host=url, api_key=key, working_dir=os.getcwd()),
            StartConversationRequest(agent=agent, workspace=LocalWorkspace(working_dir=os.getcwd()),
                                     max_iterations=iterations, autotitle=False))
        conversation.send_message(task)
        failed = None
        try:
            conversation.run(timeout=float("inf"))
        except Exception as exc:  # noqa: BLE001 (raised again once its children have ended)
            failed = exc
        for n, child in enumerate(_ended(client, str(conversation.id), say), 1):
            _keep(client, child, children, n)
        if failed is not None:
            raise failed
    finally:
        client.close()
        server.should_exit = True
        thread.join(30)


# Waits until every conversation started from conversation ``root``, or from one of those, has
#   ended. Returns: them, the first started first.
def _ended(client, root: str, say) -> list[dict]:
    first_idle: dict[str, float] = {}
    while True:
        everyone, page = [], None
        while True:
            got = client.get("/api/conversations/search",
                             params={"sort_order": "CREATED_AT", **({"page_id": page} if page else {})})
            got.raise_for_status()
            everyone += got.json()["items"]
            page = got.json().get("next_page_id")
            if not page:
                break
        family, ours = {root}, []
        for c in everyone:
            if c.get("parent_conversation_id") in family:
                family.add(c["id"])
                ours.append(c)
        busy = False
        for c in ours:
            if c["execution_status"] == "running":
                busy = True
            elif c["execution_status"] in AT_WORK:
                since = first_idle.setdefault(c["id"], time.monotonic())
                busy = busy or time.monotonic() - since < IDLE_S
        if not busy:
            return ours
        say("Waiting for its child conversations")
        time.sleep(1)


# Keeps what conversation ``child`` answered, and the patch of what it changed in a worktree of
#   its own, in ``folder`` as number ``n``, and takes the worktree away.
def _keep(client, child: dict, folder: Path, n: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    title = str(child.get("title") or f"Child conversation {n}")
    name = f"{n}-{re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:40] or 'child'}"
    got = client.get(f"/api/conversations/{child['id']}/agent_final_response")
    said = str(got.json().get("response") or "") if got.status_code == 200 else ""
    where = Path(child["workspace"]["working_dir"])
    changed = _patch(where) if where != Path.cwd() else ""
    lines = [f"# {title}", "", f"It ended as: {child['execution_status']}."]
    if changed:
        (folder / f"{name}.patch").write_text(changed, encoding="utf-8")
        lines.append(f"What it changed: {name}.patch.")
    (folder / f"{name}.md").write_text("\n".join([*lines, "", said or "It gave no answer.", ""]),
                                       encoding="utf-8")


# Returns: All that was changed in git worktree ``where`` since it was made from the project's
#   repository, committed or not, as one patch ("" for nothing, or no worktree); the worktree
#   is taken away.
def _patch(where: Path) -> str:
    def git(*args, cwd=where) -> str:
        return subprocess.run(["git", "--no-pager", "-c", "core.hooksPath=/dev/null", *args],
                              cwd=cwd, capture_output=True, text=True, errors="replace",
                              check=True).stdout

    try:
        top = Path(git("rev-parse", "--show-toplevel").strip())
        if top.resolve() == Path.cwd().resolve():
            return ""
        # (Its first entry in the worktree's own log of HEAD: the commit it was made at.)
        first = git("rev-list", "-g", "HEAD", cwd=top).split()[-1]
        git("add", "-A", cwd=top)
        patch = git("diff", "--cached", "--binary", first, cwd=top)
        git("worktree", "remove", "--force", str(top), cwd=Path.cwd())
        return patch
    except (OSError, subprocess.CalledProcessError, IndexError):
        return ""
