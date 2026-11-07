#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Speak i3 feedback only when Cthulhu is not handling it on this display."""

import os
from pathlib import Path
import subprocess
import sys

from gi.repository import Gio, GLib


def display_screen(display):
    """An omitted X screen means screen zero; other screens have their own root."""
    host, separator, number = display.rpartition(':')
    if '.' not in number:
        number += '.0'
    return host + separator + number


def cthulhu_is_active():
    display = os.environ.get('DISPLAY', '')
    if not display:
        return False
    try:
        connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        # Query the bus daemon, never activate a screen reader or call speech.
        owner = connection.call_sync(
            'org.freedesktop.DBus', '/org/freedesktop/DBus',
            'org.freedesktop.DBus', 'GetNameOwner',
            GLib.Variant('(s)', ('org.stormux.Cthulhu1.Service',)),
            GLib.VariantType.new('(s)'), Gio.DBusCallFlags.NONE, 500, None
        ).unpack()[0]
        processId = connection.call_sync(
            'org.freedesktop.DBus', '/org/freedesktop/DBus',
            'org.freedesktop.DBus', 'GetConnectionUnixProcessID',
            GLib.Variant('(s)', (owner,)), GLib.VariantType.new('(u)'),
            Gio.DBusCallFlags.NONE, 500, None
        ).unpack()[0]
        processPath = Path('/proc') / str(processId)
        if processPath.stat().st_uid != os.getuid():
            return False
        for entry in (processPath / 'environ').read_bytes().split(b'\0'):
            if entry.startswith(b'DISPLAY='):
                readerDisplay = os.fsdecode(entry[len(b'DISPLAY='):])
                return display_screen(readerDisplay) == display_screen(display)
    except (GLib.Error, OSError):
        # Uncertain detection must preserve announcements for other readers.
        pass
    return False


def main():
    if len(sys.argv) < 2:
        return 0
    if cthulhu_is_active():
        return 0
    return subprocess.call(['spd-say', '-P', 'important', '-Cw', '--',
                            ' '.join(sys.argv[1:])])


if __name__ == '__main__':
    sys.exit(main())
