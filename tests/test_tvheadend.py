from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlsplit

from pvr.tvheadend import BackendError, Tvheadend


IDENTIFIER = "0abc" * 8


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        request = urlsplit(self.path)
        self.server.requests.append((request.path, parse_qs(request.query)))
        if request.path == "/comet/poll":
            self.reply({"messages": [{"notificationClass": "accessUpdate",
                                      "freediskspace": 500, "useddiskspace": 100,
                                      "totaldiskspace": 1000}]})
        elif request.path == "/api/status/inputs":
            self.reply({"entries": "invalid"})
        elif request.path == "/api/dvr/entry/grid_failed":
            self.send_response(302)
            self.send_header("Location", "http://localhost:1/forbidden")
            self.end_headers()
        else:
            self.reply({"entries": [{"uuid": IDENTIFIER, "name": "Channel"}]})

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.server.requests.append((self.path, parse_qs(body, keep_blank_values=True)))
        result = [] if parse_qs(body).get("event_id") == ["99"] else [IDENTIFIER]
        self.reply({"uuid": result})

    def reply(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class TvheadendTest(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), FixtureHandler)
        self.server.requests = []
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self.thread.start()
        self.client = Tvheadend(f"http://127.0.0.1:{self.server.server_port}")

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def test_grids_and_storage(self):
        self.assertEqual(self.client.channels(start=5, limit=10)[0]["name"], "Channel")
        self.assertEqual(self.server.requests[-1],
                         ("/api/channel/grid", {"start": ["5"], "limit": ["10"]}))
        self.assertEqual(self.client.storage(), {"free": 500, "used": 100, "total": 1000})
        self.client.jobs()
        self.assertEqual(self.server.requests[-1][0], "/api/dvr/entry/grid")

    def test_scheduling_requires_reported_identifier(self):
        self.assertEqual(self.client.schedule_event(42, config_uuid=IDENTIFIER), IDENTIFIER)
        self.assertEqual(self.server.requests[-1],
                         ("/api/dvr/entry/create_by_event",
                          {"event_id": ["42"], "config_uuid": [IDENTIFIER]}))
        # Without a profile the default DVR profile ("") must still be named: Tvheadend
        # rejects create_by_event with HTTP 400 when config_uuid is absent.
        self.assertEqual(self.client.schedule_event(43), IDENTIFIER)
        self.assertEqual(self.server.requests[-1],
                         ("/api/dvr/entry/create_by_event",
                          {"event_id": ["43"], "config_uuid": [""]}))
        with self.assertRaisesRegex(BackendError, "did not confirm"):
            self.client.schedule_event(99)
        self.assertEqual(self.client.schedule_manual(IDENTIFIER, 10, 20, "News"), IDENTIFIER)
        path, fields = self.server.requests[-1]
        self.assertEqual(path, "/api/dvr/entry/create")
        self.assertEqual(json.loads(fields["conf"][0]),
                         {"channel": IDENTIFIER, "start": 10, "stop": 20, "disp_title": "News"})

    def test_invalid_grids_and_redirect_stay_failures(self):
        with self.assertRaisesRegex(BackendError, "invalid grid"):
            self.client.tuner_status()
        with self.assertRaisesRegex(BackendError, "HTTP 302"):
            self.client.failed()

    def test_local_endpoint_and_safe_path(self):
        for base in ("https://127.0.0.1", "http://192.0.2.1", "http://127.0.0.1/a",
                     "http://secret@127.0.0.1", "http://127.0.0.1?auth=example"):
            with self.subTest(base=base), self.assertRaises(ValueError):
                Tvheadend(base)
        self.assertTrue(self.client.stream_url(IDENTIFIER).endswith(IDENTIFIER + "?profile=pass"))
        with self.assertRaises(ValueError):
            self.client.recording_url("../other")
        with self.assertRaises(ValueError):
            self.client.schedule_event(True)
        with self.assertRaises(ValueError):
            self.client.schedule_manual(IDENTIFIER, 20, 10, "News")


if __name__ == "__main__":
    unittest.main()
