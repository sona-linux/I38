"""Weather settings checks with a fake network. Run only on a private display:

I38_PRIVATE_WEATHER_TEST=1 dbus-run-session -- xvfb-run -a python3 -B tests/native_weather.py
"""

import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

if os.environ.get('I38_PRIVATE_WEATHER_TEST') != '1':
    raise SystemExit('Set I38_PRIVATE_WEATHER_TEST=1 and use a private display. This test types into windows.')
# Otherwise the private i3 tries to use the socket of the i3 this is run from.
os.environ.pop('I3SOCK', None)

scriptPath = Path(__file__).resolve().parents[1] / 'scripts/weather.sh'
FAKE_CURL = '''#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$HOME/calls"
[[ -e "$HOME/offline" ]] && exit 6
for argument; do [[ "$argument" == http*" "* ]] && exit 3; done
if [[ "$*" == *open-meteo* && "$I38_TEST_HOLD_FORECAST" == 1 ]]; then
    touch "$HOME/forecast-started"
    until [[ -e "$HOME/forecast-release" ]]; do sleep 0.02; done
fi
case "$*" in
    *Nowhere*) echo '[]' ;;
    *nominatim*) echo '[{"lat":"40.71","lon":"-74.00","display_name":"New York, United States"}]' ;;
    *ipinfo*) echo '{"city":"Detected","region":"State","loc":"5.5,6.5"}' ;;
    *open-meteo*) echo '{"current":{"temperature_2m":10,"relative_humidity_2m":50,"weather_code":0,"wind_speed_10m":10},"daily":{"time":["2026-12-24","2026-12-25","2026-12-26"],"temperature_2m_min":[1,2,3],"temperature_2m_max":[4,5,6],"weather_code":[0,1,2]}}' ;;
esac
'''


class WeatherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.i3 = subprocess.Popen(['i3', '-c', '/dev/null'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)

    @classmethod
    def tearDownClass(cls):
        cls.i3.terminate()
        cls.i3.wait(timeout=5)

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        (self.home / 'bin').mkdir()
        for name, text in (('curl', FAKE_CURL), ('play', '#!/bin/sh\n'), ('notify-send', '#!/bin/sh\n')):
            (self.home / 'bin' / name).write_text(text)
            (self.home / 'bin' / name).chmod(0o755)
        self.config = self.home / 'stormux/I38/weather.conf'
        self.config.parent.mkdir(parents=True)
        self.environment = dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.home),
                                PATH='{}:{}'.format(self.home / 'bin', os.environ['PATH']))

    def configure(self, city='Oldtown'):
        self.config.write_text('city={}\nlatitude=1\nlongitude=2\ntempUnit=F\nupdateInterval=30\n'.format(city))

    def setting(self, name):
        script = 'source "$1"; echo "${!2}"'
        return subprocess.check_output(['bash', '-c', script, 'bash', str(self.config), name],
                                       universal_newlines=True).strip()

    def summary(self):
        return subprocess.check_output([str(scriptPath), '--summary'], env=self.environment,
                                       universal_newlines=True).strip()

    def key(self, *keys):
        subprocess.run(['xdotool', 'key'] + list(keys), check=True)
        time.sleep(0.15)

    def wait_window(self, title):
        deadline = time.monotonic() + 8
        name = None
        while time.monotonic() < deadline:
            name = subprocess.run(['xdotool', 'getactivewindow', 'getwindowname'], stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, universal_newlines=True).stdout.strip()
            if name == title:
                time.sleep(0.3)
                return
            time.sleep(0.05)
        self.fail('Expected {!r}, found {!r}'.format(title, name))

    def open_settings(self):
        process = subprocess.Popen([str(scriptPath)], env=self.environment, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)

        def close():
            self.key('Escape')
            process.wait(timeout=5)

        self.addCleanup(close)
        self.wait_window('I38 Weather Monitor')
        self.key('Tab', 'Return')
        self.wait_window('I38 Weather Settings')

    def type_location(self, text):
        self.key('ctrl+a')
        if text:
            subprocess.run(['xdotool', 'type', text], check=True)
        else:
            self.key('BackSpace')

    def test_location_with_spaces(self):
        self.configure()
        self.open_settings()
        self.type_location('New York, NY')
        self.key('Return')
        self.wait_window('I38 Weather Monitor')
        self.assertEqual((self.setting('city'), self.setting('latitude'), self.setting('longitude')),
                         ('New York, NY', '40.71', '-74.00'))
        self.assertEqual(self.summary(), '50 degrees and clear sky in New York, NY')

    def test_background_forecast_cannot_replace_new_settings(self):
        self.configure()
        environment = dict(self.environment, I38_TEST_HOLD_FORECAST='1')
        summary = subprocess.Popen([str(scriptPath), '--summary'], env=environment,
                                   stdout=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 5
            while not (self.home / 'forecast-started').exists():
                self.assertLess(time.monotonic(), deadline, 'Forecast request did not start')
                time.sleep(0.02)
            self.open_settings()
            self.type_location('New York, NY')
            self.key('Tab', 'Down', 'Tab', 'Up', 'Tab', 'Tab', 'Return')
            self.wait_window('I38 Weather Monitor')
        finally:
            (self.home / 'forecast-release').touch()
            output, _ = summary.communicate(timeout=5)

        self.assertEqual(summary.returncode, 0)
        self.assertEqual((self.setting('city'), self.setting('tempUnit'), self.setting('updateInterval')),
                         ('New York, NY', 'C', '35'))
        self.assertEqual(output.strip(), '10 degrees and clear sky in New York, NY')

    def test_unknown_location_returns_to_settings_and_keeps_the_old_one(self):
        self.configure()
        self.open_settings()
        self.type_location('Nowhere <b> & more')
        self.key('Return')
        self.wait_window('Location Error')
        self.key('Return')
        self.wait_window('I38 Weather Settings')
        self.assertEqual((self.setting('city'), self.setting('latitude')), ('Oldtown', '1'))
        self.key('Escape')
        self.wait_window('I38 Weather Monitor')

    def test_unit_and_interval(self):
        self.configure()
        self.open_settings()
        self.key('Tab', 'Down', 'Tab', 'Up', 'Tab', 'Tab', 'Return')
        self.wait_window('I38 Weather Monitor')
        self.assertEqual((self.setting('tempUnit'), self.setting('updateInterval')), ('C', '35'))
        self.assertEqual(self.summary(), '10 degrees and clear sky in Oldtown')

    def test_blank_location_is_detected(self):
        self.configure()
        self.open_settings()
        self.type_location('')
        self.key('Return')
        self.wait_window('I38 Weather Monitor')
        self.assertEqual(self.setting('city'), 'Detected, State')

    def test_offline_detection_saves_nothing_and_retries(self):
        (self.home / 'offline').touch()
        self.assertEqual(self.summary(), 'Weather location not set.')
        self.assertFalse(self.config.exists())
        (self.home / 'offline').unlink()
        self.assertEqual(self.summary(), '50 degrees and clear sky in Detected, State')


if __name__ == '__main__':
    unittest.main()
