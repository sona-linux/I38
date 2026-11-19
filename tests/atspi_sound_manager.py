#!/usr/bin/env python3
"""External accessibility client for the private Sound Manager test session."""

import os
from pathlib import Path
import subprocess
import sys
import time

import pulsectl
import pyatspi

if os.environ.get("I38_PRIVATE_SOUND_TEST") != "1" or not os.environ.get("PULSE_SERVER", "").startswith("unix:/tmp/i38-audio-"):
    raise SystemExit("This probe requires native_sound_manager.py's private server.")


def wait_for(predicate):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.05)
    raise AssertionError("The expected accessible UI did not appear")


def showing(obj):
    return obj.getState().contains(pyatspi.STATE_SHOWING)


def assert_tab_traversal(frame, count=8):
    def focused():
        return [(obj.getRoleName(), obj.name) for obj in pyatspi.findAllDescendants(
            frame, lambda obj: obj.getState().contains(pyatspi.STATE_FOCUSED))]
    sequence = [focused()]
    for key in ["Tab"] * count + ["shift+Tab"] * count:
        before = focused()
        subprocess.check_call(["xdotool", "key", "--clearmodifiers", key])
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline and focused() == before:
            time.sleep(0.02)
        after = focused()
        sequence.append(after)
        assert after and after != before, "Focus did not move after {}: {}".format(key, sequence)


def main():
    script = Path(__file__).resolve().parents[1] / "scripts/sound_manager.py"
    process = subprocess.Popen([sys.executable, "-B", str(script)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        desktop = pyatspi.Registry.getDesktop(0)
        app = wait_for(lambda: next((obj for obj in desktop if obj.get_process_id() == process.pid), None))
        frame = wait_for(lambda: pyatspi.findDescendant(app, lambda obj: obj.name == "I38 Sound Manager"))
        tabs = pyatspi.findAllDescendants(frame, lambda obj: obj.getRole() == pyatspi.ROLE_PAGE_TAB)
        assert [tab.name for tab in tabs] == ["Playback", "Recording", "Output devices", "Input devices",
                                            "Configuration", "Saved streams", "Server settings"]
        xid = subprocess.check_output(["xdotool", "search", "--name", "^I38 Sound Manager$"],
                                      universal_newlines=True).splitlines()[0]
        subprocess.check_call(["xdotool", "windowfocus", "--sync", xid])
        assert_tab_traversal(frame)
        subprocess.check_call(["xdotool", "key", "--clearmodifiers", "ctrl+Page_Down", "ctrl+Page_Down"])
        wait_for(lambda: tabs[2].getState().contains(pyatspi.STATE_SELECTED))
        volume = wait_for(lambda: pyatspi.findDescendant(frame, lambda obj:
            obj.getRole() == pyatspi.ROLE_SPIN_BUTTON and showing(obj) and obj.name == "Volume (percent)"))
        volume.queryValue().currentValue = 40
        applyButton = pyatspi.findDescendant(frame, lambda obj: obj.name == "Apply volume" and showing(obj))
        assert applyButton is not None
        assert applyButton.queryAction().doAction(0)
        try:
            status = wait_for(lambda: pyatspi.findDescendant(frame, lambda obj:
                obj.name == "Status" and "Volume applied" in obj.queryText().getText(0, -1)))
        except AssertionError:
            for obj in pyatspi.findAllDescendants(frame, lambda obj: obj.name.startswith("Status")):
                print("Accessible status:", obj.getRoleName(), repr(obj.name), repr(obj.queryText().getText(0, -1)), file=sys.stderr)
            raise
        assert status.getState().contains(pyatspi.STATE_FOCUSED)
        with pulsectl.Pulse("I38 private AT-SPI verification") as pulse:
            result = pulse.get_sink_by_name("example-output")
            assert abs(max(result.volume.values) - 0.4) < 0.0001
        # Real X11 keys through the private display exercise notebook shortcuts.
        subprocess.check_call(["xdotool", "key", "--clearmodifiers", "Tab", "shift+Tab", "ctrl+Page_Down"])
        wait_for(lambda: tabs[3].getState().contains(pyatspi.STATE_SELECTED))
        subprocess.check_call(["xdotool", "key", "--clearmodifiers", "ctrl+Page_Up"])
        wait_for(lambda: tabs[2].getState().contains(pyatspi.STATE_SELECTED))
        print("External AT-SPI labels, seven tabs, volume editing, Apply/result focus and X11 tab navigation passed.")
    finally:
        process.terminate()
        output, errors = process.communicate(timeout=5)
        if process.returncode not in (0, -15) or sys.exc_info()[0]:
            print(errors.decode("utf-8", "replace"), file=sys.stderr)


if __name__ == "__main__":
    main()
