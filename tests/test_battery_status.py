import os
from pathlib import Path
import subprocess
import tempfile
import unittest


scriptPath = Path(__file__).resolve().parents[1] / 'scripts/battery_status.sh'


class BatterySummaryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.supplies = self.path / 'power_supply'
        self.supplies.mkdir()
        # Run a copy of the script that reads the fake supplies.
        self.script = self.path / 'battery_status.sh'
        self.script.write_text(scriptPath.read_text().replace('/sys/class/power_supply', str(self.supplies)))

    def supply(self, name, **attributes):
        (self.supplies / name).mkdir()
        for attribute, value in attributes.items():
            (self.supplies / name / attribute).write_text(value + '\n')

    def battery(self, status, capacity='50', name='BAT0', **attributes):
        self.supply(name, type='Battery', status=status, capacity=capacity, **attributes)

    def mains(self, online):
        self.supply('AC', type='Mains', online=online)

    def check(self, expected):
        result = subprocess.run(['bash', str(self.script), '--summary'], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, universal_newlines=True, timeout=10)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, expected + '\n', ''))

    def test_no_battery(self):
        self.check('On AC power')

    def test_no_battery_found_while_unplugged(self):
        self.mains('0')
        self.check('No battery information available.')

    def test_reports_without_battery(self):
        # Stand-ins for the speech and dialog programs print what they are given.
        programs = self.path / 'bin'
        programs.mkdir()
        for name, text in (('spd-say', 'echo "${@: -1}"'), ('yad', 'cat'), ('acpi', 'exit 1')):
            (programs / name).write_text('#!/usr/bin/env bash\n' + text + '\n')
            (programs / name).chmod(0o755)
        environment = dict(os.environ, PATH=str(programs) + os.pathsep + os.environ['PATH'])
        for arguments in ([], ['--detailed']):
            result = subprocess.run(['bash', str(self.script)] + arguments, stdout=subprocess.PIPE,
                                    universal_newlines=True, env=environment, timeout=10)
            self.assertIn('On AC power', result.stdout.splitlines())
            self.assertNotIn('No battery', result.stdout)

    def test_discharging(self):
        self.mains('0')
        self.battery('Discharging')
        self.check('Battery 50% discharging')

    def test_charging(self):
        self.mains('1')
        self.battery('Charging')
        self.check('Battery 50% charging')

    def test_full_on_ac(self):
        self.mains('1')
        self.battery('Full', '100')
        self.check('Battery full on AC power')

    def test_full_unplugged(self):
        self.mains('0')
        self.battery('Full', '100')
        self.check('Battery full')

    def test_charge_limit(self):
        self.mains('1')
        self.battery('Not charging', '80')
        self.check('Battery 80% not charging on AC power')

    def test_unknown_status(self):
        self.battery('Unknown', '80')
        self.check('Battery 80%')

    def test_usb_c_power(self):
        self.supply('ucsi', type='USB', online='1')
        self.battery('Unknown', '80')
        self.check('Battery 80% on AC power')

    def test_nothing_known(self):
        self.supply('BAT0', type='Battery')
        self.check('Battery status unknown')

    def test_two_batteries(self):
        self.mains('0')
        self.battery('Discharging')
        self.battery('Not charging', '80', name='BAT1')
        self.check('Battery 0: 50% discharging, Battery 1: 80% not charging')

    def test_device_and_absent_batteries_are_ignored(self):
        self.battery('Discharging', name='hidpp_battery_0', scope='Device')
        self.battery('Unknown', '0', name='BAT1', present='0')
        self.check('On AC power')


if __name__ == '__main__':
    unittest.main()
