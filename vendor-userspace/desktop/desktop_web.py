"""Shared look for the JoshBox web pages (recordings, upload, control, logs).

One place for the stylesheet, the branded top bar and the page frame, so every page on
http://<host>.local/ matches and stays mobile-friendly. Pure string helpers; no I/O.
"""
import html

BRAND = "JoshBox"

# Top bar + links shared by every page. Kept small and dependency-free (inline <style>) so the
# pages work with no extra requests, which matters on the box's tiny HTTP server.
NAV = (("/", "Recordings"), ("/upload", "Upload"), ("/control", "Control"), ("/logs/", "Logs"),
       ("/report", "Report a problem"))

STYLE = """
:root{--bg:#f5f7fa;--card:#fff;--ink:#17212b;--muted:#5b6b7a;--line:#e3e8ee;
--accent:#ff7a1a;--link:#0b63ce}
*{box-sizing:border-box}
body{font:16px/1.6 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:0;color:var(--ink);
background:var(--bg)}
a{color:var(--link);text-decoration:none}a:hover{text-decoration:underline}
header{background:#0f141b;color:#fff;position:sticky;top:0}
.bar{display:flex;align-items:center;gap:1.2rem;flex-wrap:wrap;max-width:60rem;margin:0 auto;
padding:.7rem 1rem}
.brand{display:flex;align-items:center;gap:.5rem;font-weight:600;font-size:1.1rem;color:#fff}
.brand .dot{width:.7rem;height:.7rem;border-radius:50%;background:var(--accent)}
nav{display:flex;gap:1.1rem;flex-wrap:wrap}
nav a{color:#aeb9c4}nav a:hover{color:#fff;text-decoration:none}
nav a[aria-current]{color:#fff;border-bottom:2px solid var(--accent);padding-bottom:2px}
main{max-width:60rem;margin:0 auto;padding:1.5rem 1rem 3rem}
h1{margin:.2rem 0 .4rem;font-size:1.5rem}h2{margin:1.6rem 0 .4rem;font-size:1.15rem}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:1rem 1.2rem;
margin:1rem 0}
.muted{color:var(--muted)}.hint{background:#eef3f8;border:1px solid var(--line);border-radius:10px;
padding:.8rem 1.1rem;margin:1rem 0}
ul.list{padding:0;list-style:none;margin:.3rem 0}
ul.list li{padding:.5rem 0;border-bottom:1px solid var(--line)}
ul.list li:last-child{border-bottom:0}ul.list li span{display:block;color:var(--muted);font-size:.88rem}
table{border-collapse:collapse;width:100%}th{text-align:left;color:var(--muted);font-weight:600;
padding:.3rem .8rem .3rem 0;vertical-align:top}td{padding:.3rem .8rem .3rem 0;vertical-align:top}
button{font:inherit;padding:.5rem 1.1rem;border:0;border-radius:8px;background:var(--accent);
color:#fff;cursor:pointer}button:hover{filter:brightness(1.05)}
a.button{display:inline-block;padding:.5rem 1.1rem;border-radius:8px;background:#24292f;color:#fff}
a.button:hover{text-decoration:none;filter:brightness(1.2)}
form{display:inline-block;margin:.3rem .5rem .3rem 0}
input[type=url],input[name=url]{font:inherit;padding:.45rem .6rem;border:1px solid #b9c4d0;
border-radius:8px;min-width:16rem;max-width:100%}
code{background:#e7edf3;padding:.05rem .35rem;border-radius:4px;font-size:.92em}
.done{color:#0a7d3a}.failed{color:#b00020}
#drop{border:2px dashed #aab6c2;border-radius:12px;padding:2rem;text-align:center;background:var(--card)}
progress{width:100%;height:1.1rem}
"""


def nav(active=""):
    links = "".join(
        f'<a href="{href}"{" aria-current=\"page\"" if href == active else ""}>{label}</a>'
        for href, label in NAV)
    return (f'<header><div class="bar"><span class="brand"><span class="dot"></span>'
            f'{html.escape(BRAND)}</span><nav>{links}</nav></div></header>')


def shell(title, body, active="", name=BRAND):
    """A full HTML page: branded top bar, then body inside <main>."""
    bar = nav(active).replace(f'>{html.escape(BRAND)}</span>', f'>{html.escape(name)}</span>', 1)
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{html.escape(title)}</title><style>{STYLE}</style></head><body>'
            f'{bar}<main>{body}</main></body></html>')
