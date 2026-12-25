"""Keyboard checks for notes and the run dialog. Run only on a private display:

I38_PRIVATE_KEYBOARD_TEST=1 dbus-run-session -- xvfb-run -a python3 -B tests/native_keyboard.py
"""

import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest import mock

if os.environ.get('I38_PRIVATE_KEYBOARD_TEST') != '1':
    raise SystemExit('Set I38_PRIVATE_KEYBOARD_TEST=1 and use a private display. This test types into windows.')
# Otherwise the private i3 tries to use the socket of the i3 this is run from.
os.environ.pop('I3SOCK', None)


def load(name):
    path = Path(__file__).resolve().parents[1] / 'scripts' / (name + '.py')
    spec = importlib.util.spec_from_file_location(name, str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


notes = load('notes')
run_dialog = load('run_dialog')
Gdk, Gtk = run_dialog.Gdk, run_dialog.Gtk


def pump(seconds=0.12):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while Gtk.events_pending():
            Gtk.main_iteration()
        time.sleep(0.005)


def key(*keys):
    for name in keys:
        subprocess.run(['xdotool', 'key', name], check=True)
        pump()


def type_text(text):
    subprocess.run(['xdotool', 'type', text], check=True)
    pump(0.2)


def setUpModule():
    global i3Process
    i3Process = subprocess.Popen(['i3', '-c', '/dev/null'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pump(1)


def tearDownModule():
    i3Process.terminate()
    i3Process.wait(timeout=5)


class WindowCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        environment = mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': directory.name, 'XDG_STATE_HOME': directory.name,
                                                   'XDG_DATA_HOME': directory.name})
        environment.start()
        self.addCleanup(environment.stop)

    def wait_active(self, window):
        deadline = time.monotonic() + 4
        while not window.is_active():
            if time.monotonic() > deadline:
                self.fail('The window did not get focus')
            pump(0.05)


class NotesTests(WindowCase):
    @classmethod
    def setUpClass(cls):
        # GTK allows one copy of an application in a process, so the tests share it.
        cls.directory = tempfile.TemporaryDirectory()
        with mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': cls.directory.name}):
            cls.app = notes.JotApp()
        cls.app.register(None)
        cls.app.activate()
        cls.window = cls.app.window

    @classmethod
    def tearDownClass(cls):
        cls.window.destroy()
        cls.app.conn.close()
        cls.directory.cleanup()

    def setUp(self):
        self.quits = []
        self.app.quit = lambda: self.quits.append(True)
        self.app.confirmDelete = 1
        self.wait_active(self.window)
        self.app.conn.execute('DELETE FROM notes')
        self.app.newNoteEntry.set_text('')
        for text in ('one', 'two', 'three'):
            self.app.add_new_note(text)
        self.app.newNoteEntry.grab_focus()
        pump()

    def texts(self):
        return [row[1] for row in self.app.notesStore]

    def select(self, index):
        self.app.notesView.grab_focus()
        self.app.notesView.set_cursor(index)
        pump()

    def answer(self, name):
        """Press a key in the next dialog."""
        dialogs = [window for window in Gtk.Window.list_toplevels()
                   if isinstance(window, Gtk.Dialog) and window.get_visible()]
        if not dialogs or not dialogs[0].is_active():
            return True
        self.dialogKeys(name)
        return False

    def dialogKeys(self, name):
        subprocess.Popen(['xdotool', 'key'] + name.split())

    def test_typing_and_editing_text(self):
        entry = self.app.newNoteEntry
        type_text('milk and lemons')
        self.assertEqual(entry.get_text(), 'milk and lemons')
        key('Home', 'Delete')
        self.assertEqual(entry.get_text(), 'ilk and lemons')
        self.assertEqual(self.texts(), ['one', 'two', 'three'])
        self.assertFalse(any(row[2] for row in self.app.notesStore))

    def test_copy_in_the_entry_copies_its_text(self):
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        self.select(0)
        self.app.newNoteEntry.grab_focus()
        type_text('typed')
        key('ctrl+a', 'ctrl+c')
        self.assertEqual(clipboard.wait_for_text(), 'typed')
        self.select(1)
        key('ctrl+c')
        self.assertEqual(clipboard.wait_for_text(), 'two')

    def test_list_keys(self):
        self.select(1)
        key('l')
        self.assertEqual([row[2] for row in self.app.notesStore], [False, True, False])
        key('l')
        self.assertFalse(any(row[2] for row in self.app.notesStore))
        self.app.confirmDelete = 0
        key('Delete')
        self.assertEqual(self.texts(), ['one', 'three'])
        key('Delete')
        self.assertEqual(self.texts(), ['one'])

    def test_escape_cancels_an_edit_without_quitting(self):
        self.select(0)
        notes.GLib.timeout_add(100, self.answer, 'l Escape')
        subprocess.run(['xdotool', 'key', 'Return'], check=True)
        pump(1.2)
        self.assertEqual(self.quits, [])
        self.assertEqual(self.texts(), ['one', 'two', 'three'])
        self.wait_active(self.window)
        key('Escape')
        self.assertEqual(self.quits, [True])

    def test_edit_dialog_accepts_every_letter_and_tab_moves_on(self):
        self.select(0)
        # Tab must leave the text for the lock check box; space then checks it.
        notes.GLib.timeout_add(100, self.answer, 'l i l Tab space alt+s')
        subprocess.run(['xdotool', 'key', 'Return'], check=True)
        pump(1.2)
        for window in Gtk.Window.list_toplevels():
            if isinstance(window, Gtk.Dialog) and window.get_visible():
                window.response(Gtk.ResponseType.OK)
                pump()
        self.assertEqual(self.texts()[0], 'onelil')
        self.assertTrue(self.app.notesStore[0][2])


class RunDialogTests(WindowCase):
    def setUp(self):
        super().setUp()
        commands = mock.patch.object(run_dialog, 'path_commands', return_value=['alpha', 'alphabet', 'beta'])
        commands.start()
        self.addCleanup(commands.stop)
        applications = mock.patch.object(run_dialog.Gio.AppInfo, 'get_all', return_value=[])
        applications.start()
        self.addCleanup(applications.stop)
        sound = mock.patch.object(run_dialog, 'play_result_sound')
        sound.start()
        self.addCleanup(sound.stop)
        self.window = run_dialog.RunDialog()
        self.launched = []
        self.window.launch_raw = self.launched.append
        self.window.show_all()
        self.addCleanup(self.close)
        self.wait_active(self.window)
        pump()

    def close(self):
        self.window.disconnect_by_func(Gtk.main_quit)
        self.window.destroy()
        pump()

    def focus(self):
        focus = self.window.get_focus()
        return {self.window.entry: 'entry', self.window.view: 'list'}.get(focus) or focus.get_label()

    def test_tab_reaches_everything_both_ways(self):
        for typed in ('', 'alph'):
            with self.subTest(typed):
                self.window.entry.set_text(typed)
                self.window.entry.grab_focus()
                seen = []
                for name in ('Tab', 'Tab', 'Tab', 'Tab', 'shift+Tab', 'shift+Tab', 'shift+Tab', 'shift+Tab'):
                    key(name)
                    seen.append(self.focus())
                self.assertEqual(seen, ['list', '_Cancel', '_Open', 'entry', '_Open', '_Cancel', 'list', 'entry'])
                self.assertEqual(self.window.entry.get_text(), typed)

    def test_arrows_then_tab_insert_the_suggestion(self):
        type_text('alph')
        key('Down', 'Down', 'Tab')
        self.assertEqual((self.focus(), self.window.entry.get_text()), ('entry', 'alphabet'))
        type_text(' -x')
        self.assertEqual(self.window.entry.get_text(), 'alphabet -x')
        key('Tab', 'Tab')
        self.assertEqual(self.focus(), '_Cancel')

    def test_open_button_runs_what_was_typed(self):
        type_text('alph')
        key('Tab', 'Tab', 'Tab', 'Return')
        self.assertEqual(self.launched, ['alph'])

    def test_enter_after_passing_through_the_list_runs_what_was_typed(self):
        type_text('alph')
        key('Tab', 'shift+Tab', 'Return')
        self.assertEqual(self.launched, ['alph'])

    def test_enter_on_a_suggestion_opens_it(self):
        type_text('alph')
        key('Down', 'Down', 'Return')
        self.assertEqual(self.launched, ['alphabet'])


if __name__ == '__main__':
    unittest.main()
