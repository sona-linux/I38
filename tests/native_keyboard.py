"""Keyboard checks for notes, the run dialog, and the password manager. Run only on a private display:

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
passmanager = load('passmanager')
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


# Like the real pass, --clip leaves xclip running with the caller's output open.
FAKE_PASS = '''#!/usr/bin/env bash
echo "$*" >> "$HOME/calls"
case "$1 $2" in
    "show --clip") [[ "$3" == "broken" ]] && { echo "no key" >&2; exit 1; }
        echo -n "secret of $3" | xclip -selection clipboard ;;
    show*) printf 'secret\nuser: Username\n' ;;
esac
'''


class PasswordManagerTests(WindowCase):
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        for name in ('web/github', 'web/gitlab', 'mail/work/office', 'bank', 'broken'):
            path = self.home / '.password-store' / (name + '.gpg')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        (self.home / 'bin').mkdir()
        (self.home / 'bin/pass').write_text(FAKE_PASS)
        (self.home / 'bin/pass').chmod(0o755)
        environment = mock.patch.dict(os.environ, {
            'HOME': str(self.home), 'PATH': str(self.home / 'bin') + os.pathsep + os.environ['PATH']})
        environment.start()
        self.addCleanup(environment.stop)
        self.errors, self.deleted = [], []
        with mock.patch.object(passmanager.PassManager, 'play_sound_effect'):
            self.window = passmanager.PassManager()
        self.window.play_sound_effect = lambda *arguments: None
        self.window.show_error = self.errors.append
        self.window.delete_password = self.deleted.append
        self.addCleanup(self.window.destroy)
        self.wait_active(self.window)

    def shown(self, view):
        """Every row that is visible with its folders expanded."""
        rows = []
        view.get_model().foreach(lambda model, path, row: rows.append(model.get_value(row, 1)))
        return rows

    def select(self, view, name):
        view.expand_all()
        paths = {}
        view.get_model().foreach(lambda model, path, row: paths.update({model.get_value(row, 1): path.copy()}))
        view.grab_focus()
        view.set_cursor(paths[name])
        pump()

    def clipboard(self):
        return Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).wait_for_text()

    def test_slash_and_delete_edit_text(self):
        window = self.window
        self.select(window.organizeTreeView, 'bank')
        for page, entry in ((0, window.searchEntry), (1, window.manualNameEntry), (2, window.newPathEntry)):
            window.notebook.set_current_page(page)
            entry.grab_focus()
            type_text('xweb/git')
            key('Home', 'Delete')
            self.assertEqual(entry.get_text(), 'web/git')
            self.assertIs(window.get_focus(), entry)
        self.assertEqual(self.deleted, [])

    def test_slash_goes_to_the_search_box_of_the_tab(self):
        window = self.window
        self.select(window.passwordTreeView, 'bank')
        key('slash')
        self.assertIs(window.get_focus(), window.searchEntry)
        window.notebook.set_current_page(2)
        self.select(window.organizeTreeView, 'bank')
        key('slash')
        self.assertIs(window.get_focus(), window.organizeSearchEntry)
        window.notebook.set_current_page(1)
        window.manualNameEntry.grab_focus()
        key('ctrl+f')
        self.assertIs(window.get_focus(), window.searchEntry)
        self.assertEqual(window.searchEntry.get_text(), '')

    def test_delete_uses_the_focused_list(self):
        window = self.window
        window.notebook.set_current_page(2)
        self.select(window.organizeTreeView, 'bank')
        window.notebook.set_current_page(0)
        self.select(window.passwordTreeView, 'web/github')
        key('Delete')
        self.assertEqual(self.deleted, ['web/github'])
        window.copyButton.grab_focus()
        key('Delete')
        self.assertEqual(self.deleted, ['web/github'])
        window.notebook.set_current_page(2)
        window.organizeTreeView.grab_focus()
        key('Delete')
        self.assertEqual(self.deleted, ['web/github', 'bank'])

    def test_search_finds_passwords_in_folders(self):
        window = self.window
        window.searchEntry.grab_focus()
        type_text('github')
        self.assertEqual(self.shown(window.passwordTreeView), ['web', 'web/github'])
        key('ctrl+a')
        type_text('OFFICE')
        self.assertEqual(self.shown(window.passwordTreeView), ['mail', 'mail/work', 'mail/work/office'])
        # The other tab's list is filtered too, so its search box says so.
        self.assertEqual(window.organizeSearchEntry.get_text(), 'OFFICE')
        window.notebook.set_current_page(2)
        key('Escape')
        self.assertEqual(window.organizeSearchEntry.get_text(), '')
        self.assertIn('bank', self.shown(window.organizeTreeView))

    def test_copy(self):
        window = self.window
        self.select(window.passwordTreeView, 'web/github')
        started = time.monotonic()
        key('ctrl+c')
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(self.clipboard(), 'secret of web/github')
        window.searchEntry.grab_focus()
        type_text('git')
        key('ctrl+a', 'ctrl+c')
        self.assertEqual(self.clipboard(), 'git')
        key('Escape')
        self.select(window.passwordTreeView, 'broken')
        key('ctrl+c')
        self.assertEqual(self.errors, ['Copy failed: no key\n'])

    def test_edit_dialog_labels_and_tab(self):
        window = self.window
        found = {}

        def inspect():
            dialogs = [dialog for dialog in Gtk.Window.list_toplevels()
                       if isinstance(dialog, Gtk.Dialog) and dialog.get_visible()]
            if not dialogs or not dialogs[0].is_active():
                return True
            for child in dialogs[0].get_content_area().get_children():
                if isinstance(child, Gtk.Label):
                    found[child.get_text()] = type(child.get_mnemonic_widget())
                if isinstance(child, Gtk.ScrolledWindow):
                    found['traps Tab'] = child.get_child().get_accepts_tab()
            dialogs[0].response(Gtk.ResponseType.CANCEL)
            return False

        passmanager.GLib.timeout_add(100, inspect)
        window.edit_password('bank')
        self.assertEqual(found, {'Password:': Gtk.Entry, 'Metadata:': Gtk.TextView, 'traps Tab': False})

    def test_lists_are_filled_after_git_setup(self):
        subprocess.run(['git', 'init', '-q', str(self.home / '.password-store')], check=True)
        self.window.isGitRepo = True
        self.window.rebuild_ui_with_git()
        self.assertIsNotNone(self.window.passwordTreeView.get_model())
        self.assertIn('web/github', self.shown(self.window.passwordTreeView))

    def test_missing_pass_ends_the_program(self):
        passmanager.GLib.timeout_add(100, self.answer_error)
        with mock.patch.object(passmanager.shutil, 'which', return_value=None):
            with self.assertRaises(SystemExit):
                passmanager.PassManager()

    def press_in_dialog(self, keys, action):
        """Run an action, and press keys in the question it asks. Returns the question."""
        questions = []

        def answer():
            for dialog in Gtk.Window.list_toplevels():
                if isinstance(dialog, Gtk.MessageDialog) and dialog.get_visible() and dialog.is_active():
                    questions.append(dialog.get_property('text'))
                    subprocess.Popen(['xdotool', 'key'] + keys.split())
                    return False
            return True

        timer = passmanager.GLib.timeout_add(100, answer)
        action()
        if not questions:
            passmanager.GLib.source_remove(timer)
        return ''.join(questions)

    def pass_calls(self):
        path = self.home / 'calls'
        calls = path.read_text().splitlines() if path.exists() else []
        path.write_text('')
        return calls

    def test_adding_asks_before_replacing(self):
        window = self.window
        window.notebook.set_current_page(1)

        def save(name, keys):
            window.manualNameEntry.set_text(name)
            window.manualPasswordEntry.set_text('new')
            window.manualConfirmEntry.set_text('new')
            return self.press_in_dialog(keys, lambda: window.on_save_clicked(None))

        question = 'web/github already exists. Replace it?'
        for keys in ('Return', 'Escape'):
            self.assertEqual(save('web/github', keys), question)
            self.assertEqual(self.pass_calls(), [])
            self.assertEqual(window.manualNameEntry.get_text(), 'web/github')
        self.assertEqual(save('web/github', 'alt+y'), question)
        self.assertEqual(self.pass_calls(), ['insert --multiline --force web/github'])
        # A new name, including one that matches a folder, is saved without a question.
        for name in ('web/new', 'web'):
            self.assertEqual(save(name, 'Return'), '')
            self.assertEqual(self.pass_calls(), ['insert --multiline --force ' + name])

        window.generateRadio.set_active(True)
        window.generateNameEntry.set_text('bank')
        self.assertEqual(self.press_in_dialog('Return', lambda: window.on_save_clicked(None)),
                         'bank already exists. Replace it?')
        self.assertEqual(self.pass_calls(), [])

    def test_moving_and_copying_ask_before_replacing(self):
        window = self.window
        window.notebook.set_current_page(2)
        (self.home / '.password-store/web/bank.gpg').touch()

        def execute(newPath, keys):
            self.select(window.organizeTreeView, 'bank')
            window.newPathEntry.set_text(newPath)
            return self.press_in_dialog(keys, lambda: window.on_execute_clicked(None))

        for radio, command in ((window.moveRadio, 'mv'), (window.copyRadio, 'cp')):
            radio.set_active(True)
            self.assertEqual(execute('web/gitlab', 'Return'), 'web/gitlab already exists. Replace it?')
            self.assertEqual(self.pass_calls(), [])
            self.assertEqual(window.newPathEntry.get_text(), 'web/gitlab')
            # pass puts the entry inside a folder, so web means web/bank.
            for newPath in ('web', 'web/'):
                self.assertEqual(execute(newPath, 'Return'), 'web/bank already exists. Replace it?')
            self.assertEqual(self.pass_calls(), [])
            self.assertEqual(execute('web/gitlab', 'alt+y'), 'web/gitlab already exists. Replace it?')
            self.assertEqual(self.pass_calls(), [command + ' --force bank web/gitlab'])
            self.assertEqual(execute('mail', 'Return'), '')
            self.assertEqual(self.pass_calls(), [command + ' --force bank mail'])

    def test_editing_saves_without_a_question(self):
        self.assertEqual(self.press_in_dialog(
            'Return', lambda: self.window.save_manual_password('bank', 'new', '')), '')
        self.assertEqual(self.pass_calls(), ['insert --multiline --force bank'])

    def answer_error(self):
        for dialog in Gtk.Window.list_toplevels():
            if isinstance(dialog, Gtk.MessageDialog) and dialog.get_visible():
                dialog.response(Gtk.ResponseType.OK)
                return False
        return True


if __name__ == '__main__':
    unittest.main()
