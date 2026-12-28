import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


scriptPath = Path(__file__).resolve().parents[1] / 'scripts/game_controller.sh'


class GameControllerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.supplies = self.path / 'power_supply'
        self.supplies.mkdir()
        # The space checks that menu commands are quoted.
        self.script = self.path / 'my scripts' / 'game_controller.sh'
        self.script.parent.mkdir()
        self.script.write_text(scriptPath.read_text().replace('/sys/class/power_supply', str(self.supplies)))
        self.script.chmod(0o755)
        programs = self.path / 'bin'
        programs.mkdir()
        (programs / 'spd-say').write_text('#!/usr/bin/env bash\necho "${@: -1}"\n')
        (programs / 'spd-say').chmod(0o755)
        self.environment = dict(os.environ, PATH=str(programs) + os.pathsep + os.environ['PATH'],
                                XDG_STATE_HOME=str(self.path / 'state'))

    def battery(self, name, capacity, status='Discharging', product='', bus='0005', uniq='', **attributes):
        supply = self.supplies / name
        supply.mkdir(exist_ok=True)
        for attribute, value in dict(attributes, capacity=capacity, status=status).items():
            (supply / attribute).write_text(value + '\n')
        if product:
            (supply / 'device').mkdir()
            (supply / 'device/uevent').write_text('DRIVER=playstation\nHID_ID=' + bus + ':0000054C:0000' + product
                                                   + '\nHID_UNIQ=' + uniq + '\n')

    def run_script(self, *arguments):
        result = subprocess.run(['bash', str(self.script)] + list(arguments), stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, universal_newlines=True, env=self.environment, timeout=10)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return result.stdout.splitlines()

    def test_no_controller(self):
        self.battery('BAT0', '50')
        self.battery('hid-mouse-battery', '50', model_name='Wireless Mouse')
        self.assertEqual(self.run_script('--summary'), ['No game controller battery'])
        self.assertEqual(self.run_script('--menu'), ['No game controller connected'])
        self.assertEqual(self.run_script('-s'), ['Battery not found.'])

    def test_types(self):
        for name, product, expected, attributes in (
                ('steam-X1', '', 'Steam', {}),
                ('ps-controller-battery-aa', '09CC', 'PS4', {}),
                ('ps-controller-battery-aa', '0CE6', 'PS5', {}),
                ('sony_controller_battery_aa', '0268', 'PS3', {}),
                ('ps-controller-battery-aa', '', 'PlayStation', {}),
                ('nintendo_switch_controller_battery_1', '', 'Switch', {}),
                ('hid-aa:bb-battery', '', 'Xbox', {'model_name': 'Xbox Wireless Controller'})):
            with self.subTest(name=name, product=product):
                self.battery(name, '50', product=product, **attributes)
                self.assertEqual(self.run_script('--summary'), [expected + ' controller 50%'])
                shutil.rmtree(str(self.supplies / name))

    def test_choose_controller_for_panel(self):
        self.battery('ps-controller-battery-aa', '50', product='09CC')
        self.battery('steam-X1', '95', status='Charging')
        self.assertEqual(self.run_script('--summary'), ['PS4 controller 50%'])
        choices = [line.split('\t') for line in self.run_script('--menu')]
        self.assertEqual([label for label, command in choices],
                         ['PS4 controller 50%, shown in panel', 'Steam controller 95%, charging'])
        # The tray runs a choice this way.
        subprocess.run(['/bin/sh', '-c', choices[1][1]], env=self.environment, check=True, timeout=10)
        self.assertEqual(self.run_script('--summary'), ['Steam controller 95%, charging'])
        self.assertIn('shown in panel', self.run_script('--menu')[1])
        # The choice is kept while that controller is away.
        shutil.rmtree(str(self.supplies / 'steam-X1'))
        self.assertEqual(self.run_script('--summary'), ['PS4 controller 50%'])
        self.battery('steam-X1', '94')
        self.assertEqual(self.run_script('--summary'), ['Steam controller 94%'])

    def test_disconnect_bluetooth_controller(self):
        calls = self.path / 'calls'
        program = self.path / 'bin/bluetoothctl'
        program.write_text('#!/usr/bin/env bash\necho "$*" >> {}\n'
                           '[[ "$1" == "info" ]] && echo "	Connected: ${{STILL_CONNECTED:-no}}"\nexit 0\n'.format(calls))
        program.chmod(0o755)
        name = 'ps-controller-battery-aa:bb:cc:dd:ee:01'
        self.battery(name, '50', product='09CC', uniq='aa:bb:cc:dd:ee:01')
        self.battery('ps-controller-battery-wired', '60', product='0CE6', bus='0003', uniq='aa:bb:cc:dd:ee:02')
        self.battery('steam-X1', '95')
        choices = [line.split('\t') for line in self.run_script('--menu')]
        self.assertEqual([label for label, command in choices][3:], ['Disconnect PS4 controller'])
        for connected, code, message in (('no', 0, 'PS4 controller disconnected.\n'),
                                         ('yes', 1, 'Could not disconnect PS4 controller.\n')):
            result = subprocess.run(['/bin/sh', '-c', choices[3][1]], stdout=subprocess.PIPE, universal_newlines=True,
                                    env=dict(self.environment, STILL_CONNECTED=connected), timeout=10)
            self.assertEqual((result.returncode, result.stdout), (code, message))
        self.assertEqual(calls.read_text().splitlines(),
                         ['disconnect AA:BB:CC:DD:EE:01', 'info AA:BB:CC:DD:EE:01'] * 2)
        # A wired controller is never disconnected, even though it has an address.
        calls.unlink()
        result = subprocess.run(['bash', str(self.script), '--disconnect', 'ps-controller-battery-wired'],
                                stdout=subprocess.PIPE, env=self.environment, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertFalse(calls.exists())

    def test_controllers_of_one_kind_are_numbered(self):
        self.battery('steam-X1', '95')
        self.battery('steam-X2', '40')
        self.battery('steam-X3', '0', present='0')
        self.assertEqual(self.run_script('-s'), ['Steam controller 1 battery 95 percent, discharging. '
                                                 'Steam controller 2 battery 40 percent, discharging.'])

    def test_background_report(self):
        self.battery('steam-X1', '95')
        self.assertEqual(self.run_script(), ['Battery 95 percent.'])
        self.assertEqual(self.run_script(), [])
        self.battery('ps-controller-battery-aa', '9', product='09CC')
        for _ in range(2):  # a low battery is repeated
            self.assertEqual(self.run_script(), ['PS4 controller battery 9 percent.'])
        self.battery('ps-controller-battery-aa', '100', status='Full')
        self.assertEqual(self.run_script(), ['PS4 controller battery 100 percent, full.'])


if __name__ == '__main__':
    unittest.main()
