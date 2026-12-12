"""What's new (owner request 2026-12-11): whats_new.txt ships with each update; the card
opens by itself once after the update arrives and stays in Settings › What's new.

Format: the first line is the title; "## Heading" lines are headings; other non-empty
lines are items ("- " optional). At most MAX_ROWS rows fit on the screen.
"""
import hashlib
from pathlib import Path

NEWS = Path(__file__).with_name("whats_new.txt")
MAX_ROWS = 11


def card(path=NEWS):
    try:
        lines = [line.rstrip() for line in Path(path).read_text(encoding="utf-8").splitlines()]
    except (OSError, UnicodeDecodeError):
        return None
    lines = [line for line in lines if line.strip()]
    if not lines:
        return None
    rows = []
    for line in lines[1:]:
        if line.startswith("## "):
            rows.append(("#", line[3:].strip()))
        else:
            rows.append(("-", "•  " + line.lstrip("-• ").strip()))
    return (lines[0].strip(), "What's new in this update", rows[:MAX_ROWS],
            "Any button closes this · Settings › What's new shows it again")


def unseen(state_dir, path=NEWS):
    """The card if this text has not been shown yet (and remember it now), else None."""
    built = card(path)
    if built is None:
        return None
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]
    seen = Path(state_dir) / "whats_new_seen"
    try:
        if seen.read_text().strip() == digest:
            return None
    except OSError:
        pass
    try:
        seen.write_text(digest + "\n")
    except OSError:
        pass
    return built
