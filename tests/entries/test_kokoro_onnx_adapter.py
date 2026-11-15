# tests/entries/test_kokoro_onnx_adapter.py
# Purpose: Runs the real, pinned Kokoro TTS (kokoro-onnx with the pinned Kokoro-82M int8
#   weights and voices) through its adapter in its own bubblewrap jail (Haskap's entry
#   broker), with no network and no workspace: a plain text and a two-character script come
#   out as WAV files (kind audio, in its outputs folder)
#   with one voice per character and a summary of who said what, when; a voice of another
#   language is refused. Where Haskap's own voice input (local Whisper) is installed, the
#   speech is transcribed back and must hold the words read. Also checks its manifest (no
#   model, no commands, no torch), its pinned weights (URL, size, sha256), that its upstream
#   copy is the pinned commit unchanged, and how a text is cast into voices.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where the
#   entry is not installed (`harness entries install kokoro-onnx`, which fetches its pinned
#   weights and voices too) or bubblewrap cannot start a sandbox.

from __future__ import annotations

import json
import shutil
import socket
import sys
import tempfile
import wave
from pathlib import Path

import pytest

from adapters._shared import outputs as collect_outputs
from adapters._shared import pinned_files
from adapters.kokoro_onnx_adapter import runner as kokoro
from harness.entries import broker, install, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from tests.entries.test_run_entry import _bwrap_works

ENTRY = "kokoro-onnx"
SHIM = Path(__file__).resolve().parents[2] / "adapters" / "kokoro_onnx_adapter" / "shim"
sys.path.insert(0, str(SHIM))
import haskap_kokoro_speak as speak


def _entry():
    try:
        return registry.entries().get(ENTRY)
    except ValueError:
        return None


def _ready() -> bool:
    e = _entry()
    where = install.installed(e) if e is not None else None
    return where is not None and not _files_problem(where) and _bwrap_works()


# Returns: Why its pinned weights and voices cannot be used from ``where`` ("" when they can).
def _files_problem(where: Path) -> str:
    return pinned_files.problem(_entry(), where, kokoro.MODEL, kokoro.VOICES)


class _NoGrant:
    # The grant keep-alive the wait loop calls; Kokoro holds no grant.
    def extend(self, *_a, **_k) -> None:
        pass


def _ctx(tmp_path: Path, text: str, install_dir: Path | None = None) -> RunContext:
    e = _entry()
    for d in ("ws", "out", "scratch"):
        (tmp_path / d).mkdir(exist_ok=True)
    task = tmp_path / "task.md"
    task.write_text(text, encoding="utf-8")
    return RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                      install_dir=install_dir or tmp_path / "install",
                      workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                      scratch=tmp_path / "scratch", inputs={"task": task},
                      connection="claude_sub", model="", proxy_port=broker.PROXY_PORT,
                      proxy_token="")


# Runs Kokoro's speak entry point on ``text`` in its own jail through the broker, as
# harness.entries.run does after its support check (its one way out a socket nothing
# answers). Returns: (the Outcome, the context).
def run_speak(tmp_path: Path, text: str):
    entry = registry.entries()[ENTRY]
    ctx = _ctx(tmp_path, text, install.installed(entry))
    runner = entry_run.load_runner(entry)
    plan = runner.prepare(ctx)
    ptmp = Path(tempfile.mkdtemp(prefix="hxk-", dir="/tmp"))
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp,
                      writable=[tmp_path]).start()
    try:
        request = {"op": "launch", "entry": entry.id,
                   "plan": {"argv": list(plan.argv), "env": dict(plan.env),
                            "chdir": str(plan.chdir), "ro": [str(p) for p in plan.ro],
                            "rw": [str(p) for p in plan.rw]},
                   "proxy_socket": "/tmp/relay.sock", "signin": False, "risk_socket": ""}
        exited = entry_run._launch_and_wait(request, str(ptmp / broker.SOCKET_NAME),
                                            _NoGrant(), "", entry_run.Controls(),
                                            ctx.entry_point.timeout_s, lambda _e: None)
    finally:
        b.stop()
        dead.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert exited.get("event") == "exited", exited
    found, problems = collect_outputs.collect(ctx)
    outcome = runner.interpret(ctx, int(exited["returncode"]), found, problems)
    if outcome.status != "completed":
        outcome = type(outcome)(**{**outcome.__dict__,
                                   "detail": outcome.detail + "\n" + str(exited.get("output"))})
    return outcome, ctx


# ------------------------------------------------------------------ manifest and source

def test_its_manifest_calls_no_model_runs_no_commands_and_works_on_every_connection():
    e = _entry()
    assert e is not None, "kokoro-onnx is not listed in adapters/index.yaml"
    m = e.manifest
    assert m.models.protocol == "none"
    assert set(m.models.connections.values()) == {"unsupported"}
    assert m.controls["risky_commands"] == "no-commands"
    assert m.network.hosts == () and m.compute.gpu == "none"
    assert m.install.method == "pip-venv" and m.install.source_use == "package"
    assert {c: support.refusal(m, c) for c in CONNECTIONS} == dict.fromkeys(CONNECTIONS, "")


def test_its_upstream_copy_is_the_pinned_commit_unchanged():
    e = _entry()
    assert e.source_refusal() == ""
    assert (e.source_dir / "LICENSE").read_text().startswith("MIT License")
    assert 'version = "0.6.1"' in (e.source_dir / "pyproject.toml").read_text()


# Its lockfile is ONNX Runtime on the CPU and espeak-ng: no torch, no GPU runtime, no
# Hugging Face client; every requirement hash-pinned.
def test_its_lockfile_has_no_torch_and_every_package_is_hashed():
    lock = (_entry().adapter_dir / "requirements.lock").read_text()
    pins = [ln for ln in lock.splitlines() if ln and not ln.startswith((" ", "#"))]
    names = {ln.split("==")[0].strip().lower() for ln in pins}
    assert not names & {"torch", "onnxruntime-gpu", "huggingface-hub", "transformers",
                        "kokoro", "kokoro-onnx"}
    assert {"onnxruntime", "espeakng-loader", "phonemizer", "numpy", "hatchling"} <= names
    assert all("==" in ln and ln.rstrip().endswith("\\") for ln in pins)


# The weights and voices are kokoro-onnx's own release files, by URL, size and the sha256
# GitHub publishes for each asset: its manifest's pinned data files, fetched into assets/
# when it is installed.
def test_its_weights_are_pinned_by_url_size_and_sha256():
    data = _entry().manifest.install.data
    assert {Path(d.to).name for d in data} == {kokoro.MODEL, kokoro.VOICES}
    for d in data:
        assert d.url.startswith("https://github.com/thewh1teagle/kokoro-onnx/releases/"
                                "download/model-files-v1.1/")
        assert len(d.sha256) == 64 and d.size > 10_000_000 and d.to.startswith("assets/")
    model = next(d for d in data if d.to.endswith(kokoro.MODEL))
    assert model.size < 120_000_000  # the int8 export, not the 310 MB one
    # MoneyPrinterTurbo pins the very same files, so they are stored once for both.
    mpt = registry.entries()["moneyprinter-turbo"].manifest.install.data
    assert {(d.sha256, d.size, d.to) for d in mpt} == {(d.sha256, d.size, d.to) for d in data}


def test_a_missing_or_cut_weight_file_is_never_used(tmp_path):
    e = _entry()
    assert "is not in its installation" in pinned_files.problem(e, tmp_path, kokoro.MODEL)
    (tmp_path / "assets").mkdir()
    for name in (kokoro.MODEL, kokoro.VOICES):
        (tmp_path / "assets" / name).write_bytes(b"\0" * 16)
    assert "is not the pinned file" in pinned_files.problem(e, tmp_path, kokoro.MODEL)
    with pytest.raises(ValueError, match="is not the pinned file .*entries install kokoro-onnx"):
        entry_run.load_runner(e).prepare(_ctx(tmp_path, "Hello.", tmp_path))


# ------------------------------------------------------------------ casting a text

def test_a_plain_text_is_one_voice_and_its_settings_are_read():
    p = speak.parse("voice: bf_emma\nlanguage: British\nspeed: 1.2\n\nThe berries "
                    "ripen early.\nNote: they are blue.\n")
    assert p.language == "en-gb" and p.speed == 1.2
    assert [(line.speaker, line.voice) for line in p.lines] == [(None, "bf_emma")]
    assert p.lines[0].text == "The berries ripen early. Note: they are blue."


def test_a_script_gives_each_character_a_voice_of_their_own():
    p = speak.parse("voices: Bo=am_adam\nAda: Hello.\nBo: Hi there.\ncontinued.\n"
                    "Cy: And me.\nAda: Bye.\n")
    voices = {line.speaker: line.voice for line in p.lines}
    assert voices == {"Ada": "af_heart", "Bo": "am_adam", "Cy": "am_michael"}
    assert p.lines[1].text == "Hi there. continued."
    assert len({*voices.values()}) == 3


@pytest.mark.parametrize("text, why", [
    ("", "no text"),
    ("speed: 3\nHello.", "between 0.5 and 2.0"),
    ("language: klingon\nHello.", "not one it speaks"),
    ("voice: Heart\nHello.", "not a Kokoro voice name"),
    ("language: es\nvoice: af_heart\nHola.", "not a es voice"),
    ("x" * (speak.MAX_CHARS + 1), "longer than"),
])
def test_it_refuses_what_it_cannot_read(text, why):
    with pytest.raises(speak.Refused, match=why):
        speak.parse(text)


def test_its_launch_holds_no_token_and_reaches_nothing(tmp_path):
    e = _entry()
    where = install.installed(e)
    if where is None or _files_problem(where):
        pytest.skip("kokoro-onnx is not installed here")
    ctx = _ctx(tmp_path, "Hello.", where)
    plan = entry_run.load_runner(e).prepare(ctx)
    assert not any(k.endswith(("_KEY", "_TOKEN", "_URL")) for k in plan.env)
    assert plan.env["ONNX_PROVIDER"] == "CPUExecutionProvider"
    assert plan.rw == (ctx.outputs_dir, ctx.scratch) and ctx.workspace not in plan.ro
    assert (ctx.scratch / "text.txt").read_text() == "Hello."


# ------------------------------------------------------------------ real jailed runs

def _wav(path: Path) -> tuple[int, float]:
    with wave.open(str(path), "rb") as w:
        assert w.getsampwidth() == 2 and w.getnchannels() == 1
        return w.getframerate(), w.getnframes() / w.getframerate()


@pytest.mark.skipif(not _ready(), reason="kokoro-onnx is not installed here, or no sandbox")
def test_it_reads_a_script_aloud_with_a_voice_per_character_in_its_jail(tmp_path):
    outcome, ctx = run_speak(tmp_path, "Ada: Did the haskap berries ripen this week?\n"
                                       "Bo: They did, two weeks before the strawberries.\n")
    assert outcome.status == "completed", outcome
    rate, seconds = _wav(ctx.outputs_dir / "speech.wav")
    assert rate == 24000 and 3.0 < seconds < 15.0
    summary = json.loads((ctx.outputs_dir / "speech.json").read_text())
    assert summary["voices"] == {"Ada": "af_heart", "Bo": "am_michael"}
    assert [r["speaker"] for r in summary["lines"]] == ["Ada", "Bo"]
    assert summary["lines"][1]["start_s"] > summary["lines"][0]["end_s"]
    assert {(o.name, o.kind) for o in outcome.outputs} == {("summary", "data"),
                                                          ("speech", "audio")}
    assert list(ctx.workspace.iterdir()) == []
    assert "2 voice(s)" in outcome.detail
    # Haskap's own local Whisper hears the words (where voice input is installed).
    from harness.voice import runtime, transcribe

    if runtime.find() is None:
        return
    heard = transcribe.transcribe((ctx.outputs_dir / "speech.wav").read_bytes(),
                                  language="en", use_owner=False)["text"].lower()
    squashed = heard.replace(" ", "")
    assert "twoweeksbefore" in squashed and "straw" in squashed, heard


@pytest.mark.skipif(not _ready(), reason="kokoro-onnx is not installed here, or no sandbox")
def test_a_voice_of_another_language_is_refused_in_its_jail(tmp_path):
    outcome, ctx = run_speak(tmp_path, "language: fr-fr\nvoice: af_heart\nBonjour.\n")
    assert outcome.status == "failed"
    assert "refused" in outcome.detail and "not a fr-fr voice" in outcome.detail
    assert not (ctx.outputs_dir / "speech.wav").exists()
