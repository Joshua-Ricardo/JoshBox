"""Recording (docs/RECORDING_SPEC.md): reconciler, rules, clock, sidecar, UI and gating."""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor-userspace/desktop"))
sys.path.insert(0, str(ROOT / "vendor-userspace/runtime"))
from pvr import dvb, recorder  # noqa: E402
import desktop_services  # noqa: E402
from desktop_media import discover_recordings  # noqa: E402
from desktop_ui import MAIN, Menu, Programme, desktop  # noqa: E402
import supervise  # noqa: E402

CHANNELS = [
    {"lcn": 2, "name": "ABC TV", "frequency": 226500000, "sid": 0x201, "label": "11"},
    {"lcn": 22, "name": "ABC Kids", "frequency": 226500000, "sid": 0x202, "label": "11"},
    {"lcn": 7, "name": "7", "frequency": 177500000, "sid": 0x301, "label": "6"},
]


class FakeTvheadend:
    """Just enough of the Tvheadend JSON API for the reconciler."""

    def __init__(self, scanned=True):
        self.scanned = scanned
        self.calls = []
        self.networks, self.muxes, self.services, self.channels = [], [], [], []
        self.autorecs = [{"uuid": "f" * 32, "comment": "made by hand", "title": "Keep"}]
        self.config = {"uuid": "c" * 32, "storage": "/old"}
        self.upcoming = []
        self.failed = []
        self.next = 0

    def uuid(self):
        self.next += 1
        return f"{self.next:032x}"

    def __call__(self, path, **fields):
        self.calls.append(path)
        grids = {"mpegts/network/grid": self.networks, "mpegts/mux/grid": self.muxes,
                 "mpegts/service/grid": self.services, "channel/grid": self.channels,
                 "dvr/autorec/grid": self.autorecs, "dvr/config/grid": [self.config],
                 "dvr/entry/grid_upcoming": self.upcoming, "dvr/entry/grid_failed": self.failed}
        if path == "mpegts/network/grid":  # Tvheadend adds the read-only mux count
            return {"entries": [dict(row, num_mux=sum(m["network"] == row["uuid"] for m in self.muxes))
                                for row in self.networks]}
        if path in grids:
            return {"entries": [dict(row) for row in grids[path]]}
        if path == "mpegts/network/create":
            assert fields["class"] == "iptv_network"
            self.networks.append(dict(fields["conf"], uuid=self.uuid()))
        elif path == "mpegts/network/mux_create":
            mux = dict(fields["conf"], uuid=self.uuid(), network=fields["uuid"])
            self.muxes.append(mux)
            if self.scanned:  # Tvheadend's own scan discovers the services
                frequency = int(mux["iptv_url"].split("/")[-2])
                for channel in CHANNELS:
                    if channel["frequency"] == frequency:
                        self.services.append({"uuid": self.uuid(), "sid": channel["sid"],
                                              "multiplex_uuid": mux["uuid"]})
        elif path == "channel/create":
            self.channels.append(dict(fields["conf"], uuid=self.uuid()))
        elif path == "dvr/autorec/create":
            self.autorecs.append(dict(fields["conf"], uuid=self.uuid()))
        elif path == "idnode/save":
            node = fields["node"]
            for row in self.networks + self.muxes + self.autorecs + [self.config]:
                if row["uuid"] == node["uuid"]:
                    row.update(node)
        elif path == "idnode/delete":
            self.autorecs = [row for row in self.autorecs if row["uuid"] != fields["uuid"]]
            self.networks = [row for row in self.networks if row["uuid"] != fields["uuid"]]
        else:
            raise AssertionError(path)
        return {}


class ReconcilerTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = Path(self.temp.name)
        (self.state / "channels.json").write_text(json.dumps(CHANNELS))
        self.recordings = self.state / "recordings"
        self.recordings.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def reconcile(self, api, rules, clock_ok=True):
        (self.state / "rules.json").write_text(json.dumps(rules))
        return recorder.Reconciler(api, self.state, self.recordings, "ram", 64).run_once(clock_ok)

    def test_muxes_channels_config_and_rules(self):
        api = FakeTvheadend()
        rules = [{"id": "octonauts", "title": "Octonauts (S1)", "match": "contains"},
                 {"id": "news", "title": "ABC News", "match": "exact", "channel": "ABC TV",
                  "weekdays": [1, 2, 3, 4, 5], "dedup": "all", "priority": "important"}]
        summary = self.reconcile(api, rules)
        self.assertEqual(summary["errors"], [])
        self.assertEqual(len(api.networks), 1)
        self.assertEqual(api.networks[0]["max_streams"], 3)
        self.assertEqual(api.networks[0]["max_timeout"], 30)  # not Tvheadend's 5 s floor
        self.assertEqual(sorted(m["iptv_url"] for m in api.muxes), [
            "http://127.0.0.1:9990/mux/177500000/7", "http://127.0.0.1:9990/mux/226500000/7"])
        self.assertEqual({c["name"]: c["number"] for c in api.channels},
                         {"ABC TV": 2, "ABC Kids": 22, "7": 7})
        self.assertEqual(api.config["storage"], str(self.recordings))
        self.assertEqual(api.config["storage-mfree"], 64)
        self.assertIn("dvr_done.py", api.config["postproc"])
        owned = {r["comment"]: r for r in api.autorecs}
        self.assertEqual(owned["joshbox:octonauts"]["title"], r"Octonauts \(S1\)")
        self.assertEqual(owned["joshbox:octonauts"]["record"], 14)
        self.assertEqual(owned["joshbox:octonauts"]["channel"], "")
        news = owned["joshbox:news"]
        self.assertEqual((news["title"], news["record"], news["pri"], news["weekdays"]),
                         ("^ABC News$", 0, 0, [1, 2, 3, 4, 5]))
        abc = next(c["uuid"] for c in api.channels if c["name"] == "ABC TV")
        self.assertEqual(news["channel"], abc)
        self.assertEqual(json.loads((self.state / "recorder.json").read_text())["mode"], "ram")

        # A second pass is idempotent: nothing is created or saved again.
        api.calls.clear()
        self.reconcile(api, rules)
        self.assertFalse([c for c in api.calls if not c.endswith("grid") and "grid_" not in c])

        # Changing a rule updates it; removing one deletes only our own autorec.
        rules[0]["enabled"] = False
        self.reconcile(api, rules[:1])
        comments = sorted(r["comment"] for r in api.autorecs)
        self.assertEqual(comments, ["joshbox:octonauts", "made by hand"])
        self.assertFalse(next(r for r in api.autorecs if r["comment"] == "joshbox:octonauts")["enabled"])

    def test_renamed_network_is_kept_not_duplicated(self):
        # Issue #8: a FetchLinux-era config keeps its network (and muxes), renamed.
        api = FakeTvheadend()
        self.reconcile(api, [])
        old = api.networks[0]
        old["networkname"], old["max_streams"] = "FetchLinux DVB-T", 2
        del old["max_timeout"]  # made through the API by FetchLinux: Tvheadend used 5 s
        muxes = len(api.muxes)
        api.calls.clear()
        self.assertEqual(self.reconcile(api, [])["errors"], [])
        self.assertNotIn("mpegts/network/create", api.calls)
        self.assertEqual([(n["uuid"], n["networkname"], n["max_streams"], n["max_timeout"])
                          for n in api.networks], [(old["uuid"], "JoshBox DVB-T", 3, 30)])
        self.assertEqual(len(api.muxes), muxes)

    def test_empty_duplicate_network_is_removed(self):
        # A build that already made a second, empty "JoshBox DVB-T" beside the old one.
        api = FakeTvheadend()
        self.reconcile(api, [])
        old = api.networks[0]
        old["networkname"] = "FetchLinux DVB-T"
        api.networks.append({"uuid": "e" * 32, "networkname": "JoshBox DVB-T", "max_streams": 3})
        self.assertEqual(self.reconcile(api, [])["errors"], [])
        self.assertEqual([(n["uuid"], n["networkname"]) for n in api.networks],
                         [(old["uuid"], "JoshBox DVB-T")])
        self.assertTrue(all(m["network"] == old["uuid"] for m in api.muxes))
        # A network that holds muxes is never deleted, whatever its name.
        api.networks.append({"uuid": "d" * 32, "networkname": "FetchLinux DVB-T", "max_streams": 3})
        api.muxes.append({"uuid": "9" * 32, "network": "d" * 32, "iptv_url": "http://example.invalid/"})
        self.reconcile(api, [])
        self.assertEqual(len(api.networks), 2)

    def test_failed_recordings_are_reported(self):
        # Issue #3: "No assigned adapters" and "Time missed" were only in Tvheadend's log.
        import contextlib
        import io
        api = FakeTvheadend()
        self.reconcile(api, [])
        now = 1797000000
        channel = api.channels[0]
        api.failed = [
            {"uuid": "a" * 32, "disp_title": "Seinfeld", "channel": channel["uuid"], "channelname": "9Go!",
             "status": "Time missed", "start": now - 3600, "stop": now - 1800, "sched_status": "completedError"},
            {"uuid": "b" * 32, "disp_title": "Old", "status": "Time missed",
             "start": now - 9 * 86400, "stop": now - 9 * 86400 + 1800},  # over a week ago
            {"uuid": "c" * 32, "disp_title": "Deleted", "status": "File missing",
             "start": now - 7200, "stop": now - 6000}]  # not a failure
        api.upcoming = [{"uuid": "d" * 32, "disp_title": "Bluey", "channel": channel["uuid"],
                         "status": "No assigned adapters", "sched_status": "recordingError",
                         "start": now - 60, "stop": now + 1500}]
        reconciler = recorder.Reconciler(api, self.state, self.recordings, "ram", 64, wallclock=lambda: now)
        log = io.StringIO()
        with contextlib.redirect_stdout(log):
            summary = reconciler.run_once(True)
            reconciler.run_once(True)
        failed = summary["failed"]
        self.assertEqual([(f["title"], f["reason"], f["now"]) for f in failed], [
            ("Bluey", "no tuner could get the channel", True),
            ("Seinfeld", "it could not start in time", False)])
        written = json.loads((self.state / "recorder.json").read_text())
        self.assertEqual(len(written["failed"]), 2)
        # Logged once each, with the channel's service state, and without the title.
        lines = [line for line in log.getvalue().splitlines() if line.startswith("RECORDER_FAILED")]
        self.assertEqual(len(lines), 2)
        self.assertIn("status='No assigned adapters' channel_enabled=True service enabled=", lines[0])
        self.assertNotIn("Bluey", log.getvalue())

    def test_waits_for_scan_and_clock(self):
        api = FakeTvheadend(scanned=False)
        summary = self.reconcile(api, [{"id": "a", "title": "A"}], clock_ok=False)
        self.assertEqual(api.channels, [])
        self.assertEqual(len(api.autorecs), 1)  # only the hand-made rule
        self.assertTrue(any("mux scan" in e for e in summary["errors"]))
        self.assertTrue(any("clock" in e for e in summary["errors"]))

    def test_failed_mux_scans_are_retried_with_backoff_but_never_near_a_recording(self):
        api = FakeTvheadend(scanned=False)
        (self.state / "rules.json").write_text("[]")
        now = [1000.0]
        wall = 1_800_000_000
        reconciler = recorder.Reconciler(api, self.state, self.recordings, "ram", 64,
                                         monotonic=lambda: now[0], wallclock=lambda: wall)

        def run(at):
            now[0] = at
            before = len(api.calls)
            summary = reconciler.run_once(True)
            saves = [c for c in api.calls[before:] if c == "idnode/save"]
            return summary, len(saves)

        run(1000)  # creates the muxes; Tvheadend then reports one scan as failed
        failed = api.muxes[0]
        failed.update(scan_result=2, scan_state=0, iptv_muxname="CH40 0.0 MHz")
        api.muxes[1].update(scan_result=1, scan_state=0)
        self.assertEqual(run(1001)[1], 0)  # first seen: wait RESCAN_FIRST
        self.assertEqual(run(1001 + recorder.RESCAN_FIRST - 1)[1], 0)
        # A recording running (or starting soon) blocks the retry.
        api.upcoming.append({"sched_status": "recording", "start": wall - 60})
        self.assertEqual(run(1001 + recorder.RESCAN_FIRST)[1], 0)
        api.upcoming[0] = {"sched_status": "scheduled", "start": wall + recorder.RESCAN_QUIET - 1}
        self.assertEqual(run(1001 + recorder.RESCAN_FIRST)[1], 0)
        api.upcoming[0] = {"sched_status": "scheduled", "start": wall + 3 * 3600}
        t = 1001 + recorder.RESCAN_FIRST
        summary, saves = run(t)
        self.assertEqual(saves, 1)
        self.assertEqual(failed["scan_state"], recorder.SCAN_PENDING)
        self.assertNotIn("again at the next restart", summary["errors"][0])
        # While Tvheadend is scanning nothing more is queued; a fresh failure waits longer.
        self.assertEqual(run(t + 5000)[1], 0)
        failed["scan_state"] = 0
        self.assertEqual(run(t + 2 * recorder.RESCAN_FIRST - 1)[1], 0)
        self.assertEqual(run(t + 2 * recorder.RESCAN_FIRST)[1], 1)
        # Bounded: RESCAN_MAX retries per boot, then the summary says so.
        for _ in range(recorder.RESCAN_MAX):
            failed["scan_state"] = 0
            t += 10 ** 6
            summary, _ = run(t)
        self.assertEqual(reconciler.rescans[failed["uuid"]][0], recorder.RESCAN_MAX)
        self.assertIn("again at the next restart", summary["errors"][0])
        self.assertEqual(run(t + 10 ** 7)[1], 0)
        # A successful scan clears the record.
        failed["scan_result"] = 1
        run(t + 10 ** 7)
        self.assertEqual(reconciler.rescans, {})

    def test_unknown_channel_rule_is_reported_not_created(self):
        api = FakeTvheadend()
        summary = self.reconcile(api, [{"id": "x", "title": "X", "channel": "Nope"}])
        self.assertTrue(any("not found" in e for e in summary["errors"]))
        self.assertEqual(len(api.autorecs), 1)


class RulesTest(unittest.TestCase):
    def test_validation(self):
        rules, errors = recorder.valid_rules([
            {"id": "ok", "title": " Bluey ", "dedup": "bogus", "priority": "bogus",
             "start": "19:30", "start_window": "25:00", "min_minutes": 20, "max_count": 0},
            {"id": "Bad Id", "title": "x"},
            {"id": "re", "title": "(", "match": "regex"},
            {"id": "days", "title": "x", "weekdays": [0]},
            "junk"])
        self.assertEqual(len(rules), 1)
        self.assertEqual(len(errors), 3)
        rule = rules[0]
        self.assertEqual((rule["title"], rule["dedup"], rule["priority"], rule["start"]),
                         ("Bluey", "unique", "normal", "19:30"))
        self.assertNotIn("start_window", rule)
        self.assertNotIn("max_count", rule)
        conf = recorder.autorec_conf(rule, "", "c" * 32)
        self.assertEqual((conf["minduration"], conf["start_window"]), (1200, "Any"))

    def test_series_rules_and_desktop_listing(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rules.json"
            self.assertTrue(recorder.add_series_rule(path, "Bluey"))
            self.assertFalse(recorder.add_series_rule(path, "BLUEY"))
            self.assertTrue(recorder.add_series_rule(path, "Bluey!"))
            ids = [r["id"] for r in json.loads(path.read_text())]
            self.assertEqual(ids, ["bluey", "bluey-2"])
            rows = desktop_services.rule_programmes(path)
            self.assertEqual([(r.title, r.rule_id) for r in rows], [("Bluey", "bluey"), ("Bluey!", "bluey-2")])
            self.assertEqual(rows[0].detail, "On   Exact   Any channel")
            self.assertTrue(desktop_services.delete_rule(path, "bluey"))
            self.assertFalse(desktop_services.delete_rule(path, "bluey"))
            self.assertEqual([r.rule_id for r in desktop_services.rule_programmes(path)], ["bluey-2"])

    def test_series_rule_matches_only_the_exact_title_on_its_channel(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rules.json"
            self.assertTrue(recorder.add_series_rule(path, "Dune", "9Go! HD"))
            rules, errors = recorder.valid_rules(json.loads(path.read_text()))
            self.assertEqual(errors, [])
            (rule,) = rules
            self.assertEqual((rule["match"], rule["channel"]), ("exact", "9Go! HD"))
            pattern = re.compile(recorder.title_regex(rule), re.IGNORECASE)  # TVHREGEX_CASELESS
            self.assertTrue(pattern.search("Dune"))
            self.assertTrue(pattern.search("DUNE"))
            self.assertFalse(pattern.search("Lady Of The Dunes: Hunting A Cape Cod Killer"))
            self.assertFalse(pattern.search("Dune: Part Two"))
            conf = recorder.autorec_conf(rule, "a" * 32, "c" * 32)
            self.assertEqual(conf["channel"], "a" * 32)
            # Punctuation in a title is literal, never a regex.
            self.assertTrue(recorder.add_series_rule(path, "Who? (1978)", ""))
            rule = recorder.valid_rules(json.loads(path.read_text()))[0][1]
            self.assertTrue(re.search(recorder.title_regex(rule), "Who? (1978)"))
            self.assertFalse(re.search(recorder.title_regex(rule), "Who (1978)"))

    def test_old_series_rules_keep_loading_and_upgrade_when_chosen_again(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "rules.json"
            old = [{"id": "dune", "title": "Dune", "match": "contains", "channel": "",
                    "dedup": "unique", "enabled": True},
                   {"id": "news", "title": "News", "match": "contains", "channel": "ABC TV"}]
            path.write_text(json.dumps(old))
            rules, errors = recorder.valid_rules(json.loads(path.read_text()))
            self.assertEqual(errors, [])
            self.assertEqual([r["match"] for r in rules], ["contains", "contains"])
            self.assertTrue(recorder.add_series_rule(path, "dune", "9Go! HD"))
            saved = json.loads(path.read_text())
            self.assertEqual(saved[0], {"id": "dune", "title": "dune", "match": "exact",
                                        "channel": "9Go! HD", "dedup": "unique", "enabled": True})
            self.assertEqual(saved[1], old[1])  # a rule with a channel is left as written
            self.assertFalse(recorder.add_series_rule(path, "Dune", "9Go! HD"))
            self.assertFalse(recorder.add_series_rule(path, "News", "ABC TV"))


def clock_packet(table, body):
    packet = bytes([0x47, 0x40, 0x14, 0x10, 0, table, 0x70, len(body)]) + body
    return packet.ljust(188, b"\xff")


class ClockTest(unittest.TestCase):
    MJD_TIME = b"\xe9\x1d\x10\x10\x00"  # 2022-04-08 10:10:00 UTC

    def test_tdt_and_tot(self):
        utc = datetime(2022, 4, 8, 10, 10, tzinfo=timezone.utc)
        self.assertEqual(dvb.broadcast_clock(clock_packet(0x70, self.MJD_TIME)), (utc, None))
        offset = b"\x58\x1a" + b"NZL\x02\x12\x00" + self.MJD_TIME + b"\x13\x00" \
            + b"AUS\x02\x10\x30" + self.MJD_TIME + b"\x11\x00"
        body = self.MJD_TIME + bytes([0xF0, len(offset)]) + offset + b"\0" * 4
        self.assertEqual(dvb.broadcast_clock(clock_packet(0x73, body)), (utc, 630))
        self.assertIsNone(dvb.broadcast_clock(clock_packet(0x70, self.MJD_TIME)[:187]))
        other = bytearray(clock_packet(0x70, self.MJD_TIME))
        other[2] = 0x12
        self.assertIsNone(dvb.broadcast_clock(bytes(other)))
        self.assertTrue(recorder.clock_valid(utc.replace(year=2026)))

    def test_read_clock_through_manager(self):
        import socket
        import threading
        listener = socket.create_server(("127.0.0.1", 0))
        stream = (b"\x47\x1f\xff\x10" + b"\xff" * 184) * 5 + b"junk" + clock_packet(0x70, self.MJD_TIME)

        def serve():
            connection, _ = listener.accept()
            with connection:
                connection.recv(1024)
                connection.sendall(b"HTTP/1.0 200 OK\r\n\r\n" + stream)
        thread = threading.Thread(target=serve)
        thread.start()
        saved = recorder.MANAGER
        recorder.MANAGER = listener.getsockname()
        try:
            utc, offset = recorder.read_clock(226500000, seconds=3)
        finally:
            recorder.MANAGER = saved
            thread.join(5)
            listener.close()
        self.assertEqual((utc.year, utc.hour, offset), (2022, 10, None))
        self.assertFalse(recorder.clock_valid(datetime(1970, 1, 1, tzinfo=timezone.utc)))


class LocalOffsetTest(unittest.TestCase):
    """Issue #6: the broadcast offset flipped +600/+660/None and dvr_done fell back to +600."""

    def test_region_offsets_follow_daylight_saving(self):
        from pvr import settings
        try:
            import zoneinfo
            zoneinfo.ZoneInfo("Australia/Sydney")
        except Exception:  # no tz database here: the fixed cases below still run
            zoneinfo = None
        if zoneinfo is not None:
            for region in settings.REGION_TIME:
                zone = zoneinfo.ZoneInfo({"Canberra": "Australia/Sydney"}.get(region, f"Australia/{region}"))
                for when in range(1767225600, 1767225600 + 3 * 366 * 86400, 3 * 3600 + 17):  # 2026-2028
                    expected = int(datetime.fromtimestamp(when, zone).utcoffset().total_seconds() // 60)
                    self.assertEqual(settings.region_offset(region, when), expected, (region, when))
        summer, winter = 1797292800, 1782864000  # 2026-12-15 and 2026-07-01, 00:00 UTC
        self.assertEqual(settings.region_offset("Sydney", summer), 660)
        self.assertEqual(settings.region_offset("Sydney", winter), 600)
        self.assertEqual(settings.region_offset("Brisbane", summer), 600)
        self.assertIsNone(settings.region_offset("", summer))

    def test_region_then_broadcast_then_sydney(self):
        from pvr import settings
        summer = 1797292800
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            self.assertEqual(settings.local_offset(state, summer), 660)  # was a fixed 600
            self.assertEqual(settings.local_offset(state, summer, 570), 570)
            settings.save(state, guide_region="Perth")
            self.assertEqual(settings.local_offset(state, summer, 660), 480)
            # The recorder's clock.json: a TDT without an offset keeps the last good one.
            (state / "settings.json").unlink()
            (state / "clock.json").write_text(json.dumps({"offset_minutes": 570}))
            self.assertEqual(recorder.clock_offset(state, summer, None), 570)
            self.assertEqual(recorder.clock_offset(state, summer, 600), 600)
            (state / "clock.json").write_text(json.dumps({"offset_minutes": None}))
            self.assertEqual(recorder.clock_offset(state, summer, None), 660)

    def test_dvr_done_uses_the_region_in_summer(self):
        sys.path.insert(0, str(ROOT / "vendor-userspace/desktop"))
        import dvr_done
        from pvr import settings
        summer = 1797292800
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            self.assertEqual(dvr_done.local_offset(summer, (state / "none", state)), 660)
            (state / "clock.json").write_text(json.dumps({"offset_minutes": 600}))
            settings.save(state, guide_region="Adelaide")
            self.assertEqual(dvr_done.local_offset(summer, (state,)), 630)


class SidecarTest(unittest.TestCase):
    def test_hook_output_is_discovered_in_title_folders(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / "Bluey"
            folder.mkdir()
            media = folder / "Bluey - 2026-12-08 07.00.ts"
            media.write_bytes(b"\x47" + b"\0" * 187)
            hook = ROOT / "vendor-userspace/desktop/dvr_done.py"
            result = subprocess.run([sys.executable, "-I", str(hook), str(media), "Bluey", "Camping",
                                     "The family camps.", "ABC Kids", "1796680800", "1796681220", "OK"],
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(media.with_name(media.name + ".json").read_text())
            self.assertEqual((data["title"], data["show"], data["duration_ms"]),
                             ("Bluey: Camping", "Bluey", 420000))
            self.assertNotIn("error", data)
            self.assertRegex(data["recorded_at"], r"^2026-12-0\d \d\d:\d\d$")
            found = discover_recordings(root, recursive=True)
            self.assertEqual([(r.title, r.show, r.channel) for r in found],
                             [("Bluey: Camping", "Bluey", "ABC Kids")])
            self.assertEqual(discover_recordings(root), [])
            missing = subprocess.run([sys.executable, "-I", str(hook), str(root / "none.ts")],
                                     capture_output=True, timeout=10)
            self.assertEqual(missing.returncode, 1)


class RecordingUiTest(unittest.TestCase):
    def test_record_once_or_series(self):
        menu = Menu([])
        menu.series = True
        menu.information = Programme("Bluey", "Mon 07:00", "", 42)
        self.assertEqual([a for a, _ in menu.info_options()], ["schedule", "series", "close"])
        self.assertEqual(menu.key("down"), "draw")
        self.assertIn("Record every episode", desktop(menu).texts())
        self.assertEqual(menu.key("ok"), "series")
        menu.open_information(Programme("Bluey", "", "", 42))
        self.assertEqual(menu.key("ok"), "schedule")

    def test_rules_panel_and_delete(self):
        menu = Menu([])
        menu.tab = MAIN.index("Recordings")
        self.assertEqual(menu.section, "Recordings")
        menu.service_status.update({"DVR Jobs": "", "Rules": ""})
        menu.programmes["Rules"] = (Programme("Bluey", "On", "", None, "bluey"),)
        self.assertEqual(menu.recordings_choices, 3)
        menu.key("down")
        menu.key("down")
        menu.key("down")
        self.assertEqual(menu.recordings_choice, 2)
        desktop(menu)
        self.assertEqual(menu.key("ok"), "draw")
        self.assertEqual(menu.programme_panel, "Rules")
        menu.key("ok")
        self.assertEqual(menu.information.rule_id, "bluey")
        menu.key("ok")
        desktop(menu)
        self.assertEqual(menu.key("ok"), "delete_rule")

    def test_empty_rules_show_notice(self):
        menu = Menu([])
        menu.tab = MAIN.index("Recordings")
        menu.service_status.update({"DVR Jobs": "", "Rules": ""})
        menu.recordings_choice = 2
        menu.key("ok")
        self.assertEqual(menu.error, "No recording rules yet")


class MissedRecordingUiTest(unittest.TestCase):
    """Issue #3: a failed recording is shown once as a toast and marked in Scheduled."""

    def test_toast_fits_and_is_shown_once(self):
        from desktop_font import BODY, width as text_width
        from pvr.tvheadend import FAILURE_REASONS
        for reason in set(FAILURE_REASONS.values()) | {"it could not be recorded"}:
            for title in ("Seinfeld", "A Very Long Documentary Title About Absolutely Everything " * 3):
                for now in (False, True):
                    text = desktop_services.missed_text({"title": title, "reason": reason, "now": now})
                    # A toast is one line at most 620 px wide (desktop_ui.toast_layer).
                    self.assertLessEqual(text_width(text, BODY) + 64, 620, text)
        self.assertEqual(desktop_services.missed_text({"title": "Seinfeld", "reason": "poor reception"}),
                         "Missed: Seinfeld — poor reception")
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            entry = {"uuid": "a" * 32, "title": "Seinfeld", "reason": "it could not start in time"}
            (state / "recorder.json").write_text(json.dumps({"failed": [entry]}))
            clock = [0.0]
            notices = desktop_services.MissedNotices(state, clock=lambda: clock[0])
            menu = Menu([])
            self.assertTrue(notices.poll(menu))
            self.assertEqual(menu.toasts[-1][:2], ("Missed: Seinfeld — it could not start in time", "error"))
            clock[0] += 60
            (state / "recorder.json").write_text(json.dumps({"failed": [entry], "updated": 1}))
            self.assertFalse(notices.poll(menu))
            # After a restart too (the uuids shown are kept beside recorder.json).
            self.assertFalse(desktop_services.MissedNotices(state).poll(Menu([])))
            more = [dict(entry, uuid=c * 32) for c in "bc"]
            (state / "recorder.json").write_text(json.dumps({"failed": more + [entry]}))
            clock[0] += 60
            self.assertTrue(notices.poll(menu))
            self.assertEqual(menu.toasts[-1][0], "2 recordings were missed: see Recordings › Scheduled")

    def test_scheduled_list_marks_missed(self):
        class Backend:
            def jobs(self, limit):
                return [{"disp_title": "Seinfeld", "status": "No assigned adapters",
                         "sched_status": "completedError", "start": 1797000000},
                        {"disp_title": "Bluey", "status": "Scheduled for recording",
                         "sched_status": "scheduled", "start": 1797003600},
                        {"disp_title": "Gone", "status": "File missing",
                         "sched_status": "completedError", "start": 1797000000}]
        panels = desktop_services.PvrPanels(Backend(), RuntimeError, names=())
        try:
            rows, _ = panels.fetch("DVR Jobs")
        finally:
            panels.close()
        self.assertTrue(rows[0].detail.startswith("Missed: no tuner could get the channel"))
        self.assertTrue(rows[1].detail.startswith("Scheduled for recording"))
        self.assertTrue(rows[2].detail.startswith("File missing"))
        from desktop_ui import scheduled_summary
        self.assertEqual(scheduled_summary(rows), "3 upcoming and recent  ·  1 missed")
        self.assertEqual(scheduled_summary(rows[1:]), "2 upcoming and recent")


class GateTest(unittest.TestCase):
    RW = "/dev/sda1 /tmp/fetch-tuner/media/hdd xfs rw,noatime,nodev,nosuid,noexec 0 0\n"

    def test_writable_hdd_only_in_recorder_hdd_mode(self):
        self.assertFalse(supervise.storage_mounts_allowed(self.RW, hdd=True))
        self.assertTrue(supervise.storage_mounts_allowed(self.RW, hdd=True, hdd_rw=True))
        loose = self.RW.replace(",noexec", "")
        self.assertFalse(supervise.storage_mounts_allowed(loose, hdd=True, hdd_rw=True))
        other = self.RW.replace("sda1", "sda2")
        self.assertFalse(supervise.storage_mounts_allowed(other, hdd=True, hdd_rw=True))

    def test_init_writes_hdd_by_default_with_readonly_opt_out(self):
        # Owner decisions 2026-12-09 and 2026-12-15: a stock-layout internal disk is
        # writable by default (tests/test_hdd.py runs the step itself).
        script = (ROOT / "vendor-userspace/usb/init.sh.in").read_text()
        self.assertIn('[ "$approved" = stock ] && [ "$known" = yes ] && mkdir', script)
        self.assertIn("hdd-readonly ] && approved=readonly", script)
        self.assertNotIn("1953525168", script)
        self.assertIn("rw,noatime,nodev,nosuid,noexec", script)
        self.assertIn("mode=ram", script)
        self.assertLess(script.index("step state"), script.index("step hdd"))
        self.assertIn('--recorder "$rec"', script)
        self.assertIn("recorder-off", script)

    def test_recorder_paths(self):
        self.assertEqual(supervise.recorder_paths("hdd"),
                         (Path("/tmp/fetch-tuner/media/hdd/JoshBox/tvheadend"),
                          Path("/tmp/fetch-tuner/media/hdd/JoshBox/recordings")))
        config, recordings = supervise.recorder_paths("ram")
        self.assertEqual(recordings, Path("/tmp/fetch-tuner/media/ram-recordings"))

    def test_seed_config_once(self):
        with tempfile.TemporaryDirectory() as temp:
            tvh = Path(temp) / "tvh-root"
            conf = tvh / "usr/share/tvheadend/data/conf"
            conf.mkdir(parents=True)
            (conf / "profiles").write_text(json.dumps([{"name": "pass"}]))
            config = Path(temp) / "config"
            self.assertTrue(recorder.seed_config(config, tvh))
            acl = json.loads(next((config / "accesscontrol").iterdir()).read_text())
            self.assertEqual(acl["prefix"], "127.0.0.1/32")
            self.assertTrue(json.loads((config / "epggrab/config").read_text())["ota_initial"])
            self.assertFalse(recorder.seed_config(config, tvh))


if __name__ == "__main__":
    unittest.main()
