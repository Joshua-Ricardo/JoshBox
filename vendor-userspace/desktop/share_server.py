#!/usr/bin/env python3
"""Read-only home-network sharing of recordings (docs/RECORDING_SPEC.md, "Network sharing").

* A web page (http://<box>/) listing every recording, with stream links.
* An M3U playlist (http://<box>/playlist.m3u) for VLC, Kodi and similar players.
* A UPnP/DLNA MediaServer (SSDP discovery + ContentDirectory Browse), so smart TVs, VLC
  ("Universal Plug'n'Play"), Kodi and Windows find "JoshBox recordings" by themselves.

* Report a problem (http://<box>/report, desktop_report.py): a scrubbed, read-only report
  with "Copy" and "Open a GitHub issue"; nothing is sent by the box.

Nothing can be changed or deleted over the network, apart from /control (software update
and restart, desktop_update.py). Requests are answered only from private
(home network) addresses, and only while Settings > Share recordings is on. Files are named by
opaque ids: no client-supplied path ever reaches the filesystem.
"""
import argparse
from dataclasses import dataclass
import hashlib
import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import os
from pathlib import Path
import re
import socket
import struct
import sys
import threading
import time
import uuid
import xml.etree.ElementTree as ET

from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desktop_web  # noqa: E402  (sibling module: needs the path insert above under python3 -I)
from desktop_media import discover_recordings  # noqa: E402
from desktop_stock import stock_recordings  # noqa: E402

try:
    from pvr import settings
except ImportError:  # repository layout
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from pvr import settings

SSDP_ADDRESS, SSDP_PORT = "239.255.255.250", 1900
MAX_BODY = 64 * 1024
CATALOGUE_SECONDS = 60
FRIENDLY = "JoshBox recordings"
PROTOCOL = ("http-get:*:video/mpeg:DLNA.ORG_OP=01;DLNA.ORG_CI=0;"
            "DLNA.ORG_FLAGS=01700000000000000000000000000000")
DEVICE_TYPE = "urn:schemas-upnp-org:device:MediaServer:1"
SERVICES = ("urn:schemas-upnp-org:service:ContentDirectory:1",
            "urn:schemas-upnp-org:service:ConnectionManager:1")


@dataclass(frozen=True)
class Item:
    id: str
    path: Path
    title: str
    show: str
    channel: str
    recorded_at: str
    duration_ms: int | None
    description: str
    size: int


def item_id(path):
    return hashlib.sha256(str(path).encode()).hexdigest()[:20]


def show_id(name):
    return "s" + hashlib.sha256(name.casefold().encode()).hexdigest()[:16]


class Catalogue:
    """Recordings from the DVR roots and the original Fetch library, rebuilt at most once a minute."""

    def __init__(self, roots, stock_hdd=None, clock=time.monotonic):
        self.roots, self.stock_hdd, self.clock = [Path(r) for r in roots], stock_hdd, clock
        self.items, self.built, self.lock = {}, None, threading.Lock()

    def scan(self):
        found = []
        for root in self.roots:
            if root.is_dir():
                try:
                    found += discover_recordings(root, recursive=True)
                except OSError:
                    pass
        if self.stock_hdd is not None and (Path(self.stock_hdd) / "PVR").is_dir():
            try:
                found += stock_recordings(self.stock_hdd)
            except (OSError, ValueError):
                pass
        items = {}
        for recording in found:
            try:
                size = recording.path.stat().st_size
            except OSError:
                continue
            key = item_id(recording.path)
            items[key] = Item(key, recording.path, recording.title, recording.show or "",
                              recording.channel, recording.recorded_at, recording.duration_ms,
                              recording.description, size)
        return items

    def current(self):
        with self.lock:
            if self.built is None or self.clock() - self.built >= CATALOGUE_SECONDS:
                self.items, self.built = self.scan(), self.clock()
            return self.items

    def shows(self):
        """{show container id: (name, [items])} for shows with more than one recording."""
        groups = {}
        for item in self.current().values():
            if item.show:
                groups.setdefault(item.show.casefold(), []).append(item)
        return {show_id(items[0].show): (items[0].show, sorted(items, key=lambda i: (i.recorded_at, i.title)))
                for items in groups.values() if len(items) > 1}

    def children(self, object_id):
        """(containers [(id, title, count)], items) directly under a container."""
        shows = self.shows()
        if object_id == "0":
            grouped = {item.id for _, items in shows.values() for item in items}
            singles = sorted((i for i in self.current().values() if i.id not in grouped),
                             key=lambda i: i.title.casefold())
            containers = sorted(((key, name, len(items)) for key, (name, items) in shows.items()),
                                key=lambda c: c[1].casefold())
            return containers, singles
        if object_id in shows:
            return [], shows[object_id][1]
        return None


LOG_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
LOG_TAIL = 256 * 1024
LOG_TAIL_MAX = 4 * 1024 * 1024


class Diagnostics:
    """Read-only logs and status for the home network (owner request, 2026-12-10):
    http://joshbox.local/logs/ and /status.json. Live logs are read from RAM; the HDD
    copy (JoshBox/logs, written by supervise.py) also keeps the previous boot."""

    def __init__(self, logs_dir=None, live=(), state=None, manager=("127.0.0.1", 9990), stick_dir=None):
        self.logs_dir = Path(logs_dir) if logs_dir else None
        self.stick_dir = Path(stick_dir) if stick_dir else None  # boot.log, restart trace
        self.live = {Path(p).name: Path(p) for p in live}
        self.state, self.manager = state, manager

    def names(self):
        found = {}
        if self.logs_dir is not None and self.logs_dir.is_dir():
            for path in sorted(self.logs_dir.iterdir()):
                if path.is_file() and LOG_NAME.fullmatch(path.name) and not path.name.endswith(".new"):
                    found[path.name] = "HDD copy"
        for name, path in self.live.items():
            if path.is_file():
                found[name] = "live"
        previous = []
        if self.logs_dir is not None and (self.logs_dir / "previous").is_dir():
            previous = sorted(p.name for p in (self.logs_dir / "previous").iterdir()
                              if p.is_file() and LOG_NAME.fullmatch(p.name))
        return found, previous

    def stick_names(self):
        if self.stick_dir is None or not self.stick_dir.is_dir():
            return []
        return sorted(p.name for p in self.stick_dir.iterdir()
                      if p.is_file() and LOG_NAME.fullmatch(p.name) and not p.name.endswith(".new"))

    def read(self, name, previous=False, size=LOG_TAIL):
        """The last `size` bytes of a log, or None. Names are checked against the folder."""
        if not LOG_NAME.fullmatch(name or ""):
            return None
        if previous == "stick":
            path = self.stick_dir / name if self.stick_dir else None
        elif previous:
            path = self.logs_dir / "previous" / name if self.logs_dir else None
        else:
            path = self.live.get(name)
            if path is None or not path.is_file():
                path = self.logs_dir / name if self.logs_dir else None
        if path is None or not path.is_file() or path.is_symlink():
            return None
        size = max(1024, min(size, LOG_TAIL_MAX))
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - size))
            return handle.read(size)

    def index(self):
        found, previous = self.names()
        rows = "".join(f'<li><a href="/logs/{html.escape(n)}">{html.escape(n)}</a> <span>{kind}</span></li>'
                       for n, kind in found.items())
        older = "".join(f'<li><a href="/logs/previous/{html.escape(n)}">{html.escape(n)}</a></li>'
                        for n in previous)
        stick = "".join(f'<li><a href="/logs/stick/{html.escape(n)}">{html.escape(n)}</a></li>'
                        for n in self.stick_names())
        body = (f"<h1>{desktop_web.BRAND} logs</h1>"
                '<p class="muted"><a href="/status.json">status.json</a> · '
                "add <code>?bytes=N</code> for more</p>"
                f'<h2>This boot</h2><ul class="list">{rows}</ul>'
                f'<h2>Previous boot</h2><ul class="list">{older or "<li>none</li>"}</ul>'
                f'<h2>On the USB stick</h2><ul class="list">{stick or "<li>none</li>"}</ul>')
        return desktop_web.shell(f"{desktop_web.BRAND} logs", body, active="/logs/")

    def status(self):
        info = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        try:
            info["uptime_s"] = int(float(Path("/proc/uptime").read_text().split()[0]))
            info["load"] = Path("/proc/loadavg").read_text().split()[:3]
            memory = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                key, _, value = line.partition(":")
                if key in ("MemTotal", "MemAvailable", "Shmem", "Cached"):
                    memory[key + "_MiB"] = int(value.split()[0]) // 1024
            info["memory"] = memory
        except (OSError, ValueError, IndexError):
            pass
        if self.state is not None:
            for name in ("recorder.json", "xmltv.json", "settings.json", "clock.json"):
                try:
                    info[name.removesuffix(".json")] = json.loads((Path(self.state) / name).read_text())
                except (OSError, ValueError):
                    pass
        try:
            with socket.create_connection(self.manager, timeout=2) as connection:
                connection.sendall(b"GET /status HTTP/1.0\r\n\r\n")
                data = b""
                while len(data) < 65536:
                    chunk = connection.recv(8192)
                    if not chunk:
                        break
                    data += chunk
            info["tuners"] = json.loads(data.split(b"\r\n\r\n", 1)[1])
        except (OSError, ValueError, IndexError):
            info["tuners"] = None
        return json.dumps(info, indent=1, default=str) + "\n"


def allowed_client(address):
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_link_local or ip.is_loopback


def interface_address(name="eth0"):
    """IPv4 address of an interface (SIOCGIFADDR), or None; sends nothing."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            import fcntl
            packed = fcntl.ioctl(probe.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))
        return socket.inet_ntoa(packed[20:24])
    except OSError:
        return None


def duration_text(milliseconds):
    seconds = (milliseconds or 0) // 1000
    return f"{seconds // 3600}:{seconds // 60 % 60:02d}:{seconds % 60:02d}.000"


def didl(containers, items, base, parent):
    parts = ['<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
             'xmlns:dc="http://purl.org/dc/elements/1.1/" '
             'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">']
    for key, title, count in containers:
        parts.append(f'<container id="{key}" parentID="{parent}" restricted="1" childCount="{count}">'
                     f'<dc:title>{escape(title)}</dc:title><upnp:class>object.container.storageFolder'
                     f'</upnp:class></container>')
    for item in items:
        duration = f' duration="{duration_text(item.duration_ms)}"' if item.duration_ms else ""
        description = (f"<dc:description>{escape(item.description)}</dc:description>"
                       if item.description else "")
        parts.append(f'<item id="i{item.id}" parentID="{parent}" restricted="1">'
                     f'<dc:title>{escape(item.title)}</dc:title>{description}'
                     f'<upnp:class>object.item.videoItem</upnp:class>'
                     f'<res protocolInfo="{PROTOCOL}" size="{item.size}"{duration}>'
                     f'{escape(base)}/media/{item.id}.ts</res></item>')
    parts.append("</DIDL-Lite>")
    return "".join(parts)


def soap(action, service, values):
    body = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in values.items())
    return ('<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action}Response xmlns:u="{service}">{body}</u:{action}Response>'
            '</s:Body></s:Envelope>')


def soap_arguments(body):
    if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
        raise ValueError("DTDs are not accepted")
    root = ET.fromstring(body)
    for element in root.iter():
        if element.tag.endswith("}Body") or element.tag == "Body":
            call = next(iter(element), None)
            if call is None:
                break
            return call.tag.rsplit("}", 1)[-1], {c.tag.rsplit("}", 1)[-1]: (c.text or "") for c in call}
    raise ValueError("No SOAP action")


def device_xml(udn):
    services = "".join(
        f"<service><serviceType>{s}</serviceType><serviceId>urn:upnp-org:serviceId:{n}</serviceId>"
        f"<SCPDURL>/dlna/{n}.xml</SCPDURL><controlURL>/dlna/control/{n}</controlURL>"
        f"<eventSubURL>/dlna/event/{n}</eventSubURL></service>"
        for s, n in zip(SERVICES, ("ContentDirectory", "ConnectionManager")))
    return ('<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0" '
            'xmlns:dlna="urn:schemas-dlna-org:device-1-0"><specVersion><major>1</major><minor>0</minor>'
            f'</specVersion><device><deviceType>{DEVICE_TYPE}</deviceType>'
            '<dlna:X_DLNADOC>DMS-1.50</dlna:X_DLNADOC>'
            f'<friendlyName>{FRIENDLY}</friendlyName><manufacturer>JoshBox</manufacturer>'
            '<modelName>JoshBox</modelName><modelNumber>1</modelNumber>'
            f'<UDN>uuid:{udn}</UDN><serviceList>{services}</serviceList></device></root>')


def scpd(actions):
    """A service description: actions as (name, [(argument, direction, state variable)])."""
    variables = {}
    blocks = []
    for name, arguments in actions:
        args = "".join(f"<argument><name>{a}</name><direction>{d}</direction>"
                       f"<relatedStateVariable>{v}</relatedStateVariable></argument>"
                       for a, d, v in arguments)
        blocks.append(f"<action><name>{name}</name><argumentList>{args}</argumentList></action>")
        variables.update({v: None for _, _, v in arguments})
    types = {"A_ARG_TYPE_Index": "ui4", "A_ARG_TYPE_Count": "ui4", "SystemUpdateID": "ui4",
             "A_ARG_TYPE_UpdateID": "ui4", "A_ARG_TYPE_ConnectionID": "i4", "A_ARG_TYPE_RcsID": "i4",
             "A_ARG_TYPE_AVTransportID": "i4"}
    state = "".join(f'<stateVariable sendEvents="{"yes" if v == "SystemUpdateID" else "no"}">'
                    f"<name>{v}</name><dataType>{types.get(v, 'string')}</dataType></stateVariable>"
                    for v in variables)
    return ('<?xml version="1.0"?><scpd xmlns="urn:schemas-upnp-org:service-1-0"><specVersion>'
            '<major>1</major><minor>0</minor></specVersion><actionList>' + "".join(blocks)
            + f"</actionList><serviceStateTable>{state}</serviceStateTable></scpd>")


CONTENT_DIRECTORY = scpd([
    ("Browse", [("ObjectID", "in", "A_ARG_TYPE_ObjectID"), ("BrowseFlag", "in", "A_ARG_TYPE_BrowseFlag"),
                ("Filter", "in", "A_ARG_TYPE_Filter"), ("StartingIndex", "in", "A_ARG_TYPE_Index"),
                ("RequestedCount", "in", "A_ARG_TYPE_Count"), ("SortCriteria", "in", "A_ARG_TYPE_SortCriteria"),
                ("Result", "out", "A_ARG_TYPE_Result"), ("NumberReturned", "out", "A_ARG_TYPE_Count"),
                ("TotalMatches", "out", "A_ARG_TYPE_Count"), ("UpdateID", "out", "A_ARG_TYPE_UpdateID")]),
    ("GetSearchCapabilities", [("SearchCaps", "out", "SearchCapabilities")]),
    ("GetSortCapabilities", [("SortCaps", "out", "SortCapabilities")]),
    ("GetSystemUpdateID", [("Id", "out", "SystemUpdateID")]),
])
CONNECTION_MANAGER = scpd([
    ("GetProtocolInfo", [("Source", "out", "SourceProtocolInfo"), ("Sink", "out", "SinkProtocolInfo")]),
    ("GetCurrentConnectionIDs", [("ConnectionIDs", "out", "CurrentConnectionIDs")]),
    ("GetCurrentConnectionInfo", [("ConnectionID", "in", "A_ARG_TYPE_ConnectionID"),
                                  ("RcsID", "out", "A_ARG_TYPE_RcsID"),
                                  ("AVTransportID", "out", "A_ARG_TYPE_AVTransportID"),
                                  ("ProtocolInfo", "out", "A_ARG_TYPE_ProtocolInfo"),
                                  ("PeerConnectionManager", "out", "A_ARG_TYPE_ConnectionManager"),
                                  ("PeerConnectionID", "out", "A_ARG_TYPE_ConnectionID"),
                                  ("Direction", "out", "A_ARG_TYPE_Direction"),
                                  ("Status", "out", "A_ARG_TYPE_ConnectionStatus")]),
])


def parse_range(header, size):
    """(start, end) inclusive for a single 'bytes=' range, None for the whole file, or
    'invalid' when unsatisfiable."""
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", (header or "").strip())
    if not match or size == 0:
        return None
    first, last = match.groups()
    if not first and not last:
        return None
    if not first:
        length = int(last)
        if length == 0:
            return "invalid"
        return max(0, size - length), size - 1
    start = int(first)
    end = min(int(last), size - 1) if last else size - 1
    if start >= size or end < start:
        return "invalid"
    return start, end


class Share:
    def __init__(self, catalogue, state_dir, udn, port):
        self.catalogue, self.state_dir, self.udn, self.port = catalogue, Path(state_dir), udn, port
        self.update_id = 1

    def enabled(self):
        return settings.load(self.state_dir)["share"]


def page(share, base):
    items = share.catalogue.current()
    shows = share.catalogue.shows()
    grouped = {item.id for _, members in shows.values() for item in members}
    rows = []

    def row(item):
        details = " · ".join(v for v in (item.channel, item.recorded_at,
                                          duration_text(item.duration_ms)[:-4] if item.duration_ms else "") if v)
        return (f'<li><a href="/media/{item.id}.ts">{html.escape(item.title)}</a>'
                f'<span>{html.escape(details)}</span></li>')

    for name, members in sorted(shows.values(), key=lambda s: s[0].casefold()):
        rows.append(f"<h2>{html.escape(name)}</h2><ul class=\"list\">" + "".join(map(row, members)) + "</ul>")
    singles = sorted((i for i in items.values() if i.id not in grouped), key=lambda i: i.title.casefold())
    if singles:
        rows.append("<h2>Other recordings</h2><ul class=\"list\">" + "".join(map(row, singles)) + "</ul>")
    listing = "".join(rows) or '<p class="muted">No recordings yet.</p>'
    body = (f"<h1>{FRIENDLY}</h1>"
            f'<p class="muted">{len(items)} recording{"" if len(items) == 1 else "s"} on this {desktop_web.BRAND}.</p>'
            f'<div class="hint"><b>How to watch:</b> open <code>{html.escape(base)}/playlist.m3u</code> '
            "in VLC or Kodi, or find it under Media Server / DLNA / UPnP on a smart TV. Browsers "
            "usually cannot play these TV files directly: copy a link into VLC "
            "(<i>Media &gt; Open Network Stream</i>).</div>"
            f"{listing}")
    return desktop_web.shell(FRIENDLY, body, active="/")


def playlist(share, base):
    lines = ["#EXTM3U"]
    for item in sorted(share.catalogue.current().values(), key=lambda i: (i.show or i.title).casefold()):
        seconds = (item.duration_ms or 0) // 1000 or -1
        lines += [f"#EXTINF:{seconds},{item.title.replace(chr(10), ' ')}", f"{base}/media/{item.id}.ts"]
    return "\n".join(lines) + "\n"


def handler(share, diagnostics=None, control=None, uploads=None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "JoshBox-share/1"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # no client addresses or titles in logs
            pass

        def base(self):
            host = self.headers.get("Host", "")
            if not re.fullmatch(r"[A-Za-z0-9.\-\[\]:]{1,100}", host):
                host = f"{interface_address() or '127.0.0.1'}:{share.port}"
            return f"http://{host}"

        def send(self, status, body=b"", content_type="text/plain; charset=utf-8", headers=()):
            if isinstance(body, str):
                body = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for key, value in headers:
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def content_length(self):
            """The request's Content-Length (0 when absent), or None when it is malformed;
            the body is then unread, so the connection is closed after the answer."""
            text = (self.headers.get("Content-Length") or "0").strip()
            if not re.fullmatch(r"\d{1,12}", text):
                self.close_connection = True
                return None
            return int(text)

        def gate(self):
            if not allowed_client(self.client_address[0]):
                self.send(403, "Only devices on the home network can use this server.\n")
                return False
            if not share.enabled():
                self.send(503, "Sharing is turned off on the JoshBox (Settings).\n")
                return False
            return True

        def do_HEAD(self):
            self.do_GET()

        def diagnostics_get(self, path, query):
            """Logs and status: home network only, also while sharing is off."""
            if not allowed_client(self.client_address[0]):
                return self.send(403, "Only devices on the home network can use this server.\n")
            if diagnostics is None:
                return self.send(404, "Not found\n")
            if path == "/status.json":
                return self.send(200, diagnostics.status(), "application/json; charset=utf-8")
            if path in ("/logs", "/logs/"):
                return self.send(200, diagnostics.index(), "text/html; charset=utf-8")
            match = re.fullmatch(r"/logs/(previous/|stick/)?([^/]+)", path)
            size = re.fullmatch(r"bytes=(\d{1,8})", query)
            where = {"previous/": True, "stick/": "stick"}.get(match.group(1), False) if match else False
            data = diagnostics.read(match.group(2), where,
                                    int(size.group(1)) if size else LOG_TAIL) if match else None
            if data is None:
                return self.send(404, "Not found\n")
            self.send(200, data, "text/plain; charset=utf-8", [("Cache-Control", "no-store")])

        def report_get(self):
            """Report a problem (desktop_report): home network only, also while sharing is
            off; read-only, built fresh from scrubbed state and logs, never cached."""
            if not allowed_client(self.client_address[0]):
                return self.send(403, "Only devices on the home network can use this server.\n")
            if diagnostics is None:
                return self.send(404, "Not found\n")
            import desktop_report
            facts, report = desktop_report.build(
                diagnostics.state, list(diagnostics.live.values()), diagnostics.logs_dir, HOSTNAME,
                desktop_report.tuner_summary(diagnostics.manager))
            self.send(200, desktop_report.page(facts, report), "text/html; charset=utf-8",
                      [("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                       ("Referrer-Policy", "no-referrer")])

        def do_GET(self):
            path, _, query = self.path.partition("?")
            if path == "/status.json" or path == "/logs" or path.startswith("/logs/"):
                return self.diagnostics_get(path, query)
            if path in ("/upload", "/upload/status.json"):
                if not allowed_client(self.client_address[0]):
                    return self.send(403, "Only devices on the home network can use this server.\n")
                if uploads is None:
                    return self.send(404, "Uploads need the HDD in read-write mode.\n")
                if path.endswith(".json"):
                    return self.send(200, json.dumps(uploads.jobs(), indent=1), "application/json; charset=utf-8")
                return self.send(200, uploads.page(), "text/html; charset=utf-8", [("Cache-Control", "no-store")])
            if path == "/report":
                return self.report_get()
            if path == "/control":
                if not allowed_client(self.client_address[0]):
                    return self.send(403, "Only devices on the home network can use this server.\n")
                if control is None:
                    return self.send(404, "Not found\n")
                return self.send(200, control.page(), "text/html; charset=utf-8",
                                 [("Cache-Control", "no-store")])
            if not self.gate():
                return
            path = self.path.split("?", 1)[0]
            if path == "/":
                self.send(200, page(share, self.base()), "text/html; charset=utf-8")
            elif path == "/playlist.m3u":
                self.send(200, playlist(share, self.base()), "audio/x-mpegurl; charset=utf-8",
                          [("Content-Disposition", 'inline; filename="joshbox.m3u"')])
            elif path == "/dlna/device.xml":
                self.send(200, device_xml(share.udn), 'text/xml; charset="utf-8"')
            elif path == "/dlna/ContentDirectory.xml":
                self.send(200, CONTENT_DIRECTORY, 'text/xml; charset="utf-8"')
            elif path == "/dlna/ConnectionManager.xml":
                self.send(200, CONNECTION_MANAGER, 'text/xml; charset="utf-8"')
            elif (match := re.fullmatch(r"/media/([0-9a-f]{20})\.ts", path)):
                self.media(match.group(1))
            else:
                self.send(404, "Not found\n")

        def media(self, key):
            item = share.catalogue.current().get(key)
            if item is None:
                return self.send(404, "Not found\n")
            try:
                source = open(item.path, "rb")
            except OSError:
                return self.send(404, "Not found\n")
            with source:
                size = os.fstat(source.fileno()).st_size  # a recording in progress keeps growing
                wanted = parse_range(self.headers.get("Range"), size)
                if wanted == "invalid":
                    return self.send(416, b"", headers=[("Content-Range", f"bytes */{size}")])
                start, end = wanted or (0, size - 1)
                length = max(0, end - start + 1)
                self.send_response(206 if wanted else 200)
                self.send_header("Content-Type", "video/mpeg")
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("transferMode.dlna.org", "Streaming")
                self.send_header("contentFeatures.dlna.org", PROTOCOL.split(":", 3)[3])
                if wanted:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if self.command == "HEAD":
                    return
                source.seek(start)
                remaining = length
                try:
                    while remaining > 0:
                        chunk = source.read(min(256 * 1024, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    self.close_connection = True

        def control_post(self, path):
            """Update and restart (desktop_update.Control); home network only."""
            if not allowed_client(self.client_address[0]):
                return self.send(403, "Only devices on the home network can use this server.\n")
            if control is None:
                return self.send(404, "Not found\n")
            length = self.content_length()
            if length is None:
                return self.send(400, "Bad request\n")
            if not 0 <= length <= 4096:
                return self.send(413, "Bad request\n")
            body = self.rfile.read(length)
            if path == "/control/api":
                status, answer = control.api(body, self.headers.get("X-JoshBox-Signature"))
                return self.send(status, json.dumps(answer, indent=1), "application/json; charset=utf-8")
            action = path[len("/control/"):]
            # Control.browser() refuses every one of these unless developer mode is on;
            # "devmode" can only turn it off (desktop_update.Control.act).
            if action not in ("check", "install", "restart", "source", "devmode"):
                return self.send(404, "Not found\n")
            status, message = control.browser(action, body)
            self.send(status, control.page(message), "text/html; charset=utf-8",
                      [("Cache-Control", "no-store")])

        def do_PUT(self):
            """Uploads (desktop_upload.py): home network, page token, HDD only."""
            path = self.path.split("?", 1)[0]
            if not path.startswith("/upload/") or uploads is None:
                self.close_connection = True
                return self.send(404, "Not found\n")
            if not allowed_client(self.client_address[0]):
                self.close_connection = True
                return self.send(403, "Only devices on the home network can use this server.\n")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if self.headers.get("Expect", "").lower() == "100-continue":
                self.send_response_only(100)
                self.end_headers()
            status, message = uploads.receive(path[len("/upload/"):], length,
                                              self.headers.get("X-JoshBox-Token"), self.rfile)
            if status != 200:
                self.close_connection = True  # the rest of the body is not read
            self.send(status, message + "\n")

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path.startswith("/control/"):
                return self.control_post(path)
            if not self.gate():
                return
            length = self.content_length()
            if length is None:
                return self.send(400, "Bad request\n")
            if not 0 < length <= MAX_BODY:
                return self.send(413 if length else 411, "Bad request\n")
            body = self.rfile.read(length)
            path = self.path.split("?", 1)[0]
            try:
                action, arguments = soap_arguments(body)
            except (ValueError, ET.ParseError):
                return self.send(400, "Bad request\n")
            if path == "/dlna/control/ContentDirectory":
                response = self.content_directory(action, arguments)
            elif path == "/dlna/control/ConnectionManager":
                response = self.connection_manager(action, arguments)
            else:
                return self.send(404, "Not found\n")
            if response is None:
                return self.send(500, "Unsupported action\n")
            self.send(200, response, 'text/xml; charset="utf-8"', [("EXT", "")])

        def content_directory(self, action, arguments):
            service = SERVICES[0]
            if action == "GetSearchCapabilities":
                return soap(action, service, {"SearchCaps": ""})
            if action == "GetSortCapabilities":
                return soap(action, service, {"SortCaps": ""})
            if action == "GetSystemUpdateID":
                return soap(action, service, {"Id": share.update_id})
            if action != "Browse":
                return None
            object_id = arguments.get("ObjectID", "0")
            try:
                first = max(0, int(arguments.get("StartingIndex") or 0))
                count = max(0, int(arguments.get("RequestedCount") or 0))
            except ValueError:
                return None
            base = self.base()
            if arguments.get("BrowseFlag") == "BrowseMetadata":
                if object_id == "0":
                    containers, items = share.catalogue.children("0")
                    result = ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
                              'xmlns:dc="http://purl.org/dc/elements/1.1/" '
                              'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">'
                              f'<container id="0" parentID="-1" restricted="1" '
                              f'childCount="{len(containers) + len(items)}"><dc:title>{FRIENDLY}</dc:title>'
                              '<upnp:class>object.container.storageFolder</upnp:class></container></DIDL-Lite>')
                elif object_id in share.catalogue.shows():
                    name, members = share.catalogue.shows()[object_id]
                    result = didl([(object_id, name, len(members))], [], base, "0")
                elif object_id.startswith("i") and object_id[1:] in share.catalogue.current():
                    result = didl([], [share.catalogue.current()[object_id[1:]]], base, "0")
                else:
                    return None
                return soap(action, service, {"Result": result, "NumberReturned": 1, "TotalMatches": 1,
                                              "UpdateID": share.update_id})
            listing = share.catalogue.children(object_id)
            if listing is None:
                return None
            containers, items = listing
            rows = [("c", c) for c in containers] + [("i", i) for i in items]
            page_rows = rows[first:first + count] if count else rows[first:]
            result = didl([c for kind, c in page_rows if kind == "c"],
                          [i for kind, i in page_rows if kind == "i"], base, object_id)
            return soap(action, service, {"Result": result, "NumberReturned": len(page_rows),
                                          "TotalMatches": len(rows), "UpdateID": share.update_id})

        def connection_manager(self, action, arguments):
            service = SERVICES[1]
            if action == "GetProtocolInfo":
                return soap(action, service, {"Source": PROTOCOL, "Sink": ""})
            if action == "GetCurrentConnectionIDs":
                return soap(action, service, {"ConnectionIDs": "0"})
            if action == "GetCurrentConnectionInfo":
                return soap(action, service, {"RcsID": -1, "AVTransportID": -1, "ProtocolInfo": "",
                                              "PeerConnectionManager": "", "PeerConnectionID": -1,
                                              "Direction": "Output", "Status": "OK"})
            return None

        def do_SUBSCRIBE(self):
            # Eventing is not implemented; acknowledge so strict clients carry on browsing.
            if not self.gate():
                return
            self.send(200, b"", headers=[("SID", f"uuid:{uuid.uuid4()}"), ("TIMEOUT", "Second-1800")])

        def do_UNSUBSCRIBE(self):
            if self.gate():
                self.send(200)

    return Handler


class Announcer:
    """SSDP: answer M-SEARCH and announce the MediaServer on the home network."""

    def __init__(self, share, address=interface_address):
        self.share, self.address = share, address
        self.stop = threading.Event()
        self.targets = ["upnp:rootdevice", f"uuid:{share.udn}", DEVICE_TYPE, *SERVICES]

    def usn(self, target):
        return f"uuid:{self.share.udn}" if target.startswith("uuid:") else f"uuid:{self.share.udn}::{target}"

    def location(self):
        ip = self.address()
        return f"http://{ip}:{self.share.port}/dlna/device.xml" if ip else None

    def response(self, target):
        location = self.location()
        if location is None:
            return None
        return ("HTTP/1.1 200 OK\r\nCACHE-CONTROL: max-age=1800\r\nEXT:\r\n"
                f"LOCATION: {location}\r\nSERVER: Linux/4.1 UPnP/1.0 JoshBox/1\r\n"
                f"ST: {target}\r\nUSN: {self.usn(target)}\r\nContent-Length: 0\r\n\r\n").encode()

    def notify(self, kind="ssdp:alive"):
        location = self.location()
        if location is None:
            return []
        return [("NOTIFY * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nCACHE-CONTROL: max-age=1800\r\n"
                 f"LOCATION: {location}\r\nNT: {target}\r\nNTS: {kind}\r\n"
                 f"SERVER: Linux/4.1 UPnP/1.0 JoshBox/1\r\nUSN: {self.usn(target)}\r\n\r\n").encode()
                for target in self.targets]

    def matches(self, request):
        text = request.decode("utf-8", "replace")
        if not text.startswith("M-SEARCH * HTTP/1.1"):
            return []
        headers = {}
        for line in text.split("\r\n")[1:]:
            key, _, value = line.partition(":")
            headers[key.strip().upper()] = value.strip()
        if headers.get("MAN", "").strip('"') != "ssdp:discover":
            return []
        target = headers.get("ST", "")
        if target == "ssdp:all":
            return list(self.targets)
        return [target] if target in self.targets else []

    def serve(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("", SSDP_PORT))
        joined = False
        listener.settimeout(1.0)
        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        next_notify = 0.0
        try:
            while not self.stop.is_set():
                if not joined and self.address():
                    try:
                        listener.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                            socket.inet_aton(SSDP_ADDRESS) + socket.inet_aton("0.0.0.0"))
                        joined = True
                    except OSError:
                        pass
                if joined and self.share.enabled() and time.monotonic() >= next_notify:
                    for message in self.notify():
                        sender.sendto(message, (SSDP_ADDRESS, SSDP_PORT))
                    next_notify = time.monotonic() + 300
                try:
                    data, peer = listener.recvfrom(2048)
                except (TimeoutError, socket.timeout):
                    continue
                if not allowed_client(peer[0]) or not self.share.enabled():
                    continue
                for target in self.matches(data):
                    reply = self.response(target)
                    if reply is not None:
                        sender.sendto(reply, peer)
        finally:
            if joined and self.share.enabled():
                for message in self.notify("ssdp:byebye"):
                    try:
                        sender.sendto(message, (SSDP_ADDRESS, SSDP_PORT))
                    except OSError:
                        pass
            listener.close()
            sender.close()


MDNS_ADDRESS, MDNS_PORT = "224.0.0.251", 5353
HOSTNAME = "joshbox"


def dns_name(data, at, depth=0):
    """(lower-case dotted name, offset after it) from a DNS message; pointers allowed."""
    labels = []
    while True:
        if at >= len(data) or depth > 10:
            raise ValueError("truncated name")
        length = data[at]
        if length & 0xC0 == 0xC0:
            pointer = ((length & 0x3F) << 8) | data[at + 1]
            name, _ = dns_name(data, pointer, depth + 1)
            labels.append(name)
            return ".".join(l for l in labels if l), at + 2
        at += 1
        if length == 0:
            return ".".join(labels), at
        labels.append(data[at:at + length].decode("ascii", "replace").lower())
        at += length


def encode_name(name):
    return b"".join(bytes([len(part)]) + part.encode() for part in name.split(".")) + b"\0"


def a_record(address, hostname=HOSTNAME):
    import struct
    return (encode_name(f"{hostname}.local") + struct.pack(">HHIH", 1, 0x8001, 120, 4)
            + socket.inet_aton(address))


def mdns_answer(query, address, hostname=HOSTNAME):
    """The A-record reply for `hostname`.local, or None. Returns (reply, legacy) where
    legacy echoes the query id and question (a one-shot resolver, RFC 6762 6.7)."""
    import struct
    if len(query) < 12:
        return None
    ident, flags, questions = struct.unpack_from(">HHH", query)
    if flags & 0x8000 or not questions:
        return None  # a response, not a query
    wanted = f"{hostname}.local"
    at = 12
    for _ in range(min(questions, 16)):
        try:
            name, at = dns_name(query, at)
        except (ValueError, IndexError):
            return None
        if at + 4 > len(query):
            return None
        qtype, qclass = struct.unpack_from(">HH", query, at)
        question_end = at + 4
        at = question_end
        if name == wanted and qtype in (1, 255) and qclass & 0x7FFF in (1, 255):
            return ident, a_record(address, hostname), query[12:question_end] if questions == 1 else b""
    return None


class Responder:
    """mDNS: answer `joshbox.local` with this box's address, so http://joshbox.local/ works
    on phones, Macs, Windows 10+ and Linux without any router setup."""

    def __init__(self, address=interface_address, hostname=HOSTNAME):
        self.address, self.hostname = address, hostname
        self.stop = threading.Event()

    @staticmethod
    def message(ident, record, question=b""):
        import struct
        return (struct.pack(">HHHHHH", ident, 0x8400, 1 if question else 0, 1, 0, 0)
                + question + record)

    def serve(self):
        while not self.stop.is_set():
            address = self.address()
            if not address:
                self.stop.wait(10)
                continue
            try:
                self._serve(address)
            except OSError as error:
                print(f"MDNS_ERROR {error.__class__.__name__}", flush=True)
                self.stop.wait(10)

    def _serve(self, address):
        listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("", MDNS_PORT))
            listener.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                socket.inet_aton(MDNS_ADDRESS) + socket.inet_aton(address))
            listener.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
            listener.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address))
            listener.settimeout(5)
            announce = self.message(0, a_record(address, self.hostname))
            for _ in range(2):
                listener.sendto(announce, (MDNS_ADDRESS, MDNS_PORT))
            print(f"MDNS_READY {self.hostname}.local", flush=True)
            while not self.stop.is_set():
                if self.address() != address:
                    return  # new DHCP lease: rejoin with the new address
                try:
                    query, (source, port) = listener.recvfrom(1500)
                except socket.timeout:
                    continue
                if not allowed_client(source):
                    continue
                answer = mdns_answer(query, address, self.hostname)
                if answer is None:
                    continue
                ident, record, question = answer
                if port != MDNS_PORT:  # one-shot (legacy) resolver: unicast, echo the question
                    listener.sendto(self.message(ident, record, question), (source, port))
                else:
                    listener.sendto(self.message(0, record), (MDNS_ADDRESS, MDNS_PORT))
        finally:
            listener.close()


def device_uuid(state_dir):
    path = Path(state_dir) / "share-uuid"
    try:
        value = path.read_text().strip()
        return str(uuid.UUID(value))
    except (OSError, ValueError):
        value = str(uuid.uuid4())
        try:
            path.write_text(value + "\n")
        except OSError:
            pass
        return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--root", type=Path, action="append", default=[])
    parser.add_argument("--stock-hdd", type=Path)
    parser.add_argument("--port", type=int, default=80)
    parser.add_argument("--logs", type=Path, help="JoshBox/logs on the HDD (served read-only)")
    parser.add_argument("--live-log", type=Path, action="append", default=[],
                        help="a log in RAM served at /logs/<name>")
    parser.add_argument("--stick-logs", type=Path, help="the stick's joshbox-state/logs (served read-only)")
    parser.add_argument("--uploads", type=Path, help="JoshBox/uploads on the HDD: enables /upload")
    parser.add_argument("--update-script", type=Path, help="pvr/update.py: enables /control")
    parser.add_argument("--stick", type=Path, default=Path("/mnt/fl-state"))
    parser.add_argument("--download", type=Path, help="where updates download (HDD)")
    args = parser.parse_args()
    catalogue = Catalogue(args.root, args.stock_hdd)
    share = Share(catalogue, args.state, device_uuid(args.state), args.port)
    diagnostics = Diagnostics(args.logs, args.live_log, args.state, stick_dir=args.stick_logs)
    control = None
    if args.update_script is not None:
        from desktop_update import Control, Updater
        control = Control(Updater(args.state, args.update_script, args.stick, args.download), args.state)
    uploads = None
    if args.uploads is not None:
        from desktop_upload import Uploads
        here = Path(__file__).resolve().parent
        tools = args.uploads.parent / "tools/ffmpeg-tools.tar.gz"
        uploads = Uploads(args.uploads, args.uploads.parent / "recordings",
                          tools if tools.is_file() else here / "arm/ffmpeg-tools.tar.gz",
                          here / "upload_convert.py", token=control.token if control else None)
    server = ThreadingHTTPServer(("0.0.0.0", args.port), handler(share, diagnostics, control, uploads))
    server.daemon_threads = True
    announcer = Announcer(share)
    threading.Thread(target=announcer.serve, daemon=True).start()
    responder = Responder()
    threading.Thread(target=responder.serve, daemon=True).start()
    print(f"SHARE_READY port={args.port}", flush=True)
    try:
        server.serve_forever()
    finally:
        announcer.stop.set()
        responder.stop.set()


if __name__ == "__main__":
    main()
