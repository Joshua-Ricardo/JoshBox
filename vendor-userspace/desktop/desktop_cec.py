"""Settings › Test HDMI-CEC: find what makes the owner's TV respond (owner idea, 2026-12-10).

1. TV off: one way at a time (jb-cec standby methods and device types); the owner answers
   OK (it switched off) or Right (try the next way).
2. Inputs (also when no way switched the TV off): with the TV on another input,
   <Image View On> + <Active Source> as HDMI 1-4.
What worked is saved in settings.json (cec_device, cec_logical, cec_method, cec_physical)
and used by Power and TV off from then on. (The listening step went on 2026-12-11: the
CEC link to the TV is proven, it answers questions at every start.)
"""
from pvr import settings as owner_settings

INPUTS = ("1000", "2000", "3000", "4000")
# (device type, logical address, method, description); methods in cec.c.
WAYS = ((4, "4", "a", "as the active source"), (4, "4", "p", "with the Power key"),
        (4, "4", "f", "with the Power off key"), (1, "1", "a", "as a recorder"))
# No broadcast <Standby>: the Sonos Arc on the same HDMI-CEC bus reacted to it and the TV
# flipped between its speakers and the Arc (owner, 2026-12-11).
DEVICE_NAMES = {4: "playback device", 3: "tuner", 1: "recorder"}


class CecTest:
    def __init__(self, state_dir, send):
        """send(mode, physical, device, logical, done=callback(lines)) runs jb-cec in the background."""
        self.state_dir, self.send = state_dir, send
        current = owner_settings.load(state_dir)
        self.physical = current["cec_physical"]
        self.ways = list(WAYS)
        self.device, self.logical, self.method, self.way_name = self.ways[0]
        self.inputs = list(INPUTS)
        self.stage = "intro"
        self.off_works = False
        self.done = False
        self.result = ""
        self.heard = None  # messages received while listening (None: still listening)
        self.output = []

    def finished_command(self, lines):
        self.output = lines
        for line in lines:
            if line.startswith("CEC_RECEIVED_COUNT "):
                try:
                    self.heard = int(line.split()[1])
                except (IndexError, ValueError):
                    pass

    def run(self, mode):
        self.send(mode, self.physical, self.device, self.logical, done=self.finished_command,
                  method=self.method)

    def card(self):
        """(title, subtitle, rows, footer) for the help card."""
        if self.stage == "intro":
            return ("Test HDMI-CEC", "JoshBox tries to switch your TV off, then to switch it to JoshBox.",
                    [("OK", "Start: JoshBox tries to switch the TV off"), ("Back", "Cancel")],
                    "Keep the TV remote handy")
        if self.stage == "listen":
            heard = ("Listening…" if self.heard is None else
                     f"Heard {self.heard} message{'s' if self.heard != 1 else ''} from the TV"
                     + ("" if self.heard else ": HDMI-CEC may be off in the TV's settings"))
            return ("Now switch the TV off and on with its own remote", heard,
                    [("OK", "Next: JoshBox tries to switch the TV off"), ("Back", "Stop the test")],
                    "Anynet+, Bravia Sync, SimpLink, EasyLink and VIERA Link are names for HDMI-CEC")
        if self.stage == "off":
            way = self.way_name
            return (f"Did the TV switch off? ({way})", "If it did, switch it back on with the TV remote first.",
                    [("OK", "Yes, it switched off"), ("Right", "No: try another way"),
                     ("Back", "Stop the test")], f"Way {len(WAYS) - len(self.ways) + 1} of {len(WAYS)}")
        if self.stage == "input_ready":
            return ("Now: switch the TV to another input", "Use the TV remote (for example TV or another HDMI).",
                    [("OK", "Done: JoshBox will ask the TV to come back"), ("Back", "Skip this part")],
                    "The TV will try each HDMI input in turn")
        if self.stage == "input":
            return (f"Did the TV come back to JoshBox? (as HDMI {self.physical[0]})", "",
                    [("OK", "Yes"), ("Right", "No: try the next input"), ("Back", "Stop the test")],
                    "Waiting for your answer")
        return ("HDMI-CEC test finished", self.result, [("Any button", "Close")], "")

    def key(self, key):
        """Returns True while the test stays open."""
        if self.stage == "finished":
            self.done = True
            return False
        if key == "back":
            return self.finish()
        if self.stage == "intro" and key == "ok":
            self.stage = "off"
            self.run("standby")
        elif self.stage == "off" and key == "ok":
            self.off_works = True
            self.stage = "input_ready"
        elif self.stage == "off" and key == "right":
            self.ways.pop(0)
            if not self.ways:
                self.stage = "input_ready"  # still worth knowing whether it can switch inputs
                self.device, self.logical, self.method, self.way_name = WAYS[0]
                return True
            self.device, self.logical, self.method, self.way_name = self.ways[0]
            self.run("standby")
        elif self.stage == "input_ready" and key == "ok":
            self.stage = "input"
            self.physical = self.inputs[0]
            self.run("on")
        elif self.stage == "input" and key == "ok":
            self.save(physical=True)
            return self.finish(found_input=True)
        elif self.stage == "input" and key == "right":
            self.inputs.pop(0)
            if not self.inputs:
                return self.finish()
            self.physical = self.inputs[0]
            self.run("on")
        return True

    def save(self, physical=False):
        changes = {"cec_device": self.device, "cec_logical": self.logical, "cec_method": self.method}
        if physical:
            changes["cec_physical"] = self.physical
        owner_settings.save(self.state_dir, **changes)

    def finish(self, found_input=False):
        if self.off_works and not found_input:
            self.save()
        elif found_input and not self.off_works:
            owner_settings.save(self.state_dir, cec_physical=self.physical)
        if self.off_works and found_input:
            self.result = f"TV off and on both work (HDMI {self.physical[0]}). Saved."
        elif self.off_works:
            self.result = "Switching the TV off works. Saved. Switching inputs did not."
        elif found_input:
            self.result = f"Switching the TV to JoshBox works (HDMI {self.physical[0]}); switching it off did not."
        elif self.heard == 0:
            self.result = ("JoshBox heard nothing from the TV. Turn on HDMI-CEC in the TV's settings "
                           "(Anynet+, Bravia Sync, SimpLink…) or try another HDMI cable or input.")
        else:
            self.result = "The TV did not respond to any way. The log has the details for Claude."
        self.stage = "finished"
        return True
