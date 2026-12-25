import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import time
import unittest


scriptPath = Path(__file__).resolve().parents[1] / 'scripts/slideshow_record_toggle.sh'
realFfmpeg = shutil.which('ffmpeg')

# PulseAudio inputs become test tones. Everything else goes to the real ffmpeg.
FAKE_FFMPEG = '''#!/usr/bin/env bash
arguments=()
while [[ $# -gt 0 ]]; do
    if [[ "$1" == "-f" && "$2" == "pulse" ]]; then
        [[ -n "${NO_AUDIO:-}" ]] && exit 1
        arguments+=(-re -f lavfi -i sine=440:r=48000)
        shift 4
    else
        [[ "$1" == "libx264" && -n "${NO_VIDEO:-}" ]] && exit 1
        arguments+=("$1")
        shift
    fi
done
exec "$REAL_FFMPEG" "${arguments[@]}"
'''
FAKE_PACTL = '''#!/usr/bin/env bash
case "$1" in
    info) echo "Server Name: PulseAudio (on PipeWire)" ;;
    get-default-sink) echo "sink" ;;
    get-default-source) echo "microphone" ;;
esac
'''
# Text dialogs are logged, and stay open while $FAKE/hold exists.
FAKE_YAD = '''#!/usr/bin/env bash
if [[ "$1" == "--progress" ]]; then
    cat > /dev/null
    exit
fi
cat >> "$FAKE/dialogs"
while [[ -e "$FAKE/hold" ]]; do sleep 0.1; done
exit 252
'''


@unittest.skipUnless(realFfmpeg and shutil.which('ffprobe'), 'needs ffmpeg')
class RecordTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.home = self.path / 'home folder'
        self.runtime = self.path / 'runtime'
        for folder in (self.home, self.runtime, self.path / 'bin'):
            folder.mkdir()
        for name, text in (('ffmpeg', FAKE_FFMPEG), ('pactl', FAKE_PACTL), ('yad', FAKE_YAD),
                           ('spd-say', '#!/bin/sh\nexit 1\n'), ('play', '#!/bin/sh\nexit 1\n'),
                           ('sox', '#!/bin/sh\nexit 0\n')):
            program = self.path / 'bin' / name
            program.write_text(text)
            program.chmod(0o755)
        self.environment = dict(os.environ, HOME=str(self.home), XDG_RUNTIME_DIR=str(self.runtime),
                                FAKE=str(self.path), REAL_FFMPEG=realFfmpeg,
                                PATH=str(self.path / 'bin') + os.pathsep + os.environ['PATH'])
        self.environment.pop('XDG_CACHE_HOME', None)
        self.addCleanup(self.kill_recorder)

    def meta(self):
        folder = self.runtime if 'XDG_RUNTIME_DIR' in self.environment else self.home / '.cache/i38'
        return folder / 'i38SlideshowRecord.meta'

    def recorder_pid(self):
        return int(self.meta().read_text().split('recordPid=')[1].split()[0])

    def kill_recorder(self):
        if self.meta().exists():
            try:
                os.kill(self.recorder_pid(), signal.SIGKILL)
            except ProcessLookupError:
                pass

    def press(self, **environment):
        # Output goes nowhere: the recorder outlives the script and would hold a pipe open.
        return subprocess.run(['bash', str(scriptPath)], env=dict(self.environment, **environment),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60).returncode

    def dialogs(self):
        path = self.path / 'dialogs'
        return path.read_text() if path.exists() else ''

    def videos(self, pattern):
        return list((self.home / 'Videos').glob(pattern))

    def check_video(self):
        video, = self.videos('*.mkv')
        self.assertIn('Video created and saved to: {}'.format(video), self.dialogs())
        output = subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-show_format',
                                          '-of', 'json', str(video)])
        information = json.loads(output.decode())
        streams = {stream['codec_type']: stream for stream in information['streams']}
        self.assertEqual(streams['audio']['sample_rate'], '48000')
        self.assertIn('video', streams)
        self.assertGreater(float(information['format']['duration']), 1)
        self.assertEqual(self.videos('*.ogg'), [])
        self.assertFalse(self.meta().exists())

    # Speech and tones fail in every test, so this also covers those failures.
    def test_record_and_convert(self):
        self.assertEqual(self.press(), 0)
        time.sleep(2)
        self.assertEqual(self.press(), 0)
        self.check_video()
        self.assertNotIn('stopped early', self.dialogs())

    def test_without_runtime_folder(self):
        del self.environment['XDG_RUNTIME_DIR']
        self.assertEqual(self.press(), 0)
        time.sleep(2)
        self.assertEqual(self.press(), 0)
        self.check_video()

    def test_recorder_cannot_start(self):
        self.assertEqual(self.press(NO_AUDIO='1'), 1)
        self.assertIn('Recording could not start', self.dialogs())
        self.assertFalse(self.meta().exists())
        self.assertEqual(self.videos('*'), [])

    def test_recorder_dies(self):
        self.press()
        time.sleep(4)
        os.kill(self.recorder_pid(), signal.SIGKILL)
        self.assertEqual(self.press(), 0)
        self.assertIn('stopped early', self.dialogs())
        self.check_video()

    def test_reused_pid_is_left_alone(self):
        self.press()
        time.sleep(3)
        os.kill(self.recorder_pid(), signal.SIGKILL)
        other = subprocess.Popen(['sleep', '60'])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        lines = self.meta().read_text().splitlines()
        self.meta().write_text('\n'.join(['recordPid={}'.format(other.pid)] + lines[1:]) + '\n')
        self.press()
        self.assertIsNone(other.poll())
        self.assertIn('stopped early', self.dialogs())

    def test_failed_conversion_keeps_audio(self):
        self.press()
        time.sleep(1)
        self.press(NO_VIDEO='1')
        audio, = self.videos('*')
        self.assertEqual(audio.suffix, '.ogg')
        self.assertIn('Audio kept at: {}'.format(audio), self.dialogs())

    def test_key_works_while_dialog_is_open(self):
        self.press()
        time.sleep(1)
        (self.path / 'hold').touch()
        script = subprocess.Popen(['bash', str(scriptPath)], env=self.environment,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(script.wait)
        self.addCleanup((self.path / 'hold').unlink)
        deadline = time.time() + 30
        while 'Video created' not in self.dialogs() and time.time() < deadline:
            time.sleep(0.1)
        self.assertIsNone(script.poll())
        self.assertEqual(self.press(), 0)
        self.assertTrue(self.meta().exists())

    def test_killed_script_does_not_keep_lock(self):
        script = subprocess.Popen(['bash', str(scriptPath)], env=self.environment,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1)  # In the countdown.
        self.assertEqual(self.press(), 0)
        self.assertFalse(self.meta().exists())  # Locked, so nothing started.
        script.kill()
        script.wait()
        time.sleep(1.5)  # The countdown's last sleep ends.
        self.assertEqual(self.press(), 0)
        self.assertTrue(self.meta().exists())


if __name__ == '__main__':
    unittest.main()
