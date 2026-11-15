#!/usr/bin/env python3
# adapters/lean_adapter/pin/pin_release.py
# Purpose: Prints the install section of LEAN's manifest: every pinned download with the
#   sha256 Haskap checks, each verified first against what its publisher states. The .NET
#   runtime against Microsoft's sha512 (its releases.json); each NuGet package of LEAN's
#   engine (the set LeanHost.csproj's locked restore resolves, packages.lock.json, as the
#   build's deps.json lists them) against the sha512 nuget.org's catalog publishes for it;
#   each sample data file from the pinned LEAN commit on GitHub. Of each package only the folder of assemblies the build
#   resolved for net10.0 on Linux is unpacked ("only"), flat into lean/ ("strip"), so lean/
#   holds what `dotnet publish` of LeanHost.csproj would; nothing is built or run.
# Used by: maintainers, when the pin moves:
#   (cd pin && dotnet build -c Release LeanHost.csproj)   # with the pinned .NET SDK
#   .venv/bin/python adapters/lean_adapter/pin/pin_release.py \
#       pin/bin/Release/net10.0/LeanHost.deps.json > /tmp/install.yaml

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import sys
import urllib.request

COMMIT = "530072ee159c591b31b14e45843bb59226f7ce60"
_MS = "https://builds.dotnet.microsoft.com/dotnet/Runtime/10.0.15/"
# Each platform's runtime and the sha512 Microsoft publishes for it (releases.json).
RUNTIMES = {
    "linux-x64": (_MS + "dotnet-runtime-10.0.15-linux-x64.tar.gz",
                  ("a90177d75bc891f71aa814dde3bcf76a356f5a506824669f1891754457954a3d"
                   "13b72f3ca04c98fa0fe588514a5a781f8a87b17930ee802105c14f9edb28318a")),
    "linux-arm64": (_MS + "dotnet-runtime-10.0.15-linux-arm64.tar.gz",
                    ("e2e8b907d9eb6c239cccf5c1fe67fd9a72c56fddccedca9ba41c8a53ff034293"
                     "b335fdd9f7ab504f09bf7b3f165e0d14e34fc9ea1f06cc0e86d0dfb06d274b6a")),
}
# The sample data the offered algorithms read (SPY daily), from the pinned commit.
DATA = ("market-hours/market-hours-database.json",
        "symbol-properties/symbol-properties-database.csv",
        "alternative/interest-rate/usa/interest-rate.csv",
        "equity/usa/daily/spy.zip", "equity/usa/factor_files/spy.csv",
        "equity/usa/map_files/spy.csv")


# Returns: The bytes at ``url`` (decompressed when served gzip-encoded).
def get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=300) as r:
        body = r.read()
        return gzip.decompress(body) if r.headers.get("Content-Encoding") == "gzip" else body


# Returns: The sha512 (hex) nuget.org's catalog publishes for package ``pid`` ``ver``'s
#   file (its packageHash; the lockfile's contentHash leaves the signature out).
def nuget_sha512(pid: str, ver: str) -> str:
    reg = json.loads(get(f"https://api.nuget.org/v3/registration5-gz-semver2/{pid.lower()}/"
                         f"{ver.lower()}.json"))
    entry = json.loads(get(reg["catalogEntry"]))
    if entry.get("packageHashAlgorithm") != "SHA512":
        raise SystemExit(f"{pid} {ver}: nuget.org publishes no sha512 for it")
    return base64.b64decode(entry["packageHash"]).hex()


# Returns: The folder of ``assets`` (paths inside a package), which must be one.
def one_folder(name: str, assets) -> str:
    folders = {a.rsplit("/", 1)[0] for a in assets}
    if len(folders) != 1:
        raise SystemExit(f"{name}: its assemblies are in {sorted(folders)}, not one folder")
    return folders.pop()


def main(deps_path: str) -> int:
    with open(deps_path, encoding="utf-8") as f:
        deps = json.load(f)
    target = next(iter(deps["targets"].values()))
    out = ["  release:"]
    for rid, (url, sha512) in RUNTIMES.items():
        blob = get(url)
        if hashlib.sha512(blob).hexdigest() != sha512:
            raise SystemExit(f"{url}: not Microsoft's published sha512")
        out += [f"    {rid}:", f"      url: {url}",
                f"      sha256: {hashlib.sha256(blob).hexdigest()}",
                "      unpack: tar.gz", "      to: dotnet"]
    out += ["  program: dotnet/dotnet", "  data:"]
    for key, lib in sorted(deps["libraries"].items(), key=lambda kv: kv[0].lower()):
        if lib["type"] != "package":
            continue
        assets = target[key]
        # Its portable assemblies, as a portable publish puts beside the program (the
        # Windows- and Unix-only copies under runtimes/ are not used when it runs that way).
        chosen = list(assets.get("runtime") or {})
        if not chosen:
            continue
        folder = one_folder(key, chosen)
        pid, ver = key.split("/")
        url = (f"https://api.nuget.org/v3-flatcontainer/{pid.lower()}/{ver.lower()}/"
               f"{pid.lower()}.{ver.lower()}.nupkg")
        blob = get(url)
        if hashlib.sha512(blob).hexdigest() != nuget_sha512(pid, ver):
            raise SystemExit(f"{url}: not the sha512 nuget.org publishes for it")
        out += [f"    - url: {url}", f"      sha256: {hashlib.sha256(blob).hexdigest()}",
                "      unpack: zip", "      to: lean",
                f"      strip: {len(folder.split('/'))}", f"      only: [{folder}]"]
    for path in DATA:
        url = f"https://raw.githubusercontent.com/QuantConnect/Lean/{COMMIT}/Data/{path}"
        blob = get(url)
        out += [f"    - url: {url}", f"      sha256: {hashlib.sha256(blob).hexdigest()}",
                "      unpack: file", f"      to: data/{path}"]
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
