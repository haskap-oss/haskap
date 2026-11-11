"""A new Windows backend container avoids a local port something else already holds."""
import contextlib
import importlib.util
import io
import socket
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_runtime():
    spec = importlib.util.spec_from_file_location(
        'haskap_backend_port_test', ROOT / 'desktop/windows/backend/desktop.py')
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    return runtime


class PortChoiceTests(unittest.TestCase):
    def test_free_preferred_port_is_kept(self):
        runtime = load_runtime()
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
        probe.close()
        self.assertEqual(runtime.choose_port(free), free)

    def test_busy_preferred_port_falls_back_to_a_free_one(self):
        runtime = load_runtime()
        holder = socket.socket()
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        try:
            busy = holder.getsockname()[1]
            with contextlib.redirect_stdout(io.StringIO()) as out:
                chosen = runtime.choose_port(busy)
            self.assertNotEqual(chosen, busy)
            self.assertGreaterEqual(chosen, 1024)
            self.assertIn(f"Port {busy} is in use", out.getvalue())
        finally:
            holder.close()


if __name__ == "__main__":
    unittest.main()
