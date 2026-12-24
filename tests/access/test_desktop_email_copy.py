"""Desktop code emails identify the app without changing authentication origin."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from harness.access import mailer
from harness.runtime import desktop_host


class DesktopEmailCopyTests(unittest.TestCase):
    def test_native_mac_email_names_app_without_loopback_link(self):
        for origin in ("http://127.0.0.1:8765", "http://localhost:8765", "http://[::1]:8765", ""):
            with self.subTest(origin=origin), patch.dict(os.environ, {mailer.NATIVE_DESKTOP_ENV: "1"}), \
                    patch.object(desktop_host.sys, "platform", "darwin"):
                message = mailer.compose("owner@example.invalid", "123456", sender="haskap@example.invalid",
                                         origin=origin, purpose="enroll", minutes=10)
                text = message.get_content()
                self.assertIn("Enter it only in the Haskap OSS app on the Mac where you asked for it.", text)
                self.assertNotIn("127.0.0.1", text)
                self.assertNotIn("http://", text)
                self.assertNotIn("localhost", text)
                self.assertIn("Your Haskap OSS setup code is 123456.", text)
                self.assertEqual(message["Subject"], "Haskap OSS setup code")
                self.assertIn("10 minutes and works once", text)
                self.assertIn("Don't share it with anyone", text)

    def test_browser_email_keeps_actual_origin_without_desktop_context(self):
        for flag in ("", "0", "true"):
            with self.subTest(flag=flag), patch.dict(os.environ, {mailer.NATIVE_DESKTOP_ENV: flag}):
                origin = "http://127.0.0.1:8765"
                text = mailer.body("123456", origin=origin)
                self.assertIn("in the Haskap OSS app, or in your browser at " + origin + ".", text)
                self.assertNotIn("Haskap OSS app on the Mac", text)

    def test_remote_browser_origin_stays_visible_on_native_server(self):
        origin = "https://haskap.example.invalid"
        with patch.dict(os.environ, {mailer.NATIVE_DESKTOP_ENV: "1"}):
            text = mailer.body("123456", origin=origin)
        self.assertIn("the Haskap OSS page at " + origin, text)
        self.assertNotIn("Haskap OSS app on the Mac", text)

    def test_desktop_context_does_not_hide_other_or_malformed_origin(self):
        with patch.dict(os.environ, {mailer.NATIVE_DESKTOP_ENV: "1"}):
            for origin in ("http://127.0.0.1.evil.invalid:8765", "http://user@127.0.0.1:8765", "http://[invalid"):
                with self.subTest(origin=origin):
                    self.assertIn(origin, mailer.body("123456", origin=origin))


    def test_native_windows_email_names_the_computer_not_a_mac(self):
        with patch.dict(os.environ, {mailer.NATIVE_DESKTOP_ENV: "1"}), \
                patch.object(desktop_host.sys, "platform", "win32"):
            text = mailer.body("123456", origin="http://127.0.0.1:8765", purpose="enroll")
        self.assertIn("Enter it only in the Haskap OSS app on the computer where you asked for it.", text)
        self.assertNotIn("Mac", text)
        self.assertNotIn("http://", text)

    def test_linux_desktop_window_names_the_app(self):
        with patch.dict(os.environ, {"HASKAP_LINUX_DESKTOP": "1", mailer.NATIVE_DESKTOP_ENV: ""}):
            text = mailer.body("123456", origin="http://127.0.0.1:8765")
        if os.sys.platform == "linux":
            self.assertIn("Enter it only in the Haskap OSS app on the computer where you asked for it.", text)
            self.assertNotIn("http://", text)

    def test_sign_in_subject_and_first_line(self):
        message = mailer.compose("owner@example.invalid", "665292", sender="haskap@example.invalid",
                                 origin="http://127.0.0.1:8766")
        self.assertEqual(message["Subject"], "Haskap OSS sign-in code")
        self.assertTrue(message.get_content().startswith("Your Haskap OSS sign-in code is 665292."))


if __name__ == "__main__":
    unittest.main()
