#!/usr/bin/env python3
"""Exercise real D-Bus discovery with private services and recorded output."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from gi.repository import Gio, GLib


rootPath = Path(__file__).resolve().parents[1]
helperPath = rootPath / 'scripts' / 'announce_i3.py'
spec = importlib.util.spec_from_file_location('announce_i3', str(helperPath))
announcements = importlib.util.module_from_spec(spec)
spec.loader.exec_module(announcements)
readerName = 'org.stormux.Cthulhu1.Service'


class DetectionTests(unittest.TestCase):
    def test_no_display_keeps_speech_without_querying_bus(self):
        with mock.patch.dict(os.environ, {'DISPLAY': ''}):
            with mock.patch.object(Gio, 'bus_get_sync') as connect:
                self.assertFalse(announcements.cthulhu_is_active())
                connect.assert_not_called()

    def test_unreadable_process_keeps_speech(self):
        connection = mock.Mock()
        connection.call_sync.side_effect = [GLib.Variant('(s)', (':1.23',)),
                                            GLib.Variant('(u)', (123,))]
        with mock.patch.dict(os.environ, {'DISPLAY': ':123'}):
            with mock.patch.object(Gio, 'bus_get_sync', return_value=connection):
                with mock.patch.object(Path, 'stat', side_effect=PermissionError):
                    self.assertFalse(announcements.cthulhu_is_active())

    def test_wrong_user_keeps_speech(self):
        connection = mock.Mock()
        connection.call_sync.side_effect = [GLib.Variant('(s)', (':1.23',)),
                                            GLib.Variant('(u)', (123,))]
        with mock.patch.dict(os.environ, {'DISPLAY': ':123'}):
            with mock.patch.object(Gio, 'bus_get_sync', return_value=connection):
                with mock.patch.object(Path, 'stat',
                                       return_value=mock.Mock(st_uid=os.getuid() + 1)):
                    self.assertFalse(announcements.cthulhu_is_active())


class PrivateBusTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='i38-announcements-')
        self.addCleanup(self.directory.cleanup)
        self.tempPath = Path(self.directory.name)
        self.recordPath = self.tempPath / 'commands.jsonl'
        self.environment = dict(os.environ, I38_TEST_RECORD=str(self.recordPath),
                                I38_TEST_WORKSPACE='2')
        self.environment['PATH'] = str(self.tempPath) + os.pathsep + os.environ['PATH']
        for command in ('spd-say', 'play', 'i3-msg'):
            stubPath = self.tempPath / command
            stubPath.write_text(
                '#!{python}\n'
                'import json, os, sys\n'
                'from pathlib import Path\n'
                'command = Path(sys.argv[0]).name\n'
                'if command == "i3-msg":\n'
                '    print(json.dumps([{{"focused": True, "name": '
                'os.environ["I38_TEST_WORKSPACE"]}}]))\n'
                'else:\n'
                '    with open(os.environ["I38_TEST_RECORD"], "a") as record:\n'
                '        record.write(json.dumps([command] + sys.argv[1:]) + "\\n")\n'
                .format(python=sys.executable))
            stubPath.chmod(0o755)
        self.connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def bus_call(self, method, name):
        return self.connection.call_sync(
            'org.freedesktop.DBus', '/org/freedesktop/DBus',
            'org.freedesktop.DBus', method, GLib.Variant('(s)', (name,)),
            None, Gio.DBusCallFlags.NONE, 500, None).unpack()[0]

    def own_name(self, name):
        reply = self.connection.call_sync(
            'org.freedesktop.DBus', '/org/freedesktop/DBus',
            'org.freedesktop.DBus', 'RequestName', GLib.Variant('(su)', (name, 4)),
            None, Gio.DBusCallFlags.NONE, 500, None).unpack()[0]
        self.assertEqual(reply, 1)
        self.addCleanup(self.bus_call, 'ReleaseName', name)

    def run_announcement(self, message='moved to workspace 2'):
        subprocess.run([sys.executable, '-B', str(helperPath), message],
                       env=self.environment, check=True, timeout=5)

    def commands(self):
        if not self.recordPath.exists():
            return []
        return [json.loads(line) for line in self.recordPath.read_text().splitlines()]

    def test_orca_and_no_reader_keep_speech(self):
        self.run_announcement()
        self.own_name('org.gnome.Orca.Service')
        message = '--rate=100 $(echo example); quoted "workspace"'
        self.run_announcement(message)
        self.assertEqual(self.commands(), [
            ['spd-say', '-P', 'important', '-Cw', '--', 'moved to workspace 2'],
            ['spd-say', '-P', 'important', '-Cw', '--', message]])

    def test_reader_switch_is_detected_each_time(self):
        self.own_name(readerName)
        self.run_announcement()
        self.assertEqual(self.commands(), [])
        self.bus_call('ReleaseName', readerName)
        self.run_announcement()
        self.assertEqual(len(self.commands()), 1)
        self.own_name(readerName)
        self.run_announcement()
        self.assertEqual(len(self.commands()), 1)

    def test_other_display_and_screen_keep_speech(self):
        self.own_name(readerName)
        self.environment['DISPLAY'] = ':987655'
        self.run_announcement()
        self.assertEqual(len(self.commands()), 1)
        self.environment['DISPLAY'] = ':987654.1'
        self.run_announcement()
        self.assertEqual(len(self.commands()), 2)
        self.environment['DISPLAY'] = ':987654.0'
        self.run_announcement()
        self.assertEqual(len(self.commands()), 2)

    def test_unavailable_bus_keeps_speech(self):
        self.environment['DBUS_SESSION_BUS_ADDRESS'] = 'unix:path=' + str(self.tempPath / 'absent')
        self.run_announcement()
        self.assertEqual(len(self.commands()), 1)

    def test_workspace_sounds_survive_speech_suppression(self):
        self.own_name(readerName)
        workspaceScript = rootPath / 'scripts' / 'announce_workspace.sh'
        for workspace in ('2', '11', 'Named workspace'):
            with self.subTest(workspace=workspace):
                self.environment['I38_TEST_WORKSPACE'] = workspace
                subprocess.run(['bash', str(workspaceScript)], env=self.environment,
                               check=True, timeout=5, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
        self.assertEqual([command[0] for command in self.commands()], ['play'] * 3)

    def test_orca_workspace_and_panel_keep_sounds_and_speech(self):
        self.own_name('org.gnome.Orca.Service')
        workspaceScript = rootPath / 'scripts' / 'announce_workspace.sh'
        for workspace, message in (('2', 'Workspace 2'), ('11', 'I38 panel'),
                                   ('Named workspace', 'Workspace Named workspace')):
            with self.subTest(workspace=workspace):
                self.environment['I38_TEST_WORKSPACE'] = workspace
                subprocess.run(['bash', str(workspaceScript)], env=self.environment,
                               check=True, timeout=5, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE)
                speech = [command for command in self.commands() if command[0] == 'spd-say']
                self.assertEqual(speech[-1][-1], message)
        self.assertEqual(sum(command[0] == 'play' for command in self.commands()), 3)


class PrivateBusIntegrationTests(unittest.TestCase):
    def test_private_bus_and_script_output(self):
        environment = dict(os.environ, DISPLAY=':987654', PYTHONDONTWRITEBYTECODE='1')
        subprocess.run(['dbus-run-session', '--', sys.executable, '-B',
                        str(Path(__file__).resolve()), '--private-bus'],
                       env=environment, check=True, timeout=30)


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([
        loader.loadTestsFromTestCase(DetectionTests),
        loader.loadTestsFromTestCase(PrivateBusIntegrationTests)])


if __name__ == '__main__':
    if '--private-bus' in sys.argv:
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(PrivateBusTests)
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        sys.exit(not result.wasSuccessful())
    unittest.main()
