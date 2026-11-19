"""Focused Sound Manager regressions; no connection to the host audio server."""

import copy
from pathlib import Path
import queue
import sys
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import sound_manager as sound


def make_object(kind="sink", index=1):
    obj = SimpleNamespace(name="example-output", index=index, mute=False,
        proplist={}, description="Example output", client=2, owner_module=3,
        volume=SimpleNamespace(values=[0.3, 0.6]), channel_list=["front-left", "front-right"],
        state="running", port_list=[], port_active=None, card=sound.INVALID_INDEX,
        monitor_source_name="example-output.monitor", monitor_of_sink=sound.INVALID_INDEX,
        corked=False, sink=1, source=1, device=None)
    if kind == "restore":
        obj.name = "sink-input-by-media-role:event"
    return obj


def make_backend():
    backend = sound.SoundBackend.__new__(sound.SoundBackend)
    backend.pulse = mock.Mock()
    backend.extensions = mock.Mock()
    backend.generation = 1
    backend.settings = {}
    backend.rows = {}
    backend.restoreSupported = False
    backend.renameSupported = True
    backend.commands = queue.Queue()
    backend.dispatch = lambda callback, *args: callback(*args)
    backend.onSnapshot = mock.Mock()
    backend.onStatus = mock.Mock()
    obj = make_object()
    backend.pulse.sink_info.return_value = obj
    row = dict(kind="sink", key=("sink", 1), name=obj.name, index=1,
               generation=1, identity=sound.identity(obj), title="Example output")
    return backend, obj, row


class VolumeTests(unittest.TestCase):
    def test_unlinked_master_preserves_stereo_balance(self):
        self.assertEqual(sound.scale_channels([0.25, 0.5], 80, False), [0.4, 0.8])

    def test_linked_and_silent_channels_can_be_raised(self):
        self.assertEqual(sound.scale_channels([0.25, 0.5], 80, True), [0.8, 0.8])
        self.assertEqual(sound.scale_channels([0, 0], 40, False), [0.4, 0.4])

    def test_bad_numeric_volume_is_rejected(self):
        for value in (float("nan"), float("inf"), -1):
            with self.assertRaises(ValueError):
                sound.scale_channels([0.5], value, False)

    def test_pulse_volume_uses_cubic_decibels(self):
        self.assertIn("-18.06 dB", sound.volume_text(0.5))
        self.assertIn("silence", sound.volume_text(0))


class BackendTests(unittest.TestCase):
    def test_reused_index_and_old_connection_cannot_receive_edits(self):
        backend, obj, row = make_backend()
        obj.name = "replacement-output"
        with self.assertRaises(RuntimeError):
            backend.execute(row, "mute", True)
        backend.pulse.mute.assert_not_called()
        obj.name = row["name"]
        row["generation"] = 0
        with self.assertRaises(RuntimeError):
            backend.execute(row, "volume", [0.4, 0.4])
        backend.pulse.volume_set.assert_not_called()

    def test_channel_layout_changes_and_invalid_volume_are_rejected(self):
        backend, obj, row = make_backend()
        for values in ([0.5], [], [float("nan"), 0.5], [1.6, 1.6], [-0.1, 0.5]):
            with self.assertRaises(ValueError):
                backend.execute(row, "volume", values)
        backend.pulse.volume_set.assert_not_called()

    @unittest.skipIf(sound.pulsectl is None, "pulsectl is unavailable")
    def test_exact_per_channel_values_are_written(self):
        backend, obj, row = make_backend()
        backend.execute(row, "volume", [0.4, 0.7])
        target, volume = backend.pulse.volume_set.call_args[0]
        self.assertIs(target, obj)
        self.assertEqual(volume.values, [0.4, 0.7])

    def test_saved_mute_preserves_route_and_other_saved_records(self):
        backend, obj, row = make_backend()
        obj = make_object("restore")
        obj.device = "example-output"
        backend.pulse.stream_restore_list.return_value = [obj]
        row.update(kind="restore", identity=sound.identity(obj), name=obj.name)
        backend.execute(row, "mute", True)
        backend.pulse.stream_restore_write.assert_called_once_with(obj, mode="replace", apply_immediately=True)
        self.assertTrue(obj.mute)
        self.assertEqual(obj.device, "example-output")

    def test_routing_resolves_the_current_device_by_name(self):
        backend, obj, row = make_backend()
        row["kind"] = "sink_input"
        backend.pulse.sink_input_info.return_value = obj
        backend.pulse.get_sink_by_name.return_value = SimpleNamespace(index=42)
        backend.execute(row, "route", "example-output-two")
        backend.pulse.get_sink_by_name.assert_called_once_with("example-output-two")
        backend.pulse.sink_input_move.assert_called_once_with(1, 42)

    def test_offset_cannot_follow_a_changed_port(self):
        backend, obj, row = make_backend()
        row.update(card="example-card", port="headphones")
        obj.port_active = SimpleNamespace(name="speaker")
        with mock.patch.object(sound, "pactl") as command:
            with self.assertRaises(RuntimeError):
                backend.execute(row, "offset", 50)
            command.assert_not_called()

    def test_reading_advanced_controls_never_mutates_audio(self):
        backend, obj, row = make_backend()
        backend.hasPactl = True
        row["kind"] = "card"
        with mock.patch.object(sound, "optional_message", side_effect=[
                [{"name": "sbc", "description": "SBC"}], "sbc", False]) as message:
            result = backend.read_advanced(row, obj)
        self.assertEqual(result["codecs"], [("sbc", "SBC")])
        self.assertEqual([call[0][1] for call in message.call_args_list],
                         ["list-codecs", "get-codec", "get-profile-sticky"])

    def test_server_setting_requires_confirmation(self):
        backend, obj, row = make_backend()
        backend.settings["example-setting"] = False
        with mock.patch.object(sound, "pactl"), mock.patch.object(sound, "optional_message", return_value=False):
            with self.assertRaises(RuntimeError):
                backend.execute(None, "setting", ("example-setting", True))
        self.assertFalse(backend.settings["example-setting"])

    def test_server_setting_from_an_old_connection_is_rejected(self):
        backend, obj, row = make_backend()
        with mock.patch.object(sound, "pactl") as command:
            with self.assertRaises(RuntimeError):
                backend.execute({"generation": 0}, "setting", ("example-setting", True))
            command.assert_not_called()

    def test_no_selected_route_cannot_silently_use_the_default(self):
        backend, obj, row = make_backend()
        with self.assertRaises(ValueError):
            backend.execute(row, "route", None)
        backend.pulse.get_sink_by_name.assert_not_called()

    def test_saved_stream_can_resume_following_the_default(self):
        backend, obj, row = make_backend()
        obj = make_object("restore")
        obj.device = "example-output"
        backend.pulse.stream_restore_list.return_value = [obj]
        row.update(kind="restore", identity=sound.identity(obj), name=obj.name)
        backend.execute(row, "route", sound.FOLLOW_DEFAULT)
        self.assertIsNone(obj.device)
        backend.pulse.stream_restore_write.assert_called_once_with(obj, mode="replace", apply_immediately=True)

    def test_disconnection_rejects_queued_actions_without_replay(self):
        backend, obj, row = make_backend()
        done = mock.Mock()
        backend.commands.put((row, "mute", True, done))
        backend.reject_pending()
        self.assertFalse(done.call_args[0][0])
        self.assertTrue(backend.commands.empty())
        backend.pulse.mute.assert_not_called()

    def test_cli_arguments_are_literal_and_bounded(self):
        name = "example; $(do-not-run)"
        with mock.patch.object(sound.subprocess, "run", return_value=SimpleNamespace(
                returncode=0, stdout="true\n", stderr="")) as run:
            self.assertEqual(sound.pactl("send-message", name, "get-codec"), "true")
        self.assertEqual(run.call_args[0][0], ["pactl", "send-message", name, "get-codec"])
        self.assertEqual(run.call_args[1]["timeout"], 4)
        self.assertNotIn("shell", run.call_args[1])

    def test_snapshot_contains_defaults_channels_monitors_and_routes(self):
        backend, obj, row = make_backend()
        backend.pulse.server_info.return_value = SimpleNamespace(
            server_name="Example server", default_sink_name=obj.name, default_source_name="example-input")
        source = make_object("source", 2)
        source.name = "example-input"
        monitor = copy.deepcopy(source)
        monitor.index = 3
        monitor.name = "example-output.monitor"
        monitor.monitor_of_sink = 1
        stream = make_object("sink_input", 5)
        stream.name = "Example playback"
        backend.pulse.sink_list.return_value = [obj]
        backend.pulse.source_list.return_value = [source, monitor]
        backend.pulse.sink_input_list.return_value = [stream]
        backend.pulse.source_output_list.return_value = []
        backend.pulse.card_list.return_value = []
        backend.read_snapshot()
        snapshot = backend.onSnapshot.call_args[0][0]
        self.assertTrue(snapshot["rows"][("sink", 1)]["default"])
        self.assertEqual(snapshot["rows"][("sink", 1)]["channels"], ["front-left", "front-right"])
        self.assertTrue(snapshot["rows"][("source", 3)]["monitor"])
        self.assertEqual(snapshot["rows"][("sink_input", 5)]["route"], obj.name)
        self.assertEqual(snapshot["rows"][("sink", 1)]["state"], "Running")


if __name__ == "__main__":
    unittest.main()
