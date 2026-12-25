"""Checks for the applications menu, window list, and Wormhole settings. Run only on a private display:

I38_PRIVATE_MENU_TEST=1 dbus-run-session -- xvfb-run -a python3 -B tests/native_menu.py
"""

import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

if os.environ.get('I38_PRIVATE_MENU_TEST') != '1':
    raise SystemExit('Set I38_PRIVATE_MENU_TEST=1 and use a private display. This test types into windows.')
# Otherwise the private i3 tries to use the socket of the i3 this is run from.
os.environ.pop('I3SOCK', None)
scriptsPath = Path(__file__).resolve().parents[1] / 'scripts'


def key(*keys):
    for name in keys:
        subprocess.run(['xdotool', 'key', name], check=True)
        time.sleep(0.15)


def window_exists(title):
    return subprocess.run(['xdotool', 'search', '--onlyvisible', '--name', title],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def wait_for(condition, seconds=6):
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


def setUpModule():
    global i3Process
    i3Process = subprocess.Popen(['i3', '-c', '/dev/null'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)


def tearDownModule():
    i3Process.terminate()
    i3Process.wait()


class MenuTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.started = self.home / 'started'
        # A terminal that says so, then runs what it is given after -e, -x or --.
        terminal = self.home / 'bin/terminal'
        terminal.parent.mkdir()
        terminal.write_text('#!/bin/sh\necho terminal >> "$HOME/started"\n'
                            'case "$1" in -e|-x|--) shift ;; esac\nexec "$@"\n')
        terminal.chmod(0o755)
        for name in ('xdg-terminal-exec', 'kgx', 'gnome-terminal', 'mate-terminal', 'xfce4-terminal', 'xterm'):
            (terminal.parent / name).symlink_to(terminal)
        self.application('zeta', 'Zeta Tool', 'Zz-last;')
        self.application('quoted', 'Quoted Tool', 'Zz-last;', command='sh -c "echo quoted \'a  b\' >> $HOME/started" %U')
        self.application('console', 'Console Tool', 'Zz-last;', extra='Terminal=true\n')
        self.application('hidden', 'Hidden Tool', 'Zz-last;', extra='Hidden=true\n')
        self.process = None
        self.addCleanup(self.stop)

    def application(self, identifier, name, categories, command='', extra=''):
        path = self.home / '.local/share/applications' / (identifier + '.desktop')
        path.parent.mkdir(parents=True, exist_ok=True)
        launcher = self.home / 'bin' / identifier
        launcher.write_text('#!/bin/sh\necho {} >> "$HOME/started"\n'.format(identifier))
        launcher.chmod(0o755)
        command = command.replace('$HOME', str(self.home)) or str(launcher)
        path.write_text('[Desktop Entry]\nType=Application\nName={}\nExec={}\nCategories={}\n{}'.format(
            name, command, categories, extra))

    def open_menu(self):
        environment = dict(os.environ, HOME=str(self.home), PATH=str(self.home / 'bin') + os.pathsep + os.environ['PATH'])
        self.log = tempfile.TemporaryFile('w+')
        self.addCleanup(self.log.close)
        self.process = subprocess.Popen([sys.executable, '-B', str(scriptsPath / 'menu.py')], env=environment,
                                        stdout=self.log, stderr=self.log)
        self.assertTrue(wait_for(lambda: window_exists('^I38 Menu$')))
        time.sleep(0.4)

    def go_to_last_tab(self):
        # From the tab strip, End opens the last tab without opening those between.
        key('shift+Tab', 'End', 'Tab')

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait()

    def output(self):
        """What was started, once the menu has closed."""
        self.assertTrue(wait_for(lambda: self.process.poll() is not None), 'the menu did not close')
        wait_for(self.started.exists, 2)
        time.sleep(0.2)
        self.log.seek(0)
        self.assertNotIn('Traceback', self.log.read())
        return self.started.read_text().splitlines() if self.started.exists() else []

    def test_letters_on_the_last_tab(self):
        self.open_menu()
        self.go_to_last_tab()
        key('z', 'Return')
        self.assertEqual(self.output(), ['zeta'])

    def test_quoted_arguments(self):
        self.open_menu()
        self.go_to_last_tab()
        key('q', 'Return')
        self.assertEqual(self.output(), ['quoted a  b'])

    def test_terminal_program(self):
        self.open_menu()
        self.go_to_last_tab()
        key('c', 'Return')
        self.assertEqual(self.output(), ['terminal', 'console'])

    def test_hidden_program_is_not_listed(self):
        self.open_menu()
        self.go_to_last_tab()
        # The row after Console Tool would be Hidden Tool.
        key('c', 'Down', 'Return')
        self.assertEqual(self.output(), ['quoted a  b'])

    def test_search_from_another_tab(self):
        self.open_menu()
        key('Tab', 'slash')
        subprocess.run(['xdotool', 'type', '--delay', '60', 'zeta to'], check=True)
        time.sleep(0.4)
        key('Down', 'Return')
        self.assertEqual(self.output(), ['zeta'])

    def test_search_filters_the_list(self):
        self.open_menu()
        key('slash')
        subprocess.run(['xdotool', 'type', '--delay', '60', 'zeta to'], check=True)
        time.sleep(0.4)
        # Past the suggestions, search button, and tab strip. The only row left in the list is the match.
        key('Tab', 'Tab', 'Tab', 'Tab', 'Return')
        self.assertEqual(self.output(), ['zeta'])


class WormholeSettingsTests(unittest.TestCase):
    def test_download_folder_is_remembered(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': directory}):
            folder = os.path.join(directory, 'new folder')
            spec = importlib.util.spec_from_file_location('wormhole_gui', str(scriptsPath / 'wormhole.py'))
            wormhole = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(wormhole)
            window = wormhole.WormholeGUI()
            window.show_info = window.show_error = lambda message: None
            self.assertEqual(window.download_dir, wormhole.DEFAULT_DOWNLOAD_DIR)
            window.dir_entry.set_text(folder)
            window.on_save_settings(None)
            window.destroy()
            window = wormhole.WormholeGUI()
            self.assertEqual(window.download_dir, folder)
            self.assertEqual(window.dir_entry.get_text(), folder)
            window.destroy()
            Path(wormhole.SETTINGS_PATH).write_text('damaged')
            self.assertEqual(wormhole.load_download_dir(), wormhole.DEFAULT_DOWNLOAD_DIR)


if __name__ == '__main__':
    unittest.main()
