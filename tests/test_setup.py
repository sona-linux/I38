import os
from pathlib import Path
import re
import shutil
import shlex
import subprocess
import sys
import tempfile
import unittest


repoPath = Path(__file__).resolve().parents[1]
# Programs that setup binds to keys. The tests run without them.
HIDDEN = {'brave', 'brave-origin', 'chromium', 'epiphany', 'firefox', 'google-chrome-stable', 'google-chrome-unstable',
          'microsoft-edge-stable', 'microsoft-edge-beta', 'microsoft-edge-dev', 'midori', 'seamonkey', 'vivaldi',
          'emacs', 'geany', 'gedit', 'kate', 'kwrite', 'l3afpad', 'leafpad', 'libreoffice', 'mousepad', 'pluma',
          'betterbird', 'evolution', 'thunderbird', 'i38lock', 'dialog', 'git', 'mate-terminal', 'python3'}
# Answers the PIN questions: a good PIN, then Cancel when asked to repeat it.
FAKE_DIALOG = '''#!/usr/bin/env bash
case "$*" in
    *"Re-enter"*) exit 1 ;;
    *"Select Keyboard Layout"*) exit 1 ;;
    *"Enter a 4-digit"*) echo 1234 ;;
    *"Screen lock method"*) echo pin ;;
    *--progressbox*) cat > /dev/null ;;
    *--menu*) while [[ "$1" != "--menu" ]]; do shift; done; echo "$6" ;;
    *--rangebox*) echo 5 ;;
esac
'''


@unittest.skipUnless(shutil.which('i3') and shutil.which('jq') and shutil.which('rsync') and shutil.which('yad'),
                     'needs the programs setup requires')
class SetupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.checkout = Path(directory.name) / 'I38'
        shutil.copytree(str(repoPath), str(cls.checkout), ignore=shutil.ignore_patterns(
            '.git', '__pycache__', 'I38_preferences.conf', 'slideshow_record_toggle.sh', 'report.md'))
        (cls.checkout / '.git').mkdir()
        cls.programs = Path(directory.name) / 'bin'
        cls.programs.mkdir()
        for folder in os.environ['PATH'].split(os.pathsep):
            if os.path.isdir(folder):
                for name in set(os.listdir(folder)) - HIDDEN:
                    if not (cls.programs / name).is_symlink():
                        (cls.programs / name).symlink_to(os.path.join(folder, name))
        for name, text in (('mate-terminal', '#!/bin/sh\n'), ('dialog', FAKE_DIALOG),
                           ('python3', '#!/bin/sh\nexec {} "$@"\n'.format(shlex.quote(sys.executable))),
                           ('git', '#!/bin/sh\necho "$*" >> "$HOME/git-calls"\n'
                                   'case "$1" in submodule) test ! -e "$HOME/submodule-failure" ;; esac\n')):
            (cls.programs / name).write_text(text)
            (cls.programs / name).chmod(0o755)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.i3 = self.home / '.config/i3'

    def run_setup(self, *arguments):
        environment = {'HOME': str(self.home), 'PATH': str(self.programs), 'LANG': 'C.UTF-8'}
        return subprocess.run(['bash', './i38.sh'] + list(arguments), cwd=str(self.checkout), env=environment,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              universal_newlines=True, timeout=30)

    def test_missing_programs_and_backup(self):
        (self.home / '.xinitrc').write_text('exec my-old-session\n')
        result = self.run_setup('-D')
        self.assertEqual(result.returncode, 0, result.stdout)
        config = (self.i3 / 'config').read_text()
        self.assertIsNone(re.search(r'\bexec\s*(--no-startup-id\s*)?(,|$)', config, re.MULTILINE))
        for name in ('text editor', 'email client', 'web browser'):
            self.assertIn('"No {} is set up.'.format(name), config)
        self.assertIn('exec xdg-open {}/I38.html'.format(self.i3), config)
        self.assertIn('bindsym --release Control+Mod1+Tab ', config)
        for name in ('sgtk-bar', 'ocrdesktop'):
            self.assertNotIn(name, config)
        check = subprocess.run(['i3', '-C', '-c', str(self.i3 / 'config')], stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, universal_newlines=True)
        self.assertEqual((check.returncode, re.findall('ERROR.*', check.stdout)), (0, []))

        backup, = self.home.glob('.xinitrc.*.bak')
        self.assertEqual(backup.read_text(), 'exec my-old-session\n')
        self.assertIn(str(backup), result.stdout)
        xinitrc = (self.home / '.xinitrc').read_text()
        self.assertTrue(xinitrc.startswith('#!/bin/sh\n'))
        self.assertTrue(xinitrc.endswith('\nexec i3\n'))
        # Running it again changes nothing, so there is nothing to save.
        self.assertEqual(self.run_setup('-D').returncode, 0)
        self.assertEqual(len(list(self.home.glob('.xinitrc.*.bak'))), 1)

    def test_help_and_bad_options_change_nothing(self):
        result = self.run_setup('-h')
        self.assertEqual(result.returncode, 0)
        self.assertIn('This help screen.', result.stdout)
        self.assertEqual(self.run_setup('-z').returncode, 1)
        for name in ('.config', '.xinitrc', '.xprofile', 'git-calls'):
            self.assertFalse((self.home / name).exists(), name)

    def test_cancelling_the_pin_leaves_no_lock(self):
        result = self.run_setup()
        self.assertEqual(result.returncode, 0, result.stdout[-2000:])
        self.assertNotIn('screenlock.sh', (self.i3 / 'config').read_text())
        self.assertNotIn('mode "screenlock"', (self.i3 / 'config').read_text())
        self.assertNotIn('Lock screen', (self.home / '.config/i38-tray/entries.toml').read_text())
        self.assertFalse((self.i3 / '.screenpin').exists())

    def test_failed_submodule_update_leaves_existing_install_intact(self):
        self.i3.mkdir(parents=True)
        (self.i3 / 'i38-version').write_text('previous-version\n')
        (self.i3 / 'config').write_text('# Previous configuration\n')
        (self.home / 'submodule-failure').touch()

        for mode in ('-u', '-d'):
            with self.subTest(mode=mode):
                result = self.run_setup(mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Could not update submodules', result.stdout)
                self.assertEqual((self.i3 / 'i38-version').read_text(), 'previous-version\n')
                self.assertEqual((self.i3 / 'config').read_text(), '# Previous configuration\n')
                self.assertFalse((self.i3 / 'scripts').exists())


if __name__ == '__main__':
    unittest.main()
