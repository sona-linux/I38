import importlib.util
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock


scriptPath = Path(__file__).resolve().parents[1] / 'scripts/i38-clipboard.py'
spec = importlib.util.spec_from_file_location('i38_clipboard', str(scriptPath))
clipboard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(clipboard)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        environment = mock.patch.dict(os.environ, {'XDG_DATA_HOME': self.directory.name})
        environment.start()
        self.addCleanup(environment.stop)

    def reload(self):
        history = clipboard.History()
        history.load()
        return history.items

    def add_items(self, *items):
        history = clipboard.History()
        for item in items:
            history.add(item)
        return history

    def test_round_trip_keeps_newest_first_without_duplicates(self):
        self.add_items('one', 'two\nlines', 'caf\u00e9', 'one')
        self.assertEqual(self.reload(), ['one', 'caf\u00e9', 'two\nlines'])

    def test_similar_text_is_a_separate_entry(self):
        self.add_items('pass', 'password')
        self.assertEqual(self.reload(), ['password', 'pass'])

    def test_remove_and_clear_reach_the_disk(self):
        history = self.add_items('one', 'two')
        self.assertTrue(history.remove('two'))
        self.assertEqual(self.reload(), ['one'])
        self.assertTrue(history.clear())
        self.assertEqual(self.reload(), [])

    def test_file_is_private(self):
        self.add_items('one')
        path = clipboard.history_path()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        path.chmod(0o644)
        self.reload()
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_damaged_entry_is_skipped(self):
        self.add_items('good')
        path = clipboard.history_path()
        path.write_bytes(b'2\n\xff\xfe\n' + path.read_bytes())
        self.assertEqual(self.reload(), ['good'])

    def test_failed_save_is_reported_and_keeps_the_old_file(self):
        history = self.add_items('one')
        with mock.patch.object(clipboard.os, 'replace', side_effect=OSError):
            self.assertFalse(history.clear())
        self.assertEqual(self.reload(), ['one'])
        self.assertEqual(os.listdir(str(clipboard.data_dir())), ['history'])


if __name__ == '__main__':
    unittest.main()
