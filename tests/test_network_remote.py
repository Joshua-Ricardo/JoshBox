"""Internet guide (pvr/xmltv.py), home-network sharing (share_server.py), owner settings,
and every Fetch remote button (desktop_remote.py, desktop_ui.py)."""
import gzip
import http.client
import json
from pathlib import Path
import socket
import sys
import tempfile
import time
import threading
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor-userspace/desktop"))
from pvr import settings, xmltv  # noqa: E402
import share_server  # noqa: E402
from desktop_remote import KNOWN, LEARNABLE, Learning, Remote  # noqa: E402
from desktop_live import Channel  # noqa: E402
from desktop_media import Recording  # noqa: E402
from desktop_ui import MAIN, Folder, Menu, Programme, desktop  # noqa: E402
from desktop_guide import Guide, GuideChannel, GuideEvent  # noqa: E402

FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE tv SYSTEM "xmltv.dtd">
<tv>
  <channel id="mjh-seven-syd"><display-name>Seven</display-name><lcn>71</lcn></channel>
  <channel id="mjh-abc-nsw"><display-name>ABC TV</display-name><lcn>21</lcn></channel>
  <channel id="mjh-10-nsw"><display-name>10</display-name><lcn>10</lcn></channel>
  <channel id="mjh-gem-nsw"><display-name>9Gem</display-name><lcn>92</lcn></channel>
  <programme channel="mjh-seven-syd" start="20261209080000 +1100" stop="20261209090000 +1100">
    <title>Morning Show</title><icon src="x"/></programme>
  <programme channel="mjh-abc-nsw" start="20261209080000 +1100" stop="20261209083000 +1100">
    <title>News</title></programme>
  <programme channel="mjh-gem-nsw" start="20261209080000 +1100" stop="20261209083000 +1100">
    <title>Unmatched</title></programme>
</tv>"""

CHANNELS = [
    {"uuid": "a" * 32, "name": "7 Sydney", "number": 7, "epggrab": ["ota1"]},
    {"uuid": "b" * 32, "name": "7 Sydney", "number": 71},
    {"uuid": "c" * 32, "name": "ABCTV HD", "number": 0},
    {"uuid": "d" * 32, "name": "10 HD +1", "number": 14},
    {"uuid": "e" * 32, "name": "Off channel", "number": 2, "enabled": False},
]


class XmltvTest(unittest.TestCase):
    def test_match_by_number_then_name(self):
        catalogue, _ = xmltv.parse(FEED)
        chosen = xmltv.match(CHANNELS, catalogue, "Sydney")
        self.assertEqual(chosen, {"a" * 32: "mjh-seven-syd", "b" * 32: "mjh-seven-syd",
                                  "c" * 32: "mjh-abc-nsw"})  # +1 channels keep their own guide

    def test_parse_keeps_selected_programmes_without_icons(self):
        catalogue, programmes = xmltv.parse(FEED, lambda cat: {"mjh-abc-nsw"})
        self.assertEqual(len(catalogue), 4)
        self.assertEqual([p.findtext("title") for p in programmes], ["News"])
        _, programmes = xmltv.parse(FEED)
        self.assertIsNone(programmes[0].find("icon"))

    def test_expand_rejects_entities_and_accepts_gzip(self):
        self.assertEqual(xmltv.expand(gzip.compress(FEED)), FEED)
        with self.assertRaises(xmltv.GuideError):
            xmltv.expand(b'<!DOCTYPE tv [<!ENTITY a "b">]><tv/>')

    def test_urls_are_restricted(self):
        self.assertEqual(xmltv.feed_url("Perth"), "https://i.mjh.nz/au/Perth/epg.xml.gz")
        with self.assertRaises(xmltv.GuideError):
            xmltv.feed_url("../etc")
        with self.assertRaises(xmltv.GuideError):
            xmltv._check_url("http://i.mjh.nz/au/Perth/epg.xml")
        with self.assertRaises(xmltv.GuideError):
            xmltv._check_url("https://example.com/epg.xml")

    def test_importer_links_channels_and_sends_programmes(self):
        sent, saved = [], []
        registered = {}

        def api(path, **fields):
            if path == "channel/grid":
                return {"entries": CHANNELS}
            if path == "epggrab/module/list":
                return {"entries": [{"uuid": "m1"}, {"uuid": "m2"}]}
            if path == "idnode/load":
                params = {"m1": [{"id": "name", "value": "XMLTV"}, {"id": "type", "value": "External"},
                                 {"id": "enabled", "value": False}, {"id": "priority", "value": 0}],
                          "m2": [{"id": "name", "value": "EIT"}, {"id": "type", "value": "Over-the-air"},
                                 {"id": "enabled", "value": True}, {"id": "priority", "value": 3}]}
                return {"entries": [{"params": params[fields["uuid"]]}]}
            if path == "epggrab/channel/grid":
                return {"entries": list(registered.values())}
            if path == "idnode/save":
                saved.append(fields["node"])
                return {}
            raise AssertionError(path)

        def sender(document, path):
            sent.append(ET.tostring(document))
            for channel in document.findall("channel"):
                key = channel.get("id")
                registered[key] = {"id": key, "modid": "xmltv", "uuid": "src-" + key}

        with tempfile.TemporaryDirectory() as tmp:
            sock = Path(tmp) / "xmltv.sock"
            sock.touch()
            importer = xmltv.Importer(api, sock, retrieve=lambda url: gzip.compress(FEED), sender=sender,
                                      sleep=lambda s: None)
            result = importer.run("Sydney")
        self.assertEqual(result["mapped"], 3)
        self.assertEqual(result["programmes"], 2)
        self.assertIn({"uuid": "m1", "enabled": True, "priority": 4}, saved)
        self.assertIn({"uuid": "a" * 32, "epgauto": False, "epggrab": ["ota1", "src-mjh-seven-syd"]}, saved)
        self.assertIn(b"JoshBox XMLTV mjh-abc-nsw", sent[0])
        self.assertNotIn(b"Unmatched", sent[1])
        self.assertIn(b"Morning Show", sent[1])

    def test_schedule(self):
        now = [0.0]
        schedule = xmltv.Schedule(clock=lambda: now[0])
        self.assertFalse(schedule.ready(""))
        self.assertTrue(schedule.ready("Sydney"))
        schedule.done(False)
        self.assertFalse(schedule.ready("Sydney"))
        now[0] = 120  # first retry after two minutes
        self.assertTrue(schedule.ready("Sydney"))
        schedule.done(False)
        self.assertFalse(schedule.ready("Sydney"))
        now[0] = 420
        self.assertTrue(schedule.ready("Sydney"))
        schedule.done(True)
        self.assertFalse(schedule.ready("Sydney", 5))
        self.assertTrue(schedule.ready("Sydney", 23))  # channels appeared: import again at once
        schedule.done(True)
        self.assertFalse(schedule.ready("Sydney", 23))
        self.assertTrue(schedule.ready("Perth"))  # a new region refreshes at once


class SettingsTest(unittest.TestCase):
    def test_defaults_and_save(self):
        with tempfile.TemporaryDirectory() as tmp:
            cec = {"cec_physical": "1000", "cec_device": 4, "cec_logical": "4", "cec_method": "a"}
            self.assertEqual(settings.load(tmp), {"guide_region": "", "share": True, "record_light": "both",
                                                  "tv_power": True, **cec})
            settings.save(tmp, guide_region="Perth", bogus=1)
            settings.save(tmp, share=False, record_light="power")
            self.assertEqual(settings.load(tmp), {"guide_region": "Perth", "share": False,
                                                  "record_light": "power", "tv_power": True, **cec})
            settings.save(tmp, record_light="disco")
            self.assertEqual(settings.load(tmp)["record_light"], "power")
            (Path(tmp) / "settings.json").write_text("{bad")
            self.assertEqual(settings.load(tmp)["share"], True)


def media(root, name, size, sidecar=None):
    path = Path(root) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((b"\x47" + bytes(187)) * (size // 188))
    if sidecar:
        path.with_suffix(path.suffix + ".json").write_text(json.dumps(sidecar))
    return path


class ShareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.state.mkdir()
        self.roots = Path(self.tmp.name) / "rec"
        media(self.roots, "Show/Show - 1.ts", 188 * 100, {"title": "Show: One", "show": "Show",
                                                         "duration_ms": 61000})
        media(self.roots, "Show/Show - 2.ts", 188 * 10, {"title": "Show: Two", "show": "Show"})
        media(self.roots, "Film/Film.ts", 188 * 20, {"title": "Film & <Fun>"})
        self.share = share_server.Share(share_server.Catalogue([self.roots]), self.state, "1" * 32, 0)
        self.server = share_server.ThreadingHTTPServer(("127.0.0.1", 0), share_server.handler(self.share))
        self.share.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.share.port, timeout=5)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response, data

    def raw(self, port, request):
        with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
            connection.sendall(request)
            data = b""
            while chunk := connection.recv(4096):
                data += chunk
        return data

    def test_malformed_content_length_is_a_bad_request(self):
        class StubControl:
            def browser(self, action, body):
                raise AssertionError("must not be reached")

            def page(self, message=""):
                return message

        control = share_server.ThreadingHTTPServer(
            ("127.0.0.1", 0), share_server.handler(self.share, control=StubControl()))
        threading.Thread(target=control.serve_forever, daemon=True).start()
        self.addCleanup(control.server_close)
        self.addCleanup(control.shutdown)
        for port, path in ((self.share.port, "/dlna/control/ContentDirectory"),
                           (control.server_address[1], "/control/check")):
            for value in (b"abc", b"-5", b"1e3", b"12 34"):
                with self.subTest(path=path, value=value):
                    reply = self.raw(port, b"POST " + path.encode() + b" HTTP/1.1\r\nHost: x\r\n"
                                     b"Content-Length: " + value + b"\r\n\r\n")
                    self.assertTrue(reply.startswith(b"HTTP/1.1 400 "), reply[:60])
        # The server is still healthy afterwards.
        self.assertEqual(self.request("GET", "/")[0].status, 200)

    def test_page_and_playlist(self):
        response, page = self.request("GET", "/")
        self.assertEqual(response.status, 200)
        self.assertIn(b"Film &amp; &lt;Fun&gt;", page)
        self.assertIn(b"<h2>Show</h2>", page)
        _, playlist = self.request("GET", "/playlist.m3u")
        lines = playlist.decode().splitlines()
        self.assertEqual(lines[0], "#EXTM3U")
        self.assertEqual(sum(line.startswith("http://127.0.0.1:") for line in lines), 3)
        self.assertIn("#EXTINF:61,Show: One", lines)

    def test_ranges_and_unknown_ids(self):
        key = next(i.id for i in self.share.catalogue.current().values() if i.title == "Film & <Fun>")
        response, data = self.request("GET", f"/media/{key}.ts", headers={"Range": "bytes=188-375"})
        self.assertEqual(response.status, 206)
        self.assertEqual(response.getheader("Content-Range"), f"bytes 188-375/{188 * 20}")
        self.assertEqual(len(data), 188)
        response, data = self.request("HEAD", f"/media/{key}.ts")
        self.assertEqual((response.status, response.getheader("Content-Length"), data), (200, str(188 * 20), b""))
        response, _ = self.request("GET", f"/media/{key}.ts", headers={"Range": "bytes=99999-"})
        self.assertEqual(response.status, 416)
        self.assertEqual(self.request("GET", "/media/" + "0" * 20 + ".ts")[0].status, 404)
        self.assertEqual(self.request("GET", "/media/../../etc/passwd")[0].status, 404)

    def test_parse_range(self):
        self.assertEqual(share_server.parse_range("bytes=0-", 10), (0, 9))
        self.assertEqual(share_server.parse_range("bytes=-4", 10), (6, 9))
        self.assertEqual(share_server.parse_range("bytes=5-100", 10), (5, 9))
        self.assertIsNone(share_server.parse_range(None, 10))
        self.assertEqual(share_server.parse_range("bytes=10-", 10), "invalid")

    def browse(self, object_id, flag="BrowseDirectChildren"):
        body = (f'<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
                f'<s:Body><u:Browse xmlns:u="urn:schemas-upnp-org:service:ContentDirectory:1">'
                f'<ObjectID>{object_id}</ObjectID><BrowseFlag>{flag}</BrowseFlag><Filter>*</Filter>'
                f'<StartingIndex>0</StartingIndex><RequestedCount>0</RequestedCount><SortCriteria></SortCriteria>'
                f'</u:Browse></s:Body></s:Envelope>').encode()
        response, data = self.request("POST", "/dlna/control/ContentDirectory", body,
                                      {"Content-Type": 'text/xml; charset="utf-8"',
                                       "SOAPACTION": '"urn:schemas-upnp-org:service:ContentDirectory:1#Browse"'})
        self.assertEqual(response.status, 200)
        envelope = ET.fromstring(data)
        result = next(e for e in envelope.iter() if e.tag == "Result").text
        return ET.fromstring(result), int(next(e for e in envelope.iter() if e.tag == "TotalMatches").text)

    def test_dlna_browse(self):
        ns = "{urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/}"
        root, total = self.browse("0")
        self.assertEqual(total, 2)
        container = root.find(ns + "container")
        self.assertEqual(container.find("{http://purl.org/dc/elements/1.1/}title").text, "Show")
        item = root.find(ns + "item")
        self.assertTrue(item.find(ns + "res").text.endswith(".ts"))
        children, total = self.browse(container.get("id"))
        self.assertEqual(total, 2)
        self.assertEqual(children.findall(ns + "item")[0].find(ns + "res").get("duration"), "0:01:01.000")
        meta, _ = self.browse("0", "BrowseMetadata")
        self.assertEqual(meta.find(ns + "container").get("id"), "0")
        response, device = self.request("GET", "/dlna/device.xml")
        self.assertIn(b"JoshBox recordings", device)
        self.assertIn(b"uuid:" + b"1" * 32, device)
        self.assertEqual(self.request("GET", "/dlna/ContentDirectory.xml")[0].status, 200)

    def test_soap_rejects_entities(self):
        body = b'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>'
        response, _ = self.request("POST", "/dlna/control/ContentDirectory", body)
        self.assertEqual(response.status, 400)

    def test_sharing_switch(self):
        settings.save(self.state, share=False)
        self.assertEqual(self.request("GET", "/")[0].status, 503)

    def test_clients_and_ssdp(self):
        for address, allowed in (("192.168.1.5", True), ("10.0.0.2", True), ("172.20.1.1", True),
                                 ("127.0.0.1", True), ("fe80::1", True), ("8.8.8.8", False),
                                 ("::ffff:1.1.1.1", False), ("bogus", False)):
            self.assertEqual(share_server.allowed_client(address), allowed, address)
        announcer = share_server.Announcer(self.share, address=lambda: "192.168.1.9")
        search = (b"M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
                  b"MX: 1\r\nST: urn:schemas-upnp-org:device:MediaServer:1\r\n\r\n")
        self.assertEqual(announcer.matches(search), ["urn:schemas-upnp-org:device:MediaServer:1"])
        self.assertEqual(len(announcer.matches(search.replace(b"urn:schemas-upnp-org:device:MediaServer:1",
                                                              b"ssdp:all"))), 5)
        self.assertEqual(announcer.matches(b"NOTIFY * HTTP/1.1\r\n\r\n"), [])
        reply = announcer.response("upnp:rootdevice").decode()
        self.assertIn(f"LOCATION: http://192.168.1.9:{self.share.port}/dlna/device.xml", reply)
        self.assertIn("USN: uuid:" + "1" * 32 + "::upnp:rootdevice", reply)
        self.assertIsNone(share_server.Announcer(self.share, address=lambda: None).response("upnp:rootdevice"))


class RemoteTest(unittest.TestCase):
    def test_known_names_unknown_log_and_learned_map(self):
        now = [100.0]
        with tempfile.TemporaryDirectory() as tmp:
            remote = Remote(tmp, clock=lambda: now[0])
            self.assertEqual(remote.name(KNOWN["ok"]), "ok")
            self.assertIsNone(remote.name("a1504664"))
            self.assertIsNone(remote.name("a1504664"))  # second write is throttled
            unknown = json.loads((Path(tmp) / "remote-unknown.json").read_text())
            self.assertEqual(unknown["codes"]["a1504664"]["count"], 1)
            now[0] += 10
            remote.flush_unknown()
            unknown = json.loads((Path(tmp) / "remote-unknown.json").read_text())
            self.assertEqual(unknown["codes"]["a1504664"]["count"], 2)
            remote.save({"power": "a1504664", "vol_up": "11ee4664", "mute": "13ec4664"})
            self.assertEqual(remote.name("a1504664"), "power")
            self.assertEqual(remote.volume_keys(), "11ee4664,,13ec4664")
            again = Remote(tmp)
            self.assertEqual(again.name("a1504664"), "power")
            unknown = json.loads((Path(tmp) / "remote-unknown.json").read_text())
            self.assertNotIn("a1504664", unknown["codes"])
            # A learned map can never take over a known button.
            (Path(tmp) / "remote-map.json").write_text(json.dumps({"buttons": {"power": KNOWN["back"]}}))
            self.assertEqual(Remote(tmp).name(KNOWN["back"]), "back")
            # The owner's remote is known without a map file; Menu, Search and Apps
            # act as Home, Guide and Recordings once learned.
            self.assertEqual(Remote(None).name("31ce4664"), "red")
            remote = Remote(tmp)
            remote.save({"menu": "26d94664", "search": "cc334664", "tv_off": "0ff04664"})
            self.assertEqual([remote.name(c) for c in ("26d94664", "cc334664", "0ff04664")],
                             ["home", "guide", "power"])
            self.assertFalse(remote.needs_learning())
            self.assertTrue(Remote(None).needs_learning())

    def test_learning_flow(self):
        learning = Learning()
        self.assertEqual(learning.current[0], "power")
        self.assertTrue(learning.press("26d94664"))
        self.assertEqual(learning.learned, {"power": "26d94664"})
        self.assertEqual(learning.current[0], "ch_up")
        learning.press("26d94664")  # already Power: not stored again
        self.assertIn("already Power", learning.message)
        learning.press(KNOWN["right"])  # skip Channel up
        self.assertEqual(learning.current[0], "ch_down")
        learning.press(KNOWN["left"])
        self.assertEqual(learning.current[0], "ch_up")
        learning.press(KNOWN["ok"])
        self.assertIn("already known", learning.message)
        learning.press(KNOWN["back"])
        self.assertTrue(learning.done)
        self.assertEqual(len(LEARNABLE), 26)

    def test_learning_starts_at_the_new_buttons(self):
        from desktop_remote import DEFAULT_LEARNED
        learned = dict(DEFAULT_LEARNED, menu="26d94664", search="1fe04664", apps="cc334664",
                       av="cb344664", tv_off="a15e4664")
        learning = Learning(learned)
        self.assertEqual(learning.current[0], "ch_up")  # only the buttons added since
        learning.press("aa554664")
        learning.press("ab544664")
        self.assertEqual((learning.learned["ch_up"], learning.learned["ch_down"]), ("aa554664", "ab544664"))
        everything = Learning(learning.learned)
        self.assertEqual(everything.current[0], "power")  # all known: from the top


def watching_menu():
    menu = Menu([Recording(Path("/m/a.ts"), "A")])
    menu.live_tv, menu.series = True, True
    menu.channels = [Channel(7, "Seven", 177500000, 1), Channel(9, "Nine", 191625000, 2),
                     Channel(10, "Ten", 219500000, 3)]
    menu.tab = MAIN.index("Live TV")
    menu.key("ok")
    menu.key("ok")
    return menu


class ButtonsTest(unittest.TestCase):
    def test_power_toggles_from_anywhere(self):
        menu = watching_menu()
        self.assertEqual(menu.key("power"), "power")
        menu.standby = True
        self.assertIsNone(menu.key("ok"))
        self.assertEqual(menu.key("power"), "power")
        frame = desktop(menu)
        self.assertEqual(frame.commands, [("C", 0, 0, 1280, 720, 0xff000000)])

    def test_numbers_and_channel_keys_while_watching(self):
        menu = watching_menu()
        self.assertTrue(menu.watching)
        self.assertEqual(menu.key("1"), "digits")
        self.assertEqual(menu.key("0"), "digits")
        self.assertEqual(menu.digits, "10")
        self.assertEqual(menu.key("ok"), "digits_now")  # OK tunes at once
        menu.digits = ""
        self.assertEqual(menu.key("ch_up"), "tune")
        self.assertEqual(menu.channel, 2)
        self.assertEqual(menu.key("ch_down"), "tune")
        self.assertEqual(menu.key("record"), "record_live")
        self.assertEqual(menu.key("stop"), "unwatch")

    def test_section_buttons(self):
        menu = watching_menu()
        now = int(time.time())
        menu.guide = Guide((GuideChannel("a" * 32, "Seven", 7),),
                           {"a" * 32: [GuideEvent(now - 600, now + 600, "News", 5),
                                       GuideEvent(now + 600, now + 4200, "Film", 6)]},
                           (now - 3600, now + 4 * 3600))
        self.assertEqual(menu.key("guide"), "unwatch")
        self.assertEqual((menu.section, menu.cursor.row), ("TV Guide", 0))
        self.assertEqual(menu.cursor.event.title, "News")
        self.assertEqual(menu.key("right"), "draw")
        self.assertEqual(menu.cursor.event.title, "Film")
        self.assertEqual(menu.key("record"), "draw")
        self.assertEqual(menu.information.title, "Film")
        self.assertEqual(menu.info_options()[menu.info_choice][0], "schedule")
        self.assertIn("Film", desktop(menu).texts())
        self.assertEqual(menu.key("back"), "draw")
        self.assertEqual(menu.key("left"), "draw")
        self.assertEqual(menu.key("ok"), "draw")
        self.assertEqual([a for a, _ in menu.info_options()][:2], ["watch", "schedule"])
        self.assertEqual(menu.key("ok"), "watch")
        menu.information = None
        self.assertEqual(menu.key("back"), "draw")  # leaves the grid
        self.assertIsNone(menu.cursor)
        self.assertEqual(menu.key("recordings"), "draw")
        self.assertEqual((menu.section, menu.recording), ("Recordings", 0))
        menu.playing = True
        self.assertEqual(menu.key("tv"), "stop")
        self.assertEqual((menu.section, menu.channel), ("Live TV", 1))
        self.assertEqual(menu.key("exit"), "draw")
        self.assertEqual(menu.section, "Home")

    def test_red_deletes_and_unused_keys_say_so(self):
        recording = Recording(Path("/m/b.ts"), "B")
        menu = Menu([recording])
        menu.can_delete = lambda r: True
        menu.tab = MAIN.index("Recordings")
        menu.key("ok")
        self.assertEqual(menu.key("red"), "draw")
        self.assertEqual(menu.prompt_options[menu.resume_prompt[1]], "delete")
        menu.key("exit")
        self.assertIsNone(menu.resume_prompt)
        menu.recording = None
        menu.tab = 0
        self.assertEqual(menu.key("yellow"), "draw")
        self.assertIn("Yellow", menu.notice)

    def test_settings_rows(self):
        menu = Menu([])
        menu.settings_rows = lambda: [("What's new", ""), ("Restart JoshBox", "Press OK twice")]
        menu.tab = MAIN.index("Settings")
        self.assertEqual(menu.key("ok"), "draw")
        self.assertEqual(menu.setting, 0)
        self.assertEqual(menu.key("down"), "draw")
        self.assertEqual(menu.key("ok"), "setting")
        self.assertFalse(menu.in_advanced)
        self.assertEqual(menu.key("back"), "draw")
        self.assertIsNone(menu.setting)
        desktop(menu)

    def advanced_menu(self):
        from desktop_ui import ADVANCED
        menu = Menu([])
        top = [("What's new", ""), ("Report a problem", ""), ("Restart JoshBox", ""), (ADVANCED, "")]
        advanced = [("Learn remote buttons", "0 learned"), ("TV guide region", "Perth"),
                    ("Update source", "Not set")]
        menu.settings_rows = lambda: advanced if menu.in_advanced else top
        menu.tab = MAIN.index("Settings")
        return menu

    def test_settings_advanced_submenu(self):
        menu = self.advanced_menu()
        menu.key("ok")
        for _ in range(5):  # down stops at the last row, Advanced
            menu.key("down")
        self.assertEqual(menu.setting, 3)
        self.assertEqual(menu.key("ok"), "draw")  # opens Advanced; nothing for native.py to do
        self.assertTrue(menu.in_advanced)
        self.assertEqual(menu.setting, 0)
        self.assertIn("Settings › Advanced", desktop(menu).texts())
        self.assertIn("Learn remote buttons", desktop(menu).texts())
        menu.key("down")
        self.assertEqual(menu.key("ok"), "setting")  # TV guide region, handled by native.py
        self.assertEqual(menu.settings_rows()[menu.setting][0], "TV guide region")
        for _ in range(5):
            menu.key("down")
        self.assertEqual(menu.setting, 2)
        self.assertEqual(menu.key("back"), "draw")  # back to Settings, on Advanced
        self.assertFalse(menu.in_advanced)
        self.assertEqual(menu.setting, 3)
        self.assertIn("Settings", desktop(menu).texts())
        self.assertNotIn("Settings › Advanced", desktop(menu).texts())
        self.assertEqual(menu.key("back"), "draw")  # and out of the list
        self.assertIsNone(menu.setting)

    def test_settings_advanced_resets(self):
        menu = self.advanced_menu()
        menu.key("ok")
        menu.setting = 3
        menu.key("ok")
        self.assertTrue(menu.in_advanced)
        self.assertEqual(menu.key("home"), "draw")  # Home leaves Settings altogether
        self.assertFalse(menu.in_advanced)
        self.assertEqual(menu.settings_rows()[-1][0], "Advanced")
        menu.tab = MAIN.index("Settings")
        menu.key("ok")  # Settings opens at its top level again
        self.assertEqual((menu.setting, menu.in_advanced), (0, False))
        menu.setting = 3
        menu.key("ok")
        menu.key("exit")  # Exit goes Home, as everywhere else
        self.assertEqual((menu.section, menu.setting, menu.in_advanced), ("Home", None, False))

    def test_settings_advanced_help_and_hints(self):
        menu = self.advanced_menu()
        menu.key("ok")
        menu.setting = 3
        menu.key("ok")
        self.assertIn("OK change  ·  Back to Settings", desktop(menu).texts())
        menu.help = ("Report a problem", "x", [("-", "line")])
        self.assertEqual(menu.key("back"), "draw")  # the card closes; Advanced stays open
        self.assertIsNone(menu.help)
        self.assertTrue(menu.in_advanced)

    def test_learning_screen_draws(self):
        menu = Menu([])
        menu.learning = Learning()
        frame = desktop(menu)
        self.assertIn("Press", frame.texts())

    def test_folders_page_with_channel_keys(self):
        menu = Menu([Recording(Path(f"/m/{n}.ts"), f"R{n:02d}") for n in range(12)])
        menu.tab = MAIN.index("Recordings")
        menu.key("ok")
        self.assertFalse(isinstance(menu.recordings[0], Folder))
        menu.key("ch_down")
        self.assertEqual(menu.recording, 6)
        menu.key("skip_back")
        self.assertEqual(menu.recording, 0)


if __name__ == "__main__":
    unittest.main()


class FixesTest(unittest.TestCase):
    def test_record_next_hour_without_guide(self):
        from desktop_services import PvrPanels

        class Backend:
            def __init__(self):
                self.manual, self.entries = [], []

            def channels(self, limit):
                return [{"name": "Seven", "uuid": "a" * 32}]

            def now_on(self, uuid):
                return []

            def schedule_manual(self, uuid, start, stop, title):
                self.manual.append((uuid, stop - start, title))
                self.entries.append({"channel": uuid, "start": start, "stop": stop,
                                     "disp_title": title, "sched_status": "recording"})

            def scheduled(self, limit):
                return self.entries

        backend = Backend()
        panels = PvrPanels(backend, OSError, names=())
        self.addCleanup(panels.close)
        programme, message = panels.now_event("Seven")
        self.assertEqual((programme.channel_uuid, programme.event_id, message), ("a" * 32, None, ""))
        menu = watching_menu()
        menu.information = programme
        self.assertIn("Record the next hour", desktop(menu).texts())  # the dialog draws
        self.assertEqual(menu.key("ok"), "record_now")
        self.assertEqual(panels.record_now("a" * 32, programme.title, 60), (True, "Recording the next 60 minutes"))
        self.assertEqual(backend.manual, [("a" * 32, 3600, "Seven: the next hour")])
        # Pressing Record again does not record the same channel twice.
        self.assertEqual(panels.record_now("a" * 32, programme.title, 60),
                         (False, "Already recording this channel (Seven: the next hour)"))
        self.assertEqual(len(backend.manual), 1)

    def test_log_copier_and_memory_line(self):
        sys.path.insert(0, str(ROOT / "vendor-userspace/runtime"))
        import supervise
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "recorder.log"
            source.write_bytes(b"x" * (supervise.LOG_BYTES + 10) + b"END")
            meminfo = Path(tmp) / "meminfo"
            meminfo.write_text("MemTotal: 1024000 kB\nMemAvailable: 512000 kB\nShmem: 102400 kB\n")
            line = supervise.memory_line([], meminfo)
            self.assertIn("MemTotal=1000M MemAvailable=500M Shmem=100M", line)
            copier = supervise.LogCopier(Path(tmp) / "logs", [], sources=[str(source)])
            copier.tick(copier.due)
            copied = (Path(tmp) / "logs/recorder.log").read_bytes()
            self.assertEqual(len(copied), supervise.LOG_BYTES)
            self.assertTrue(copied.endswith(b"END"))
            self.assertTrue((Path(tmp) / "logs/memory.log").read_text().strip())


class ChannelButtonsTest(unittest.TestCase):
    def test_learned_channel_buttons_change_channel_and_page_the_guide(self):
        remote = Remote(None)
        remote.learned = {"ch_up": "aa554664", "ch_down": "ab544664"}
        remote.rebuild()
        self.assertEqual((remote.name("aa554664"), remote.name("ab544664")), ("ch_up", "ch_down"))
        menu = watching_menu()
        first = menu.current_channel
        self.assertEqual(menu.key("ch_up"), "tune")
        self.assertIsNot(menu.current_channel, first)
        self.assertEqual(menu.key("ch_down"), "tune")
        self.assertIs(menu.current_channel, first)
