# adapters/syft_adapter/shim/haskap_cosign.py
# Purpose: The `cosign` that `syft attest` finds first on its PATH in its jail (its
#   attest.go: exec.LookPath("cosign"), then `cosign attest <image> --predicate <its SBOM>
#   --type <predicate type> -y [--key <key>]`, COSIGN_PASSWORD set from its attest.password).
#   Syft passes -y, so cosign's own questions (whether to upload to the transparency log of
#   a private image) are skipped; this asks the person instead, before anything leaves the
#   jail: the image, its registry, the SBOM's format and package count, the key's file and
#   that cosign records the signature in Sigstore's public transparency log, with "Attach it"
#   / "Don't attach". The key is a file, or a key management service's (cosign's
#   awskms://, gcpkms://, azurekms://, hashivault://), which signs it there. Only on their
#   yes is the pinned cosign (HASKAP_COSIGN) run with exactly syft's arguments and
#   environment, its output kept in OUT/attest/cosign.log; otherwise nothing is signed or
#   pushed. The SBOM syft made is kept as OUT/attest/sbom.<format>, and
#   what was asked and decided in OUT/attest/attestation.json.
# Used by: adapters/syft_adapter/runner.py (its attest entry point: a `cosign` launcher in the
#   run's scratch that starts this with the system Python: python3 -I haskap_cosign.py ...).
#
# Exit codes: cosign's own when it ran; 3 the person did not say yes; 2 a call it does not
#   carry (syft runs only `cosign attest`).

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

# Haskap's questions are at most 4000 characters (harness.entries.ask_person.MAX_QUESTION).
MAX_QUESTION = 3800
# The file each predicate type is kept as (syft attest.go: predicateType).
KEPT = {"cyclonedx": "sbom.cdx.json", "spdxjson": "sbom.spdx.json", "spdx": "sbom.spdx",
        "custom": "sbom.syft.json"}
FORMAT = {"cyclonedx": "CycloneDX JSON", "spdxjson": "SPDX JSON", "spdx": "SPDX tag-value",
          "custom": "Syft JSON"}


# Returns: The value after ``flag`` in ``args`` ("" when it is not there).
def flag(args: list[str], name: str) -> str:
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(name + "="):
            return a.split("=", 1)[1]
    return ""


# Returns: The number of packages in the SBOM at ``path`` of predicate type ``kind``, or None.
def packages(path: Path, kind: str) -> int | None:
    if kind == "spdx":
        try:
            return sum(1 for line in path.read_text(encoding="utf-8", errors="replace")
                       .splitlines() if line.startswith("PackageName:"))
        except OSError:
            return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if kind == "cyclonedx":
        return sum(1 for c in data.get("components") or [] if isinstance(c, dict)
                   and c.get("type") != "file")
    if kind == "spdxjson":
        return len(data.get("packages") or [])
    return len(data.get("artifacts") or [])


# Returns: The registry an image name pushes to (Docker Hub's for a name with none), as
#   go-containerregistry reads it.
def registry_of(ref: str) -> str:
    first, _, rest = ref.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        return first.lower()
    return "Docker Hub"


# Returns: The person's answer to ``question`` through Haskap's ask socket (HASKAP_ASK_SOCKET:
#   {"answered", "choice", ...}), or {"answered": False, "why"} when the run cannot ask.
def ask_person(question: str, choices: list[str]) -> dict:
    import socket

    path = os.environ.get("HASKAP_ASK_SOCKET", "")
    if not path:
        return {"answered": False, "why": "this run has no way to ask the person"}
    doc = {"op": "ask", "question": question[:MAX_QUESTION], "choices": choices,
           "other": False}
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.connect(path)
            s.sendall(json.dumps(doc).encode() + b"\n")
            data = b""
            while b"\n" not in data:
                chunk = s.recv(1 << 16)
                if not chunk:
                    break
                data += chunk
        got = json.loads(data.split(b"\n", 1)[0] or b"{}")
    except (OSError, ValueError) as exc:
        return {"answered": False, "why": f"Haskap could not be asked ({exc})"}
    return got if isinstance(got, dict) else {"answered": False, "why": "no answer"}


def main(args: list[str]) -> int:
    out = Path(os.environ.get("HASKAP_ATTEST_OUT", ".")) / "attest"
    out.mkdir(parents=True, exist_ok=True)
    if not args or args[0] != "attest" or len(args) < 2 or args[1].startswith("-"):
        print("haskap: syft's attest runs only `cosign attest <image>`", file=sys.stderr)
        return 2
    image, kind = args[1], flag(args, "--type") or "custom"
    predicate = Path(flag(args, "--predicate"))
    key = flag(args, "--key")
    kept = out / KEPT.get(kind, "sbom.syft.json")
    try:
        shutil.copyfile(predicate, kept)
    except OSError as exc:
        print(f"haskap: syft's SBOM could not be read ({exc})", file=sys.stderr)
        return 2
    n = packages(kept, kind)
    record = {"image": image, "registry": registry_of(image), "predicate_type": kind,
              "format": FORMAT.get(kind, kind), "packages": n, "sbom": kept.name,
              # (A key in a key management service by its URI, awskms://...; a file by its name.)
              "key": key if "://" in key else Path(key).name if key else "",
              "transparency_log": True}
    count = f"{n} package{'s' if n != 1 else ''}" if n is not None else "its packages"
    got = ask_person(
        f"Attach a signed SBOM to the container image {image} in its registry "
        f"({record['registry']})?\n\n"
        f"- The SBOM: {record['format']}, {count} (kept in this run's outputs as "
        f"attest/{kept.name}).\n"
        f"- Signed with your key {record['key'] or '(none)'}"
        + (" (in your key management service, which signs it there)" if "://" in key else "")
        + ", on your container-registry "
        "login, and pushed to the image's repository as an in-toto attestation.\n"
        "- On Sigstore's public services (cosign's default), cosign also records the "
        "signature in Sigstore's public transparency log (Rekor): anyone can see the image's "
        "digest, the attestation's hash and your public key there, and an entry cannot be "
        "removed.",
        ["Attach it", "Don't attach"])
    choice = got.get("choice") if got.get("answered") else None
    record["decision"] = ("attached" if choice == 0 else
                          "declined" if got.get("answered") else "unanswered")
    if choice != 0:
        record["why"] = got.get("why", "")
        (out / "attestation.json").write_text(json.dumps(record, indent=1), encoding="utf-8")
        print("haskap: nothing was attached (the person did not say yes)", file=sys.stderr)
        return 3
    real = os.environ.get("HASKAP_COSIGN", "")
    log = out / "cosign.log"
    with log.open("wb") as f:
        proc = subprocess.run([real, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              check=False)
        f.write(proc.stdout)
    sys.stdout.buffer.write(proc.stdout)
    record["cosign_exit"] = proc.returncode
    if proc.returncode != 0:
        record["decision"] = "failed"
    (out / "attestation.json").write_text(json.dumps(record, indent=1), encoding="utf-8")
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
