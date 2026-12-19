# tests/entries/test_pack_tools_windows.py
# Purpose: Checks an MCP server's program on a platform where its installation keeps it
#   elsewhere (pack.mcp platform_commands), the brief's folders written with / and its {exe},
#   and Haskap's own shims given on one platform only (pack.platform_adapter_tools).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from harness.entries import manifest, packs


def test_an_mcp_servers_program_may_be_elsewhere_on_one_platform():
    server = manifest.PackMcp(command="node/bin/node", tools=("t",),
                              platform_commands={"windows-x64": "node/node.exe"})
    assert server.platform_commands == {"windows-x64": "node/node.exe"}
    with pytest.raises(ValueError, match="not a platform"):
        manifest.PackMcp(command="node/bin/node", tools=("t",),
                         platform_commands={"windows": "node/node.exe"})
    with pytest.raises(ValueError):
        manifest.PackMcp(command="node/bin/node", tools=("t",),
                         platform_commands={"windows-x64": "../node.exe"})


def test_a_brief_names_its_folders_with_slashes_and_the_programs_suffix(tmp_path, monkeypatch):
    from harness.entries import install

    (tmp_path / "brief.md").write_text(
        "<!-- for maintainers -->\nallow: ['{install}/node_modules']\n"
        "bash {source}/run.sh {install}/browser/chrome{exe} --out {outputs} in {workdir}\n",
        encoding="utf-8")
    pack = SimpleNamespace(manifest=SimpleNamespace(pack=SimpleNamespace(brief="brief.md")),
                           adapter_dir=tmp_path, source_dir=tmp_path / "src", id="p")
    root = tmp_path / "install"
    monkeypatch.setattr(packs, "tools", lambda pack: (root, ()))
    monkeypatch.setattr(install, "requirements", lambda pack: [])
    out = tmp_path / "out"
    text = packs.brief(pack, out, tmp_path / "work")
    exe = ".exe" if sys.platform == "win32" else ""
    assert text == (f"allow: ['{root.as_posix()}/node_modules']\n"
                    f"bash {(tmp_path / 'src').as_posix()}/run.sh {root.as_posix()}/browser/"
                    f"chrome{exe} --out {out.as_posix()} in {(tmp_path / 'work').as_posix()}\n")
    # (A shell would lose each \\ of a Windows path in a command.)
    assert "\\" not in text


# Haskap's own shims on some platforms only (pack.platform_adapter_tools: godogen's rsync on
# Windows): each a platform's, a command name of its own, a file inside its adapter folder; and
# given (with the folder its host's jail reads it from) only on that platform.
def test_a_shim_may_be_given_on_one_platform_alone(tmp_path, monkeypatch):
    from harness.entries import install, registry

    pack = manifest.Pack(hosts=("claude-code",), tools={"godot": "bin/godot"},
                             platform_adapter_tools={"windows-x64": {"rsync": "shim/rsync.py"}})
    assert pack.tier == "R1"
    for bad, error in (({"windows": {"rsync": "shim/rsync.py"}}, "unknown platform"),
                       ({"windows-x64": {"godot": "shim/rsync.py"}}, "command name"),
                       ({"windows-x64": {"rsync": "../rsync.py"}}, "inside")):
        with pytest.raises(ValueError, match=error):
            manifest.Pack(hosts=("claude-code",), tools={"godot": "bin/godot"},
                              platform_adapter_tools=bad)
    e = registry.get("godogen")
    inst = tmp_path / "inst"
    m = e.manifest.pack
    for plat in ("linux-x64", "windows-x64"):
        for rel in (*m.tools.values(), *m.platform_tools.get(plat, {}).values()):
            (inst / rel).parent.mkdir(parents=True, exist_ok=True)
            (inst / rel).write_bytes(b"#!/bin/sh\n")
    py = install.venv_bin(inst / "venv") / ("python.exe" if sys.platform == "win32" else "python3")
    py.parent.mkdir(parents=True, exist_ok=True)
    py.write_bytes(b"")
    monkeypatch.setattr(install, "installed", lambda entry: inst)
    for plat, given in (("windows-x64", True), ("linux-x64", False)):
        monkeypatch.setattr(install, "platform_key", lambda plat=plat: plat)
        _root, found = packs.tools(e)
        shim = dict(found).get("rsync")
        assert (shim is not None) == given, plat
        if given:
            assert shim == (e.adapter_dir / "shim" / "rsync.py").resolve()
