# adapters/jcode_adapter/shim/haskap_jcode_server.py
# Purpose: Starts jcode's server for its screen (adapters/jcode_adapter/fenced.py): the pinned program with
#   the arguments the screen gives it, without the person's Nari Labs key, with the server's own word in
#   place of the screen's, and in a Landlock domain of its own (confine.py), so that nothing its model's
#   tools read is the screen's.
# Used by: jcode's screen, through jcode's folder builds/shared-server. Standard library only.
#
#   python3 -I haskap_jcode_server.py PATH PROGRAM [ARGS...]    PATH: where it finds programs

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "_shared",
                                "injail"))

import confine

# The variables that hold the screen's word, and the one with the server's.
WORDS = ("HASKAP_JCODE_VOICE", "LAYA_API_KEY")
SERVER = "HASKAP_JCODE_VOICE_SERVER"


def main(path, program, *args):
    env = {**os.environ, "PATH": path}
    env.pop("NARI_API_KEY", None)
    word = env.pop(SERVER, "")
    for name in WORDS:
        if name in env:
            env[name] = word
    if confine.restrict():
        env[confine.CONFINED_ENV] = os.environ[confine.CONFINED_ENV]
    os.execve(program, [program, *args], env)


main(*sys.argv[1:])
