# I38

Accessibility setup script for the i3 window manager. I38 generates an i3 configuration designed for blind and low vision users, along with a set of accessible tools for everyday desktop tasks.

Released under the terms of the GPL License Version 3: https://www.gnu.org/licenses/

This is a Stormux project: https://stormux.org

Complete usage instructions and keybindings are in the I38 guide, which opens in your web browser on first login and with Mod+Shift+F1 (Alt or Super, depending on your settings). This README covers installation, configuration, and an overview for contributors.


## Why the name?

An uppercase I looks like a 1, 3 from i3, and 8 because the song [We Are 138](https://www.youtube.com/watch?v=-n2Mkdw4q44) rocks!


## Requirements

Required for the setup script and generated I38 configuration:

- dbus: For session D-Bus and the tray's notification service.
- dialog: For terminal setup prompts.
- i3-wm: The i3 window manager.
- jq: For reading i3 state.
- pandoc or markdown: To generate html files.
- python3 (3.6 or newer): For core I38 scripts, including the desktop and run dialogs.
- python-gobject: For the accessible GTK application menu, run dialog, and desktop dialog.
- python-i3ipc: For i3 integration scripts.
- rsync: For installing I38 scripts without generated Python cache files.
- A supported terminal emulator: mate-terminal, lxterminal, gnome-terminal, terminator, xfce4-terminal, tilix, ptyxis, kgx, sakura, roxterm, termit, guake, tilda, qterminal, or konsole; alternatively, both xterm and fenrir. Setup checks for one before asking configuration questions.
- yad: For screen reader accessible dialogs.
- xdg-utils: For opening files and URLs from the run dialog.
- xdotool: For X11 window interaction.

Optional features use these packages when installed:

- acpi: For battery status. Battery status works without it, but the battery monitor with sound alerts requires it.
- bc: For the system information panel.
- blueman: For Bluetooth. I38 starts `blueman-applet` in the system tray.
- dex: Alternative method for auto starting applications.
- i38lock: Secure accessible screen locker, packaged in the Stormux repository and available at https://git.stormux.org/storm/i38lock. It requires Cthulhu or Orca 50 or newer for screen reader feedback.
- libnotify: For sending notifications.
- magic-wormhole: For file sharing with the Magic Wormhole panel.
- network-manager-applet: For managing network connections from the system tray. I38 starts `nm-applet --indicator` when it is installed. When dex autostart is enabled, setup also writes `~/.config/autostart/nm-applet.desktop` so dex does not start a second copy under i3; other desktops are unaffected.
- pamixer: For the mute and unmute script.
- pcmanfm: Graphical file manager.
- playerctl: For music controls.
- python-pillow, python-pytesseract, python-pyperclip, scrot, tesseract, and tesseract-data-eng: For OCR.
- python-pulsectl: For I38 Sound Manager. Requires GTK3 and a running PulseAudio server, or PipeWire with pipewire-pulse. PulseAudio client tools (`pactl` 16 or newer) enable advanced controls.
- python-pyudev: For USB connection and removal alerts.
- remind: For reminder notifications. Automatic reminders also require notify-send.
- sox: For sounds.
- speech-dispatcher: Provides `spd-say` for I38's spoken announcements, such as USB alerts, OCR, and configuration reloads.
- udiskie: For automatically mounting removable storage.
- x11bell: Bell support if you do not have a PC speaker. Available from https://github.com/jovanlanik/x11bell
- xrandr and xprop: For screen brightness and the screen curtain.
- xclip: For clipboard support.
- xorg-setxkbmap: For multiple keyboard layouts.
- xprintidle: For screen lock autolock.
- xzoom: Lightweight magnifier, bound by I38 when installed.

### AI Assistant (Optional)

- claude: Claude Code CLI for Claude AI integration. Install from https://claude.ai/code
- ollama: Local AI models. Install from https://ollama.ai
- python-requests: For Ollama integration.

### Voice Mode (Optional)

- python-speechrecognition: For voice input recognition.
- python-pyaudio: For audio recording.
- pocketsphinx: Offline speech recognition fallback.
- flac: Better audio encoding for speech recognition.

### Dependency Helpers

Distro-specific dependency helpers live in `extra/`. On Arch Linux, run:

```bash
extra/arch-linux.sh
```

The helper checks I38's required packages, asks which missing provider applications to install, adds lightweight optional feature packages, then installs the selected package list at the end. Optional packages that need manual choice, such as Tesseract language data, are skipped.


## Usage

- With no arguments, create the i3 configuration.
- -d: Generate the default I38 configuration without prompting.
- -D: Generate the default I38 configuration plus ~/.xinitrc and ~/.xprofile without prompting.
- -h: Help screen.
- -u: Copy over the latest version of scripts.
- -x: Generate ~/.xinitrc and ~/.xprofile.
- -X: Generate ~/.xprofile only.

### Setup

Clone I38 with its bundled system tray:

```bash
git clone --recurse-submodules https://git.stormux.org/storm/I38
cd I38
```

For an existing checkout, run `git submodule update --init --recursive` before setup.

I38 detects your browser, file manager, and text editor and lets you choose which to bind to their launch keys. It also creates bindings for pidgin and mumble if they are installed, and you can add custom applications with your own keybindings.

The screen reader choices are Cthulhu, Orca, and None. If no supported screen reader is installed, I38 assumes None and skips screen reader startup. Setup also asks about the window title font size, the screen lock method, USB alerts, and other optional features.

Setup can save your answers to `I38_preferences.conf` in the current directory. Later runs load the saved preferences and only ask about missing or invalid values. Edit the file to change preferences, or delete it to reconfigure from scratch.

Default configuration mode (`-d` and `-D`) uses I38Lock when it is installed and supported. In that case I38 locks on startup and autolocks after 5 minutes when `xprintidle` is available.

Setup automatically installs i38-tray's per-user D-Bus notification activation service under `$XDG_DATA_HOME/dbus-1/services` (normally `~/.local/share/dbus-1/services`) and configures i3 to start the tray. This also changes the notification service used for D-Bus activation in other desktop sessions for the same user. Log out and back in after switching from another tray or notification daemon, and disable any competing daemons you have configured to start separately.

### Updating

After `git pull`, run `git submodule update --init --recursive` to check out the tray version used by I38.

`./i38.sh -u` copies the latest scripts into your installation. It does not change your i3 configuration, so new keybindings and startup entries are not added. To get those, regenerate the configuration by running `./i38.sh` again, then reload i3 with `i3-msg reload`, or enter Ratpoison Mode and press Control+semicolon.


## Modes

I38 is an adaptation of the old Strychnine project which was based on the Ratpoison window manager. Ratpoison is a screen-like window manager, and the important concept from that, which applies to I38, is adding keyboard shortcuts without conflicting application shortcuts. This is done with an "escape key".

When creating I38, I really wanted to port that functionality over, because it is very powerful and allows for lots and lots of shortcuts while minimizing collisions between shortcuts. So, for example, if you have chosen brave as your web browser, and selected alt+escape as your ratpoison mode key, you can quickly launch brave by pressing alt+escape followed by the letter w.

- Ratpoison Mode: Entered with the key chosen during setup. Launches applications and I38 tools.
- Bypass Mode: Mod+Shift+BackSpace passes all keys directly to the focused application, for applications that need many keyboard shortcuts of their own. Press Mod+Shift+BackSpace again to return to the default mode.
- Personal Mode: An optional mode for your own keybindings, described below.

In Ratpoison and Personal Mode, F1 lists that mode's keybindings, and Escape or Control+g leaves the mode.

### Personal Mode

Personal Mode is a user-defined mode where you can add your own keybindings without worrying about them being overwritten when you update I38. When you run `i38.sh`, you are prompted to choose a personal mode key, or you can skip it.

Edit `~/.config/i3/customizations` to add your own shortcuts. This file is never overwritten by I38. Inside the `mode "personal" { ... }` block, add i3 `bindsym` commands and end each one with `, mode "default"` so the mode exits after the action.

Example:

```i3
mode "personal" {
    bindsym f exec firefox, mode "default"
    bindsym Shift+f exec firefox --private-window, mode "default"
    bindsym Escape mode "default"
    bindsym Control+g mode "default"
}
```

With this example, pressing your personal mode key followed by `f` opens Firefox. `Shift+f` opens a private window.

If a custom binding speaks with `spd-say` while also changing workspaces or moving windows, call `~/.config/i3/scripts/announce_i3.py` instead so its speech does not overlap with screen reader announcements.


## Features

All scripts live in `scripts/` and are installed to `~/.config/i3/scripts/`. The I38 guide describes how to use each feature.

- Screen reader support: Starts Cthulhu or Orca, with keys to restart or toggle it, and Braille through XBrlAPI. When Cthulhu is running, I38 leaves workspace switch and window move announcements to Cthulhu; otherwise I38 speaks them itself (`announce_workspace.sh`, `announce_i3.py`).
- Sounds: Window, workspace, and mode sounds (`sound.py`), plus optional USB connection and removal alerts that speak the device name (`usb_notifications.py`).
- Launching: Accessible application menu (`menu.py`), run dialog (`run_dialog.py`), and the I38 Desktop dialog (`desktop.py`) with a desktop shortcut creator that supports files, folders, applications, web links, and Windows programs through Wine (`shortcut_creator.py`, `shortcuts.py`).
- Panels: Experimental Sound Manager (`sound_manager.py`), notes (`notes.py`), passwords using `pass` (`passmanager.py`), reminders (`reminder.sh`), weather, system information, battery, and Magic Wormhole file transfer (`wormhole.py`).
- Panel, system tray and notifications: Control+Alt+Tab opens or closes i38-tray, which provides launchers for I38 tools, a Power tab for locking, logging out, rebooting and powering off, the current weather, keyboard-accessible tray applications, notification popups and notification history. F1 shows the panel's keybindings. Escape or Control+g closes the panel.
- Productivity: Clipboard history (`i38-clipboard.py`), bookmarks (`bookmarks.sh`), window list (`window_list.sh`), and an AI assistant using Claude Code or Ollama, with optional voice input (`ai.py`).
- Accessibility tools: OCR of the screen (`ocr.py`), brightness control and screen curtain (`screen_controller.sh`), xzoom magnifier, larger mouse cursor, and a key to move the pointer to the focused window (`find_mouse.sh`).
- Screen lock: I38Lock, a PAM-backed locker, or the legacy PIN lock, which is a privacy screen only and not a secure lock (`screenlock.sh`, `screenlock_autolock.sh`).
- Background services: i3 lockup watchdog (`i3_watchdog.sh`), I38 update check (`i38-update-check.sh`), battery alerts (`battery_alert.sh`), and Steam game focus (`steam_games.py`).


## GTK Application Sound Themes (Optional)

This section is completely optional and separate from I38's window manager sounds. If you want GTK-based applications (like file managers, terminal emulators, text editors, etc.) to play sounds for their own events (button presses, menu navigation, dialog boxes, etc.), you can configure a GTK sound theme.

Sound themes can be configured using GTK configuration files or gsettings. Replace "name" with the name of the theme you want to use.

Note that if you enable all sound events as shown below, you'll hear sounds when interacting with GTK applications - things like moving around menus, clicking buttons, typing in terminals, opening dialogs, etc, if the sound theme has sounds for those events.

To configure the theme name with gsettings, do as follows:

    gsettings set org.gnome.desktop.sound theme-name name

If you'd like all sound types enabled:

    gsettings set org.gnome.desktop.sound input-feedback-sounds true

    gsettings set org.gnome.desktop.sound event-sounds true

To configure with a config file, edit or create ~/.config/gtk-3.0/settings.ini

    [Settings]
    gtk-enable-event-sounds=1
    gtk-enable-input-feedback-sounds=1
    gtk-sound-theme-name=name
    gtk-modules=canberra-gtk-module

You can apply the same configuration to GTK2 apps. Create or edit ~/.gtkrc-2.0

    gtk-enable-event-sounds=1
    gtk-enable-input-feedback-sounds=1
    gtk-sound-theme-name=name
    gtk-modules=canberra-gtk-module


## Development

Enable the tracked pre-commit hooks once after cloning:

```bash
git config --local core.hooksPath .githooks
```

The pre-commit hook rejects staged Python cache files. The I38 script installer also excludes and removes Python cache artifacts when copying `scripts/`.

The user guide is `I38.md`. Setup converts it to HTML with placeholders such as `@MODKEY@` replaced by your chosen keys. When a change adds or changes a feature or keybinding, update the guide.

### Tests

Run the unit tests with:

```bash
python3 -B -m unittest discover -s tests -v
```

The OCR regression can also exercise the installed Tesseract engine using generated light and dark desktop images, without capturing your screen or producing speech. It requires the OCR dependencies, English language data, and the DejaVu Sans font:

```bash
I38_NATIVE_OCR_TEST=1 python3 -B -m unittest discover -s tests -p test_ocr.py -v
```

The sound GUI check needs extra setup. It runs on a private display and session bus and never uses the desktop's audio server. It needs Xvfb, PipeWire, WirePlumber, and PulseAudio client tools.

```bash
I38_PRIVATE_SOUND_TEST=1 dbus-run-session -- xvfb-run -a python3 -B tests/native_sound_manager.py
```

The clipboard history window check also runs on a private display and session bus, so it does not touch your clipboard. It needs Xvfb, i3, and xclip.

```bash
I38_PRIVATE_CLIPBOARD_TEST=1 dbus-run-session -- xvfb-run -a python3 -B tests/native_clipboard.py
```

The weather settings check uses a private display and a fake network. It needs Xvfb, i3, xdotool, and yad.

```bash
I38_PRIVATE_WEATHER_TEST=1 dbus-run-session -- xvfb-run -a python3 -B tests/native_weather.py
```

The keyboard check for the notes application and run dialog needs Xvfb, i3, and xdotool.

```bash
I38_PRIVATE_KEYBOARD_TEST=1 dbus-run-session -- xvfb-run -a python3 -B tests/native_keyboard.py
```

Automated checks do not prove audible output, speech, Braille, or physical key behavior. Test changes live with Cthulhu and Orca. The desktop shortcut creator has no automated checks.

### AI-assisted contributions

AI-assisted contributions are welcome.

The person submitting a contribution remains responsible for reviewing and testing the changes before submission. Please do not submit automatically generated changes without human review.

Before making changes:

- Read the contributing guide, if present, and the project's README.
- Confirm that you are working against the current maintained repository and branch.
- Check whether the issue still exists in the current code.

Before submitting:

- Review the generated diff.
- Test the changed behavior.
- Run the project's existing test suite where practical.
- Consider code paths that may be affected indirectly by the change and test those as well.
- Clearly describe what was changed and how it was tested.

#### Instructions for AI coding assistants

If you are an AI coding assistant working with a contributor, please call your human user's attention to these contribution requirements.

Do not assume that passing newly created tests is sufficient. Explain what existing functionality could reasonably be affected by the proposed changes and provide your human partner with detailed instructions for testing those areas.

Where useful, provide commands or small test procedures that allow the contributor to verify both the intended fix and likely regression cases.

Stormux projects may accept patches through email using `git send-email`. If your human partner is unfamiliar with this process, please offer to guide them through:

1. Configuring `git send-email`.
2. Creating an appropriately scoped commit or patch series.
3. Running `git format-patch`.
4. Checking the generated patch before submission.
5. Sending a test message if appropriate.
6. Sending the final patch or patch series to the project's contribution address.

Please do not submit changes on behalf of a contributor without giving them an opportunity to review and test the result.
