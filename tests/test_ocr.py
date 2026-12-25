import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest import mock


scriptPath = Path(__file__).resolve().parents[1] / 'scripts/ocr.py'
spec = importlib.util.spec_from_file_location('i38_ocr', str(scriptPath))
ocr = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(ocr)
except ImportError:
    ocr = None


@unittest.skipIf(ocr is None, 'optional OCR Python dependencies are not installed')
class OcrTests(unittest.TestCase):
    def test_overlapping_captures_keep_their_own_pixels_and_remove_files(self):
        capturePaths = []
        nestedImages = []

        def capture(command, check):
            capturePath = Path(command[-1])
            capturePaths.append(capturePath)
            color = 'red' if len(capturePaths) == 1 else 'blue'
            with ocr.Image.new('RGB', (10, 10), color) as image:
                image.save(str(capturePath))
            if len(capturePaths) == 1:
                nestedImages.append(ocr.capture_screen())

        with mock.patch.object(ocr.subprocess, 'run', side_effect=capture):
            with ocr.capture_screen() as image:
                self.assertEqual(image.getpixel((0, 0)), (255, 0, 0))
        with nestedImages[0] as image:
            self.assertEqual(image.getpixel((0, 0)), (0, 0, 255))
        self.assertNotEqual(capturePaths[0].parent, capturePaths[1].parent)
        for capturePath in capturePaths:
            self.assertFalse(capturePath.parent.exists())

    def test_capture_failures_remove_private_files(self):
        for failure in ('scrot', 'image'):
            with self.subTest(failure=failure):
                capturePaths = []

                def capture(command, check):
                    capturePath = Path(command[-1])
                    capturePaths.append(capturePath)
                    capturePath.write_bytes(b'not a PNG')
                    if failure == 'scrot':
                        raise subprocess.CalledProcessError(1, command)

                error = subprocess.CalledProcessError if failure == 'scrot' else OSError
                with mock.patch.object(ocr.subprocess, 'run', side_effect=capture):
                    with self.assertRaises(error):
                        ocr.capture_screen()
                self.assertFalse(capturePaths[0].parent.exists())

    def test_capture_source_selection(self):
        for wholeScreen in (False, True):
            with self.subTest(wholeScreen=wholeScreen):
                commands = []

                def capture(command, check):
                    commands.append(command)
                    with ocr.Image.new('RGB', (10, 10)) as image:
                        image.save(command[-1])

                with mock.patch.object(ocr.subprocess, 'run', side_effect=capture):
                    with ocr.capture_screen(wholeScreen=wholeScreen):
                        pass
                self.assertEqual(commands[0][:-1],
                                 ['scrot'] if wholeScreen else ['scrot', '-u'])

    def test_main_recognizes_original_pixels_and_delivers_text(self):
        for argv in ([], ['--screen']):
            with self.subTest(argv=argv):
                self.check_main(argv)

    def check_main(self, argv):
        # No real speech or clipboard access: check the F5 path through to both
        # outputs, including preserving a color image at its captured size.
        image = ocr.Image.new('RGB', (120, 80), (20, 40, 60))
        expected = 'Open settings\n\nCheck messages\n'
        with mock.patch.dict(os.environ, {}), \
                mock.patch.object(ocr, 'capture_screen', return_value=image) as capture, \
                mock.patch.object(ocr.pytesseract, 'image_to_string',
                                  return_value=expected) as recognize, \
                mock.patch.object(ocr.pyperclip, 'copy') as copy, \
                mock.patch.object(ocr.subprocess, 'run') as run:
            ocr.main(argv)
        capture.assert_called_once_with(wholeScreen=bool(argv))
        recognize.assert_called_once_with(image, lang='eng',
                                          config='--oem 1 --psm 3')
        copy.assert_called_once_with('Open settings\nCheck messages')
        self.assertEqual(run.call_args_list, [
            mock.call(['spd-say', '-Cw', 'performing OCR']),
            mock.call(['spd-say', '-Cw', '--', 'Open settings Check messages']),
        ])

    @unittest.skipUnless(os.environ.get('I38_NATIVE_OCR_TEST') == '1',
                         'set I38_NATIVE_OCR_TEST=1 to test installed Tesseract')
    def test_native_desktop_icons_are_not_read_as_characters(self):
        if not shutil.which('tesseract'):
            self.skipTest('Tesseract is not installed')
        from PIL import ImageDraw, ImageFont

        try:
            font = ImageFont.truetype('DejaVuSans.ttf', 20)
        except OSError:
            self.skipTest('DejaVu Sans is needed to paint the OCR fixture')
        labels = ['Open settings', 'Check messages', 'Save document']
        for background, foreground in (('white', 'black'), ('#202020', 'white')):
            with self.subTest(background=background):
                with ocr.Image.new('RGB', (1100, 700), background) as image:
                    draw = ImageDraw.Draw(image)
                    for row, label in enumerate(labels):
                        y = 100 + row * 150
                        draw.rectangle((60, y, 140, y + 80), fill='#336699')
                        draw.ellipse((70, y + 10, 130, y + 70),
                                     outline='white', width=5)
                        draw.text((200, y + 25), label, font=font, fill=foreground)
                    text = ocr.perform_ocr(image)
                # The previous PSM 6 path read each icon as "[\u00ae)". Require
                # the actual labels without invented characters or lost words.
                self.assertEqual(' '.join(text.split()), ' '.join(labels))


if __name__ == '__main__':
    unittest.main()
