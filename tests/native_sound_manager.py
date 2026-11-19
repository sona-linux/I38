#!/usr/bin/env python3
"""Private GTK/virtual-audio checks. Never uses the desktop's audio server.

Run: I38_PRIVATE_SOUND_TEST=1 dbus-run-session -- xvfb-run -a \
         python3 -B tests/native_sound_manager.py
Requires PipeWire, WirePlumber, PulseAudio client tools, GTK3 and pulsectl.
WirePlumber runs its policy-only profile, without hardware monitors.
"""

import copy
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import queue
from unittest import mock

if os.environ.get("I38_PRIVATE_SOUND_TEST") != "1":
    raise SystemExit("Run on a private display and bus with I38_PRIVATE_SOUND_TEST=1; see the module docstring.")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sound_manager as sound
from test_sound_manager import make_backend, make_object

applicationClass, windowClass = sound.build_application()
from gi.repository import Atk, Gdk, Gio, GLib, Gtk


def drain_events():
    context = GLib.MainContext.default()
    deadline = time.monotonic() + 1
    while context.pending() and time.monotonic() < deadline:
        context.iteration(False)


def snapshot():
    backend, obj, row = make_backend()
    obj2 = copy.deepcopy(obj)
    obj2.index = 2
    obj2.name = "example-output-two"
    obj2.description = "Example output two"
    backend.pulse.server_info.return_value = mock.Mock(
        server_name="Example server", default_sink_name=obj.name, default_source_name="")
    backend.pulse.sink_list.return_value = [obj, obj2]
    for kind in ("sink_input", "source_output", "source", "card"):
        getattr(backend.pulse, kind + "_list").return_value = []
    backend.read_snapshot()
    return backend.onSnapshot.call_args[0][0]


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Gtk.Application(application_id="org.stormux.I38.SoundTest", flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def setUp(self):
        self.backend = mock.Mock()
        self.window = windowClass(self.app, lambda *args: self.backend)
        self.data = snapshot()
        self.window.on_snapshot(self.data)
        self.window.notebook.set_current_page(2)
        self.window.present()
        self.page = self.window.pages["sink"]
        drain_events()

    def tearDown(self):
        self.window.destroy()
        drain_events()

    def test_native_roles_labels_and_no_writes_on_selection(self):
        self.assertEqual(self.window.get_title(), "I38 Sound Manager")
        self.assertEqual(self.page.tree.get_accessible().get_name(), "Output devices")
        self.assertEqual(self.page.master.get_accessible().get_role(), Atk.Role.SPIN_BUTTON)
        relations = self.page.master.get_accessible().ref_relation_set()
        self.assertTrue(relations.contains(Atk.RelationType.LABELLED_BY))
        self.assertIn("Example output", self.page.tree.get_accessible().ref_at(0, 0).get_name())
        self.page.tree.set_cursor(Gtk.TreePath.new_from_indices([1]))
        self.backend.request.assert_not_called()

    def test_refresh_preserves_focus_widgets_and_pending_edits(self):
        control = self.page.master
        control.grab_focus()
        control.set_value(75)
        self.page.mute.set_active(True)
        newData = copy.deepcopy(self.data)
        newData["rows"][("sink", 1)]["volumes"] = [0.1, 0.2]
        self.window.on_snapshot(newData)
        drain_events()
        self.assertIs(self.page.master, control)
        self.assertTrue(self.page.master.is_focus())
        self.assertEqual(self.page.master.get_value(), 75)
        self.assertTrue(self.page.mute.get_active())
        self.assertEqual(self.page.drafts, {"volume", "mute"})

    def test_refresh_syncs_clean_values_without_audio_writes(self):
        self.data["rows"][("sink", 1)]["volumes"] = [0.2, 0.8]
        self.data["rows"][("sink", 1)]["mute"] = True
        self.window.on_snapshot(self.data)
        self.assertEqual(self.page.master.get_value(), 80)
        self.assertEqual(self.page.volumeSpins[0].get_value(), 20)
        self.assertTrue(self.page.mute.get_active())
        self.backend.request.assert_not_called()

    def test_unrelated_hotplug_preserves_device_volume_draft_and_focus(self):
        control = self.page.master
        control.grab_focus()
        control.set_value(55)
        data = copy.deepcopy(self.data)
        row = copy.deepcopy(data["rows"][("sink", 2)])
        row.update(key=("sink", 3), index=3, name="example-output-three", title="Example output three")
        data["rows"][row["key"]] = row
        self.window.on_snapshot(data)
        self.assertIs(self.page.master, control)
        self.assertEqual(control.get_value(), 55)
        self.assertTrue(control.is_focus())

    def test_server_settings_refresh_preserves_pending_choice(self):
        message = sound.SERVER_SETTINGS[0][0]
        self.data["settings"] = {message: False}
        self.window.on_snapshot(self.data)
        control = self.window.settingControls[message]
        self.data["settings"][message] = True
        self.window.on_snapshot(self.data)
        self.assertTrue(control.get_active())
        control.set_active(False)
        self.window.on_snapshot(self.data)
        self.assertFalse(control.get_active())
        self.window.apply_settings(None)
        self.assertEqual(self.backend.request.call_args[0][2], (message, False))

    def test_mute_completion_preserves_separate_volume_edits(self):
        self.page.master.set_value(70)
        self.page.mute.set_active(True)
        self.page.submit("mute", True)
        self.backend.request.call_args[0][3](True, "Muted.")
        self.assertIn("volume", self.page.drafts)
        self.assertNotIn("mute", self.page.drafts)

    def test_async_completion_cannot_erase_newer_edits(self):
        self.page.master.set_value(70)
        self.page.submit("volume", [0.35, 0.7])
        done = self.backend.request.call_args[0][3]
        self.page.master.set_value(80)
        done(True, "Volume applied.")
        self.assertIn("volume", self.page.drafts)
        self.assertEqual(self.page.master.get_value(), 80)

    def test_disconnection_removes_controls_and_rejects_stale_selection(self):
        self.page.master.grab_focus()
        self.window.on_snapshot(None)
        self.assertIsNone(self.page.selected())
        self.assertEqual(len(self.page.volumeSpins), 0)
        self.assertFalse(self.window.settingsBox.get_sensitive())
        self.page.submit("mute", True)
        self.backend.request.assert_not_called()

    def test_details_text_view_does_not_capture_tab(self):
        def inspect(dialog):
            scroll = dialog.get_content_area().get_children()[0]
            view = scroll.get_child()
            self.assertIsInstance(view, Gtk.TextView)
            self.assertFalse(view.get_accepts_tab())
            self.assertEqual(view.get_accessible().get_name(), "Sound details")
            return Gtk.ResponseType.CLOSE
        with mock.patch.object(Gtk.Dialog, "run", inspect):
            self.page.on_details(None)

    def test_rename_keeps_original_identity_during_hotplug(self):
        original = dict(self.page.selected())
        def change_selection(dialog):
            self.page.tree.set_cursor(Gtk.TreePath.new_from_indices([1]))
            return Gtk.ResponseType.OK
        with mock.patch.object(Gtk.Dialog, "run", change_selection):
            self.page.on_rename(None)
        self.assertEqual(self.backend.request.call_args[0][0]["key"], original["key"])

    def test_empty_tab_can_be_searched_without_losing_keyboard_navigation(self):
        page = self.window.pages["sink_input"]
        self.window.notebook.set_current_page(0)
        page.search.set_text("Example")
        self.assertIsNone(page.selected())
        event = Gdk.Event.new(Gdk.EventType.KEY_PRESS)
        event.state = Gdk.ModifierType(0)
        event.keyval = Gdk.KEY_Escape
        self.assertTrue(self.window.on_key(self.window, event))
        self.assertEqual(page.search.get_text(), "")
        self.assertFalse(self.window.closed)

    def test_tab_shortcuts_work_from_status_outside_the_notebook(self):
        self.window.status.grab_focus()
        self.window.notebook.set_current_page(2)
        event = Gdk.Event.new(Gdk.EventType.KEY_PRESS)
        event.state = Gdk.ModifierType.CONTROL_MASK
        event.keyval = Gdk.KEY_Page_Down
        self.assertTrue(self.window.on_key(self.window, event))
        self.assertEqual(self.window.notebook.get_current_page(), 3)
        self.assertTrue(self.window.pages["source"].tree.is_focus())


class PrivateAudioSession:
    def __enter__(self):
        self.directory = tempfile.TemporaryDirectory(prefix="i38-audio-")
        self.path = Path(self.directory.name)
        (self.path / "pulse").mkdir()
        self.processes = []
        self.logs = []
        self.oldEnvironment = dict(os.environ)
        os.environ.update(XDG_RUNTIME_DIR=str(self.path), PIPEWIRE_RUNTIME_DIR=str(self.path),
            PIPEWIRE_REMOTE="pipewire-0", PULSE_SERVER="unix:" + str(self.path / "pulse/native"),
            XDG_CONFIG_HOME=str(self.path / "config"), XDG_STATE_HOME=str(self.path / "state"),
            PIPEWIRE_CONFIG_DIR="/usr/share/pipewire", WIREPLUMBER_CONFIG_DIR="/usr/share/wireplumber")
        config = self.path / "private.conf"
        config.write_text('''
context.properties = { core.daemon = true core.name = pipewire-0 }
context.spa-libs = {
    support.* = support/libspa-support
    audio.convert.* = audioconvert/libspa-audioconvert
}
context.modules = [
    { name = libpipewire-module-protocol-native }
    { name = libpipewire-module-metadata }
    { name = libpipewire-module-spa-node-factory }
    { name = libpipewire-module-client-node }
    { name = libpipewire-module-adapter }
    { name = libpipewire-module-link-factory }
    { name = libpipewire-module-access }
    { name = libpipewire-module-protocol-pulse }
]
context.objects = [
    { factory = spa-node-factory args = {
        factory.name = support.node.driver node.name = Dummy-Driver
        node.group = pipewire.dummy priority.driver = 20000
    } }
]
pulse.properties = { server.address = [ "unix:PRIVATE_SOCKET" ] }
pulse.cmd = [
    { cmd = load-module args = module-device-manager }
    { cmd = load-module args = module-device-restore }
    { cmd = load-module args = module-stream-restore }
]
'''.replace("PRIVATE_SOCKET", str(self.path / "pulse/native")))
        try:
            self.start(["pipewire", "-c", str(config)], "pipewire")
            self.wait_for(lambda: (self.path / "pipewire-0").exists())
            # Installed WirePlumber has a profile for policy alone: no ALSA,
            # Bluetooth, MIDI or camera monitors can acquire physical devices.
            self.start(["wireplumber", "--profile=policy"], "wireplumber")
            self.wait_for(lambda: (self.path / "pulse/native").exists())
            sound.pactl("load-module", "module-null-sink", "sink_name=example-output", "channels=2")
            sound.pactl("load-module", "module-null-sink", "sink_name=example-output-two", "channels=2")
            self.wait_for(self.devices_ready)
        except Exception:
            self.__exit__(*sys.exc_info())
            raise
        return self

    def devices_ready(self):
        with sound.pulsectl.Pulse("I38 private readiness") as pulse:
            return len(pulse.sink_list()) == 2

    def start(self, command, name):
        log = open(str(self.path / (name + ".log")), "w+")
        self.logs.append(log)
        process = subprocess.Popen(command, stdout=log, stderr=log)
        self.processes.append(process)
        return process

    def wait_for(self, predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if any(p.poll() is not None for p in self.processes):
                raise RuntimeError("A private audio daemon stopped.")
            try:
                if predicate():
                    return
            except (RuntimeError, sound.pulsectl.PulseError):
                pass
            time.sleep(0.05)
        raise RuntimeError("Private audio setup timed out.")

    def __exit__(self, errorType, error, traceback):
        for process in reversed(self.processes):
            process.terminate()
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if error:
            for log in self.logs:
                log.seek(0)
                print(log.read()[-4000:], file=sys.stderr)
        for log in self.logs:
            log.close()
        os.environ.clear()
        os.environ.update(self.oldEnvironment)
        self.directory.cleanup()


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.backend, obj, row = make_backend()
        self.backend.pulse = sound.pulsectl.Pulse("I38 private sound tests")
        self.backend.extensions = sound.NativeExtensions(self.backend.pulse)
        self.backend.renameSupported = self.backend.extensions.can_rename()
        self.backend.restoreSupported = bool(self.backend.pulse.stream_restore_test())
        self.backend.hasPactl = True
        self.backend.read_snapshot()
        self.row = next(row for row in self.backend.rows.values()
                        if row["kind"] == "sink" and row["name"] == "example-output")

    def tearDown(self):
        self.backend.pulse.close()

    def test_only_virtual_devices_are_visible(self):
        self.assertEqual({obj.name for obj in self.backend.pulse.sink_list()},
                         {"example-output", "example-output-two"})
        self.assertTrue(all(obj.monitor_of_sink != sound.INVALID_INDEX for obj in self.backend.pulse.source_list()))

    def test_worker_connection_and_shutdown(self):
        snapshots = queue.Queue()
        backend = sound.SoundBackend(snapshots.put, lambda text: None,
                                     lambda callback, *args: callback(*args))
        try:
            data = snapshots.get(timeout=5)
            self.assertIsNotNone(data)
            self.assertIn("PipeWire", data["server"])
        finally:
            backend.close()
            backend.thread.join(timeout=5)
        self.assertFalse(backend.thread.is_alive())

    def test_external_atspi_volume_workflow_and_keyboard_tabs(self):
        probe = Path(__file__).with_name("atspi_sound_manager.py")
        process = subprocess.Popen([sys.executable, "-B", str(probe)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            deadline = time.monotonic() + 35
            while process.poll() is None and time.monotonic() < deadline:
                drain_events()
                time.sleep(0.02)
            if process.poll() is None:
                process.kill()
            output, errors = process.communicate(timeout=5)
            self.assertEqual(process.returncode, 0, (output + errors).decode("utf-8", "replace"))
        finally:
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=5)

    def test_channel_volume_mute_and_default_round_trip(self):
        self.backend.execute(self.row, "volume", [0.25, 0.75])
        self.backend.execute(self.row, "mute", True)
        self.backend.execute(self.row, "default", None)
        obj = self.backend.pulse.get_sink_by_name("example-output")
        self.assertAlmostEqual(obj.volume.values[0], 0.25, places=4)
        self.assertAlmostEqual(obj.volume.values[1], 0.75, places=4)
        self.assertTrue(obj.mute)
        self.assertEqual(self.backend.pulse.server_info().default_sink_name, obj.name)
        self.backend.execute(self.row, "mute", False)

    def test_unsupported_device_rename_is_reported_and_disabled(self):
        # PipeWire 1.6.11's module-device-manager is a placeholder, with no
        # PulseAudio device-manager extension. A loaded module proves nothing.
        self.assertFalse(self.backend.renameSupported)
        self.assertFalse(self.row["canRename"])
        with self.assertRaisesRegex(RuntimeError, "unavailable"):
            self.backend.execute(self.row, "rename", "Example renamed output")

    def test_saved_stream_settings_preserve_channels(self):
        pulse = self.backend.pulse
        saved = sound.pulsectl.PulseExtStreamRestoreInfo("sink-input-by-media-role:event",
                    volume=[0.2, 0.6], channel_list=["front-left", "front-right"], device="example-output-two")
        pulse.stream_restore_write(saved, mode="replace", apply_immediately=True)
        self.backend.read_snapshot()
        row = self.backend.rows[("restore", saved.name)]
        self.backend.execute(row, "mute", True)
        self.backend.execute(row, "volume", [0.3, 0.7])
        result = next(obj for obj in pulse.stream_restore_list() if obj.name == saved.name)
        self.assertTrue(result.mute)
        self.assertEqual(result.device, "example-output-two")
        self.assertAlmostEqual(result.volume.values[0], 0.3, places=4)
        self.assertAlmostEqual(result.volume.values[1], 0.7, places=4)

    def test_peak_sampling_does_not_leave_monitor_streams(self):
        before = len(self.backend.pulse.source_output_list())
        result = self.backend.execute(self.row, "peak", None)
        self.assertIn("Peak:", result)
        self.assertIn("silence", result)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and len(self.backend.pulse.source_output_list()) != before:
            time.sleep(0.05)
        self.assertEqual(len(self.backend.pulse.source_output_list()), before,
            [(obj.name, obj.proplist) for obj in self.backend.pulse.source_output_list()])

    def test_peak_sampling_detects_nonzero_virtual_audio(self):
        process = subprocess.Popen(["pacat", "--playback", "--raw", "--channels=2", "--rate=48000",
            "--format=s16le", "--device=example-output", "--client-name=I38 private signal"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        stop = threading.Event()
        def feed_signal():
            try:
                while not stop.is_set():
                    process.stdin.write(b"\0\x20" * 960)
                    process.stdin.flush()
            except (OSError, ValueError):
                pass
        feeder = threading.Thread(target=feed_signal, daemon=True)
        feeder.start()
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not self.backend.pulse.sink_input_list():
                time.sleep(0.05)
            result = self.backend.execute(self.row, "peak", None)
            self.assertNotIn("silence", result)
            self.assertGreater(float(result.split()[1]), 0)
        finally:
            stop.set()
            process.terminate()
            feeder.join(timeout=3)
            process.communicate(timeout=3)

    def test_playback_routing_and_native_termination(self):
        process = subprocess.Popen(["pacat", "--playback", "--raw", "--channels=2", "--rate=48000",
            "--device=example-output", "--client-name=I38 private playback", "--stream-name=Example playback"],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            process.stdin.write(b"\0" * 4096)
            process.stdin.flush()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                self.backend.read_snapshot()
                rows = [row for row in self.backend.rows.values() if row["kind"] == "sink_input"
                        and row["name"] == "Example playback"]
                if rows:
                    break
                time.sleep(0.05)
            self.assertTrue(rows, "Private playback stream did not appear")
            row = rows[0]
            self.backend.execute(row, "route", "example-output-two")
            stream = self.backend.pulse.sink_input_info(row["index"])
            self.assertEqual(stream.sink, self.backend.pulse.get_sink_by_name("example-output-two").index)
            self.backend.execute(row, "kill", None)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if not any(obj.index == row["index"] for obj in self.backend.pulse.sink_input_list()):
                    break
                time.sleep(0.05)
            self.assertFalse(any(obj.index == row["index"] for obj in self.backend.pulse.sink_input_list()))
        finally:
            process.terminate()
            process.communicate(timeout=3)

    def test_recording_routing_and_native_termination(self):
        process = subprocess.Popen(["parec", "--raw", "--device=example-output.monitor",
            "--client-name=I38 private recording", "--stream-name=Example recording"],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            rows = []
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                self.backend.read_snapshot()
                rows = [row for row in self.backend.rows.values() if row["kind"] == "source_output"
                        and row["name"] == "Example recording"]
                if rows:
                    break
                time.sleep(0.05)
            self.assertTrue(rows, "Private recording stream did not appear")
            row = rows[0]
            self.backend.execute(row, "route", "example-output-two.monitor")
            stream = self.backend.pulse.source_output_info(row["index"])
            self.assertEqual(stream.source, self.backend.pulse.get_source_by_name("example-output-two.monitor").index)
            self.backend.execute(row, "kill", None)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if not any(obj.index == row["index"] for obj in self.backend.pulse.source_output_list()):
                    break
                time.sleep(0.05)
            self.assertFalse(any(obj.index == row["index"] for obj in self.backend.pulse.source_output_list()))
        finally:
            process.terminate()
            process.communicate(timeout=3)


def main():
    missing = [name for name in ("pipewire", "wireplumber", "pactl", "pacat", "parec", "xdotool") if not shutil.which(name)]
    if missing:
        raise SystemExit("Missing private-test tools: " + ", ".join(missing))
    suite = unittest.TestSuite()
    if len(sys.argv) > 1:
        suite.addTests(unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:], sys.modules[__name__]))
    else:
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(GuiTests))
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(AudioTests))
    with PrivateAudioSession():
        result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
