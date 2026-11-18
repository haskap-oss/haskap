# adapters/kokoro_onnx_adapter/__init__.py
# Purpose: The adapter for Kokoro TTS through kokoro-onnx (catalog_upstream/kokoro-onnx, MIT; Kokoro-82M
#   weights Apache-2.0), which reads a text aloud on the CPU: its manifest (with its pinned
#   weights and voices as install.data), its runner (runner.py) and the small program that
#   drives its documented Python API inside its jail (shim/haskap_kokoro_speak.py).
# Used by: tests import runner.py through it; harness.entries.run loads runner.py from its
#   file.
