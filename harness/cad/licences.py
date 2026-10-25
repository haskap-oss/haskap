# harness/cad/licences.py
# Purpose: Checks that an installed CAD tools folder holds only permissively licensed components: no OCCT, LGPL or GPL part.
# Used by: harness.cad.install (after a build, before the folder counts as installed),
#   harness.documents.install (the document readers' folder, the same way), tests/cad/test_cad_runtime.py.
#
# What is read, nothing run:
#   * every Python distribution's declared licence (License-Expression, else the licence
#     classifiers, else the License field), which must be made of ALLOWED identifiers;
#   * every installed licence text, which must not be a GPL, LGPL, MPL or OFL text;
#   * every ELF file's own name and the libraries it needs (DT_NEEDED), none of which may be
#     an OCCT library (libTK*), libquadmath, libgfortran or OpenBLAS;
#   * font files (none: smlibpy's bundled font is removed);
#   * the viewer packages' declared licences (runtime.json, written by the installer).

from __future__ import annotations

import re
import struct
from pathlib import Path

# The licences the CAD tools may hold, as SPDX identifiers.
ALLOWED = frozenset({"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "0BSD", "ISC", "Zlib",
                     "CC0-1.0", "Python-2.0"})
# Licence classifiers by the identifier they name ("BSD License" is a family: BSD-3-Clause).
_CLASSIFIERS = {"MIT License": "MIT", "Apache Software License": "Apache-2.0",
                "BSD License": "BSD-3-Clause", "ISC License (ISCL)": "ISC",
                "zlib/libpng License": "Zlib"}
# Library names that must not be present or needed.
FORBIDDEN_LIBS = re.compile(r"^(libTK\w*|libquadmath\S*|libgfortran\S*|\S*openblas\S*|libocc\S*|"
                            r"libOCC\S*|libTKernel\S*)$", re.IGNORECASE)
# Licence texts that are not permissive, by a phrase each one holds.
FORBIDDEN_TEXTS = ("GNU LESSER GENERAL PUBLIC LICENSE", "GNU GENERAL PUBLIC LICENSE",
                   "GNU Lesser General Public License", "Mozilla Public License",
                   "SIL OPEN FONT LICENSE", "Open CASCADE Technology")
FONT_SUFFIXES = (".ttf", ".otf", ".woff", ".woff2", ".ttc")


# Returns: The SPDX identifiers of a licence expression (operators and brackets removed).
def identifiers(expression: str) -> set[str]:
    return {t for t in re.split(r"[\s()]+", expression or "")
            if t and t.upper() not in ("AND", "OR", "WITH")}


# Returns: The licence identifiers a METADATA text declares: License-Expression, else the
#   licence classifiers, else a License field naming MIT or Apache 2.0 in its first line.
def declared(metadata: str) -> set[str]:
    expr = re.search(r"^License-Expression:\s*(.+)$", metadata, re.MULTILINE)
    if expr:
        return identifiers(expr.group(1))
    found = {_CLASSIFIERS.get(m.group(1).strip(), m.group(1).strip())
             for m in re.finditer(r"^Classifier: License :: OSI Approved :: (.+)$", metadata,
                                  re.MULTILINE)}
    if found:
        return found
    field = re.search(r"^License:\s*(.+)$", metadata, re.MULTILINE)
    first = field.group(1).strip() if field else ""
    return {"MIT"} if "MIT" in first else {"Apache-2.0"} if "Apache" in first else \
        ({first[:60]} if first else set())


# Returns: The libraries an ELF file needs (DT_NEEDED), or None when it is not a 64-bit
#   little-endian ELF file (others are not checked here; the CAD tools are x86-64 only).
def needed(path: Path) -> list[str] | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return None
    try:
        shoff, = struct.unpack_from("<Q", data, 0x28)
        shentsize, shnum = struct.unpack_from("<HH", data, 0x3A)
        sections = [struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * shentsize)
                    for i in range(shnum)]
        out: list[str] = []
        for sec in sections:
            if sec[1] != 6:                      # SHT_DYNAMIC
                continue
            strtab = sections[sec[6]]            # sh_link: its string table
            for off in range(sec[4], sec[4] + sec[5], 16):
                tag, val = struct.unpack_from("<qQ", data, off)
                if tag == 0:
                    break
                if tag == 1:                     # DT_NEEDED
                    start = strtab[4] + val
                    out.append(data[start:data.index(b"\0", start)].decode("utf-8", "replace"))
        return out
    except (struct.error, IndexError, ValueError):
        return []


# Checks an installed CAD tools folder.
# Inputs: home is the folder; viewer_licences maps each installed viewer package to its
#   declared licence (runtime.json "viewer_licences").
# Returns: The problems, one sentence each ([] when it holds only permissive components).
def scan(home: Path, viewer_licences: dict | None = None) -> list[str]:
    home = Path(home)
    problems: list[str] = []
    for dist in sorted(home.rglob("*.dist-info")):
        try:
            meta = (dist / "METADATA").read_text(errors="replace")
        except OSError:
            problems.append(f"{dist.name} has no readable METADATA")
            continue
        ids = declared(meta)
        bad = sorted(ids - ALLOWED)
        if not ids or bad:
            problems.append(f"{dist.name} declares the licence {', '.join(bad) or 'none'}, "
                            "which is not permissive")
        for lic in (p for p in dist.rglob("*") if p.is_file() and p.name not in ("RECORD",)):
            text = lic.read_text(errors="replace")
            hit = next((t for t in FORBIDDEN_TEXTS if t in text), "")
            if hit and lic.name != "METADATA":
                problems.append(f"{lic.relative_to(home)} holds a {hit} text")
    for f in home.rglob("*"):
        if f.is_symlink() or not f.is_file():
            continue
        if f.suffix.lower() in FONT_SUFFIXES:
            problems.append(f"{f.relative_to(home)} is a font file")
        if FORBIDDEN_LIBS.match(f.name.split(".so")[0] if ".so" in f.name else f.name) \
                and (".so" in f.name or f.suffix in (".a", "")):
            problems.append(f"{f.relative_to(home)} is a library that is not permissive")
        if ".so" in f.name or f.suffix == "" or f.suffix == ".node":
            libs = needed(f)
            for lib in libs or ():
                if FORBIDDEN_LIBS.match(lib.split(".so")[0]):
                    problems.append(f"{f.relative_to(home)} needs {lib}, which is not permissive")
    for name, lic in sorted((viewer_licences or {}).items()):
        bad = sorted(identifiers(str(lic)) - ALLOWED)
        if not identifiers(str(lic)) or bad:
            problems.append(f"the viewer package {name} declares the licence "
                            f"{', '.join(bad) or 'none'}, which is not permissive")
    return problems
