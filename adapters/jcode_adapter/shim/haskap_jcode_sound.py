# adapters/jcode_adapter/shim/haskap_jcode_sound.py
# Purpose: What jcode records and plays with in its jail, which has no microphone and no speakers:
#   its `pw-record`, `pw-play` and `espeak-ng` are this program, which hands the sound over to Haskap
#   on this computer (voice.py), where the person is asked first. While they are asked, a
#   recording is silence, so jcode waits for them. It works for jcode alone: a command of its
#   model's does not hold the word it proves itself with.
# Used by: adapters/jcode_adapter/voice.py (begin), which writes those three programs;
#   haskap_jcode_talk.py (door).
#
#   python3 -I haskap_jcode_sound.py record ARGS...    16 kHz mono 16-bit sound on its output
#   python3 -I haskap_jcode_sound.py play FILE|-       plays a WAV
#   python3 -I haskap_jcode_sound.py say ARGS... TEXT  speaks TEXT

import json
import os
import signal
import socket
import sys
import threading
import time

WORD_ENV = "HASKAP_JCODE_VOICE"
SOCKET_ENV = "HASKAP_JCODE_VOICE_SOCKET"
# A tenth of a second of silence.
SILENCE = bytes(3200)


# Returns: A connection to the Unix socket ``path``, however long it is.
def reach(path):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    folder = os.open(os.path.dirname(path), os.O_PATH | os.O_DIRECTORY)
    try:
        s.connect(f"/proc/self/fd/{folder}/{os.path.basename(path)}")
    finally:
        os.close(folder)
    return s


# Asks Haskap for ``what``, which may ask the person.
# Returns: The connection it is had through.
# Errors: SystemExit, with why, when it is not to be had.
def door(what):
    word, at = os.environ.get(WORD_ENV), os.environ.get("HASKAP_ASK_SOCKET")
    if not word or not at:
        sys.exit("only jcode itself uses this computer's sound")
    s = reach(at)
    s.sendall(json.dumps({"op": "send", "sender": "jcode-voice", "what": what,
                          "word": word}).encode() + b"\n")
    got = json.loads(b"".join(iter(lambda: s.recv(65536), b"")) or b"{}")
    if not got.get("sent"):
        sys.exit(str(got.get("text") or "Haskap gave no answer"))
    conn = reach(os.environ[SOCKET_ENV])
    conn.sendall(got["text"].encode() + b"\n")
    return conn


# The microphone's sound on this program's output, silence until the person has answered.
def record():
    got = []

    def ask():
        try:
            got.append(door("microphone"))
        except SystemExit as why:
            got.append(why)
        except (OSError, ValueError) as why:
            got.append(SystemExit(str(why)))

    threading.Thread(target=ask, daemon=True).start()
    out = sys.stdout.fileno()
    while not got:
        os.write(out, SILENCE)
        time.sleep(0.1)
    if isinstance(got[0], SystemExit):
        raise got[0]
    while data := got[0].recv(65536):
        os.write(out, data)


# Plays ``data`` or has it spoken (``what``), and waits until it has been.
def play(what, data):
    conn = door(what)
    conn.sendall(b"%d\n" % len(data) + data)
    if conn.recv(1) != b"1":
        sys.exit("it could not be played")


def main():
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    what, args = sys.argv[1], sys.argv[2:]
    if "--version" in args:
        print("Haskap")
    elif what == "record":
        record()
    elif what == "play":
        if args[-1] == "-":
            data = sys.stdin.buffer.read()
        else:
            with open(args[-1], "rb") as f:
                data = f.read()
        play("speakers", data)
    else:
        play("say", args[-1].strip().encode())


if __name__ == "__main__":
    main()
