"""Clipboard history window checks. Run only on a private display:

I38_PRIVATE_CLIPBOARD_TEST=1 dbus-run-session -- xvfb-run -a python3 -B tests/native_clipboard.py
"""

import os
import subprocess
import tempfile
import time
import unittest

if os.environ.get('I38_PRIVATE_CLIPBOARD_TEST') != '1':
    raise SystemExit('Set I38_PRIVATE_CLIPBOARD_TEST=1 and use a private display. This test changes the clipboard.')
# Otherwise the private i3 tries to use the socket of the i3 this is run from.
os.environ.pop('I3SOCK', None)

from test_clipboard import HistoryTests, clipboard

Gdk = clipboard.Gdk
GLib = clipboard.GLib
Gtk = clipboard.Gtk


def pump(seconds=0.2):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while Gtk.events_pending():
            Gtk.main_iteration()
        time.sleep(0.01)


def setUpModule():
    # The window hides when it loses focus, so it needs a real window manager.
    global i3Process, i3Directory
    i3Directory = tempfile.TemporaryDirectory()
    configPath = os.path.join(i3Directory.name, 'config')
    with open(configPath, 'w') as config:
        config.write('font pango:monospace 8\n')
    i3Process = subprocess.Popen(['i3', '-c', configPath],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pump(1)
    if i3Process.poll() is not None:
        raise RuntimeError('i3 did not start on the private display.')


def tearDownModule():
    i3Process.terminate()
    i3Process.wait(timeout=5)
    i3Directory.cleanup()


def copy(text, selection='clipboard'):
    # xclip keeps the selection in another process, as a real application does.
    subprocess.run(['xclip', '-selection', selection], input=text.encode('utf-8'),
                   stdout=subprocess.DEVNULL, check=True)
    pump()


class WindowTests(unittest.TestCase):
    setUpBase = HistoryTests.setUp
    reload = HistoryTests.reload

    def setUp(self):
        self.setUpBase()
        copy('')
        self.history = clipboard.History()
        self.watcher = clipboard.ClipboardWatcher(self.history)
        self.popup = clipboard.ClipboardPopup(self.history, self.watcher)
        self.addCleanup(self.popup.window.destroy)
        for item in ('three', 'two', 'one'):
            copy(item)
        self.popup.show()
        pump()

    def key(self, value, state=0):
        window = self.popup.window
        event = Gdk.Event.new(Gdk.EventType.KEY_PRESS)
        event.window = window.get_window()
        event.keyval = value
        event.state = Gdk.ModifierType(state)
        found, keys = Gdk.Keymap.get_default().get_entries_for_keyval(value)
        if found and keys:
            event.hardware_keycode = keys[0].keycode
        event.set_device(Gdk.Display.get_default().get_default_seat().get_keyboard())
        Gtk.main_do_event(event)
        pump(0.05)

    def selected(self):
        model, row = self.popup.selection.get_selected()
        return model[row][4] if row is not None else None

    def answer(self, response):
        """Answer the next dialog and record what it offered."""
        seen = {}

        def respond():
            dialog = next((window for window in Gtk.Window.list_toplevels()
                           if isinstance(window, Gtk.MessageDialog) and window.get_visible()), None)
            if dialog is None:
                return True
            default = dialog.get_widget_for_response(Gtk.ResponseType.NO)
            seen['noFocused'] = dialog.get_focus() is default
            seen['popupVisible'] = self.popup.window.get_visible()
            seen['details'] = dialog.get_property('secondary-text')
            dialog.response(response)
            return False

        GLib.timeout_add(150, respond)
        return seen

    def test_selected_text_is_not_recorded(self):
        copy('only selected', 'primary')
        self.assertEqual(self.history.items, ['one', 'two', 'three'])

    def test_delete_removes_the_entry_and_moves_to_the_next(self):
        self.key(Gdk.KEY_Down)
        self.assertEqual(self.selected(), 'two')
        self.key(Gdk.KEY_Delete)
        self.assertEqual(self.reload(), ['one', 'three'])
        self.assertEqual(self.selected(), 'three')
        self.assertIs(self.popup.window.get_focus(), self.popup.treeview)
        self.assertEqual(self.watcher.current_text(), 'one')

    def test_delete_in_the_search_box_edits_text(self):
        entry = self.popup.search_entry
        entry.set_text('one')
        entry.grab_focus()
        entry.set_position(0)
        self.key(Gdk.KEY_Delete)
        self.assertEqual(entry.get_text(), 'ne')
        self.assertEqual(len(self.history.items), 3)

    def test_removed_text_leaves_the_clipboard_and_stays_gone(self):
        self.popup.remove_button.clicked()
        pump()
        self.assertFalse(self.watcher.current_text())
        self.assertEqual(self.reload(), ['two', 'three'])
        clipboard.ClipboardWatcher(self.history)
        self.assertEqual(self.history.items, ['two', 'three'])

    def test_removing_a_search_result(self):
        self.popup.search_entry.set_text('two')
        self.popup.remove_button.clicked()
        pump()
        self.assertEqual(self.history.items, ['one', 'three'])
        self.assertIs(self.popup.window.get_focus(), self.popup.search_entry)
        self.assertFalse(self.popup.remove_button.get_sensitive())
        self.assertTrue(self.popup.clear_button.get_sensitive())

    def test_declining_clear_keeps_everything(self):
        seen = self.answer(Gtk.ResponseType.NO)
        self.popup.clear_button.clicked()
        pump()
        self.assertEqual(seen, {'noFocused': True, 'popupVisible': True,
                                'details': 'This removes all 3 entries and cannot be undone.'})
        self.assertEqual(self.reload(), ['one', 'two', 'three'])
        self.assertTrue(self.popup.window.get_visible())

    def test_accepting_clear_empties_history_and_clipboard(self):
        self.answer(Gtk.ResponseType.YES)
        self.popup.clear_button.clicked()
        pump()
        self.assertEqual(self.reload(), [])
        self.assertFalse(self.watcher.current_text())
        self.assertFalse(self.popup.window.get_visible())

    def test_tab_reaches_every_control_both_ways(self):
        popup = self.popup
        order = [popup.search_entry, popup.remove_button, popup.clear_button, popup.treeview]
        for widget in order:
            self.key(Gdk.KEY_Tab)
            self.assertIs(popup.window.get_focus(), widget)
        for widget in (popup.clear_button, popup.remove_button, popup.search_entry, popup.treeview):
            self.key(Gdk.KEY_ISO_Left_Tab, Gdk.ModifierType.SHIFT_MASK)
            self.assertIs(popup.window.get_focus(), widget)

    def test_escape_closes_from_a_button(self):
        self.popup.clear_button.grab_focus()
        self.key(Gdk.KEY_Escape)
        self.assertFalse(self.popup.window.get_visible())


if __name__ == '__main__':
    unittest.main()
