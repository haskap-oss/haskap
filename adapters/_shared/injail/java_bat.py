# adapters/_shared/injail/java_bat.py
# Purpose: Runs a Java program's Windows start script (sdkmanager.bat, avdmanager.bat,
#   apkanalyzer.bat, a project's gradlew.bat) without cmd.exe, which in a Windows jail cannot
#   start the java.exe the script names by its full path ("Access is denied": it looks the path
#   up from the drive's root). The script is Gradle's own start script (its "application" and
#   "wrapper" templates): it is read, never changed, and the one command it ends in is started as
#   it says, its class path, options and main class its own, on the Java JAVA_HOME names. The
#   Android SDK's own d8.bat and apksigner.bat are not that script: their jar, in the lib folder
#   beside them, is started by its main class.
#   Java takes neither its proxy nor its home from the environment, so both are told to every
#   Java the program starts too (JAVA_TOOL_OPTIONS): the run's way out, as HTTPS_PROXY names it,
#   and the jail's home (it would ask Windows for the person's own, which a jail cannot read).
# Used by: harness.entries.packs.windows_command (a pack's .bat tool); usage: java_bat.py
#   <script.bat> [arguments]. tests/entries/test_windows_vendor_packs.py. Standard library only.

import ntpath
import os
import re
import subprocess
import sys
import urllib.parse

# The SDK's two programs whose start scripts are its own: {name: (jar beside it, main class)}.
JARS = {"d8": ("lib/d8.jar", "com.android.tools.r8.D8"),
        "apksigner": ("lib/apksigner.jar", "com.android.apksigner.ApkSignerTool")}
# What a start script sets that is not its program's own: the Java, which is JAVA_HOME's.
JAVA_OWN = {"JAVA_HOME", "JAVA_EXE"}
# How the template writes "the arguments this script was given", at its command's end.
ARGUMENTS = re.compile(r"(%\*|%CMD_LINE_ARGS%)\s*$", re.IGNORECASE)
COMMAND = re.compile(r'^"?%JAVA_EXE%"?\s', re.IGNORECASE)
# How it makes a folder's name a full path (for %%i in ("%APP_HOME%") do set APP_HOME=%%~fi).
FULL_PATH = re.compile(r'for %%i in \("%(\w+)%"\) do set \1=%%~fi', re.IGNORECASE)


# Returns: ``text`` with each %NAME% its value in ``values`` (by upper-case name; "" for one that
#   is not set, as in a script), and the script's own %~dp0 (its folder) and %~n0 (its name).
def expand(text: str, values: dict, script: str) -> str:
    folder, name = ntpath.split(script)
    text = text.replace("%~dp0", folder.rstrip("\\") + "\\").replace(
        "%~n0", ntpath.splitext(name)[0])
    return re.sub(r"%([A-Za-z_][A-Za-z0-9_]*)%",
                  lambda m: values.get(m.group(1).upper(), ""), text)


# Returns: The words of a command line, as Windows splits it: at spaces outside double quotes,
#   the quotes left out.
def words(line: str) -> list:
    return [w.replace('"', "") for w in re.findall(r'(?:[^\s"]|"[^"]*")+', line)]


# Returns: What start script ``script`` (its contents ``text``) starts Java with, before its own
#   arguments, or None when it is not Gradle's start script. ``env`` is its environment.
def gradle_command(text: str, script: str, env: dict) -> "list | None":
    values = {k.upper(): v for k, v in env.items()}
    found = None
    for raw in text.splitlines():
        line = raw.strip().lstrip("@")
        # (A setting under an "if" is its way to find Java.)
        got = re.match(r'set\s+("?)([A-Za-z_][A-Za-z0-9_]*)=(.*)$', line, re.IGNORECASE)
        if got and got.group(2).upper() not in JAVA_OWN:
            value = got.group(3)
            if got.group(1) and value.endswith('"'):
                value = value[:-1]
            values[got.group(2).upper()] = expand(value, values, script)
        elif FULL_PATH.match(line):
            name = FULL_PATH.match(line).group(1).upper()
            values[name] = ntpath.normpath(values.get(name, ""))
        elif COMMAND.match(line) and ARGUMENTS.search(line):
            command = COMMAND.sub("", ARGUMENTS.sub("", line), count=1)
            found = words(expand(command, values, script))
    return found


# Returns: JAVA_TOOL_OPTIONS for the Java a run in ``env`` starts: what it holds already, then
#   the jail's home and its way out.
def tool_options(env: dict) -> str:
    out = [env["JAVA_TOOL_OPTIONS"]] if env.get("JAVA_TOOL_OPTIONS") else []
    home = env.get("USERPROFILE") or env.get("HOME")
    if home:
        # (Written with / where BusyBox's sh started this.)
        out.append(f'"-Duser.home={ntpath.normpath(home)}"')
    for scheme, names in (("https", ("HTTPS_PROXY", "https_proxy")),
                          ("http", ("HTTP_PROXY", "http_proxy"))):
        url = urllib.parse.urlsplit(next((env[n] for n in names if env.get(n)), ""))
        if url.hostname and url.port:
            out += [f"-D{scheme}.proxyHost={url.hostname}", f"-D{scheme}.proxyPort={url.port}"]
    return " ".join(out)


# Returns: The whole command that runs ``script`` with ``args``.
# Errors: SystemExit, saying why, when there is no Java or the script is not one it can read.
def command(script: str, args: list, env: dict) -> list:
    home = (env.get("JAVA_HOME") or "").strip('"')
    java = os.path.join(home, "bin", "java.exe") if home else ""
    if not os.path.isfile(java):
        raise SystemExit("haskap: JAVA_HOME does not name a Java with bin\\java.exe")
    with open(script, encoding="utf-8", errors="replace") as fh:
        given = gradle_command(fh.read(), script, env)
    if given is None:
        jar, main = JARS.get(os.path.splitext(os.path.basename(script))[0].lower(), ("", ""))
        path = os.path.join(os.path.dirname(script), *jar.split("/"))
        if not jar or not os.path.isfile(path):
            raise SystemExit(f"haskap: {script} is not a Java start script Haskap can read, and "
                             "cmd.exe cannot start a program for it in this sandbox")
        given = ["-cp", path, main]
    return [java, *given, *args]


def main(argv: list) -> int:
    script = os.path.abspath(argv[0])
    env = dict(os.environ)
    env["JAVA_TOOL_OPTIONS"] = tool_options(env)
    return subprocess.call(command(script, argv[1:], env), env=env)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
