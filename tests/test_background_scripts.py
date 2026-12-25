import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest


scriptsPath = Path(__file__).resolve().parents[1] / 'scripts'


class ScriptCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        (self.path / 'bin').mkdir()
        self.environment = dict(os.environ, HOME=str(self.path), XDG_RUNTIME_DIR=str(self.path), FAKE=str(self.path),
                                PATH=str(self.path / 'bin') + os.pathsep + os.environ['PATH'])
        self.environment.pop('XDG_STATE_HOME', None)
        self.processes = []
        self.addCleanup(self.stop_all)

    def program(self, name, text):
        path = self.path / 'bin' / name
        path.write_text('#!/usr/bin/env bash\n' + text + '\n')
        path.chmod(0o755)

    def start(self, name):
        process = subprocess.Popen(['bash', str(scriptsPath / name)], env=self.environment, start_new_session=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.processes.append(process)
        return process

    def stop_all(self):
        """Stop the scripts and the programs they started."""
        for process in self.processes:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        self.processes = []

    def forget(self, *names):
        for name in names:
            if (self.path / name).exists():
                (self.path / name).unlink()

    def wait_for_check(self, process):
        """Wait until the script has done its work and sleeps, or ends."""
        deadline = time.time() + 10
        while process.poll() is None and not (self.path / 'checked').exists() and time.time() < deadline:
            time.sleep(0.02)


class BatteryAlertTests(ScriptCase):
    def alert(self, *batteries):
        self.forget('spoken', 'checked')
        self.program('acpi', '\n'.join('echo "Battery {}: {}"'.format(index, battery)
                                       for index, battery in enumerate(batteries)))
        self.program('play', 'exit 0')
        self.program('spd-say', 'echo "$*" >> "$FAKE/spoken"')
        self.program('sleep', 'touch "$FAKE/checked"; exec /bin/sleep "$@"')
        self.wait_for_check(self.start('battery_alert.sh'))
        self.stop_all()
        spoken = self.path / 'spoken'
        return spoken.read_text().strip() if spoken.exists() else ''

    def test_levels(self):
        for capacity, spoken in ((16, False), (15, True), (10, True), (6, True), (5, True), (4, True), (0, True)):
            expected = '-P important Battery {} percent.'.format(capacity) if spoken else ''
            self.assertEqual(self.alert('Discharging, {}%, 00:20:00 remaining'.format(capacity)), expected)
        self.assertEqual(self.alert('Charging, 5%, 00:20:00 until charged'), '')

    def test_several_batteries(self):
        self.assertEqual(self.alert('Discharging, 4%, 00:20:00 remaining', 'Not charging, 90%'), '')
        self.assertEqual(self.alert('Not charging, 6%', 'Discharging, 4%, 00:20:00 remaining'),
                         '-P important Battery 5 percent.')
        # An empty battery slot must not halve the charge.
        self.assertEqual(self.alert('Unknown, 0%, rate information unavailable',
                                    'Discharging, 20%, 01:00:00 remaining'), '')

    def test_only_one_copy_runs(self):
        self.program('acpi', 'echo "Battery 0: Full, 100%"')
        first = self.start('battery_alert.sh')
        time.sleep(0.5)
        self.assertEqual(self.start('battery_alert.sh').wait(timeout=5), 0)
        self.assertIsNone(first.poll())
        # Killing the script alone leaves its sleep behind, which must not keep the lock.
        first.kill()
        first.wait()
        again = self.start('battery_alert.sh')
        time.sleep(0.5)
        self.assertIsNone(again.poll())


@unittest.skipUnless(shutil.which('git'), 'needs git')
class UpdateCheckTests(ScriptCase):
    def setUp(self):
        super().setUp()
        self.environment.update(I38_UPDATE_INITIAL_DELAY='0', I38_UPDATE_REMOTE_URL=str(self.path / 'remote'),
                                I38_VERSION_FILE=str(self.path / 'version'), GIT_CONFIG_GLOBAL=os.devnull,
                                GIT_AUTHOR_NAME='Username', GIT_AUTHOR_EMAIL='user@example.com',
                                GIT_COMMITTER_NAME='Username', GIT_COMMITTER_EMAIL='user@example.com')
        self.commits = 0
        self.program('notify-send', 'echo "$*" >> "$FAKE/notices"')
        self.program('sleep', '[[ "$1" == 0 ]] || touch "$FAKE/checked"; exec /bin/sleep "$@"')
        self.git('init', '-q', '-b', 'master', str(self.path / 'remote'), folder='.')
        self.old = self.commit('remote')
        self.git('branch', 'testing')
        self.newMaster = self.commit('remote')

    def git(self, *arguments, folder='remote'):
        return subprocess.check_output(['git'] + list(arguments), cwd=str(self.path / folder),
                                       env=self.environment, universal_newlines=True).strip()

    def commit(self, folder):
        # A different message each time, because equal commits made in the same second have the same id.
        self.commits += 1
        self.git('commit', '-q', '--allow-empty', '-m', 'Change {}'.format(self.commits), folder=folder)
        return self.git('rev-parse', 'HEAD', folder=folder)

    def notified(self, *version):
        self.forget('notices', 'checked', '.local/state/I38/update-check-notified')
        (self.path / 'version').write_text('\n'.join(version) + '\n')
        self.wait_for_check(self.start('i38-update-check.sh'))
        self.stop_all()
        return (self.path / 'notices').exists()

    def test_compares_with_the_installed_branch(self):
        self.assertFalse(self.notified(self.old, 'testing', ''))
        self.assertTrue(self.notified(self.old, 'master', ''))
        self.assertFalse(self.notified(self.newMaster, 'master', ''))
        # Version files from before branches were recorded, and a detached checkout.
        self.assertTrue(self.notified(self.old))
        self.assertTrue(self.notified(self.old, '', ''))

    def test_unpushed_commits_are_not_an_update(self):
        self.git('clone', '-q', str(self.path / 'remote'), str(self.path / 'checkout'), folder='.')
        ahead = self.commit('checkout')
        self.assertFalse(self.notified(ahead, 'master', str(self.path / 'checkout')))
        self.commit('remote')
        self.assertTrue(self.notified(ahead, 'master', str(self.path / 'checkout')))


if __name__ == '__main__':
    unittest.main()
