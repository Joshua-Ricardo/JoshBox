"""Box branding, resolved at build time (a compile-time define, not a runtime variable).

The source tree keeps the JoshBox defaults, so running it un-built (tests, dev, deploy)
always reads "JoshBox" / "joshbox". A build may pass a different name; the on-screen name
and the <host>.local hostname are then substituted into the staged copies only. Internal
things that are not branding -- the JOSHBOX_* log markers, module and test names, doc text --
are deliberately left alone.

    name, host = branding.resolve("Bob-box")      # -> ("Bob-box", "bob-box")
    text = branding.rewrite("splash.py", text, name, host)

A default build (name None/blank/"JoshBox") rewrites nothing, so its output is byte-identical
to a build with no branding support at all.
"""
import re

DEFAULT_NAME = "JoshBox"   # the on-screen name
DEFAULT_HOST = "joshbox"   # the box hostname and <host>.local

# init.sh.in carries this token on its hostname lines; build_usb_payload substitutes it.
HOST_TOKEN = "@BOX_HOST@"

# Per-file rewrites for the RAM bundle (keys match build_ram_bundle SOURCE_FILES names):
#   ("word",)              -> replace the whole word "JoshBox" with the display name
#   ("line", old, tmpl)    -> replace an exact line with tmpl.format(host=..., name=...)
_RULES = {
    "splash.py": [("word",)],
    "desktop_ui.py": [("word",)],
    "share_server.py": [("line", 'HOSTNAME = "joshbox"', 'HOSTNAME = "{host}"')],
}
RULE_FILES = frozenset(_RULES)


def host_from_name(name):
    """A DNS-safe lowercase label for <host>.local derived from a display name."""
    host = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    if not host or not host[0].isalnum() or len(host) > 63:
        raise ValueError(f"{name!r} has no valid DNS hostname label")
    return host


def resolve(name=None):
    """Return (display_name, host). None, blank or the default name give the JoshBox default."""
    if name is None or not name.strip() or name.strip() == DEFAULT_NAME:
        return DEFAULT_NAME, DEFAULT_HOST
    name = name.strip()
    if len(name) > 40 or any(c in name for c in '\r\n\t"\\'):
        raise ValueError("box name must be at most 40 characters and free of quotes/newlines")
    return name, host_from_name(name)


def rewrite(relname, text, name, host):
    """Apply this file's branding rewrites. A default (name, host) returns text unchanged."""
    if (name, host) == (DEFAULT_NAME, DEFAULT_HOST):
        return text
    for rule in _RULES.get(relname, ()):
        if rule[0] == "word":
            text, count = re.subn(r"\bJoshBox\b", name, text)
            if not count:
                raise ValueError(f"no 'JoshBox' to brand in {relname}")
        else:  # ("line", old, tmpl)
            _, old, tmpl = rule
            if old not in text:
                raise ValueError(f"branding anchor missing in {relname}: {old!r}")
            text = text.replace(old, tmpl.format(host=host, name=name))
    return text
