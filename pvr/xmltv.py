"""Internet TV guide (XMLTV) for Tvheadend: docs/RECORDING_SPEC.md, "Internet guide".

The feed is Matt Huisman's free Australian guide (https://i.mjh.nz/au/<Region>/epg.xml.gz),
the same source PhoenixDVR offers (dvr/source/frontend/xmltv.py at 9b40ee1e). This module is
JoshBox's own implementation of that design:

* download one region's feed over HTTPS (bounded size and time, no proxies or credentials);
* match feed channels to Tvheadend channels by logical channel number, then by name;
* register the matched feed channels through Tvheadend's external XMLTV socket under private
  names, link each matched channel to its source explicitly (no automatic name matching), and
  send only the matched channels' programmes;
* keep the over-the-air EIT guide enabled, below XMLTV priority, for channels the feed lacks.

Nothing is sent anywhere except the feed request itself (a plain GET with a generic agent).
"""
import gzip
import io
import json
import re
import socket
import time
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

REGIONS = ("Adelaide", "Brisbane", "Canberra", "Darwin", "Hobart", "Melbourne", "Perth", "Sydney")
ZONES = {"Adelaide": "Australia/Adelaide", "Brisbane": "Australia/Brisbane",
         "Canberra": "Australia/Sydney", "Darwin": "Australia/Darwin", "Hobart": "Australia/Hobart",
         "Melbourne": "Australia/Melbourne", "Perth": "Australia/Perth", "Sydney": "Australia/Sydney"}
FEED = "https://i.mjh.nz/au/{}/epg.xml.gz"
ALLOWED_HOSTS = ("i.mjh.nz", "raw.githubusercontent.com")
MAX_DOWNLOAD = 8 * 1024 * 1024
MAX_XML = 64 * 1024 * 1024
REFRESH = 12 * 3600
RETRY = 30 * 60
RETRY_STEPS = (120, 300, 600, RETRY)
PRIVATE_NAME = "JoshBox XMLTV "
# Broadcast names that differ from the feed's (after normalising).
ALIASES = {"7": "seven", "9": "channel9", "sbsone": "sbs", "sbs1": "sbs", "abc": "abctv",
           "10peach": "10comedy", "10bold": "10drama", "gecko": "geckotv", "youtv": "youtv"}


class GuideError(Exception):
    pass


def feed_url(region):
    if region not in REGIONS:
        raise GuideError("Unknown guide region")
    return FEED.format(region)


def _check_url(value):
    parts = urllib.parse.urlsplit(value)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS or parts.username or parts.password:
        raise GuideError("Unexpected guide address")
    return value


def download(url, limit=MAX_DOWNLOAD, timeout=40):
    class Redirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, request, fp, code, msg, headers, newurl):
            _check_url(newurl)
            return super().redirect_request(request, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), Redirect())
    request = urllib.request.Request(_check_url(url), headers={"User-Agent": "JoshBox-guide/1"})
    try:
        with opener.open(request, timeout=timeout) as response:
            data = response.read(limit + 1)
    except OSError as error:  # URLError, timeouts, DNS: the network may simply be down
        raise GuideError(f"Guide download failed ({error.__class__.__name__})") from None
    if len(data) > limit:
        raise GuideError("Guide feed is too large")
    return data


def expand(data):
    if data[:2] == b"\x1f\x8b":
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as source:
            data = source.read(MAX_XML + 1)
    if len(data) > MAX_XML:
        raise GuideError("Guide feed is too large")
    if b"<!ENTITY" in data.replace(b"\x00", b"").upper():
        raise GuideError("Guide feed declares XML entities")
    return data


def normalise(name, region=""):
    text = unicodedata.normalize("NFKD", str(name)).casefold().replace("&", "and")
    text = re.sub(r"hd\b", " ", text)
    if region:
        text = text.replace(region.casefold(), " ")
    text = re.sub(r"[^a-z0-9+]", "", text)
    return ALIASES.get(text, text)


def parse(data, select=None):
    """Return (catalogue {id: (names, lcn)}, programmes [Element]) from XMLTV bytes.

    select(catalogue) -> set of feed ids, called once at the first programme (XMLTV lists
    channels first), keeps only those channels' programmes in memory."""
    catalogue, programmes, wanted = {}, [], None
    try:
        for _, element in ET.iterparse(io.BytesIO(data), events=("end",)):
            if element.tag == "channel":
                key = element.get("id", "")
                names = [n.text.strip() for n in element.findall("display-name") if n.text and n.text.strip()]
                lcn = element.findtext("lcn", "").strip()
                if key and names:
                    catalogue[key] = (names, int(lcn) if lcn.isdigit() else None)
                element.clear()
            elif element.tag == "programme":
                if wanted is None:
                    wanted = select(catalogue) if select is not None else True
                keep = (element.get("channel") and element.get("start") and element.get("stop")
                        and (wanted is True or element.get("channel") in wanted))
                if keep:
                    for child in list(element):
                        if child.tag in ("icon", "rating", "star-rating", "credits", "video", "audio"):
                            element.remove(child)
                    programmes.append(element)
                else:
                    element.clear()
    except ET.ParseError as error:
        raise GuideError("Guide feed is not valid XMLTV") from error
    if not catalogue:
        raise GuideError("Guide feed has no channels")
    return catalogue, programmes


def match(channels, catalogue, region=""):
    """{tvheadend channel uuid: feed id}. LCN first (unique), then normalised name (unique)."""
    by_lcn, by_name = {}, {}
    for key, (names, lcn) in catalogue.items():
        if lcn:
            by_lcn.setdefault(lcn, set()).add(key)
        for name in names:
            by_name.setdefault(normalise(name, region), set()).add(key)
    chosen = {}
    for channel in channels:
        uuid, number = channel.get("uuid"), channel.get("number")
        if not isinstance(uuid, str) or channel.get("enabled") is False:
            continue
        found = by_lcn.get(number, set()) if type(number) is int and number > 0 else set()
        if len(found) != 1:
            found = by_name.get(normalise(channel.get("name", ""), region), set())
        if len(found) == 1:
            chosen[uuid] = next(iter(found))
    return chosen


def send(element, path, timeout=60):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
        stream.settimeout(timeout)
        stream.connect(str(path))
        stream.sendall(ET.tostring(element, encoding="utf-8", xml_declaration=True))
        stream.shutdown(socket.SHUT_WR)
        while stream.recv(1024):  # EOF: Tvheadend has parsed the document
            pass


class Importer:
    def __init__(self, api, socket_path, *, retrieve=download, sender=send, sleep=time.sleep):
        self.api, self.socket_path = api, socket_path
        self.retrieve, self.sender, self.sleep = retrieve, sender, sleep

    def grid(self, path):
        return self.api(path, start=0, limit=5000).get("entries", [])

    def module(self):
        """Enable Tvheadend's external XMLTV grabber above the over-the-air grabbers."""
        modules = []
        for row in self.api("epggrab/module/list").get("entries", []):
            loaded = self.api("idnode/load", uuid=row["uuid"]).get("entries", [{}])[0]
            values = {p["id"]: p.get("value", p.get("default")) for p in loaded.get("params", [])}
            modules.append(dict(values, uuid=row["uuid"]))
        external = next((m for m in modules if m.get("type") == "External" and m.get("name") == "XMLTV"), None)
        if external is None:
            raise GuideError("Tvheadend has no external XMLTV grabber")
        priority = max([int(m.get("priority") or 0) for m in modules if m.get("type") == "Over-the-air"] + [0]) + 1
        if not external.get("enabled") or int(external.get("priority") or 0) < priority:
            self.api("idnode/save", node={"uuid": external["uuid"], "enabled": True, "priority": priority})
        for _ in range(50):
            if self.socket_path.exists():
                return
            self.sleep(0.2)
        raise GuideError("Tvheadend's XMLTV socket did not appear")

    def sources(self):
        return {row["id"]: row for row in self.grid("epggrab/channel/grid")
                if row.get("modid") == "xmltv" and isinstance(row.get("id"), str)}

    def run(self, region):
        channels = self.grid("channel/grid")
        chosen = {}

        def select(catalogue):
            chosen.update(match(channels, catalogue, region))
            return set(chosen.values())

        catalogue, programmes = parse(expand(self.retrieve(feed_url(region))), select)
        if not chosen:  # a feed without programmes never called select
            chosen = match(channels, catalogue, region)
        if not chosen:
            return {"region": region, "mapped": 0, "channels": len(channels),
                    "message": "No channels matched the guide yet"}
        self.module()
        selected = sorted(set(chosen.values()))
        document = ET.Element("tv")
        for key in selected:
            ET.SubElement(ET.SubElement(document, "channel", id=key), "display-name").text = PRIVATE_NAME + key
        self.sender(document, self.socket_path)
        sources = {}
        for _ in range(50):
            sources = self.sources()
            if all(key in sources for key in selected):
                break
            self.sleep(0.2)
        else:
            raise GuideError("Tvheadend did not register the guide channels")
        source_uuids = {row["uuid"] for row in sources.values()}
        for channel in channels:
            key = chosen.get(channel.get("uuid"))
            if key is None:
                continue
            source = sources[key]["uuid"]
            links = [v for v in (channel.get("epggrab") or []) if v not in source_uuids] + [source]
            if channel.get("epgauto", True) or (channel.get("epggrab") or []) != links:
                self.api("idnode/save", node={"uuid": channel["uuid"], "epgauto": False, "epggrab": links})
        document.extend(programmes)
        count = len(programmes)
        self.sender(document, self.socket_path)
        return {"region": region, "mapped": len(chosen), "channels": len(channels), "programmes": count,
                "message": f"Guide for {region}: {len(chosen)} channels"}


class Schedule:
    """When to refresh: at once on a region change or when Tvheadend's channel count changes
    (a fresh config fills in over the first minutes), every REFRESH seconds after success,
    and after a failure in RETRY_STEPS (2, 5, 10 then 30 minutes)."""

    def __init__(self, clock=time.monotonic):
        self.clock, self.region, self.due = clock, None, 0.0
        self.channels, self.failures = None, 0

    def ready(self, region, channels=None):
        if region != self.region:
            self.region, self.due, self.failures = region, 0.0, 0
        if channels is not None and channels != self.channels:
            if self.channels is not None:
                self.due = 0.0
            self.channels = channels
        return bool(region) and self.clock() >= self.due

    def done(self, ok):
        if ok:
            self.failures = 0
            self.due = self.clock() + REFRESH
        else:
            self.due = self.clock() + RETRY_STEPS[min(self.failures, len(RETRY_STEPS) - 1)]
            self.failures += 1


def status_text(path):
    try:
        status = json.loads(path.read_text())
    except (OSError, ValueError):
        return ""
    return str(status.get("message", ""))[:90] if isinstance(status, dict) else ""
