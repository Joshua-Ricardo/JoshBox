"""Loopback client for a separately supervised Tvheadend service."""

from http.client import HTTPConnection, HTTPException
import json
import re
from urllib.parse import urlencode, urlsplit


class BackendError(RuntimeError):
    """The PVR service could not complete a request."""


# Tvheadend's status text for a recording that failed (src/dvr/dvr_db.c dvr_entry_status,
# src/streaming.c streaming_code2txt) -> a few plain words for the viewer (issue #3).
NO_TUNER = "no tuner could get the channel"
FAILURE_REASONS = {
    "Time missed": "it could not start in time",
    "No assigned adapters": NO_TUNER,
    "No free adapter": "all tuners were busy",
    "Adapter in use by another subscription": "all tuners were busy",
    "No source available": NO_TUNER,
    "No input detected": NO_TUNER,
    "No service enabled": "the channel is switched off",
    "No service assigned to channel": NO_TUNER,
    "Tuning failed": "poor reception",
    "Signal quality too poor": "poor reception",
    "Weak stream": "poor reception",
    "No A/V data received": "poor reception",
    "Too many data errors": "poor reception",
    "Not enough disk space": "the disk is full",
    "File not created": "the recording file could not be made",
}
NOT_FAILURES = ("Completed OK", "Aborted by user", "User request", "Previously recorded", "File missing")


def failure_reason(status):
    """Plain reason for a failed recording's Tvheadend status, or None when the status is
    not a failure (completed, stopped by the viewer, or its file deleted since)."""
    if not isinstance(status, str) or not status or status in NOT_FAILURES:
        return None
    return FAILURE_REASONS.get(status, "it could not be recorded")


class Tvheadend:
    def __init__(self, base="http://127.0.0.1:9981", *, timeout=3):
        endpoint = urlsplit(base)
        if (endpoint.scheme != "http" or endpoint.hostname != "127.0.0.1"
                or endpoint.username is not None or endpoint.password is not None
                or endpoint.path not in ("", "/") or endpoint.query or endpoint.fragment):
            raise ValueError("Tvheadend must use a local IPv4 loopback HTTP endpoint")
        self.port = 80 if endpoint.port is None else endpoint.port
        if not self.port:
            raise ValueError("Tvheadend requires a listening port")
        self.base = f"http://127.0.0.1:{self.port}"
        self.timeout = timeout
        self.limit = 4 << 20  # bytes per response (a busy guide window is about 1 MiB)

    def _request(self, path, *, query=None, fields=None):
        if query:
            path += "?" + urlencode(query)
        connection = HTTPConnection("127.0.0.1", self.port, timeout=self.timeout)
        try:
            if fields is None:
                connection.request("GET", path)
            else:
                connection.request("POST", path, urlencode(fields),
                                   {"Content-Type": "application/x-www-form-urlencoded"})
            response = connection.getresponse()
            if response.status != 200:
                raise BackendError(f"Tvheadend returned HTTP {response.status}")
            data = response.read(self.limit + 1)
            if len(data) > self.limit:
                raise BackendError("Tvheadend response exceeds the size limit")
            result = json.loads(data)
        except (OSError, HTTPException, ValueError) as exc:
            raise BackendError("Tvheadend response unavailable or invalid") from exc
        finally:
            connection.close()
        if not isinstance(result, dict):
            raise BackendError("Tvheadend returned an invalid object")
        return result

    def _entries(self, path, **query):
        rows = self._request("/api/" + path, query=query).get("entries")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise BackendError("Tvheadend returned an invalid grid")
        return rows

    @staticmethod
    def _uuid(value):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
            raise ValueError("Invalid Tvheadend object identifier")
        return value

    def api(self, path, **fields):
        """POST to /api/<path>; dict and list values are sent as JSON."""
        if not re.fullmatch(r"[a-z_]+(/[a-z_]+)+", path):
            raise ValueError("Invalid Tvheadend API path")
        encoded = {key: json.dumps(value) if isinstance(value, (dict, list)) else value
                   for key, value in fields.items()}
        return self._request("/api/" + path, fields=encoded)

    def channels(self, *, start=0, limit=100):
        return self._entries("channel/grid", start=start, limit=limit)

    def guide(self, *, start=0, limit=100):
        return self._entries("epg/events/grid", start=start, limit=limit)

    def now_on(self, channel_uuid):
        """EPG events on air now on one channel."""
        return self._entries("epg/events/grid", channel=self._uuid(channel_uuid), mode="now", limit=5)

    def events(self, channel_uuid, *, limit=200):
        """One channel's guide, soonest first."""
        return self._entries("epg/events/grid", channel=self._uuid(channel_uuid), sort="start",
                             dir="ASC", limit=limit)

    def events_between(self, start, stop, *, limit=3000):
        """Every channel's events overlapping [start, stop), soonest first (the guide grid)."""
        if type(start) is not int or type(stop) is not int or not 0 <= start < stop:
            raise ValueError("Guide times must be increasing Unix timestamps")
        conditions = [{"field": "start", "type": "numeric", "value": stop, "comparison": "lt"},
                      {"field": "stop", "type": "numeric", "value": start, "comparison": "gt"}]
        return self._entries("epg/events/grid", filter=json.dumps(conditions), sort="start",
                             dir="ASC", limit=limit)

    def cancel(self, entry_uuid, *, recording=False):
        """Stop a running recording (keeping what was recorded) or cancel a scheduled one."""
        return self.api("dvr/entry/stop" if recording else "dvr/entry/cancel",
                        uuid=self._uuid(entry_uuid))

    def recordings(self, *, start=0, limit=100):
        return self._entries("dvr/entry/grid_finished", start=start, limit=limit)

    def scheduled(self, *, start=0, limit=100):
        return self._entries("dvr/entry/grid_upcoming", start=start, limit=limit)

    def jobs(self, *, start=0, limit=100):
        """Return all DVR entries, including jobs with no remaining media."""
        return self._entries("dvr/entry/grid", start=start, limit=limit)

    def failed(self, *, start=0, limit=100):
        return self._entries("dvr/entry/grid_failed", start=start, limit=limit)

    def tuner_status(self):
        return self._entries("status/inputs")

    def storage(self):
        """Return the recorder filesystem counters from the local UI event."""
        messages = self._request("/comet/poll").get("messages")
        if not isinstance(messages, list):
            raise BackendError("Tvheadend did not report recorder storage")
        keys = {"free": "freediskspace", "used": "useddiskspace", "total": "totaldiskspace"}
        for row in messages:
            if (isinstance(row, dict) and row.get("notificationClass") == "accessUpdate"
                    and all(type(row.get(key)) is int and row[key] >= 0 for key in keys.values())):
                return {name: row[key] for name, key in keys.items()}
        raise BackendError("Tvheadend did not report recorder storage")

    def stream_url(self, channel_uuid):
        return f"{self.base}/stream/channel/{self._uuid(channel_uuid)}?profile=pass"

    def recording_url(self, recording_uuid):
        return f"{self.base}/dvrfile/{self._uuid(recording_uuid)}"

    def schedule_event(self, event_id, *, config_uuid=None):
        if type(event_id) is not int or not 0 < event_id <= 0xffffffff:
            raise ValueError("Invalid Tvheadend event identifier")
        # api_dvr.c api_dvr_entry_create_from_single() answers EINVAL (HTTP 400) when
        # config_uuid is absent, so it is always sent. An empty value selects the default
        # DVR profile: dvr_config_find_by_list() matches the profile named "" and otherwise
        # falls back to dvr_config_find_by_name_default().
        fields = {"event_id": event_id,
                  "config_uuid": "" if config_uuid is None else self._uuid(config_uuid)}
        return self._created("dvr/entry/create_by_event", fields)

    def schedule_manual(self, channel_uuid, start, stop, title, *, config_uuid=None, priority=None):
        if type(start) is not int or type(stop) is not int or not 0 <= start < stop:
            raise ValueError("Recording times must be increasing Unix timestamps")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("A recording title is required")
        if priority is not None and (type(priority) is not int or not 0 <= priority <= 4):
            raise ValueError("Recording priority must be between 0 and 4")
        config = {"channel": self._uuid(channel_uuid), "start": start,
                  "stop": stop, "disp_title": title}
        if config_uuid is not None:
            config["config_name"] = self._uuid(config_uuid)
        if priority is not None:
            config["pri"] = priority
        return self._created("dvr/entry/create", {"conf": json.dumps(config)})

    def _created(self, path, fields):
        result = self._request("/api/" + path, fields=fields)
        identifier = result.get("uuid")
        if isinstance(identifier, list) and len(identifier) == 1:
            identifier = identifier[0]
        try:
            return self._uuid(identifier)
        except ValueError as exc:
            raise BackendError("Tvheadend did not confirm a recording") from exc
