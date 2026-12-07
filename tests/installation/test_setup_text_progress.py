"""The text log shows how far a catalog entry's install has got while it runs.

harness.setup_progress._progress_line turns disk growth into a throttled one-line note, and
text_meter calls it on a timer so pip-venv and npm-ci entries (whose own downloads this process
cannot count) are never a silent gap. See harness/setup_cli.py install_entries.
"""
import time

from harness import setup_progress as sp


def _write(path, nbytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * nbytes)


# The note counts each file once even when entries/ and entries/<id>/ are both new, and names
# the share of a known size.
def test_a_known_size_reads_as_a_percentage_and_counts_each_file_once(tmp_path):
    before = sp._tops(tmp_path)                       # entries/ does not exist yet
    _write(tmp_path / "entries" / "hermes" / "a.bin", 30_000_000)
    shown = {}
    line = sp._progress_line("Hermes", tmp_path, before, 342_000_000,
                             lambda: "Installing its Python packages", shown)
    assert line == "    Hermes: Installing its Python packages — 30 MB of 342 MB (8%)"


# A note is given every 5% of a known size, not on every sample.
def test_repeats_within_the_same_five_percent_bucket_are_dropped(tmp_path):
    before = sp._tops(tmp_path)
    _write(tmp_path / "entries" / "x" / "a.bin", 30_000_000)
    shown = {}
    assert sp._progress_line("X", tmp_path, before, 342_000_000, None, shown) is not None
    _write(tmp_path / "entries" / "x" / "b.bin", 1_000_000)      # still the same 5% bucket
    assert sp._progress_line("X", tmp_path, before, 342_000_000, None, shown) is None
    _write(tmp_path / "entries" / "x" / "c.bin", 60_000_000)     # crosses into a new bucket
    assert sp._progress_line("X", tmp_path, before, 342_000_000, None, shown) is not None


# With no known size the note is the bytes written so far, every 25 MB.
def test_an_unknown_size_reads_as_bytes_so_far(tmp_path):
    (tmp_path / "entries").mkdir()
    before = sp._tops(tmp_path)                       # entries/ already there (a later entry)
    _write(tmp_path / "entries" / "rea" / "a.bin", 500_000_000)
    assert sp._progress_line("REA", tmp_path, before, 0, None, {}) == "    REA: 500 MB so far"


# Nothing written yet, or a root that cannot be read, says nothing rather than raising.
def test_no_growth_and_no_root_say_nothing(tmp_path):
    assert sp._progress_line("X", tmp_path, sp._tops(tmp_path), 342_000_000, None, {}) is None
    assert sp._progress_line("X", None, set(), 342_000_000, None, {}) is None


# text_meter samples on its own thread, emits at least one note as the entry grows, and stops
# cleanly; a say that raises never escapes.
def test_text_meter_emits_while_an_entry_grows_and_stops_cleanly(tmp_path):
    (tmp_path / "entries").mkdir()
    before_root = lambda: tmp_path
    lines = []

    def say(text):
        lines.append(text)
        raise RuntimeError("a failing say must not break the install")

    with sp.text_meter(say, "Hermes", 100_000_000, sample=0.02, root=before_root):
        _write(tmp_path / "entries" / "hermes" / "big.bin", 60_000_000)
        deadline = time.monotonic() + 2.0
        while not lines and time.monotonic() < deadline:
            time.sleep(0.02)
    assert lines, "expected at least one progress note"
    assert lines[0].startswith("    Hermes: ") and "of 100 MB" in lines[0]


# sample <= 0 starts no thread and emits nothing (tests, or progress turned off).
def test_sample_off_starts_no_thread(tmp_path):
    (tmp_path / "entries").mkdir()
    lines = []
    with sp.text_meter(lines.append, "X", 10_000_000, sample=0, root=lambda: tmp_path):
        _write(tmp_path / "entries" / "x" / "a.bin", 5_000_000)
    assert lines == []


# More written than estimated: the size it says grows with it (never "1.87 GB of 1.23 GB").
def test_more_than_estimated_says_a_size_that_grows(tmp_path):
    before = sp._tops(tmp_path)
    _write(tmp_path / "entries" / "g" / "a.bin", 200_000_000)
    line = sp._progress_line("GPT Researcher", tmp_path, before, 100_000_000, None, {})
    assert line == "    GPT Researcher: 200 MB of 211 MB (94%)", line


# Nothing new for a while, but still running: a "still working" note says so (with how long it
# has taken), then again only after another quiet spell.
def test_a_quiet_spell_says_it_is_still_working(tmp_path, monkeypatch):
    now = {"t": 1000.0}
    monkeypatch.setattr(sp.time, "monotonic", lambda: now["t"])
    before = sp._tops(tmp_path)
    _write(tmp_path / "entries" / "g" / "a.bin", 30_000_000)
    shown = {}
    word = lambda: "Installing Haskap's embedding model"
    assert sp._progress_line("G", tmp_path, before, 342_000_000, word, shown) is not None
    now["t"] += 10
    assert sp._progress_line("G", tmp_path, before, 342_000_000, word, shown) is None
    now["t"] += sp.QUIET_SECONDS + 65
    assert sp._progress_line("G", tmp_path, before, 342_000_000, word, shown) == (
        "    G: Installing Haskap's embedding model — still working, 30 MB written "
        "(1 min 45 s so far)")
    now["t"] += 5
    assert sp._progress_line("G", tmp_path, before, 342_000_000, word, shown) is None

