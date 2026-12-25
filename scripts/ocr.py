#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# This file is part of I38.

# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.

# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.

# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.


"""
Simple OCR Screen Reader
A lightweight tool that performs OCR on the screen and speaks the results
"""

import argparse
import os
import subprocess
import tempfile
try:
    from PIL import Image
    import pytesseract
    import pyperclip
except ImportError as error:
    if __name__ == "__main__":
        packageName = {"PIL": "pillow"}.get(error.name, error.name)
        subprocess.run(["spd-say", "-Cw", f"OCR needs the Python package {packageName}, which is not installed."])
    raise

def capture_screen(wholeScreen=False):
    """Capture the focused window, or the whole screen when requested."""
    # scrot is synchronous. Decode all pixels before removing the private file,
    # so concurrent OCR runs cannot overwrite or remove each other's capture.
    with tempfile.TemporaryDirectory(prefix="i38-ocr-") as captureDir:
        capturePath = os.path.join(captureDir, "screen.png")
        command = ["scrot"]
        if not wholeScreen:
            command.append("-u")
        subprocess.run(command + [capturePath], check=True)
        with Image.open(capturePath) as screenshot:
            return screenshot.copy()

def perform_ocr(img, lang='eng'):
    """Perform OCR on the image"""
    # Match Cthulhu's default automatic page layout. Desktop controls and icons
    # are not a single uniform text block (PSM 6); that mode invents characters
    # from graphics and can merge unrelated labels into the same line.
    # --oem 1: Use LSTM OCR Engine
    # --psm 3: Automatically detect text layout
    text = pytesseract.image_to_string(img, lang=lang, config='--oem 1 --psm 3')
    
    return text

def copy_to_clipboard(text):
    """Copy text to clipboard using pyperclip"""
    try:
        # Filter out empty lines and clean up the text
        lines = [line.strip() for line in text.split('\n') if line.strip()]
        cleaned_text = '\n'.join(lines)  # Preserve line breaks for clipboard
        
        if cleaned_text:
            pyperclip.copy(cleaned_text)
            return True
        else:
            return False
    except Exception as e:
        print(f"Error copying to clipboard: {e}")
        return False

def speak_text(text):
    """Speak the text using speech-dispatcher"""
    # Filter out empty lines and clean up the text
    lines = [line.strip() for line in text.split('\n') if line.strip()]
    cleaned_text = ' '.join(lines)
    
    # Use speech-dispatcher to speak the text
    if cleaned_text:
        subprocess.run(["spd-say", "-Cw", "--", cleaned_text])
    else:
        subprocess.run(["spd-say", "-Cw", "No text detected"])

def main(argv=None):
    parser = argparse.ArgumentParser(description="Read the focused window using OCR.")
    parser.add_argument('--screen', action='store_true',
                        help="capture the whole screen instead of the focused window")
    args = parser.parse_args(argv)

    # Limit tesseract thread usage to improve performance on Pi
    os.environ["OMP_THREAD_LIMIT"] = "4"
    
    try:
        # Announce start
        subprocess.run(["spd-say", "-Cw", "performing OCR"])
        
        # Preserve the original pixels, as Cthulhu does by default. Mandatory
        # fractional resizing can blur small text and amplify graphic artifacts.
        with capture_screen(wholeScreen=args.screen) as img:
            text = perform_ocr(img)
        
        # Copy to clipboard
        copy_to_clipboard(text)
        
        # Speak the results
        speak_text(text)
        
    except Exception as e:
        # Let the user know something went wrong
        error_msg = f"Error during OCR: {str(e)}"
        print(error_msg)
        try:
            subprocess.run(["spd-say", "-Cw", "OCR failed"])
        except:
            # If even speech fails, at least we tried
            pass

if __name__ == "__main__":
    main()
