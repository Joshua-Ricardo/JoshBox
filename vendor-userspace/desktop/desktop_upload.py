"""http://joshbox.local/upload: send videos to JoshBox from a browser (owner, 2026-12-10).

The page sends each file with PUT /upload/<name> (raw body, progress shown), carrying the
per-start token from the page in X-JoshBox-Token: another website cannot set that header
without a CORS preflight this server never answers, so only this page can upload. Files are
written to <HDD>/JoshBox/uploads/incoming/ (".part" until complete), then
upload_convert.py (a short-lived process) repackages them into Recordings (stored under recordings/Uploads/).
Home network only, the HDD only, and never within 20 GiB of full (recordings come first).
"""
import html
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import urllib.parse

import desktop_web

SUFFIXES = {".mp4", ".m4v", ".mkv", ".mov", ".avi", ".ts", ".m2ts", ".mts", ".webm", ".flv", ".mpg", ".mpeg"}
MAX_BYTES = 64 << 30
RESERVE = 20 << 30  # the recorder keeps this much free as well
CHUNK = 1 << 20


class Uploads:
    def __init__(self, uploads, recordings, tools, converter, token=None, popen=subprocess.Popen,
                 free=lambda path: shutil.disk_usage(path).free):
        self.uploads, self.recordings = Path(uploads), Path(recordings)
        self.tools, self.converter = Path(tools), Path(converter)
        self.token = token or secrets.token_hex(16)
        self.popen, self.free = popen, free
        self.process = None

    def available(self):
        return self.recordings.parent.is_dir() and os.access(self.recordings.parent, os.W_OK)

    def jobs(self):
        try:
            jobs = json.loads((self.uploads / "status.json").read_text())
            return [j for j in jobs if isinstance(j, dict)][::-1] if isinstance(jobs, list) else []
        except (OSError, ValueError):
            return []

    def receive(self, name, length, token, stream):
        """Store one upload; returns (HTTP status, message)."""
        if not secrets.compare_digest(token or "", self.token):
            return 403, "This page has expired: reload it and try again."
        if not self.available():
            return 503, "Uploads need the HDD in read-write mode."
        name = Path(urllib.parse.unquote(name)).name
        if Path(name).suffix.lower() not in SUFFIXES or not re.fullmatch(r"[^\x00-\x1f/\\]{1,200}", name):
            return 415, "Choose a video file (mp4, mkv, mov, avi, ts…)."
        if not 0 < length <= MAX_BYTES:
            return 413, "That file is too large."
        incoming = self.uploads / "incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        if self.free(incoming) - 2 * length < RESERVE:  # the upload, then its repackaged copy
            return 507, "Not enough free space on the HDD for that file."
        stored = incoming / f"{secrets.token_hex(4)}-{name}"
        partial = stored.with_name(stored.name + ".part")
        received = 0
        try:
            with open(partial, "wb") as out:
                while received < length:
                    chunk = stream.read(min(CHUNK, length - received))
                    if not chunk:
                        break
                    out.write(chunk)
                    received += len(chunk)
        except OSError:
            partial.unlink(missing_ok=True)
            return 500, "The upload could not be saved."
        if received != length:
            partial.unlink(missing_ok=True)
            return 400, "The upload was interrupted."
        os.replace(partial, stored)
        self.convert()
        return 200, f"Received {name}; repackaging it now."

    def convert(self):
        if self.process is not None and self.process.poll() is None:
            return  # it picks up the new file before it exits
        self.process = self.popen([sys.executable, "-I", str(self.converter), "--uploads", str(self.uploads),
                                   "--recordings", str(self.recordings), "--tools", str(self.tools)],
                                  stdin=subprocess.DEVNULL)

    def page(self):
        rows = "".join(
            f"<tr><td>{html.escape(str(j.get('name', ''))[9:] or j.get('name', ''))}</td>"
            f"<td class={html.escape(str(j.get('state', '')))}>{html.escape(str(j.get('state', '')))}</td>"
            f"<td>{html.escape(str(j.get('message', '')))}</td></tr>" for j in self.jobs()[:20])
        body = f"""<h1>Upload to JoshBox</h1>
<p class="muted">Videos in mp4, mkv, mov, avi or ts. They are repackaged on the box (not
re-encoded), so the video must be H.264, HEVC or MPEG-2 — most phone, camera and downloaded
videos are. They appear in <b>Recordings</b> on the TV.</p>
<div id="drop"><input type="file" id="files" multiple accept="video/*,.mkv,.ts,.m2ts"></div>
<p id="what" class="muted"></p><progress id="bar" max="1" value="0" hidden></progress>
<h2>Recent uploads</h2>
<div class="card"><table>{rows or '<tr><td class="muted">None yet</td></tr>'}</table></div>
<p class="muted"><a href="/upload">Refresh</a></p>
<script>
const token = "{self.token}", bar = document.getElementById("bar"), what = document.getElementById("what");
async function send(file) {{
  return new Promise((done) => {{
    const x = new XMLHttpRequest();
    x.open("PUT", "/upload/" + encodeURIComponent(file.name));
    x.setRequestHeader("X-JoshBox-Token", token);
    x.upload.onprogress = (e) => {{ bar.hidden = false; bar.value = e.loaded / e.total;
      what.textContent = file.name + ": " + Math.round(100 * e.loaded / e.total) + "%"; }};
    x.onload = () => {{ what.textContent = x.responseText; done(); }};
    x.onerror = () => {{ what.textContent = file.name + ": the upload failed"; done(); }};
    x.send(file);
  }});
}}
document.getElementById("files").onchange = async (e) => {{
  for (const file of e.target.files) await send(file);
  setTimeout(() => location.reload(), 1500);
}};
</script>"""
        return desktop_web.shell("Upload to JoshBox", body, active="/upload")
