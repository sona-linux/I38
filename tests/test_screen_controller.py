import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest


scriptPath = Path(__file__).resolve().parents[1] / 'scripts/screen_controller.sh'

# Each screen is a file in $FAKE/screens holding its brightness. "stuck" ignores
# changes, "unknown" reports no brightness.
FAKE_XRANDR = '''#!/usr/bin/env bash
if [[ "$1" == "--output" ]]; then
    echo "$2 $4" >> "$FAKE/calls"
    [[ "$2" == *stuck* ]] || echo "$4" > "$FAKE/screens/$2"
    exit
fi
echo "Screen 0: minimum 8 x 8, current 1920 x 1080, maximum 32767 x 32767"
echo "OFF-1 disconnected (normal left inverted right x axis y axis)"
echo "OFF-2 connected (normal left inverted right x axis y axis)"
for path in "$FAKE"/screens/*; do
    [[ -e "$path" ]] || continue
    echo "${path##*/} connected primary 1920x1080+0+0 (0x1c5) normal (normal left) 800mm x 450mm"
    printf '\\tGamma:      1.0:1.0:1.0\\n'
    [[ "$path" == *unknown* ]] || printf '\\tBrightness: %s\\n' "$(< "$path")"
    echo "  1920x1080 (0x1c5) 148.500MHz +HSync +VSync *current +preferred"
done
'''
FAKE_XPROP = '''#!/usr/bin/env bash
case "$*" in
    *-set*) echo 1 > "$FAKE/wanted" ;;
    *-remove*) rm -f "$FAKE/wanted" ;;
    *) [[ -e "$FAKE/wanted" ]] && echo '_I38_SCREEN_CURTAIN(STRING) = "1"' || echo '_I38_SCREEN_CURTAIN:  not found.' ;;
esac
'''
FAKE_NOTIFY = '#!/usr/bin/env bash\necho "$*" >> "$FAKE/notices"\n'
FAKE_I3MSG = '#!/usr/bin/env bash\nexec sleep 30\n'


class ScreenTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        (self.path / 'screens').mkdir()
        (self.path / 'bin').mkdir()
        for name, text in (('xrandr', FAKE_XRANDR), ('xprop', FAKE_XPROP),
                           ('notify-send', FAKE_NOTIFY), ('i3-msg', FAKE_I3MSG)):
            program = self.path / 'bin' / name
            program.write_text(text)
            program.chmod(0o755)
        self.environment = dict(os.environ, FAKE=str(self.path), XDG_RUNTIME_DIR=str(self.path), DISPLAY=':test',
                                I38_CURTAIN_INTERVAL='1', PATH='{}:{}'.format(self.path / 'bin', os.environ['PATH']))
        self.addCleanup(self.stop_watcher)

    def stop_watcher(self):
        """End the watcher the way a user would, and wait until it has released its lock."""
        try:
            (self.path / 'wanted').unlink()
        except OSError:
            pass
        subprocess.run(['flock', '-w', '10', str(self.path / 'i38-screen-{}-_test.watch'.format(os.getuid())), 'true'],
                       check=True)

    def screens(self, **levels):
        for name, level in levels.items():
            (self.path / 'screens' / name.replace('_', '-')).write_text(level + '\n')

    def level(self, name):
        return (self.path / 'screens' / name).read_text().strip()

    def notices(self):
        try:
            return (self.path / 'notices').read_text().splitlines()
        except OSError:
            return []

    def run_script(self, *arguments):
        result = subprocess.run([str(scriptPath)] + list(arguments), env=self.environment, timeout=10,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True)
        return result.returncode, result.stdout.strip()

    def wait_for(self, predicate):
        deadline = time.monotonic() + 6
        while not predicate():
            if time.monotonic() > deadline:
                self.fail('Timed out')
            time.sleep(0.05)

    def test_status(self):
        for levels, text in (
                ({'HDMI_1': '1.0'}, 'Screen brightness 100 percent'),
                ({'DP_1': '1.0'}, 'Screen brightness 100 percent'),
                ({'HDMI_1': '0.50'}, 'Screen brightness: DP-1 100 percent, HDMI-1 50 percent'),
                ({'HDMI_1': '0.0'}, 'Warning: screen curtain covers 1 of 2 screens: DP-1 100 percent, HDMI-1 0 percent'),
                ({'DP_1': '0.0'}, 'Screen curtain active'),
                ({'DP_unknown': ''}, 'Warning: screen curtain covers 2 of 3 screens: '
                                     'DP-1 0 percent, DP-unknown unknown, HDMI-1 0 percent')):
            self.screens(**levels)
            self.assertEqual(self.run_script('status'), (0, text))

    def test_no_screens(self):
        self.assertEqual(self.run_script('status')[1], 'Could not read the screen state.')
        self.assertEqual(self.run_script('set', '0')[0], 1)

    def test_curtain_covers_every_screen_in_use_only(self):
        self.screens(HDMI_1='1.0', DP_1='1.0')
        self.assertEqual(self.run_script('set', '0'), (0, 'Screen curtain active'))
        calls = (self.path / 'calls').read_text().splitlines()
        self.assertEqual(calls[:2], ['DP-1 0.00', 'HDMI-1 0.00'])
        self.assertNotIn('OFF', ' '.join(calls))
        self.assertEqual(self.notices(), ['--hint=int:transient:1 Screen curtain active'])

    def test_partial_curtain_is_a_lasting_warning(self):
        self.screens(HDMI_1='1.0', DP_stuck='1.0')
        code, text = self.run_script('set', '0')
        self.assertEqual(code, 1)
        self.assertTrue(text.startswith('Warning: screen curtain covers 1 of 2 screens'))
        self.assertTrue(self.notices()[0].startswith('-u critical Warning'))

    def test_brightness_failure_is_reported(self):
        self.screens(HDMI_1='1.0', DP_stuck='1.0')
        code, text = self.run_script('set', '50')
        self.assertEqual(code, 1)
        self.assertIn('could not set every screen to 50 percent', text)

    def test_watcher_covers_new_and_restored_screens_until_turned_off(self):
        self.screens(HDMI_1='1.0')
        self.run_script('set', '0')
        self.screens(DP_1='1.0')
        self.wait_for(lambda: self.level('DP-1') == '0.00')
        self.wait_for(lambda: any('turned on again' in notice for notice in self.notices()))
        self.screens(HDMI_1='1.0')
        self.wait_for(lambda: self.level('HDMI-1') == '0.00')
        self.assertEqual(self.run_script('set', '75'), (0, 'Screen brightness 75 percent'))
        time.sleep(2.5)
        self.assertEqual((self.level('HDMI-1'), self.level('DP-1')), ('0.75', '0.75'))
        # Restoring twice in a row is only announced once.
        self.assertEqual(sum('turned on again' in notice for notice in self.notices()), 1)

    def test_invalid_levels(self):
        self.screens(HDMI_1='1.0')
        for level in ('', '-1', '101', '05', '5; true', 'x'):
            self.assertEqual(self.run_script('set', level)[0], 1)
        self.assertEqual(self.run_script()[0], 1)
        self.assertEqual(self.level('HDMI-1'), '1.0')


if __name__ == '__main__':
    unittest.main()
