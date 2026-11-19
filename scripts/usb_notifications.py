#!/usr/bin/env python3

# This file is part of I38.

# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.

# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.

# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.

"""Announce USB hotplug events without claiming or configuring devices."""

import collections
import fcntl
import hashlib
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time


CONNECT_SOUND = (
    'play', '-q', '-r', '44100', '-c', '1', '-n',
    'synth', '0.65', 'triangle', '360:1190', 'tremolo', '14', '85',
    'fade', 'h', '0.01', '0.65', '0.1', 'gain', '-14',
)


def clean_name(value):
    if isinstance(value, bytes):
        value = value.decode('utf-8', errors='replace')
    value = value or ''
    value = ''.join(char if char.isprintable() else ' ' for char in value)
    return ' '.join(value.replace('_', ' ').split())[:160]


def read_attribute(device, name):
    try:
        return clean_name(device.attributes.get(name))
    except OSError:
        # Sysfs attributes can disappear before the removal event arrives.
        return ''


def device_name(device):
    model = (clean_name(device.properties.get('ID_MODEL_FROM_DATABASE'))
             or read_attribute(device, 'product')
             or clean_name(device.properties.get('ID_MODEL')))
    if not model:
        return 'USB device'
    vendor = (read_attribute(device, 'manufacturer')
              or clean_name(device.properties.get('ID_VENDOR_FROM_DATABASE'))
              or clean_name(device.properties.get('ID_VENDOR')))
    if vendor and vendor.casefold() not in model.casefold():
        return '{} {}'.format(vendor, model)[:160]
    return model


class UsbDevices:
    def __init__(self, devices):
        # Seed silently so devices already present are named when unplugged.
        self.names = {device.device_path: device_name(device)
                      for device in devices if self.is_usb_device(device)}
        self.removedPaths = collections.deque(maxlen=64)

    @staticmethod
    def is_usb_device(device):
        return (device.subsystem == 'usb'
                and device.device_type == 'usb_device')

    def handle_event(self, device):
        if not self.is_usb_device(device):
            return None
        action = device.action
        devicePath = device.device_path
        if action in ('add', 'change'):
            wasPresent = devicePath in self.names
            name = device_name(device)
            if name != 'USB device' or not wasPresent:
                self.names[devicePath] = name
            if action != 'add' or wasPresent:
                return None
            if devicePath in self.removedPaths:
                self.removedPaths.remove(devicePath)
            return action, '{} connected'.format(self.names[devicePath])
        if action == 'remove':
            if devicePath in self.removedPaths:
                return None
            name = self.names.pop(devicePath, None) or device_name(device)
            self.removedPaths.append(devicePath)
            return action, '{} disconnected'.format(name)
        return None


class Announcer:
    def __init__(self, stopEvent):
        self.stopEvent = stopEvent
        self.playCommand = shutil.which('play')
        self.speechCommand = shutil.which('spd-say')
        self.events = queue.Queue(maxsize=32)

    def enqueue(self, event):
        if event is None or self.stopEvent.is_set():
            return
        try:
            self.events.put_nowait(event)
        except queue.Full:
            # Prefer recent events during a burst, without blocking udev reads.
            try:
                self.events.get_nowait()
            except queue.Empty:
                pass
            self.events.put_nowait(event)

    def run_command(self, command, timeout):
        if self.stopEvent.is_set():
            return
        try:
            with subprocess.Popen(command, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL) as process:
                deadline = time.monotonic() + timeout
                while process.poll() is None:
                    if self.stopEvent.wait(0.05) or time.monotonic() >= deadline:
                        process.terminate()
                        try:
                            process.wait(timeout=1)
                        except subprocess.TimeoutExpired:
                            process.kill()
                        return
                if process.returncode:
                    print('USB notifications: {} exited with status {}'.format(
                        command[0], process.returncode), file=sys.stderr)
        except OSError as error:
            print('USB notifications: {}'.format(error), file=sys.stderr)

    def run(self):
        while not self.stopEvent.is_set():
            try:
                action, message = self.events.get(timeout=0.2)
            except queue.Empty:
                continue
            if self.playCommand:
                command = [self.playCommand] + list(CONNECT_SOUND[1:])
                if action == 'remove':
                    command.append('reverse')
                self.run_command(command, 5)
            if self.speechCommand:
                # Do not use -C: hotplug must not globally cancel other speech.
                self.run_command([self.speechCommand, '-P', 'important', '-w',
                                  '--', message], 15)


def acquire_lock():
    displayName = os.environ.get('DISPLAY', '')
    if not displayName:
        raise RuntimeError('an i3 X11 session is required (DISPLAY is unset)')
    runtimeDir = Path(os.environ.get('XDG_RUNTIME_DIR')
                      or Path.home() / '.cache' / 'i38')
    runtimeDir.mkdir(mode=0o700, parents=True, exist_ok=True)
    sessionId = hashlib.sha256(displayName.encode('utf-8')).hexdigest()[:16]
    lockPath = runtimeDir / ('i38-usb-{}.lock'.format(sessionId))
    descriptor = os.open(str(lockPath), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
                         0o600)
    lockFile = os.fdopen(descriptor, 'w')
    try:
        fcntl.flock(lockFile, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lockFile.close()
        return None
    # Leave the inode in place so concurrent launches cannot lock a new file.
    return lockFile


def main():
    try:
        import i3ipc
        import pyudev
    except ImportError as error:
        print('USB notifications require python-pyudev and python-i3ipc: {}'.format(
            error), file=sys.stderr)
        return 1

    try:
        lockFile = acquire_lock()
        if lockFile is None:
            return 0
        with lockFile:
            connection = i3ipc.Connection(auto_reconnect=True)
            stopEvent = threading.Event()
            announcer = Announcer(stopEvent)
            if not announcer.playCommand and not announcer.speechCommand:
                print('USB notifications require play or spd-say.', file=sys.stderr)
                return 1
            context = pyudev.Context()
            monitor = pyudev.Monitor.from_netlink(context)
            monitor.filter_by(subsystem='usb', device_type='usb_device')
            # Start buffering before enumeration to avoid losing a removal.
            monitor.start()
            devices = UsbDevices(context.list_devices(
                subsystem='usb', DEVTYPE='usb_device'))
            observer = pyudev.MonitorObserver(
                monitor, callback=lambda device: announcer.enqueue(
                    devices.handle_event(device)))
            worker = threading.Thread(target=announcer.run, daemon=True)

            def stop_listener(*unused):
                stopEvent.set()
                connection.main_quit()

            # Reconnect through i3 restarts; exit with the actual desktop session.
            connection.on('shutdown::exit', stop_listener)
            signal.signal(signal.SIGTERM, stop_listener)
            signal.signal(signal.SIGINT, stop_listener)
            try:
                observer.start()
                worker.start()
                connection.main()
            finally:
                stopEvent.set()
                observer.stop()
                if worker.is_alive():
                    worker.join(timeout=2)
        return 0
    except (OSError, RuntimeError) as error:
        print('USB notifications: {}'.format(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
