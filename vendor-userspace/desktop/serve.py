#!/usr/bin/env python3
"""Serve the JoshBox television desktop on loopback."""

import html
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


PAGES = {
    "/": (
        "Home",
        '<h1>JoshBox</h1><p>Television, recordings and system information.</p>',
    ),
    "/television": (
        "Live TV",
        '<h1>Live TV</h1><p>Broadcast reception is awaiting an aerial test.</p>',
    ),
    "/recordings": (
        "Recordings",
        '<h1>Recordings</h1><p>The HDMI demo library contains two test titles.</p>'
        '<ul><li>Fetch HDMI 1080p</li><li>Blue Countdown</li></ul>',
    ),
    "/system": ("System", ""),
}

STYLE = """
html { color-scheme: dark; background: #111b27; color: #f4f7fa; }
body { font: 24px system-ui, sans-serif; max-width: 1200px; margin: 6vh auto; padding: 0 5vw; }
header { color: #9db6cc; font-size: .75em; font-weight: 700; }
nav { display: flex; flex-wrap: wrap; gap: 12px; margin: 24px 0 40px; }
a { background: #23374a; color: inherit; text-decoration: none; padding: 14px 20px; border-radius: 4px; }
a[aria-current] { background: #18516b; }
a:focus { outline: 4px solid #81e5ff; outline-offset: 3px; }
main { border-top: 1px solid #415a70; padding-top: 10px; }
h1 { font-size: clamp(36px, 5vw, 64px); margin-bottom: 12px; }
dt { color: #9db6cc; }
dd { margin: 0 0 12px; }
"""

SCRIPT = """
(function () {
  var items = document.querySelectorAll('nav a');
  var active = document.querySelector('nav a[aria-current]');
  active.focus();
  document.addEventListener('keydown', function (event) {
    var index = Array.prototype.indexOf.call(items, document.activeElement);
    if (event.key === 'ArrowLeft' || event.key === 'ArrowUp' ||
        event.keyCode === 37 || event.keyCode === 38) {
      event.preventDefault();
      items[Math.max(0, index - 1)].focus();
    } else if (event.key === 'ArrowRight' || event.key === 'ArrowDown' ||
               event.keyCode === 39 || event.keyCode === 40) {
      event.preventDefault();
      items[Math.min(items.length - 1, index + 1)].focus();
    } else if ((event.key === 'Escape' || event.key === 'Backspace' ||
                event.keyCode === 27 || event.keyCode === 8) &&
               window.location.pathname !== '/') {
      event.preventDefault();
      window.location.assign('/');
    }
  });
}());
"""


def system_view():
    machine = os.uname()
    ram = next(
        line.split()[1] for line in Path("/proc/meminfo").read_text().splitlines()
        if line.startswith("MemAvailable:")
    )
    root = next(
        fields[2] for line in Path("/proc/mounts").read_text().splitlines()
        if (fields := line.split())[1] == "/"
    )
    fields = {
        "Kernel": machine.release,
        "Architecture": machine.machine,
        "Available RAM": f"{int(ram) // 1024} MiB",
        "Root filesystem": root,
    }
    listing = "".join(
        f"<dt>{name}</dt><dd>{html.escape(value)}</dd>"
        for name, value in fields.items()
    )
    return f"<h1>System</h1><dl>{listing}</dl>"


def render(path):
    title, content = PAGES[path]
    if path == "/system":
        content = system_view()
    navigation = "".join(
        f'<a href="{url}"' + (' aria-current="page"' if url == path else "")
        + f">{label}</a>" for url, (label, _) in PAGES.items()
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f'<title>{title} | JoshBox</title><style>{STYLE}</style></head>'
        f'<body><header>JoshBox</header><nav aria-label="Desktop">{navigation}</nav>'
        f'<main>{content}</main><script>{SCRIPT}</script></body></html>'
    ).encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in PAGES:
            self.send_error(404)
            return
        body = render(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 8765), Handler) as server:
        server.serve_forever()
