import array
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import wave


scriptPath = Path(__file__).resolve().parents[1] / 'scripts/usb_notifications.py'
spec = importlib.util.spec_from_file_location('usb_notifications', str(scriptPath))
usb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(usb)


class VanishedAttributes:
    def get(self, name):
        raise OSError('Device has been removed')


class Device:
    def __init__(self, path='/usb1/1-1', action='add', properties=None,
                 attributes=None, deviceType='usb_device', subsystem='usb'):
        self.device_path = path
        self.action = action
        self.properties = properties or {}
        self.attributes = attributes if attributes is not None else {}
        self.device_type = deviceType
        self.subsystem = subsystem


class UsbDevicesTests(unittest.TestCase):
    def test_product_and_manufacturer_name(self):
        device = Device(attributes={'manufacturer': b'Example Devices',
                                    'product': b'Mechanical Keyboard'})
        self.assertEqual(usb.device_name(device),
                         'Example Devices Mechanical Keyboard')

    def test_database_name_and_udev_name(self):
        device = Device(properties={'ID_MODEL_FROM_DATABASE': 'Bolt Receiver',
                                    'ID_MODEL': 'USB_Receiver',
                                    'ID_VENDOR': 'Example_Devices'})
        self.assertEqual(usb.device_name(device), 'Example Devices Bolt Receiver')
        device.properties.pop('ID_MODEL_FROM_DATABASE')
        self.assertEqual(usb.device_name(device), 'Example Devices USB Receiver')

    def test_clean_names_and_no_duplicate_vendor(self):
        device = Device(attributes={'manufacturer': b'Example',
                                    'product': b'EXAMPLE\x00Keyboard\n\tPro'})
        self.assertEqual(usb.device_name(device), 'EXAMPLE Keyboard Pro')

    def test_startup_is_silent_and_removal_uses_cached_name(self):
        device = Device(attributes={'manufacturer': b'Example',
                                    'product': b'Keyboard'})
        devices = usb.UsbDevices([device])
        self.assertIsNone(devices.handle_event(device))
        removed = Device(action='remove', attributes=VanishedAttributes())
        self.assertEqual(devices.handle_event(removed),
                         ('remove', 'Example Keyboard disconnected'))

    def test_connect_then_sparse_disconnect_and_reconnect(self):
        devices = usb.UsbDevices([])
        device = Device(attributes={'product': b'Keyboard'})
        self.assertEqual(devices.handle_event(device),
                         ('add', 'Keyboard connected'))
        removed = Device(action='remove', attributes=VanishedAttributes())
        self.assertEqual(devices.handle_event(removed),
                         ('remove', 'Keyboard disconnected'))
        self.assertEqual(devices.handle_event(device),
                         ('add', 'Keyboard connected'))

    def test_unidentified_devices_get_generic_announcements(self):
        devices = usb.UsbDevices([])
        self.assertEqual(devices.handle_event(Device()),
                         ('add', 'USB device connected'))
        self.assertEqual(devices.handle_event(Device(action='remove')),
                         ('remove', 'USB device disconnected'))
        self.assertEqual(usb.device_name(Device(
            attributes={'manufacturer': b'Example'})), 'USB device')

    def test_uncached_removal_uses_event_properties_or_generic_name(self):
        devices = usb.UsbDevices([])
        device = Device(action='remove', attributes=VanishedAttributes(),
                        properties={'ID_MODEL': 'USB_Sound_Card'})
        self.assertEqual(devices.handle_event(device),
                         ('remove', 'USB Sound Card disconnected'))
        self.assertEqual(devices.handle_event(Device(
            path='/usb1/1-2', action='remove', attributes=VanishedAttributes())),
            ('remove', 'USB device disconnected'))

    def test_interfaces_other_subsystems_and_duplicate_events_are_silent(self):
        devices = usb.UsbDevices([])
        self.assertIsNone(devices.handle_event(Device(deviceType='usb_interface')))
        self.assertIsNone(devices.handle_event(Device(subsystem='input')))
        self.assertIsNotNone(devices.handle_event(Device()))
        self.assertIsNone(devices.handle_event(Device()))
        self.assertIsNotNone(devices.handle_event(Device(action='remove')))
        self.assertIsNone(devices.handle_event(Device(action='remove')))
        self.assertIsNone(devices.handle_event(Device(action='bind')))

    def test_same_model_on_different_ports_is_not_deduplicated(self):
        devices = usb.UsbDevices([])
        for path in ('/usb1/1-1', '/usb1/1-2'):
            self.assertEqual(devices.handle_event(Device(
                path=path, attributes={'product': b'Keyboard'})),
                ('add', 'Keyboard connected'))
        for path in ('/usb1/1-2', '/usb1/1-1'):
            self.assertEqual(devices.handle_event(Device(path=path, action='remove')),
                             ('remove', 'Keyboard disconnected'))

    def test_change_improves_cached_name_without_announcing(self):
        devices = usb.UsbDevices([Device()])
        self.assertIsNone(devices.handle_event(Device(
            action='change', properties={'ID_MODEL': 'Keyboard'})))
        self.assertIsNone(devices.handle_event(Device(action='change')))
        self.assertEqual(devices.handle_event(Device(action='remove')),
                         ('remove', 'Keyboard disconnected'))


class AnnouncerTests(unittest.TestCase):
    def make_announcer(self, play=True, speech=True):
        commands = {'play': '/example/play' if play else None,
                    'spd-say': '/example/spd-say' if speech else None}
        with mock.patch.object(usb.shutil, 'which', side_effect=commands.get):
            return usb.Announcer(threading.Event())

    def record_commands(self, announcer, expectedCount):
        commands = []

        def record(command, timeout):
            commands.append(command)
            if len(commands) == expectedCount:
                announcer.stopEvent.set()

        with mock.patch.object(announcer, 'run_command', side_effect=record):
            announcer.run()
        return commands

    def test_sound_then_speech_and_exact_reverse_without_global_cancel(self):
        announcer = self.make_announcer()
        # Device text must remain a single argument, even if it resembles code.
        name = '--rate=100 $(touch unexpected) Keyboard'
        announcer.enqueue(('add', name + ' connected'))
        announcer.enqueue(('remove', name + ' disconnected'))
        commands = self.record_commands(announcer, 4)
        expectedSound = ['-q', '-r', '44100', '-c', '1', '-n', 'synth', '0.65',
                         'triangle', '360:1190', 'tremolo', '14', '85', 'fade',
                         'h', '0.01', '0.65', '0.1', 'gain', '-14']
        self.assertEqual(commands[0], ['/example/play'] + expectedSound)
        self.assertEqual(commands[2], commands[0] + ['reverse'])
        for index, suffix in ((1, ' connected'), (3, ' disconnected')):
            self.assertEqual(commands[index], ['/example/spd-say', '-P',
                             'important', '-w', '--', name + suffix])

    def test_missing_output_does_not_disable_other_output(self):
        for play, speech in ((True, False), (False, True)):
            with self.subTest(play=play, speech=speech):
                announcer = self.make_announcer(play, speech)
                announcer.enqueue(('add', 'USB device connected'))
                commands = self.record_commands(announcer, 1)
                self.assertEqual(commands[0][0],
                                 '/example/play' if play else '/example/spd-say')

    def test_bursts_are_bounded_and_keep_recent_events(self):
        announcer = self.make_announcer()
        for number in range(100):
            announcer.enqueue(('add', str(number)))
        self.assertEqual(announcer.events.qsize(), 32)
        self.assertEqual(announcer.events.get_nowait(), ('add', '68'))

    def test_shutdown_terminates_a_stuck_output_process(self):
        announcer = self.make_announcer()
        timer = threading.Timer(0.1, announcer.stopEvent.set)
        startTime = time.monotonic()
        timer.start()
        try:
            announcer.run_command([sys.executable, '-c',
                                   'import time; time.sleep(60)'], 5)
        finally:
            timer.cancel()
            timer.join()
        self.assertLess(time.monotonic() - startTime, 2)

    def test_output_timeout_does_not_stall_following_events(self):
        announcer = self.make_announcer()
        startTime = time.monotonic()
        announcer.run_command([sys.executable, '-c',
                               'import time; time.sleep(60)'], 0.1)
        self.assertLess(time.monotonic() - startTime, 2)
        self.assertFalse(announcer.stopEvent.is_set())


class SessionTests(unittest.TestCase):
    def test_singleton_is_per_display_and_releases_on_close(self):
        with tempfile.TemporaryDirectory() as runtimeDir:
            with mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': runtimeDir,
                                              'DISPLAY': ':99'}):
                lockFile = usb.acquire_lock()
                self.assertIsNotNone(lockFile)
                try:
                    self.assertIsNone(usb.acquire_lock())
                    with mock.patch.dict(os.environ, {'DISPLAY': ':100'}):
                        with usb.acquire_lock():
                            pass
                finally:
                    lockFile.close()
                with usb.acquire_lock():
                    pass

    @unittest.skipUnless(shutil.which('sox'), 'SoX is not installed')
    def test_rendered_disconnect_is_the_exact_reverse(self):
        with tempfile.TemporaryDirectory() as outputDir:
            rendered = []
            for suffix in ([], ['reverse']):
                outputPath = Path(outputDir) / ('%d.wav' % len(rendered))
                command = ['sox', '-D', '-r', '44100', '-c', '1', '-n',
                           '-b', '16', str(outputPath)] + list(usb.CONNECT_SOUND[7:])
                result = subprocess.run(command + suffix, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, b'')
                with wave.open(str(outputPath), 'rb') as audio:
                    self.assertEqual(audio.getnchannels(), 1)
                    self.assertEqual(audio.getframerate(), 44100)
                    self.assertAlmostEqual(audio.getnframes() / 44100, 0.65,
                                           delta=1 / 44100)
                    samples = array.array('h', audio.readframes(audio.getnframes()))
                self.assertGreater(max(abs(sample) for sample in samples), 1000)
                self.assertLess(max(abs(sample) for sample in samples), 7000)
                rendered.append(samples.tolist())
            self.assertEqual(rendered[1], rendered[0][::-1])


if __name__ == '__main__':
    unittest.main()
