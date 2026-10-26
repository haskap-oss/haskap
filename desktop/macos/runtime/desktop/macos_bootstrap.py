"""Small, dependency-free checks for the macOS shell bootstrap.

This module never starts a VM or a container. Lima parses its own YAML; these
checks consume the resulting JSON so the Mac needs no third-party Python
packages and security checks do not depend on matching YAML text with grep.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit


def port_number(value: object) -> int:
    if isinstance(value, bool):
        raise ValueError("The app port must be a number from 1024 to 65535.")
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("The app port must be a number from 1024 to 65535.") from exc
    if not 1024 <= port <= 65535:
        raise ValueError("The app port must be a number from 1024 to 65535.")
    return port


def arguments(launcher: Path, argv: list[str]) -> tuple[str, int | None]:
    """Use the real shared parser before allowing any Lima side effect."""
    spec = importlib.util.spec_from_file_location("haskap_macos_argument_check", launcher)
    if spec is None or spec.loader is None:
        raise ValueError("The shared desktop launcher is missing or damaged.")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    args = module.parse_args(argv)
    if args.backend not in {"auto", "lima"}:
        raise ValueError("The macOS launcher uses Lima; --backend must be auto or lima.")
    return args.command, args.port


def require_lima_version(text: str) -> None:
    version = re.search(r"\b(\d+)\.(\d+)\.(\d+)\b", text)
    if version is None or tuple(map(int, version.groups())) < (2, 0, 0):
        raise ValueError("Lima 2.0 or later is required. Run: brew upgrade lima lima-additional-guestagents")


GUEST_ARCHES = ("aarch64", "x86_64")


def guest_arch(arch: object) -> str:
    """The Linux guest runs at the Mac's own architecture, never emulated."""
    if arch not in GUEST_ARCHES:
        raise ValueError("The Linux guest must be aarch64 (Apple Silicon) or x86_64 (Intel).")
    return str(arch)


def selected_image(images: object, arch: str) -> dict[str, str]:
    """Keep one checked Ubuntu image, never Lima's unchecked latest fallback."""
    arch = guest_arch(arch)
    if isinstance(images, list):
        for image in images:
            if not isinstance(image, dict) or image.get("arch") != arch:
                continue
            location, digest = image.get("location"), image.get("digest")
            if not isinstance(location, str) or not isinstance(digest, str):
                continue
            parsed = urlsplit(location)
            if (parsed.scheme == "https" and parsed.netloc == "cloud-images.ubuntu.com"
                    and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
                return {"location": location, "arch": arch, "digest": digest}
    raise ValueError(f"Lima has no SHA256-pinned Ubuntu 26.04 {arch} image. "
                     "Run: brew upgrade lima, then retry.")


def check_images(images: object, arch: str) -> None:
    """An existing VM must retain the single checked image created here."""
    if not isinstance(images, list) or len(images) != 1:
        raise ValueError("The haskap VM must have exactly one SHA256-pinned guest image, without fallback images.")
    selected_image(images, arch)


def render_template(source: str, port: int, images: object, arch: str) -> str:
    port = port_number(port)
    image = selected_image(images, arch)
    base = "base:\n  - template:_images/ubuntu-26.04\n"
    if source.count(base) != 1:
        raise ValueError("Haskap's Lima image template is damaged.")
    text = source.replace(base, "")
    for key in ("guestPort", "hostPort"):
        marker = f"    {key}: 8765\n"
        if text.count(marker) != 1:
            raise ValueError("Haskap's single-port Lima template is damaged.")
        text = text.replace(marker, f"    {key}: {port}\n")
    # JSON flow objects are valid YAML. Only this checked image is retained,
    # so removal of an older dated URL cannot trigger an unchecked fallback.
    if re.search(r"^arch:", text, re.MULTILINE):
        raise ValueError("Haskap's Lima template must leave the guest architecture to the launcher.")
    return (text + f"\narch: {image['arch']}\n"
            + "\nimages:\n  - " + json.dumps(image, ensure_ascii=True) + "\n")


def forwarding_port(rules: object) -> int:
    """Validate Lima's filled rules and return the only forwarded app port."""
    reason = "The haskap VM must forward one localhost TCP app port and ignore every other guest port."
    if not isinstance(rules, list) or len(rules) < 2 or any(not isinstance(r, dict) for r in rules):
        raise ValueError(reason)
    app, block = rules[:2]
    port = port_number(app.get("guestPort"))
    if (app.get("guestIP") != "127.0.0.1" or app.get("hostIP") != "127.0.0.1"
            or app.get("proto") != "tcp" or app.get("ignore") is True
            or app.get("hostPort") != port
            or app.get("guestPortRange") != [port, port]
            or app.get("hostPortRange") != [port, port]):
        raise ValueError(reason)
    if (block.get("guestIP") != "0.0.0.0" or block.get("guestIPMustBeZero") is True
            or block.get("proto") != "any" or block.get("ignore") is not True
            or block.get("guestPortRange") != [1, 65535]):
        raise ValueError(reason)
    # Lima can append a dynamic fallback after the catch-all ignore rule.
    # Socket, reverse, and static forwards are independent of dynamic rule
    # matching and must be refused even if they appear after that catch-all.
    for rule in rules:
        if (rule.get("guestSocket") or rule.get("hostSocket")
                or rule.get("reverse") is True or rule.get("static") is True):
            raise ValueError(reason + " Socket, reverse, and static forwards are disabled.")
    return port


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        command = args[0] if args else ""
        if command == "arguments" and len(args) >= 2:
            name, port = arguments(Path(args[1]), args[2:])
            print(f"{name}|{port if port is not None else ''}")
        elif command == "check-lima" and len(args) == 1:
            require_lima_version(sys.stdin.read())
        elif command == "forward-port" and len(args) == 1:
            print(forwarding_port(json.load(sys.stdin)))
        elif command == "check-images" and len(args) == 2:
            check_images(json.load(sys.stdin), args[1])
        elif command == "render-template" and len(args) == 5:
            text = render_template(Path(args[1]).read_text(), port_number(args[3]),
                                   json.load(sys.stdin), args[4])
            Path(args[2]).write_text(text)
        else:
            raise ValueError("Unknown macOS bootstrap check.")
        return 0
    except (OSError, TypeError, ValueError) as exc:
        print(f"Haskap: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
