"""Keyboard interface for the local JoshBox Tvheadend development instance."""
import argparse
import curses
from datetime import datetime
import subprocess

from pvr.tvheadend import BackendError, Tvheadend


PAGES = ("Channels", "Guide", "Recordings")


def television(screen, base, player):
    backend = Tvheadend(base)
    grids = (backend.channels, backend.guide, backend.recordings)

    page, selected = 0, 0
    message = ""
    rows = []

    def refresh():
        return grids[page]()

    try:
        rows = refresh()
    except (BackendError, OSError, ValueError) as exc:
        message = str(exc)
    while True:
        screen.erase()
        height, width = screen.getmaxyx()

        def draw(row, text, style=0):
            if row < height and width > 1:
                screen.addnstr(row, 0, text.replace("\n", " "), width - 1, style)

        draw(0, "    ".join(f"[{name}]" if i == page else name for i, name in enumerate(PAGES)))
        draw(1, "←/→ sections   ↑/↓ select   Enter play   R record guide event   U refresh   Q quit")
        limit = max(1, height - 4)
        offset = max(0, selected - limit + 1)
        for i, item in enumerate(rows[offset:offset + limit], offset):
            title = item.get("name") or item.get("title") or item.get("disp_title") or "(untitled)"
            if item.get("start"):
                title = datetime.fromtimestamp(item["start"]).strftime("%a %H:%M  ") + title
            if page == 1 and item.get("channelName"):
                title += f"  ·  {item['channelName']}"
            draw(i - offset + 2, title, curses.A_REVERSE if i == selected else 0)
        draw(height - 1, message or ("No entries" if not rows else ""))
        screen.refresh()
        key = screen.getch()
        try:
            if key in (ord("q"), ord("Q")):
                return
            if key in (curses.KEY_LEFT, curses.KEY_RIGHT):
                page = (page + (1 if key == curses.KEY_RIGHT else -1)) % len(PAGES)
                selected, rows = 0, []
                rows = refresh()
            elif key in (curses.KEY_UP, curses.KEY_DOWN):
                selected = max(0, min(len(rows) - 1, selected + (1 if key == curses.KEY_DOWN else -1)))
            elif key in (ord("u"), ord("U")):
                rows = refresh()
                selected = min(selected, max(0, len(rows) - 1))
            elif rows:
                item = rows[selected]
                if key in (ord("r"), ord("R")) and page == 1:
                    backend.schedule_event(item["eventId"])
                    message = "Recording scheduled"
                elif key in (10, 13, curses.KEY_ENTER) and page != 1:
                    uri = (backend.stream_url(item["uuid"]) if page == 0
                           else backend.recording_url(item["uuid"]))
                    curses.def_prog_mode()
                    curses.endwin()
                    try:
                        subprocess.run([player, "-autoexit", uri], check=False)
                    finally:
                        curses.reset_prog_mode()
        except (BackendError, OSError, ValueError, KeyError) as exc:
            message = str(exc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=9981)
    parser.add_argument("--player", default="ffplay")
    args = parser.parse_args()
    curses.wrapper(television, f"http://127.0.0.1:{args.port}", args.player)


if __name__ == "__main__":
    main()
