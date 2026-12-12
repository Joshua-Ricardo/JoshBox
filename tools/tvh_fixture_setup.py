"""Shared configuration for isolated Tvheadend transport fixtures."""

from datetime import datetime, timedelta, timezone
import json
from shutil import copytree
import socket
import subprocess
import time
from urllib.error import URLError
from uuid import uuid4
from xml.etree import ElementTree


SERVICES = {
    101: ("Red", (160, 96)),
    102: ("Green", (192, 112)),
    201: ("Blue", (224, 128)),
}


def eventually(operation, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if result := operation():
                return result
        except (URLError, TimeoutError):
            pass
        time.sleep(0.5)
    raise TimeoutError(f"Timed out checking {operation.__name__}")


def port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def stop_process(process):
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def seed_config(tvh_root, work, *, explicit_acl=False):
    """Create a private, fresh fixture configuration and recording directory."""
    work.mkdir(mode=0o700)
    config = work / "config"
    profiles = config / "profile"
    profiles.mkdir(parents=True, mode=0o700)
    defaults = tvh_root / "usr/share/tvheadend/data/conf"
    eit = defaults / "epggrab/eit"
    epg = config / "epggrab"
    epg.mkdir(mode=0o700)
    if eit.is_dir():
        copytree(eit, epg / "eit")
    # The synthetic multiplexes carry no broadcast guide. Only the explicit
    # XMLTV feed should subscribe; an OTA grab would occupy fixture inputs.
    (epg / "config").write_text(json.dumps({"ota_initial": False, "ota_cron": "",
                                          "modules": {}}))
    for profile in json.loads((defaults / "profiles").read_text()):
        (profiles / uuid4().hex).write_text(json.dumps(dict(profile, enabled=True)))
    recordings = work / "recordings"
    recordings.mkdir(mode=0o700)
    if explicit_acl:
        access = config / "accesscontrol"
        access.mkdir(mode=0o700)
        (access / uuid4().hex).write_text(json.dumps({
            "index": 1, "enabled": True, "username": "*", "prefix": "127.0.0.1/32",
            "streaming": ["basic", "advanced", "htsp"],
            "dvr": ["basic", "htsp", "all", "all_rw", "failed"],
            "webui": True, "admin": True, "wizard": False,
            "comment": "Synthetic loopback bench only",
        }))
    return config, recordings


def fixture_options(command, *, work, env):
    # A lean build omits these switches with their respective input features.
    help_result = subprocess.run([*command, "--help"], cwd=work, env=env,
                                 capture_output=True, text=True, timeout=10, check=True)
    switches = {line.strip().partition(" ")[0] for line in help_result.stdout.splitlines()}
    options = []
    if "-a," in switches:
        options += ["-a", "-1"]
    if "--nosatipcli" in switches:
        options.append("--nosatipcli")
    if "--satip_rtsp" in switches:
        options += ["--satip_rtsp", "-1"]
    return options


def configure_muxes(api, backend, fixture_port, recording_dir, max_streams, free_mib=None):
    """Create the fixture network and channels and point the DVR at RAM.

    Tvheadend refuses to start a recording unless `storage-mfree` MiB stay
    free (default 1000). The Fetch RAM root is only 512 MiB, so callers on
    small tmpfs must pass an explicit bounded floor.
    """
    playlist = f"http://127.0.0.1:{fixture_port}/muxes.m3u"
    api("mpegts/network/create", **{"class": "iptv_auto_network"},
        conf=json.dumps({"networkname": "JoshBox fixture", "url": playlist,
                         "skipinitscan": False, "max_streams": max_streams}))
    networks = api("mpegts/network/grid")["entries"]
    if len(networks) != 1 or networks[0]["max_streams"] != max_streams:
        raise ValueError(f"Tvheadend did not apply IPTV input limit {max_streams}")

    def discovered():
        services = {row["sid"]: row for row in api("mpegts/service/grid")["entries"]}
        return services if services.keys() == SERVICES.keys() else None

    services = eventually(discovered, seconds=50)
    if len(api("mpegts/mux/grid")["entries"]) != 2:
        raise ValueError("Expected two multiplexes")
    for sid, (name, _) in SERVICES.items():
        api("channel/create", conf=json.dumps({"name": f"Fixture {name}",
                                               "services": [services[sid]["uuid"]]}))
    channels_by_name = {row["name"]: row["uuid"] for row in backend.channels()}
    channels = {sid: channels_by_name[f"Fixture {name}"] for sid, (name, _) in SERVICES.items()}
    eventually(lambda: not backend.tuner_status(), seconds=25)
    config = api("dvr/config/grid")["entries"][0]
    node = {"uuid": config["uuid"], "storage": str(recording_dir),
            "pre_extra_time": 0, "post_extra_time": 0}
    if free_mib is not None:
        if not 50 <= free_mib <= 1000:
            raise ValueError("DVR free-space floor must be 50-1000 MiB (Tvheadend clamps lower values)")
        node["storage-mfree"] = free_mib
    api("idnode/save", node=json.dumps(node))
    if free_mib is not None:
        applied = api("dvr/config/grid")["entries"][0].get("storage-mfree")
        if applied != free_mib:
            raise ValueError(f"Tvheadend did not apply DVR free-space floor {free_mib}")
    return channels, config


def configure_timeshift(api):
    api("timeshift/config/save", node=json.dumps({"enabled": True,
        "ondemand": False, "ram_only": True, "ram_size": 16, "max_size": 16,
        "max_period": 1, "unlimited_size": False, "unlimited_period": False}))

def xmltv_fixture(api, work, channel_id):
    def save(**node):
        api("idnode/save", node=json.dumps(node))

    modules = api("epggrab/module/list")["entries"]
    for module in modules:
        row = api("idnode/load", uuid=module["uuid"])["entries"][0]
        values = {p["id"]: p.get("value", p.get("default")) for p in row["params"]}
        if values.get("name") == "XMLTV" and values.get("type") == "External":
            save(uuid=module["uuid"], enabled=True)
            break
    else:
        raise ValueError("No external XMLTV module")
    endpoint = work / "config/epggrab/xmltv.sock"
    eventually(endpoint.exists)
    xml = ElementTree.Element("tv")
    source = ElementTree.SubElement(xml, "channel", id="fixture")
    ElementTree.SubElement(source, "display-name").text = "Synthetic guide source"

    def send():
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(4)
            connection.connect(str(endpoint))
            connection.sendall(ElementTree.tostring(xml))
            connection.shutdown(socket.SHUT_WR)

    send()
    sources = eventually(lambda: api("epggrab/channel/grid")["entries"])
    source_id = next(row["uuid"] for row in sources if row["id"] == "fixture")
    save(uuid=channel_id, epgauto=False, epggrab=[source_id])
    now = datetime.now(timezone.utc)
    event = ElementTree.SubElement(xml, "programme", channel="fixture",
        start=now.strftime("%Y%m%d%H%M%S +0000"),
        stop=(now + timedelta(minutes=20)).strftime("%Y%m%d%H%M%S +0000"))
    ElementTree.SubElement(event, "title").text = "Synthetic guide programme"
    send()
    rows = eventually(lambda: api("epg/events/grid")["entries"])
    if not any(row["title"] == "Synthetic guide programme" for row in rows):
        raise ValueError("Synthetic XMLTV event missing")
    print("XMLTV event ingested", flush=True)
