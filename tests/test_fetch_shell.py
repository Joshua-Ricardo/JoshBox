import unittest

from tools import fetch_shell


class FrameTest(unittest.TestCase):
    def test_echoed_command_does_not_match_markers(self):
        wire = fetch_shell.frame("uname -a", "ab12cd34")
        echo = wire.rstrip(b"\r") + b"\r\r\n"
        self.assertIsNone(fetch_shell.parse_reply(echo, "ab12cd34"))

    def test_parses_body_and_status(self):
        raw = (fetch_shell.frame("uname -a", "ab12cd34") + b"\n"
               b"FL_BEGIN_ab12cd34\r\nLinux fetch 4.1.20\r\n\x1b[6n"
               b"FL_END_ab12cd34_0\r\n/ # ")
        self.assertEqual(fetch_shell.parse_reply(raw, "ab12cd34"),
                         ("Linux fetch 4.1.20", 0))

    def test_reports_nonzero_status(self):
        raw = b"FL_BEGIN_00000000\nno such file\nFL_END_00000000_1\n"
        self.assertEqual(fetch_shell.parse_reply(raw, "00000000")[1], 1)

    def test_allowlist_is_exact_and_read_only(self):
        for command in fetch_shell.READ_ONLY.values():
            for word in ("rm ", "mount -o", "reboot", "dd ", "mkfs", "insmod", ">"):
                self.assertNotIn(word, command.replace("2>&1", "").replace("2>/dev/null", ""))


class UploadTest(unittest.TestCase):
    def test_upload_round_trip_and_guards(self):
        import base64, gzip, re
        data = bytes(range(256)) * 20
        commands = list(fetch_shell.upload_commands(data, "r2-x.py"))
        self.assertTrue(all(c.startswith("set -e;") for c in commands))
        self.assertIn("test ! -e /tmp/recording-stage/r2-x.py;", commands[0])
        packed = b"".join(base64.b64decode(re.search(r"printf '%s' '([^']+)'", c).group(1))
                          for c in commands[1:-1])
        self.assertEqual(gzip.decompress(packed), data)

    def test_rejects_paths(self):
        for bad in ("../x", "a/b", "", ".hidden", "x;rm"):
            with self.assertRaises(ValueError):
                list(fetch_shell.upload_commands(b"x", bad))

    def test_rerun_guards_abort_explicitly(self):
        command = fetch_shell.r2_command()
        self.assertNotIn("! grep", command)
        self.assertNotIn("! ps", command)
        self.assertIn("sha256sum -c -", command)
        self.assertNotIn("/dev/sd", command.split("then exit 3")[1])


class RoundTest(unittest.TestCase):
    def test_round_names_are_consistent(self):
        command = fetch_shell.r2_command()
        tag = f"r{fetch_shell.ROUND}"
        self.assertEqual(command.count(fetch_shell.BENCH), 2)
        self.assertNotIn("bench2", command)
        self.assertIn(f"tvh-physical-{tag}.log", command)
        self.assertTrue(all(n.startswith(tag + "-") for n in fetch_shell.R2_FILES))


class LaunchTest(unittest.TestCase):
    def test_probe_classification(self):
        self.assertEqual(fetch_shell.classify(b"echo FL_PROBE_$((6*7))\r\r\nFL_PROBE_42\r\n/ # "), "shell")
        self.assertEqual(fetch_shell.classify(
            b'echo FL_PROBE_$((6*7))\r\nInvalid command: "echo"\r\n*** command status = -1\r\nBOLT> '), "bolt")
        self.assertIsNone(fetch_shell.classify(b"echo FL_PROBE_$((6*7))\r\n"))

    def test_probe_is_single_segment(self):
        self.assertNotIn(b";", fetch_shell.PROBE)

    def test_launch_commands_parse_and_guard(self):
        import subprocess
        from pathlib import Path
        if not (fetch_shell.LAUNCH_DIR / "MANIFEST.json").exists():
            self.skipTest("launch payload not built")
        for name in ("launch-prepare", "launch-runtime", "launch-nxserver", "launch-pvr",
                     "launch-desktop", "launch-stop"):
            command = fetch_shell.APPROVED[name]()
            subprocess.run(["sh", "-n", "-c", command], check=True)
            if name != "launch-stop":
                self.assertTrue(command.startswith("set -e;"), name)
                self.assertIn("then exit 3", command)
            self.assertNotIn("; ! grep", command)


if __name__ == "__main__":
    unittest.main()


class BoltEnvironmentTest(unittest.TestCase):
    def test_writes_are_exact_and_identifiers_hidden(self):
        self.assertEqual(fetch_shell.BOLT_WRITES, {
            "bolt-set-startup": 'setenv -p STARTUP "waitusb -t=10 && batch -fatfs usbdisk0:joshbox/f00.txt"',
            "bolt-set-startup-robust": 'setenv -p STARTUP "waitusb -t=10 && '
                'batch -fatfs usbdisk0:joshbox/f00.txt || batch -fatfs usbdisk1:joshbox/f00.txt'
                ' || batch -fatfs usbdisk2:joshbox/f00.txt"',
            "bolt-set-startup-only-joshbox": 'setenv -p STARTUP "waitusb -t=10 && '
                'batch -fatfs usbdisk0:joshbox/f00.txt || batch -fatfs usbdisk1:joshbox/f00.txt'
                ' || batch -fatfs usbdisk2:joshbox/f00.txt || reboot"',
            "bolt-unset-startup": "unsetenv STARTUP"})
        self.assertEqual(set(fetch_shell.BOLT_READS),
                         {"bolt-printenv", "bolt-show-usb", "bolt-show-devices"})
        text = "             BOARDSN 123456789\n         ETH0_HWADDR 00:11:22:33:44:55\n              BOOTOK 6\n"
        hidden = fetch_shell.PRIVATE_ENV.sub(lambda m: f"{m.group(1)} <hidden>", text)
        self.assertNotIn("123456789", hidden)
        self.assertNotIn("44:55", hidden)
        self.assertIn("BOOTOK 6", hidden)

