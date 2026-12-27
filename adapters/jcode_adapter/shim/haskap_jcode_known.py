# adapters/jcode_adapter/shim/haskap_jcode_known.py
# Purpose: Has jcode's screen offer the tools of Haskap's MCP servers from its first request to the
#   model on. jcode connects to its servers beside its first turn, and offers from the start those it
#   knows from an earlier time (mcp-schema-cache.json, crates/jcode-base/src/mcp/schema_cache.rs); each run's
#   home is new, so it would know none. Before it starts, each server of its mcp.json that is a program
#   is asked here for its tools, all at once, and they are written down as jcode does itself. It still
#   connects to each and takes what it says then; one that does not answer is left to that.
# Used by: adapters/jcode_adapter/shim/haskap_jcode_screen.py, in the run's jail. Standard library only.

import json
import os
import subprocess
import threading

# How long the servers may take to answer, in seconds.
WAIT = 10.0
MASK = 0xFFFFFFFFFFFFFFFF


# Returns: What Rust's own hasher (std's DefaultHasher: SipHash-1-3, its keys zero) makes of ``data``.
def rust_hash(data):
    v = [0x736F6D6570736575, 0x646F72616E646F6D, 0x6C7967656E657261, 0x7465646279746573]

    def turn(n):
        a, b, c, d = v
        for _ in range(n):
            a = (a + b) & MASK
            b = ((b << 13 | b >> 51) & MASK) ^ a
            a = (a << 32 | a >> 32) & MASK
            c = (c + d) & MASK
            d = ((d << 16 | d >> 48) & MASK) ^ c
            a = (a + d) & MASK
            d = ((d << 21 | d >> 43) & MASK) ^ a
            c = (c + b) & MASK
            b = ((b << 17 | b >> 47) & MASK) ^ c
            c = (c << 32 | c >> 32) & MASK
        v[:] = a, b, c, d

    whole = len(data) // 8 * 8
    words = [int.from_bytes(data[i:i + 8], "little") for i in range(0, whole, 8)]
    words.append(int.from_bytes(data[whole:], "little") | (len(data) & 0xFF) << 56)
    for m in words:
        v[3] ^= m
        turn(1)
        v[0] ^= m
    v[2] ^= 0xFF
    turn(3)
    return v[0] ^ v[1] ^ v[2] ^ v[3]


# Returns: jcode's own mark of a server's entry ``config`` in its mcp.json (fingerprint_config): tools it
#   knows are taken for that entry alone.
def fingerprint(config):
    def text(s):
        return s.encode() + b"\xff"

    def maybe(s):
        return bytes(8) if s is None else (1).to_bytes(8, "little") + text(s)

    data = text(config.get("command", ""))
    data += b"".join(text(a) + b"\0" for a in config.get("args", []))
    data += b"".join(text(k) + text(v) + b"\0" for k, v in sorted(config.get("env", {}).items()))
    data += maybe(config.get("type")) + maybe(config.get("url"))
    data += b"".join(text(k) + text(v) + b"\0" for k, v in sorted(config.get("headers", {}).items()))
    return f"{rust_hash(data + bytes([config.get('shared', True)])):016x}"


# Returns: The tools the server started by ``config`` says it has; None when it says none in time.
def tools_of(config):
    # (None of them is given the screen's key: fenced.py.)
    env = {k: v for k, v in os.environ.items() if k != "NARI_API_KEY"}
    proc = subprocess.Popen(
        [config["command"], *config.get("args", [])], env={**env, **config.get("env", {})},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    late = threading.Timer(WAIT, proc.kill)
    late.start()
    try:
        for said in ({"id": 1, "method": "initialize", "params": {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "jcode", "version": "1"}}},
                {"method": "notifications/initialized"}, {"id": 2, "method": "tools/list", "params": {}}):
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", **said}).encode() + b"\n")
        proc.stdin.flush()
        for line in proc.stdout:
            got = json.loads(line)
            if got.get("id") == 2:
                return [{"name": t["name"], "description": t.get("description"),
                         "inputSchema": t["inputSchema"]} for t in got["result"]["tools"]]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    finally:
        late.cancel()
        proc.kill()
        proc.wait()
    return None


# Writes down in jcode's ``home`` the tools of each server its mcp.json starts.
def write(home):
    with open(os.path.join(home, "mcp.json"), encoding="utf-8") as f:
        servers = json.load(f)["mcpServers"]
    known = {}

    def ask(name, config):
        try:
            tools = tools_of(config)
        except OSError:
            return
        if tools:
            known[name] = {"fingerprint": fingerprint(config), "tools": tools}

    # (A remote one is asked by jcode alone, and so is one whose entry jcode fills in from its environment.)
    asked = [threading.Thread(target=ask, args=(n, c)) for n, c in servers.items()
             if c.get("command") and "${" not in json.dumps(c)]
    for t in asked:
        t.start()
    for t in asked:
        t.join()
    if known:
        with open(os.path.join(home, "mcp-schema-cache.json"), "w", encoding="utf-8") as f:
            json.dump({"version": 1, "servers": known}, f)
