# tests/record/test_private_keys.py
# Purpose: No line of a private key is shown, also where only a part of the key is: its first or last lines cut off, its
#   lines cleaned one by one, or said in pieces. (harness/platform/shared/native/src/record/private_key.rs)
# Used by: pytest.

from __future__ import annotations

import base64
import json
import random

import pytest

from harness.context import project_sources
from harness.haskap_agents import activity
from harness.record import redaction

MARK = "[redacted private_key_block]"
RANDOM = random.Random(20270101)


# Returns: The lines of a made-up key of kind ``kind`` with ``n`` lines of ``width`` characters and a shorter last one.
def key(n: int = 24, kind: str = "RSA ", width: int = 64) -> list[str]:
    data = base64.b64encode(RANDOM.randbytes(n * width)).decode()
    name = kind + "PRIVATE" + " KEY"
    return [f"-----BEGIN {name}-----", *(data[i * width:(i + 1) * width] for i in range(n)),
            data[-width:][:width - 21] + "w==", f"-----END {name}-----"]


# Returns: Which lines of key ``lines`` can be read in ``said``, any 12 characters of one in a row.
def read_in(lines: list[str], said) -> list[str]:
    said = said if isinstance(said, str) else json.dumps(said)
    return [x for x in lines[1:-1] if any(x[i:i + 12] in said for i in range(0, len(x) - 11, 4))]


@pytest.mark.parametrize("kind,width", [("RSA ", 64), ("", 64), ("OPENSSH ", 70), ("EC ", 64), ("ENCRYPTED ", 76)])
def test_a_key_is_taken_out_wherever_it_was_cut(kind, width):
    k = key(20, kind, width)
    for first in range(len(k)):
        for before in ("", "  ", "+", "-", "> ", " 12 | "):
            cut = "\n".join(before + x for x in k[first:]) + "\ndone: 3 files\n"
            # (Cut in the middle of a line, too.)
            for text in (cut, cut[9:] if 0 < first < len(k) - 2 else cut):
                out = redaction.redact(text)
                assert not read_in(k, out), (first, before, out)
                assert out.endswith("done: 3 files\n")
    # One whose last lines are missing goes on to the end of its text.
    for last in range(2, len(k)):
        assert not read_in(k, redaction.redact("made it\n" + "\n".join(k[:last])))
    # As JSON has it, as one line, and as a list a program printed.
    for text in (json.dumps("\n".join(k[3:])), " ".join(k[3:]), str(k[3:]), json.dumps(json.dumps("\n".join(k[3:])))):
        assert not read_in(k, redaction.redact(text)), text


def test_what_an_encrypted_or_a_pgp_key_says_first_hides_nothing_of_it():
    k = key(12)
    k[1:1] = ["Proc-Type: 4,ENCRYPTED", "DEK-Info: AES-256-CBC," + "0A1B2C3D" * 4, ""]
    assert redaction.redact("\n".join(["x", *k, "y"])) == f"x\n{MARK}\ny"
    assert not read_in(k[3:], redaction.Redactor().free_text(k))
    pgp = [x.replace(" KEY-", " KEY BLOCK-") for x in key(12, "PGP ")]
    assert redaction.redact("\n".join(["x", *pgp, "y"])) == f"x\n{MARK}\ny"


# The private lines of a PuTTY key file (.ppk), which has no armour, whole, cut off and line by line; its other lines stay.
@pytest.mark.parametrize("n", [1, 14])
def test_the_private_lines_of_a_putty_key_are_taken_out_too(n):
    top = ["PuTTY-User-Key-File-3: ssh-rsa", "Encryption: none", "Comment: me@work", "Public-Lines: 2", *key(2)[1:3]]
    k = [f"Private-Lines: {n + 1}", *key(n)[1:-1], "Private-MAC: " + "0a1b2c3d" * 8]
    said = ["$ cat key.ppk", *top, *k, "ok"]
    assert redaction.redact("\n".join(said)) == "\n".join([*said[:7], MARK, "ok"])
    for first in range(1, len(k) - 1):
        for text in ("\n".join(k[first:]), "\r\n".join(k[first:]), json.dumps("\n".join(k[first:]))):
            assert not read_in(k, redaction.redact(text + "\nok")), text
        assert not read_in(k, redaction.redact("\n".join([*top, *k[:first + 1]])))
    for part in (said, [*top, *k[:-1]], k[1:]):
        assert not read_in(k, redaction.Redactor().free_text(part))
    assert activity.tail("\n".join(said), "")["lines"][-2:] == [MARK, "ok"]
    for text in ("Private-Lines: how many lines follow", "the Private-MAC: is checked", "Private-MAC: " + "0a1b2c3d" * 8):
        assert redaction.redact(text) == text


# Who speaks of a key's first line, and shows no key after it, hides nothing that follows; nor does a key that was cut off hide
# what follows its lines. Its lines may have something before them, and be written as one.
def test_a_key_with_no_end_hides_nothing_but_itself():
    k = key(9)
    lost = ["Downloading 40%", "Error: no space left on device", "4096", "Could not read /home/someone/Documents/Work/keys/id_rsa"]
    for after in (lost, ["", *lost], [lost[0]]):
        for first in (k[0], "expected " + k[0], k[0].replace(" KEY-", " KEY BLOCK-"), "Private-Lines: 14"):
            # (That line itself is said without its words; what it is, is a guess.)
            kept = [redaction.redact(first), *after]
            assert redaction.redact("\n".join([first, *after])) == "\n".join(kept)
            assert redaction.Redactor().free_text([first, *after]) == kept
            # (Another's end, further on, is its own.)
            assert redaction.redact("\n".join([first, *after, *k, "ok"])) == "\n".join([*kept, MARK, "ok"])
    times = [f"2027-01-01T06:3{i % 10}:00.123Z app[{i}]: {x}" for i, x in enumerate(k)]
    for cut in range(2, len(k)):
        for lines in (k, times, ["> " + x for x in k], [x + "\r" for x in k]):
            out = redaction.redact("\n".join([*lines[:cut], *lost]))
            assert not read_in(k, out) and out.endswith("\n".join(lost)), (cut, out)
            # (Cut off in the middle of a line.)
            assert not read_in(k, redaction.redact("\n".join(lines[:cut])[:-31]))
        for text in (json.dumps("\n".join(k[:cut])), " ".join(k[:cut])):
            assert not read_in(k, redaction.redact(text)), text
    words = [k[0], "Version: GnuPG v2.0.22 (GNU/Linux)", "Comment: made by me, for 2 friends", "", *k[1:-1]]
    for text in ("\n".join(words), "\r\n".join(words)):
        assert not read_in(k, redaction.redact(text))
    assert not read_in(k, redaction.Redactor().free_text(words))


# What another program said between a running key's lines takes nothing from that; a certificate after it is none of it.
def test_lines_of_a_key_that_another_program_came_between_are_taken_out():
    k, certificate = key(9), [x.replace("RSA PRIVATE KEY", "CERTIFICATE") for x in key(6)]
    for at in range(1, 6):
        said = [*k[:at], "password 12 of 40", *k[at:-2], "ok", *certificate]
        kept = ["password 12 of 40", MARK, "ok", *certificate]
        kept = [MARK, *kept]
        assert redaction.redact("\n".join(said)) == "\n".join(kept), at
        out = redaction.Redactor().free_text(said)
        assert not read_in(k, out) and out[-len(certificate) - 1:] == kept[3:]


BEFORE = ["web-1  | ", "[INFO] ", "2027-01-01T06:3%d:00.123Z ", "Jan 01 06:35:%02d host app[123]: ", "key.pem:%d:", "%4d  ", "stdout: ",
          "\x1b[32mapp\x1b[0m | ", "  #12 0.%d ", "> + "]


# Each line of it with something before it: as one text, as a list, and as a run's events.
@pytest.mark.parametrize("before", BEFORE)
def test_a_key_with_something_before_each_line_is_taken_out(before):
    free = redaction.Redactor().free_text
    k = key(14)
    lines = [(before % i if "%" in before else before) + x for i, x in enumerate(k)]
    after = [(before % 7 if "%" in before else before) + x for x in ("done", "Error: no space left on device", "3 files")]
    for first in range(len(k) - 1):
        for last in range(first + 2, len(k) + 1):
            if first and last < len(k):
                continue    # (Nothing in it says that it is one.)
            part = [*lines[first:last], *after]
            out = redaction.redact("\n".join(part))
            assert not read_in(k, out) and out.endswith("\n".join(after)), (first, last, out)
            out = free(part)
            assert not read_in(k, out) and out[-3:] == after, (first, last, out)
            out = free({"events": [{"step": "a", "text": x} for x in part]})["events"]
            assert not read_in(k, out) and [x["text"] for x in out][-3:] == after, (first, last, out)
    # Another line of the same step came between two of its own.
    mixed = [x for line in lines for x in (line, after[0])]
    for part in (mixed, mixed[:12]):
        out = free(part)
        assert not read_in(k, out) and out.count(after[0]) == len(part) // 2


# A text that begins in the middle of a key's first line.
# What may stand around a key's lines, line ``i`` of them being ``x``: code, a page, and what changes from one line to the next.
AROUND = {
    "js": lambda i, x: f'  "{x}" +', "sh": lambda i, x: f"echo {x} >> k", "html": lambda i, x: f"{x}<br>",
    "xml": lambda i, x: f"<l>{x}</l>", "level": lambda i, x: ["[INFO] ", "[DEBUG] "][i % 2] + x,
    "container": lambda i, x: ["web", "worker-long", "a"][i % 3] + " | " + x, "hex id": lambda i, x: f"[{i * 7919:x}] {x}",
    "uuid": lambda i, x: f"{i * 40503:08x}-{i * 271:04x} {x}", "clock": lambda i, x: f"{i % 12 + 1}:05:07 {'AP'[i % 2]}M {x}",
    "seconds": lambda i, x: f"#12 {i * 0.5:g} {x}", "quote": lambda i, x: "> " * (i % 3 + 1) + x,
    "not the first": lambda i, x: ("web | " if i else "") + x, "a checksum": lambda i, x: f"{base64.b64encode(bytes([i] * 32)).decode()} {x}"}


# A key that has no end here is known by its lines' one width, whatever is put around them, also where others come between.
@pytest.mark.parametrize("name", list(AROUND))
@pytest.mark.parametrize("between", [False, True])
def test_a_key_with_no_end_is_known_by_the_width_of_its_lines(name, between):
    for width in (64, 70, 76):
        k = key(20, width=width)
        lines = [y for i, x in enumerate(k[:14]) for y in ([AROUND[name](i, x), f"db-1 | query {i} ok"] if between and i % 4 == 2
                                                           else [AROUND[name](i, x)])]
        text = "\n".join(["before", *lines])
        for out in (redaction.redact(text), redaction.Redactor().free_text(["before", *lines]), activity.tail(text, "")["lines"],
                    project_sources.redact(text)):
            assert not read_in(k, out), (name, out)
            assert "before" in str(out) and (not between or "query 10 ok" in str(out))


# What a line that only speaks of a key is followed by stays: checksums, other keys' public parts, addresses, long names.
def test_checksums_and_public_keys_after_a_mention_stay():
    def b64(n: int) -> str:
        return base64.b64encode(RANDOM.randbytes(n)).decode()

    after = [x for i in range(6) for x in (
        f"  integrity sha512-{b64(64)}", f'      "integrity": "sha512-{b64(64)}",', f"  /p{i}@1.0.0: {{integrity: sha512-{b64(64)}}}",
        f"github.com/x/y{i} v1.2.{i} h1:{b64(32)}", f'<script integrity="sha384-{b64(48)}"></script>', f'hash = "sha256-{b64(32)}";',
        f"ssh-rsa {b64(279)} me@host", f"ssh-ed25519 {b64(51)} me@host", f"{b64(20)}.{b64(60)}.{b64(32)}",
        f'<img src="data:image/png;base64,{b64(200)}">', "getUserAccountSettingsFromRemoteServer2WithRetry()",
        "src/ApplicationConfigurationManagerFactoryBuilder2/Index.tsx")]
    first = f"It starts with {key()[0]}"
    for lines in ([first, *after], [first, "", "def other():", "    return 1", *after]):
        for out in (redaction.redact("\n".join(lines)).split("\n"), redaction.Redactor().free_text(lines)):
            assert out[1:] == lines[1:]


@pytest.mark.parametrize("kind", ["RSA ", "", "PGP "])
def test_a_text_cut_off_within_a_keys_first_line_shows_no_part_of_it(kind):
    k = [x.replace(" KEY-", " KEY BLOCK-") if kind == "PGP " else x for x in key(12, kind)]
    for cut in range(len(k[0])):
        for end in ("\n", "\r\n"):
            text = end.join([k[0][cut:], *k[1:-1], "done: 3 files"])
            out = redaction.redact(text)
            assert not read_in(k, out) and out.endswith("done: 3 files"), (cut, out)
            assert not read_in(k, activity.tail(text, ""))
    for text in ("-----\ndone", "KEY-----\nError: no", "-----\n" + "a" * 64, "# A title\n-----\n" + k[1]):
        assert redaction.redact(text) == text


# The last of a running output may begin within a key's first line, which then does not say what it is.
def test_an_output_read_from_within_a_keys_first_line_shows_no_part_of_it(tmp_path):
    k = key(300)
    # (2 * TAIL_CHARS of haskap_agents/actions.rs are read.)
    read = 12_000
    text = "\n".join(["row"] * 40 + k[:-1]) + "\n"
    begins = text.index(k[0])
    (tmp_path / "stderr.txt").write_bytes(b"")
    for size in range(begins + read, begins + read + 40, 3):
        (tmp_path / "stdout.txt").write_text(text[:size], encoding="utf-8")
        assert not read_in(k, activity._actions().running_tail(str(tmp_path))), size


# What only speaks of a key, or looks like a part of one, stays as it is.
def test_other_text_stays():
    k = key(6)
    certificate = [x.replace("RSA PRIVATE KEY", "CERTIFICATE") for x in key(6)]
    for text in ("\n".join(certificate), "\n".join(k[1:-1]), "the line " + k[-1] + " ends it", 'at = text.split("' + k[-1] + '")',
                 "a PRIVATE KEY is never shown", "sha " + "0a1b2c3d" * 8, "-----END CERTIFICATE-----\n" + k[-1],
                 "/usr/share/dictionaries/words\n/home/someone/work/thing.txt\n" + k[-1]):
        assert redaction.redact(text) == text, text
    assert redaction.Redactor().free_text(["ctx", 7, "done", k[-1]]) == ["ctx", 7, "done", k[-1]]
    both = "\n".join([*k, *certificate])
    assert redaction.redact(both) == "\n".join([MARK, *certificate])
    assert redaction.Redactor().free_text(both.split("\n"))[-len(certificate):] == certificate


# A text as long as a log, with many first and last lines in it, is gone over once.
def test_many_signs_take_no_longer_than_their_length():
    import time

    begin, end = key()[0], key()[-1]
    for text in (begin * 20000, end * 20000, (begin + "\n" + "x" * 300_000) * 20, ("A1b2" * 8 + "\n") * 40000 + end, (MARK + "\n") * 30000,
                 "a token " + "x" * 300_000, "TOKEN " + "X_" * 150_000):
        began = time.perf_counter()
        redaction.redact(text)
        redaction.Redactor().free_text(text.split("\n"))
        assert time.perf_counter() - began < 5


# ---- what a tool call says (harness.haskap_agents.activity)

@pytest.mark.parametrize("n", [24, 38, 60, 400])
def test_a_commands_last_lines_hold_no_part_of_a_key(n):
    k = key(n)
    for after in ([], ["ok"], [f"row {i}" for i in range(30)]):
        said = ["$ cat key.pem", *k, *after]
        text = "\n".join(said) + "\n"
        out = activity.tail(text, "")
        assert not read_in(k, out) and out["total"] == len(said)
        assert out["lines"] == ["$ cat key.pem", MARK, *after][-activity.TAIL_LINES:]
        assert "more" not in out
        # Printed as errors; and of the end of a kept file, without what is before it.
        assert not read_in(k, activity.tail("", text))
        assert not read_in(k, activity.tail("x", "", "\n".join(said[3:]), 9999))
    assert not read_in(k, activity.tail("\n".join(k[:-1]), ""))


def test_a_running_command_shows_no_part_of_a_key_however_far_it_is(tmp_path):
    k = key(380)
    text = ("row\n" * 50 + "\n".join(k) + "\nok\n").encode()
    # (Its output comes in pieces that end anywhere.)
    for upto in [*range(150, len(text), 977), len(text)]:
        for name, other in (("stdout.txt", "stderr.txt"), ("stderr.txt", "stdout.txt")):
            (tmp_path / name).write_bytes(text[:upto])
            (tmp_path / other).write_bytes(b"")
            out = activity._actions().running_tail(str(tmp_path))
            assert not read_in(k, out), (upto, out)
    assert out["lines"][-1].lstrip("!") == "ok" and out["more"] is True
    # (Each line with something before it.)
    text = "\n".join(["row"] * 50 + [f"web-1  | 06:35:{i % 60:02} {x}" for i, x in enumerate(k[:-1])]).encode()
    (tmp_path / "stdout.txt").write_bytes(b"")
    for upto in range(150, len(text), 977):
        (tmp_path / "stderr.txt").write_bytes(text[:upto])
        out = activity._actions().running_tail(str(tmp_path))
        assert not read_in(k, out), (upto, out)


def test_the_reason_of_a_failure_and_a_commands_own_words_hold_none():
    k = key()
    assert not read_in(k, activity._actions().first_line("\n".join(k[4:]), 300))
    command = "cat > key.pem <<'E'\n" + "\n".join(k) + "\nE"
    assert not read_in(k, activity.summarize_args("workspace_run", {"command": command}))


# A change inside a key shows neither its first line nor its last.
@pytest.mark.parametrize("at", [2, 9, 15, 24])
def test_the_diff_of_a_key_holds_no_part_of_it(at):
    k = key(24)
    new = list(k)
    new[at] = key(1)[1]
    was, now = ("\n".join(["a = 1", *x, "b = 2", ""]) for x in (k, new))
    shown, whole = activity.diff("key.pem", was, now)
    for said in (shown, whole):
        assert not read_in(k, said) and not read_in([k[0], new[at], k[-1]], said)
    assert (shown["added"], shown["removed"]) == (1, 1)
    lines = [x for h in shown["hunks"] for x in h["lines"]]
    assert ["del", at + 2, None, MARK] in lines and ["add", None, at + 2, MARK] in lines
    for old in (None, was):
        for text in (was, None):
            if old != text:
                assert not read_in(k, activity.diff("key.pem", old, text))


# ---- what a page is given (harness.ui.server.UIState.page_cleaned)

def test_a_page_shows_no_part_of_a_key_that_came_line_by_line():
    k = key()
    free = redaction.Redactor().free_text
    assert free(["before it", *k, "after it"])[0::len(k) + 1] == ["before it", "after it"]
    for part in (k, k[:9], k[7:], [k[0] + "\n" + k[1], *k[2:]], ["\n".join(k[:5]), "\n".join(k[5:9]), "\n".join(k[9:])]):
        assert not read_in(k, free({"lines": ["a", *part, "b"]})), part
        rows = [{"at": i, "step": "build", "text": x, "n": i} for i, x in enumerate(part)]
        other = [{"at": i, "step": "test", "text": f"case {i}"} for i in range(len(part))]
        mixed = [x for both in zip(rows, other, strict=True) for x in both]
        got = free({"events": mixed})
        assert not read_in(k, got), part
        assert [x for x in got["events"] if x["step"] == "test"] == other
        assert [x["n"] for x in got["events"] if x["step"] == "build"] == list(range(len(part)))
        assert not read_in(k, redaction.Redactor().value(mixed))


@pytest.mark.parametrize("at", [1, 2, 9, 22, 25])
def test_a_projects_change_shows_no_part_of_a_key(at):
    import difflib

    from harness.host import deliverables

    k = key(24)
    new = list(k)
    new[at] = key(1)[1]
    was, now = (["a = 1", *x, "b = 2"] for x in (k, new))
    patch = "diff --git a/k.pem b/k.pem\n" + "\n".join(
        x.rstrip("\n") for x in difflib.unified_diff(was, now, "a/k.pem", "b/k.pem", lineterm="")) + "\n"
    files = deliverables.parse_patch(patch)
    got = redaction.Redactor().free_text({"change": {"files": files}})
    assert not read_in(k, got) and not read_in(new, got)
    # (Nothing but the text of a line is another.)
    assert {x[0] for h in got["change"]["files"][0]["hunks"] for x in h["lines"]} <= {"ctx", "add", "del"}
    assert [len(h["lines"]) for h in got["change"]["files"][0]["hunks"]] == [len(h["lines"]) for h in files[0]["hunks"]]


# ---- what other models are told

def test_a_projects_context_holds_no_part_of_a_key():
    k = key()
    for part in (k, k[5:], k[:9]):
        assert not read_in(k, project_sources.redact("\n".join(["asked", *part])))


# Haskap's look at a step: its change, its words and its commands, each cleaned for itself and then cut.
@pytest.mark.parametrize("first", [0, 1, 6])
def test_haskap_is_told_no_part_of_a_key_a_step_changed(tmp_path, first):
    from harness.haskap_agents import driving
    from harness.host import run_files

    k = key(24)
    lines = k[first:first + 12]
    patch = ("diff --git a/k.pem b/k.pem\n--- a/k.pem\n+++ b/k.pem\n"
             f"@@ -{first + 1},{len(lines)} +{first + 1},{len(lines) + 1} @@\n"
             + "".join(f" {x}\n" for x in lines[:6]) + "+" + key(1)[1] + "\n" + "".join(f" {x}\n" for x in lines[6:]))
    (tmp_path / "host").mkdir()
    run_files.write_json(tmp_path / "host" / "workflow.json", {"nodes": []})
    told = driving.digest(tmp_path, {"at": "s", "type": "agent", "route": "One", "path": ["r", "one"], "trail": [],
                                     "detail": "It said:\n" + "\n".join(k[first:]) + "\nand ended", "patch": patch})
    assert "k.pem +1 -0" in told and "and ended" in told and not read_in(k, told), told
