# adapters/gstack_adapter/upgrade.py
# Purpose: What gstack-upgrade changes when the person approves it in Haskap (the generic part is
#   harness.entries.local_pins): gstack's newest release, and what of gstack's manifest that
#   release changes, read from its own source:
#   * its Bun: GSTACK_BUN_DEFAULT in bin/gstack-bun-version.sh, each platform's archive by the
#     sha256 gstack itself records for it there (gstack_bun_archive_sha256), the same release
#     URLs as the shipped pin's;
#   * its Playwright's browsers (the playwright-core version its bun.lock pins, that package
#     checked against the lock's own sha512, its browsers.json's chromium revision and Chrome
#     for Testing version): Chrome and Chrome Headless Shell for this computer, each by the
#     sha256 Haskap records on first fetching it (Playwright records none), and kept in the
#     download store for the installer; the same as the shipped pin's when unchanged;
#   * its skills: the shipped list's still in it, and each one it adds (a folder with a
#     SKILL.md), at Haskap's risk for a skill it has not reviewed (R3: asked every time), with a
#     note saying so.
#   gbrain, FFmpeg, gh and glab stay as pinned: gstack-upgrade upgrades gstack alone (gbrain is
#   setup-gbrain's own, upgraded by gbrain's).
# Used by: harness.entries.local_pins (latest, plan, starts), adapters/gstack_adapter/sender.py,
#   tests/entries/test_gstack_upgrade.py.

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import subprocess
import tarfile
import urllib.request
from pathlib import Path

REPO = "https://github.com/garrytan/gstack"
# Bun's archive names, by Haskap's platform (gstack's GSTACK_BUN_TARGETS name them alike).
BUN_TARGETS = {"linux-x64": "linux-x64", "linux-arm64": "linux-aarch64",
               "darwin-arm64": "darwin-aarch64", "darwin-x64": "darwin-x64",
               "windows-x64": "windows-x64"}
# Chrome for Testing's platform names in Playwright's builds, by Haskap's platform (on Windows
# gstack's pin holds Chrome Headless Shell alone: the full Chrome does not start in its jail).
CFT = {"linux-x64": "linux64", "linux-arm64": "linux-arm64", "darwin-arm64": "mac-arm64",
       "darwin-x64": "mac-x64", "windows-x64": "win64"}
NPM = "https://registry.npmjs.org"
UNREVIEWED = ("Added by your upgrade to gstack {tag}: Haskap has not reviewed it, so a run that "
              "uses it asks you every time.")
USER_AGENT = "Haskap-installer"


# Returns: (version tuple, tag) of tag ``t`` when it is a release tag (v1.2.3.4), else None.
def _version(t: str):
    m = re.fullmatch(r"v(\d+(?:\.\d+)*)", t)
    return (tuple(int(x) for x in m.group(1).split(".")), t) if m else None


# Returns: gstack's newest release: {"tag", "commit"} (the highest v-numbered tag and the commit
#   it points to), read from its repository.
# Errors: ValueError when no release tag can be read.
def latest(repo: str = REPO) -> dict:
    from harness.runtime.run_env import subprocess_env

    out = subprocess.run(["git", "ls-remote", "--tags", repo], check=True, capture_output=True,
                         text=True, timeout=60,
                         env={**subprocess_env(harness_tools=False), "GIT_TERMINAL_PROMPT": "0"}
                         ).stdout
    tags: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        name = ref.removeprefix("refs/tags/")
        if name.endswith("^{}"):
            tags[name[:-3]] = sha              # an annotated tag's commit
        else:
            tags.setdefault(name, sha)
    found = sorted(v for v in map(_version, tags) if v)
    if not found:
        raise ValueError(f"{repo} has no release tags")
    tag = found[-1][1]
    return {"tag": tag, "commit": tags[tag]}


# Returns: Whether release ``a`` ({"tag"}) is newer than ``b``.
def newer(a: dict, b: dict) -> bool:
    va, vb = _version(a.get("tag") or ""), _version(b.get("tag") or "")
    return bool(va and vb and va[0] > vb[0])


# Returns: {Bun version: {gstack target: sha256}} as gstack's bin/gstack-bun-version.sh records
#   them, and its GSTACK_BUN_DEFAULT.
def bun_records(source: Path) -> tuple[str, dict[str, dict[str, str]]]:
    text = (Path(source) / "bin" / "gstack-bun-version.sh").read_text(encoding="utf-8")
    default = re.search(r'^GSTACK_BUN_DEFAULT="([0-9.]+)"', text, re.MULTILINE)
    out: dict[str, dict[str, str]] = {}
    for block in re.finditer(r'^\s*([0-9]+\.[0-9]+\.[0-9]+)\) case "\$1" in\n(.*?)\n\s*esac', text,
                             re.MULTILINE | re.DOTALL):
        out[block.group(1)] = dict(re.findall(r"^\s*([a-z0-9-]+)\) echo ([0-9a-f]{64}) ;;",
                                              block.group(2), re.MULTILINE))
    if not default:
        raise ValueError("gstack's bin/gstack-bun-version.sh names no GSTACK_BUN_DEFAULT")
    return default.group(1), out


# Returns: (version, sha512 integrity) of package ``name`` in bun.lock ``text``.
def lock_package(text: str, name: str) -> tuple[str, str]:
    m = re.search(r'^\s*"' + re.escape(name) + r'": \["' + re.escape(name)
                  + r'@([0-9][^"]*)", "[^"]*", \{.*?\}, "(sha512-[A-Za-z0-9+/=]+)"\]', text, re.MULTILINE)
    if not m:
        raise ValueError(f"gstack's bun.lock pins no {name}")
    return m.group(1), m.group(2)


def _get(url: str, limit: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = resp.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{url} is larger than expected")
    return data


# Returns: Playwright's chromium and chromium-headless-shell (revision, Chrome for Testing
#   version) for playwright-core ``version``, from its package checked against ``integrity``.
def playwright_browsers(version: str, integrity: str) -> dict[str, tuple[str, str]]:
    blob = _get(f"{NPM}/playwright-core/-/playwright-core-{version}.tgz", 50 * 1024 * 1024)
    want = base64.b64decode(integrity.removeprefix("sha512-"))
    if hashlib.sha512(blob).digest() != want:
        raise ValueError(f"playwright-core {version} is not the package gstack's bun.lock pins")
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        member = tar.extractfile("package/browsers.json")
        if member is None:
            raise ValueError(f"playwright-core {version} has no browsers.json")
        doc = json.loads(member.read())
    return {b["name"]: (str(b["revision"]), str(b.get("browserVersion") or ""))
            for b in doc.get("browsers") or [] if b.get("name") in
            ("chromium", "chromium-headless-shell")}


# Returns: (sha256, size) of ``url``, recorded on first fetching it, the file kept in Haskap's
#   download store under its sha256 for the installer (harness.entries.install).
def first_fetch(url: str) -> tuple[str, int]:
    from harness.entries import install

    return install.first_fetch(url)


# Returns: The skills (manifest pack.skills, as dicts) of release ``tag`` from its ``source``:
#   the shipped ``current`` ones still there, then each skill folder it adds, unreviewed.
def skills(current: list[dict], source: Path, tag: str) -> list[dict]:
    source = Path(source)
    have = {s["path"] for s in current}
    out = [s for s in current if (source / s["path"] / "SKILL.md").is_file()]
    names = {s["name"] for s in out}
    for f in sorted(source.glob("*/SKILL.md")):
        rel = f.parent.relative_to(source).as_posix()
        if rel in have:
            continue
        m = re.search(r"^name:\s*['\"]?([A-Za-z0-9_.-]+)", f.read_text(encoding="utf-8",
                                                                         errors="replace"), re.MULTILINE)
        name = m.group(1) if m else rel
        if name in names:
            continue                            # a second folder of a skill it has (connect-chrome)
        names.add(name)
        out.append({"name": name, "path": rel, "risk": "R3",
                    "note": UNREVIEWED.format(tag=tag)})
    return out


# Returns: What release ``source`` (gstack's source at its commit) changes of ``entry``'s
#   manifest, as {dotted field: value} (harness.entries.local_pins.patched), for this computer.
def plan(entry, source: Path) -> dict:
    from harness.entries import install

    source = Path(source)
    m = entry.manifest
    d = m.model_dump(by_alias=True)
    here = install.platform_key()
    rec = json.loads((source / ".haskap-upstream.json").read_text(encoding="utf-8"))
    tag = rec.get("tag") or rec["commit"][:12]
    patches: dict = {}
    # Its Bun, by gstack's own records.
    want, records = bun_records(source)
    release = dict(d["install"]["release"])
    changed = False
    for plat, target in BUN_TARGETS.items():
        cur = release.get(plat)
        if not cur:
            continue
        url = (f"https://github.com/oven-sh/bun/releases/download/bun-v{want}/"
               f"bun-{target}.zip")
        if cur["url"] == url:
            continue
        sha = (records.get(want) or {}).get(target)
        if not sha:
            raise ValueError(f"gstack {tag} asks for Bun {want}, which it records no sha256 of "
                             f"for {target}")
        release[plat] = {**cur, "url": url, "sha256": sha, "size": 0}
        changed = True
    if changed:
        patches["install.release"] = release
    # Its Playwright's Chrome for this computer, by the sha256 recorded on first fetching it.
    version, integrity = lock_package((source / "bun.lock").read_text(encoding="utf-8"),
                                      "playwright-core")
    browsers = playwright_browsers(version, integrity)
    extra = {k: list(v) for k, v in (d["install"].get("extra") or {}).items()}
    mine = extra.get(here) or []
    out_extra, moved = [], False
    for f in mine:
        to = str(f.get("to") or "")
        kind = ("chromium_headless_shell" if to.startswith("browsers/chromium_headless_shell-")
                else "chromium" if to.startswith("browsers/chromium-") else "")
        if not kind:
            out_extra.append(f)
            continue
        rev, cft = browsers["chromium-headless-shell" if kind != "chromium" else "chromium"]
        if to == f"browsers/{kind}-{rev}":
            out_extra.append(f)
            continue
        zip_name = (f"chrome-headless-shell-{CFT[here]}.zip" if kind != "chromium"
                    else f"chrome-{CFT[here]}.zip")
        url = f"https://cdn.playwright.dev/builds/cft/{cft}/{CFT[here]}/{zip_name}"
        sha, size = first_fetch(url)
        out_extra.append({**f, "url": url, "sha256": sha, "size": size,
                          "to": f"browsers/{kind}-{rev}"})
        moved = True
    if moved:
        extra[here] = out_extra
        patches["install.extra"] = extra
    # Its skills: the ones still there, and the ones it adds.
    got = skills([dict(s) for s in d["pack"]["skills"]], source, tag)
    if got != d["pack"]["skills"]:
        patches["pack.skills"] = got
    return patches


# What the start check's page says, served in the jail itself by its Bun.
PAGE_TEXT = "gstack reads this page"
PAGE = "<title>Haskap</title><h1>" + PAGE_TEXT + "</h1>"


# Starts ``entry``'s installed release: its Bun serves a page in the jail, which its compiled browser
# opens in its Chrome and reads, and its MCP server answers.
# Errors: ValueError with why when one does not.
def starts(entry) -> None:
    from harness.entries import start_check

    serve = (f"Bun.serve({{port: 8771, hostname: '127.0.0.1', fetch: () => new Response("
             f"{json.dumps(PAGE)}, {{headers: {{'content-type': 'text/html'}}}})}}); "
             "setTimeout(() => {}, 600000)")
    script = ("bun \"$1\" & \nbrowse goto http://127.0.0.1:8771/ && browse text; s=$?; "
              "browse stop; exit $s")
    code, out, said = start_check.jailed(
        entry, ["/bin/sh", "-c", script, "sh", "{files}/page.ts"], files={"page.ts": serve},
        env={"BROWSE_PARENT_PID": "0"})
    if code != 0 or PAGE_TEXT not in out:
        raise ValueError("it was installed but its browser did not open a page: "
                         + (said or out.strip()[-600:] or f"exit code {code}"))
    start_check.mcp(entry, "gstack")
