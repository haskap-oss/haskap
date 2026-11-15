# harness/decide/marked_runner.py
# Purpose: Run mixed acceptance files inside run_marked_tests' existing confinement.
# Used by: completeness.marked_argv; executable with only the Python standard library.
# JavaScript attribution is deliberately file-level: no guessed mapping from JS syntax
# to runtime names. Raw runner reports and logs stay beside the combined report.

from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

FILE_CASE = "__haskap_file__"


def runner_environment() -> dict[str, str]:
    # This coordinator already runs inside untrusted confinement. Pass only its
    # runtime paths and locale, never ambient credentials, to either test runner.
    names = ("PATH", "HOME", "TMPDIR", "TMP", "TEMP", "LANG", "LC_ALL", "LC_CTYPE",
             "PYTHONPATH", "VIRTUAL_ENV", "SYSTEMROOT", "WINDIR", "HASKAP_CHECK",
             "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "NO_PROXY", "no_proxy",
             "SSL_CERT_FILE", "SSL_CERT_DIR", "GIT_SSL_CAINFO", "GIT_SSL_CAPATH")
    return {name: os.environ[name] for name in names if name in os.environ}


def run(python: str, tree: str, output: str, files: list[str]) -> int:
    root, out = Path(tree), Path(output)
    combined = ET.Element("testsuites")
    failed = False
    for index, rel in enumerate(files):
        raw = out / f"runner-{index}.xml"
        suffix = Path(rel).suffix
        if suffix == ".py":
            argv = [python, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                    "--rootdir", tree, "-o", "junit_family=xunit1",
                    f"--junitxml={raw}", rel]
        elif suffix in (".js", ".cjs", ".mjs"):
            argv = ["node", "--test", "--test-reporter=junit",
                    f"--test-reporter-destination={raw}", str(root / rel)]
        else:
            argv = []
        suite = ET.SubElement(combined, "testsuite", name=rel)
        case = ET.SubElement(suite, "testcase", name=FILE_CASE, file=rel)
        problem = "unsupported acceptance test format"
        try:
            if argv:
                with (out / f"runner-{index}.log").open("w") as log:
                    proc = subprocess.run(argv, cwd=root, stdout=log, stderr=log, check=False,
                                          env=runner_environment())
                report = ET.parse(raw).getroot()
                if report.tag not in ("testsuites", "testsuite"):
                    raise ValueError("not a JUnit report")
                cases = list(report.iter("testcase"))
                # Node reports a bare, empty file as one successful case named after
                # its absolute path. That is not an executed acceptance test.
                real = [c for c in cases if c.get("name") != str(root / rel)]
                broken = any(c.find("failure") is not None or c.find("error") is not None
                             for c in cases)
                skipped = any(c.find("skipped") is not None for c in cases)
                if suffix == ".py":
                    suite.extend(cases)
                if proc.returncode or broken:
                    ET.SubElement(case, "failure", message="runner or acceptance test failed")
                    failed = True
                elif not real or skipped:
                    ET.SubElement(case, "skipped", message="empty or incomplete acceptance run")
                    failed = True
                else:
                    continue
                continue
        except (OSError, ET.ParseError, ValueError) as exc:
            problem = f"acceptance runner unavailable or unreadable report: {type(exc).__name__}"
        ET.SubElement(case, "error", message=problem)
        failed = True
    ET.ElementTree(combined).write(out / "junit.xml", encoding="utf-8", xml_declaration=True)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]))