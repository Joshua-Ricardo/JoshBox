import subprocess
import unittest
from unittest.mock import patch

from fetchctl import capture_bolt, summarize


class ConsoleTests(unittest.TestCase):
    def test_uart_capture_with_color_and_crlf(self):
        result = summarize(b"\xffreply\r\n*** command status = -1\r\n\x1b[32mBOLT> \x1b[0m")
        self.assertTrue(result["ends_at_bolt_prompt"])
        self.assertEqual(result["last_command_status"], -1)

    def test_prompt_followed_by_confirmation(self):
        result = summarize(b"BOLT>\nType YES to send: ")
        self.assertFalse(result["ends_at_bolt_prompt"])
        self.assertEqual(result["bolt_prompt_lines"], 1)

    def test_prompt_substring_and_command_echo(self):
        result = summarize(b"contains BOLT>\nBOLT> show devices\n")
        self.assertFalse(result["ends_at_bolt_prompt"])
        self.assertEqual(result["bolt_prompt_lines"], 0)

    @patch("fetchctl.subprocess.run")
    def test_only_uses_bounded_pane_capture(self, run):
        run.return_value.stdout = b"BOLT>\n"
        self.assertEqual(capture_bolt(), b"BOLT>\n")
        run.assert_called_once_with(
            ["tmux", "capture-pane", "-t", "bolt", "-p", "-S", "-25"],
            capture_output=True, check=True, timeout=3,
        )

    @patch("fetchctl.subprocess.run")
    def test_timeout_is_not_retried(self, run):
        run.side_effect = subprocess.TimeoutExpired("tmux", 3)
        with self.assertRaises(subprocess.TimeoutExpired):
            capture_bolt()
        run.assert_called_once()
