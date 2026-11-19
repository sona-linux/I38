#!/usr/bin/env python3

# This file is part of I38.

# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.

# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.

# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.

"""I38 Sound Manager: native GTK3 audio controls, compatible with Python 3.6.

Requires PyGObject/GTK3, pulsectl and libpulse. Optional advanced controls use
pactl 16+ (JSON output). Works with PulseAudio and PipeWire's pipewire-pulse.
All audio API calls run on one worker; GTK is only touched on its main thread.

"""

import ctypes
import ctypes.util
import json
import math
import queue
import shutil
import subprocess
import sys
import threading
import time

try:
    import pulsectl
except (ImportError, OSError):
    pulsectl = None


KINDS = ("sink_input", "source_output", "sink", "source", "card", "restore")
TITLES = ("Playback", "Recording", "Output devices", "Input devices",
          "Configuration", "Saved streams")
INVALID_INDEX = 2 ** 32 - 1
FOLLOW_DEFAULT = "@DEFAULT@"
ENCODINGS = (("pcm", "PCM"), ("ac3-iec61937", "AC-3"),
             ("eac3-iec61937", "E-AC-3"), ("mpeg-iec61937", "MPEG"),
             ("dts-iec61937", "DTS"), ("mpeg2-aac-iec61937", "AAC"),
             ("truehd-iec61937", "TrueHD"), ("dtshd-iec61937", "DTS-HD"))
SERVER_SETTINGS = (("pipewire-pulse:force-mono-output", "_Mono output"),
                   ("pipewire-pulse:bluetooth-headset-autoswitch",
                    "Bluetooth headset _automatic switching"))


def volume_text(value):
    dbText = "silence" if value <= 0 else "{:.2f} dB".format(60 * math.log10(value))
    return "{:.1f} percent; {}".format(value * 100, dbText)


def scale_channels(values, percent, linked):
    """Use the loudest channel as master, preserving balance when unlocked."""
    target = float(percent) / 100
    if not math.isfinite(target) or target < 0 or target > 10:
        raise ValueError("Invalid volume")
    maximum = max(values) if values else 0
    if linked or maximum == 0:
        return [target] * len(values)
    return [value * target / maximum for value in values]


def identity(obj):
    props = getattr(obj, "proplist", {})
    return (obj.name, getattr(obj, "client", None),
            getattr(obj, "owner_module", None), props.get("object.serial"))


def describe(obj):
    props = getattr(obj, "proplist", {})
    application = props.get("application.name")
    if application:
        return "{}: {}".format(application, obj.name) if obj.name != application else application
    return getattr(obj, "description", None) or props.get("device.description") or obj.name


def enum_text(value, choices):
    return next((text for name, text in choices if value == name), "Unknown")


def pactl(*args):
    """Never use a shell: server-supplied names are single literal arguments."""
    result = subprocess.run(["pactl"] + [str(arg) for arg in args],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            universal_newlines=True, timeout=4)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "The audio server rejected the operation.")
    return result.stdout.strip()


def optional_message(path, message):
    try:
        return json.loads(pactl("send-message", path, message))
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        return None


class NativeExtensions:
    """Small libpulse operations missing from pulsectl's public API.

    The only private pulsectl interfaces used here are _ctx and _pulse_op_cb.
    Function signatures follow pulse/context.h, introspect.h and
    ext-device-manager.h. Keep callbacks and operations alive until completion.
    """
    def __init__(self, pulse):
        self.pulse = pulse
        self.lib = ctypes.CDLL(ctypes.util.find_library("pulse") or "libpulse.so.0")
        self.lib.pa_operation_unref.argtypes = [ctypes.c_void_p]
        self.lib.pa_operation_unref.restype = None

    def call(self, name, args, argTypes):
        with self.pulse._pulse_op_cb() as callback:
            function = getattr(self.lib, name)
            function.restype = ctypes.c_void_p
            function.argtypes = [ctypes.c_void_p] + argTypes + [type(callback), ctypes.c_void_p]
            operation = function(self.pulse._ctx, *args, callback, None)
            if not operation:
                raise RuntimeError("This operation is unavailable on the audio server.")
            self.lib.pa_operation_unref(operation)

    def error_text(self):
        self.lib.pa_context_errno.argtypes = [ctypes.c_void_p]
        self.lib.pa_context_errno.restype = ctypes.c_int
        self.lib.pa_strerror.argtypes = [ctypes.c_int]
        self.lib.pa_strerror.restype = ctypes.c_char_p
        return self.lib.pa_strerror(self.lib.pa_context_errno(self.pulse._ctx)).decode("utf-8", "replace")

    def kill(self, kind, index):
        if kind not in ("sink_input", "source_output"):
            raise ValueError("Only playback and recording streams can be terminated.")
        self.call("pa_context_kill_" + kind, [index], [ctypes.c_uint32])

    def can_rename(self):
        callbackType = ctypes.CFUNCTYPE(None, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)
        try:
            with self.pulse._pulse_op_cb(raw=True) as done:
                callback = callbackType(lambda context, version, data: done(version != INVALID_INDEX))
                function = self.lib.pa_ext_device_manager_test
                function.restype = ctypes.c_void_p
                function.argtypes = [ctypes.c_void_p, callbackType, ctypes.c_void_p]
                operation = function(self.pulse._ctx, callback, None)
                if not operation:
                    raise RuntimeError("Device manager test unavailable")
                self.lib.pa_operation_unref(operation)
            return True
        except (pulsectl.PulseError, RuntimeError):
            return False

    def rename(self, kind, name, description):
        self.call("pa_ext_device_manager_set_device_description",
                  [(kind + ":" + name).encode("utf-8"), description.encode("utf-8")],
                  [ctypes.c_char_p, ctypes.c_char_p])


class SoundBackend:
    """One connection and one worker serialize reads, writes and peak samples."""
    def __init__(self, onSnapshot, onStatus, dispatch, pulseFactory=None):
        self.onSnapshot = onSnapshot
        self.onStatus = onStatus
        self.dispatch = dispatch
        self.pulseFactory = pulseFactory
        self.commands = queue.Queue()
        self.stopped = threading.Event()
        self.rows = {}
        self.generation = 0
        self.pulse = None
        self.extensions = None
        self.hasPactl = bool(shutil.which("pactl"))
        self.settings = {}
        self.nextSettingsRead = 0
        self.restoreSupported = False
        self.renameSupported = False
        self.thread = threading.Thread(target=self.run, name="i38-sound", daemon=True)
        self.thread.start()

    def emit(self, function, *args):
        self.dispatch(function, *args)

    def request(self, row, action, value=None, done=None):
        if action == "setting" and row is None:
            row = {"generation": self.generation}
        self.commands.put((row, action, value, done))

    def close(self):
        # The worker owns the connection, including disconnect and cleanup.
        self.stopped.set()

    def open_connection(self):
        factory = self.pulseFactory or (pulsectl.Pulse if pulsectl else None)
        if factory is None:
            raise RuntimeError("Install python-pulsectl (pulsectl), python-gobject and GTK3 to use Sound Manager.")
        self.pulse = factory("I38 Sound Manager", connect=False)
        self.pulse.connect(timeout=3)
        self.extensions = NativeExtensions(self.pulse)
        self.renameSupported = self.extensions.can_rename()
        self.generation += 1
        self.settings = {}
        self.read_settings()
        try:
            self.restoreSupported = bool(self.pulse.stream_restore_test())
        except pulsectl.PulseError:
            self.restoreSupported = False

    def read_settings(self):
        if self.hasPactl:
            for message, label in SERVER_SETTINGS:
                value = optional_message("/core", message)
                if isinstance(value, bool):
                    self.settings[message] = value
        self.nextSettingsRead = time.monotonic() + 10

    def run(self):
        while not self.stopped.is_set():
            try:
                self.open_connection()
                self.emit(self.onStatus, "Connected. Select an item, then Tab to its controls.")
                nextRead = 0
                while not self.stopped.is_set():
                    try:
                        command = self.commands.get(timeout=0.15)
                    except queue.Empty:
                        command = None
                    if command:
                        self.perform(command)
                        nextRead = 0
                    if time.monotonic() >= nextRead:
                        self.read_snapshot()
                        nextRead = time.monotonic() + 1.5
            except Exception as error:
                self.rows = {}
                self.emit(self.onSnapshot, None)
                self.emit(self.onStatus, "Audio connection unavailable: {}. Retrying…".format(error))
                self.reject_pending()
            finally:
                if self.pulse is not None:
                    self.pulse.close()
                    self.pulse = None
            self.stopped.wait(2)
        self.reject_pending()

    def reject_pending(self):
        while True:
            try:
                row, action, value, done = self.commands.get_nowait()
            except queue.Empty:
                break
            if done:
                self.emit(done, False, "The connection changed; select the item again.")

    def read_snapshot(self):
        if time.monotonic() >= getattr(self, "nextSettingsRead", float("inf")):
            self.read_settings()
        server = self.pulse.server_info()
        objects = {kind: getattr(self.pulse, kind + "_list")() for kind in KINDS[:-1]}
        objects["restore"] = self.pulse.stream_restore_list() if self.restoreSupported else []
        cards = {obj.index: obj for obj in objects["card"]}
        devices = {"sink": {obj.index: obj for obj in objects["sink"]},
                   "source": {obj.index: obj for obj in objects["source"]}}
        rows = {}
        for kind in KINDS:
            for obj in objects[kind]:
                props = getattr(obj, "proplist", {})
                if props.get("application.id") == "org.PulseAudio.pavucontrol":
                    continue  # Peak-monitor streams are implementation details.
                key = (kind, obj.name if kind == "restore" else obj.index)
                row = dict(key=key, kind=kind, name=obj.name, title=describe(obj),
                           identity=identity(obj), generation=self.generation,
                           index=getattr(obj, "index", None), properties=dict(props),
                           volumes=list(obj.volume.values) if hasattr(obj, "volume") else [],
                           channels=list(getattr(obj, "channel_list", [])),
                           mute=bool(getattr(obj, "mute", False)),
                           state=enum_text(obj.state, (("running", "Running"), ("idle", "Idle"),
                               ("suspended", "Suspended"))) if hasattr(obj, "state") else "",
                           base=getattr(obj, "base_volume", 1.0),
                           monitor=False, default=False, ports=[], route=None,
                           routeTitle="", profiles=[], profile=None, card=None,
                           offset=None)
                row["canRename"] = getattr(self, "renameSupported", False)
                if kind in devices:
                    row["default"] = obj.name == getattr(server, "default_" + kind + "_name")
                    row["monitor"] = kind == "source" and obj.monitor_of_sink != INVALID_INDEX
                    row["ports"] = [(p.name, p.description, enum_text(p.available,
                        (("yes", "available"), ("no", "unavailable"), ("unknown", "availability unknown")))) for p in obj.port_list]
                    row["port"] = obj.port_active.name if obj.port_active else None
                    card = cards.get(obj.card)
                    if card:
                        row["card"] = card.name
                        for port in card.port_list:
                            if port.name == row["port"]:
                                row["offset"] = port.latency_offset / 1000.0
                    row["peakSource"] = obj.monitor_source_name if kind == "sink" else obj.name
                elif kind in ("sink_input", "source_output"):
                    deviceKind = "sink" if kind == "sink_input" else "source"
                    device = devices[deviceKind].get(getattr(obj, deviceKind))
                    row["route"] = device.name if device else None
                    row["routeTitle"] = describe(device) if device else "Unavailable device"
                    row["state"] = "Paused" if obj.corked else "Active"
                    if device:
                        row["peakSource"] = device.monitor_source_name if kind == "sink_input" else device.name
                        if kind == "sink_input":
                            row["peakStream"] = obj.index
                elif kind == "card":
                    row["profiles"] = [(p.name, p.description, p.available != 0) for p in obj.profile_list]
                    row["profile"] = obj.profile_active.name
                elif kind == "restore":
                    row["route"] = obj.device or None
                    row["title"] = ("System sounds" if obj.name == "sink-input-by-media-role:event" else obj.name)
                rows[key] = row
        self.rows = rows
        self.emit(self.onSnapshot, dict(rows=rows, server=server.server_name,
                                       settings=dict(self.settings),
                                       restoreSupported=self.restoreSupported))

    def current_object(self, row):
        if row["generation"] != self.generation:
            raise RuntimeError("The connection changed; select the item again.")
        if row["kind"] == "restore":
            obj = next((obj for obj in self.pulse.stream_restore_list() if obj.name == row["name"]), None)
        else:
            obj = getattr(self.pulse, row["kind"] + "_info")(row["index"])
        if obj is None or identity(obj) != row["identity"]:
            raise RuntimeError("This item was removed or replaced; select it again.")
        return obj

    def perform(self, command):
        row, action, value, done = command
        try:
            result = self.execute(row, action, value)
            if done:
                self.emit(done, True, result)
        except Exception as error:
            errorText = self.extensions.error_text() if pulsectl and isinstance(error, pulsectl.PulseError) else str(error)
            if done:
                self.emit(done, False, errorText)
            else:
                self.emit(self.onStatus, "Operation failed: {}".format(errorText))

    def write_saved(self, obj):
        """Wait for asynchronous route metadata before another edit reads it."""
        self.pulse.stream_restore_write(obj, mode="replace", apply_immediately=True)
        server = self.pulse.server_info()
        defaultName = server.default_source_name if obj.name.startswith("source-output") else server.default_sink_name
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            current = next((item for item in self.pulse.stream_restore_list() if item.name == obj.name), None)
            if current is not None:
                routeMatches = current.device == obj.device or (not current.device and obj.device == defaultName)
                volumeMatches = len(current.volume.values) == len(obj.volume.values) and all(
                    abs(a - b) < 0.0001 for a, b in zip(current.volume.values, obj.volume.values))
                if routeMatches and volumeMatches and bool(current.mute) == bool(obj.mute):
                    return
            time.sleep(0.05)
        raise RuntimeError("The server has not confirmed the saved stream settings. Refresh to check their current state.")

    def execute(self, row, action, value):
        if action == "refresh":
            self.read_settings()
            return "Refreshed."
        if action == "setting":
            if row is not None and row["generation"] != self.generation:
                raise RuntimeError("The connection changed; review the server setting again.")
            message, enabled = value
            if message not in self.settings:
                raise ValueError("This setting is unavailable.")
            pactl("send-message", "/core", message, json.dumps(bool(enabled)))
            actual = optional_message("/core", message)
            if not isinstance(actual, bool) or actual != enabled:
                raise RuntimeError("The server did not confirm the setting.")
            self.settings[message] = actual
            return "Audio setting applied."
        obj = self.current_object(row)
        kind = row["kind"]
        if action in ("route", "profile", "port", "codec") and (not isinstance(value, str) or not value):
            raise ValueError("Select an available option before applying this change.")
        if action == "volume":
            if len(value) != len(obj.volume.values) or not value:
                raise ValueError("The channel layout changed; select the item again.")
            if any(not math.isfinite(v) or v < 0 or v > 1.53 for v in value):
                raise ValueError("Volume must be between 0 and 153 percent.")
            volume = pulsectl.PulseVolumeInfo(list(value))
            if kind == "restore":
                obj.volume = volume
                self.write_saved(obj)
            else:
                self.pulse.volume_set(obj, volume)
            return "Volume applied to {}.".format(row["title"])
        if action == "mute":
            if kind == "restore":
                obj.mute = bool(value)
                self.write_saved(obj)
            else:
                self.pulse.mute(obj, bool(value))
            return "{} {}.".format(row["title"], "muted" if value else "unmuted")
        if action == "route":
            if kind == "restore" and value == FOLLOW_DEFAULT:
                obj.device = None
                self.write_saved(obj)
                return "Saved stream now follows the default device."
            deviceKind = "source" if kind == "source_output" or (
                kind == "restore" and obj.name.startswith("source-output")) else "sink"
            device = getattr(self.pulse, "get_" + deviceKind + "_by_name")(value)
            if kind == "restore":
                obj.device = device.name
                self.write_saved(obj)
            else:
                getattr(self.pulse, kind + "_move")(obj.index, device.index)
            return "Device selection applied."
        if action == "default":
            self.pulse.default_set(obj)
            return "Default device set to {}. Existing streams may retain their routing.".format(row["title"])
        if action == "port":
            self.pulse.port_set(obj, value)
            return "Port applied."
        if action == "profile":
            self.pulse.card_profile_set(obj, value)
            return "Profile applied."
        if action == "kill":
            self.extensions.kill(kind, obj.index)
            return "Stream terminated. Its application may create a new stream."
        if action == "rename":
            if not self.renameSupported:
                raise RuntimeError("Device renaming is unavailable on this audio server.")
            if kind not in ("sink", "source") or not value.strip():
                raise ValueError("Enter a device name.")
            self.extensions.rename(kind, obj.name, value.strip())
            return "Device renamed."
        if action == "offset":
            if not row["card"] or obj.port_active is None or obj.port_active.name != row.get("port"):
                raise RuntimeError("The active port changed; select the item again.")
            pactl("set-port-latency-offset", row["card"], obj.port_active.name, int(round(value * 1000)))
            return "Port latency offset applied."
        if action == "formats":
            if kind != "sink" or not value or any(v not in dict(ENCODINGS) for v in value):
                raise ValueError("Choose at least one supported encoding.")
            pactl("set-sink-formats", obj.index, ";".join(value))
            return "Digital formats applied."
        if action == "codec":
            pactl("send-message", "/card/" + obj.name + "/bluez", "switch-codec", json.dumps(value))
            return "Bluetooth codec applied."
        if action == "sticky":
            pactl("send-message", "/card/" + obj.name, "set-profile-sticky", json.dumps(bool(value)))
            return "Profile lock applied."
        if action == "peak":
            source = row.get("peakSource")
            if not source:
                raise RuntimeError("Level measurement is unavailable for this item.")
            # A separate context guarantees cleanup even if the source is cold
            # and libpulse's stream has not finished connecting after 0.4 s.
            with pulsectl.Pulse("I38 Sound Manager level measurement", connect=False) as meter:
                meter.connect(timeout=3)
                peak = meter.get_peak_sample(source, 0.4, row.get("peakStream"))
            return "Peak: {:.1f} percent; {}.".format(peak * 100,
                "silence" if peak <= 0 else "{:.1f} dBFS".format(20 * math.log10(peak)))
        if action == "advanced":
            return self.read_advanced(row, obj)
        raise ValueError("Unknown audio operation")

    def read_advanced(self, row, obj):
        if not self.hasPactl:
            raise RuntimeError("Install pactl (PulseAudio client tools) for advanced controls.")
        result = {}
        if row["kind"] == "card":
            path = "/card/" + obj.name
            codecs = optional_message(path + "/bluez", "list-codecs")
            if isinstance(codecs, list):
                result["codecs"] = [(c["name"], c.get("description") or c["name"]) for c in codecs]
                result["codec"] = optional_message(path + "/bluez", "get-codec")
            sticky = optional_message(path, "get-profile-sticky")
            if isinstance(sticky, bool):
                result["sticky"] = sticky
        elif row["kind"] == "sink":
            sinks = json.loads(pactl("--format=json", "list", "sinks"))
            sink = next((s for s in sinks if s["name"] == obj.name), None)
            if sink and "SET_FORMATS" in sink.get("flags", []):
                result["formats"] = sink.get("formats", ["pcm"])
        return result


def load_gtk():
    # Backend helpers remain importable by Python 3.6 without its own GI build.
    import gi
    gi.require_version("Atk", "1.0")
    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    global Atk, Gdk, Gio, GLib, Gtk
    from gi.repository import Atk, Gdk, Gio, GLib, Gtk


def build_application():
    load_gtk()

    def labeled(box, text, control):
        label = Gtk.Label.new_with_mnemonic(text)
        label.set_xalign(0)
        label.set_mnemonic_widget(control)
        control.get_accessible().set_name(label.get_text().rstrip(":"))
        box.pack_start(label, False, False, 0)
        box.pack_start(control, False, False, 0)
        return control

    def button(box, text, handler):
        control = Gtk.Button.new_with_mnemonic(text)
        control.connect("clicked", handler)
        box.pack_start(control, False, False, 0)
        return control

    def combo(box, label, options, active):
        control = Gtk.ComboBoxText()
        for key, text in options:
            control.append(str(key), text)
        control.set_active_id(str(active) if active is not None else None)
        labeled(box, label, control)
        return control

    def spin(box, label, value, lower, upper, step=1):
        control = Gtk.SpinButton.new_with_range(lower, upper, step)
        control.set_digits(1)
        control.set_value(value)
        labeled(box, label, control)
        return control

    class SoundPage(Gtk.Box):
        def __init__(self, window, kind, title):
            super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            self.window = window
            self.kind = kind
            self.rows = {}
            self.schema = object()
            self.drafts = set()
            self.editVersions = {}
            self.updating = False
            self.volumeSpins = []
            self.set_border_width(10)
            self.search = Gtk.SearchEntry()
            self.search.get_accessible().set_name("Find in " + title)
            labeled(self, "_Find:", self.search)
            self.showMonitors = Gtk.CheckButton.new_with_mnemonic("Show output _monitors")
            self.showMonitors.set_active(False)
            if kind == "source":
                self.pack_start(self.showMonitors, False, False, 0)
            self.store = Gtk.ListStore(object, str, str, bool)
            self.filtered = self.store.filter_new()
            self.filtered.set_visible_func(self.visible)
            self.tree = Gtk.TreeView(model=self.filtered)
            self.tree.set_headers_visible(False)
            self.tree.set_enable_search(False)
            self.tree.append_column(Gtk.TreeViewColumn("Item", Gtk.CellRendererText(), text=1))
            self.tree.get_accessible().set_name(title)
            self.tree.get_accessible().set_description(
                "Use Up and Down to select an item. Tab moves to its controls. Selection changes no audio settings.")
            self.tree.get_selection().connect("changed", self.on_selection)
            left = Gtk.ScrolledWindow()
            left.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            left.set_min_content_width(300)
            left.add(self.tree)
            self.controls = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            self.controls.set_border_width(8)
            right = Gtk.ScrolledWindow()
            right.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            right.set_min_content_width(340)
            right.add(self.controls)
            paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            paned.pack1(left, True, False)
            paned.pack2(right, True, False)
            self.pack_start(paned, True, True, 0)
            self.search.connect("search-changed", self.on_filter)
            self.showMonitors.connect("toggled", self.on_filter)

        def visible(self, model, treeIter, data):
            text = self.search.get_text().casefold()
            return text in model[treeIter][2].casefold() and (
                not model[treeIter][3] or self.showMonitors.get_active())

        def on_filter(self, *args):
            self.filtered.refilter()
            if self.selected() is None and len(self.filtered):
                self.tree.set_cursor(Gtk.TreePath.new_first())
            self.on_selection()

        def selected(self):
            model, treeIter = self.tree.get_selection().get_selected()
            return self.rows.get(model[treeIter][0]) if treeIter is not None else None

        def update_rows(self, rows):
            self.rows = {key: row for key, row in rows.items() if row["kind"] == self.kind}
            existing = set()
            treeIter = self.store.get_iter_first()
            while treeIter is not None:
                key = self.store[treeIter][0]
                if key not in self.rows:
                    if not self.store.remove(treeIter):
                        break
                    continue
                row = self.rows[key]
                text = self.row_text(row)
                if self.store[treeIter][1] != text:
                    self.store[treeIter][1] = text
                if self.store[treeIter][2] != row["title"]:
                    self.store[treeIter][2] = row["title"]
                if self.store[treeIter][3] != row["monitor"]:
                    self.store[treeIter][3] = row["monitor"]
                existing.add(key)
                treeIter = self.store.iter_next(treeIter)
            for key, row in self.rows.items():
                if key not in existing:
                    self.store.append((key, self.row_text(row), row["title"], row["monitor"]))
            self.filtered.refilter()
            if self.selected() is None and len(self.filtered):
                self.tree.set_cursor(Gtk.TreePath.new_first())
            self.on_selection()

        def row_text(self, row):
            parts = [row["title"]]
            if row["default"]:
                parts.append("Default")
            if row["mute"]:
                parts.append("Muted")
            if row["state"]:
                parts.append(row["state"].split(".")[-1])
            return "; ".join(parts)

        def on_selection(self, *args):
            row = self.selected()
            # Structural updates are rare; periodic volume/state reads reuse widgets.
            schema = None if row is None else (
                row["key"], row["generation"], row["identity"], tuple(row["channels"]),
                tuple(row["ports"]), tuple(row["profiles"]))
            if schema != self.schema:
                focus = self.window.get_focus()
                if focus is not None and focus.is_ancestor(self.controls):
                    self.tree.grab_focus()
                self.schema = schema
                self.drafts.clear()
                self.editVersions.clear()
                self.rebuild(row)
            if row:
                self.sync(row)

        def rebuild(self, row):
            for child in self.controls.get_children():
                child.destroy()
            self.volumeSpins = []
            for name in ("master", "mute", "route", "profile", "port", "offset", "boost", "link"):
                if hasattr(self, name):
                    delattr(self, name)
            if row is None:
                text = {
                    "sink_input": "No matching playback streams. Start audio playback in an application.",
                    "source_output": "No matching recording streams. Start recording in an application.",
                    "sink": "No matching output devices.",
                    "source": "No matching input devices. Show output monitors to include output capture.",
                    "card": "No matching sound cards.",
                    "restore": "The server has no saved stream settings yet." if self.window.restoreSupported
                        else "Saved stream controls are unavailable on this server."
                }[self.kind]
                label = Gtk.Label(label=text)
                label.set_line_wrap(True)
                self.controls.add(label)
                self.controls.show_all()
                return
            heading = Gtk.Label(label=row["title"])
            heading.set_line_wrap(True)
            heading.set_xalign(0)
            self.controls.add(heading)
            self.heading = heading
            if row["volumes"]:
                self.link = Gtk.CheckButton.new_with_mnemonic("_Link channels")
                self.link.set_active(max(row["volumes"]) - min(row["volumes"]) < 0.001)
                self.controls.add(self.link)
                self.boost = Gtk.CheckButton.new_with_mnemonic("Allow volume above _100 percent")
                self.boost.set_active(max(row["volumes"]) > 1.0)
                self.controls.add(self.boost)
                upper = max(153, max(row["volumes"]) * 100) if self.boost.get_active() else 100
                self.master = spin(self.controls, "_Volume (percent):", max(row["volumes"]) * 100, 0, upper)
                self.master.get_accessible().set_description("Apply volume commits this value. Unlinked channels preserve their relative balance.")
                self.master.connect("value-changed", self.on_master)
                for index, value in enumerate(row["volumes"]):
                    name = row["channels"][index] if index < len(row["channels"]) else "Channel {}".format(index + 1)
                    control = spin(self.controls, name.replace("-", " ") + " (percent):", value * 100, 0, upper)
                    control.connect("value-changed", self.on_channel, index)
                    self.volumeSpins.append(control)
                self.boost.connect("toggled", self.on_boost)
                button(self.controls, "_Apply volume", self.on_apply_volume)
                button(self.controls, "_Discard volume edits", self.on_discard)
                self.mute = Gtk.CheckButton.new_with_mnemonic("_Muted")
                self.mute.set_active(row["mute"])
                self.mute.connect("toggled", lambda b: self.mark_dirty("mute"))
                self.controls.add(self.mute)
                button(self.controls, "Apply _mute", lambda b: self.submit("mute", self.mute.get_active()))
            if self.kind in ("sink_input", "source_output", "restore"):
                deviceKind = "source" if self.kind == "source_output" or (
                    self.kind == "restore" and row["name"].startswith("source-output")) else "sink"
                options = [(r["name"], r["title"]) for r in self.window.rows.values() if r["kind"] == deviceKind]
                if self.kind == "restore":
                    options.insert(0, (FOLLOW_DEFAULT, "Follow the current default device"))
                self.routeOptions = options
                self.routeKind = deviceKind
                self.route = combo(self.controls, "_Device:", options,
                    row["route"] or (FOLLOW_DEFAULT if self.kind == "restore" else None))
                self.route.connect("changed", lambda b: self.mark_dirty("route"))
                button(self.controls, "Apply _device", lambda b: self.submit("route", self.route.get_active_id()))
            if self.kind in ("sink", "source"):
                button(self.controls, "Set as _default", lambda b: self.submit("default"))
                if row["ports"]:
                    self.port = combo(self.controls, "_Port:", [(name, "{} ({})".format(text, available))
                        for name, text, available in row["ports"]], row.get("port"))
                    self.port.connect("changed", lambda b: self.mark_dirty("port"))
                    button(self.controls, "Apply p_ort", lambda b: self.submit("port", self.port.get_active_id()))
                if row["canRename"]:
                    button(self.controls, "_Rename device…", self.on_rename)
                if row["offset"] is not None:
                    self.offset = spin(self.controls, "Latency offset (milliseconds):", row["offset"], -2000, 5000, 10)
                    self.offsetPort = row.get("port")
                    self.offset.connect("value-changed", lambda b: self.mark_dirty("offset"))
                    button(self.controls, "Apply latency offset", lambda b: self.submit("offset", self.offset.get_value()))
            if self.kind == "card":
                self.profile = combo(self.controls, "_Profile:", [(name, text + (" (unavailable)" if not available else ""))
                    for name, text, available in row["profiles"]], row["profile"])
                self.profile.connect("changed", lambda b: self.mark_dirty("profile"))
                button(self.controls, "Apply _profile", lambda b: self.submit("profile", self.profile.get_active_id()))
            if "peakSource" in row:
                text = "Measure _level" if self.kind != "source_output" else "Measure input device _level"
                button(self.controls, text, lambda b: self.submit("peak"))
            if self.kind in ("sink_input", "source_output"):
                button(self.controls, "_Terminate stream…", self.on_kill)
            if self.kind in ("sink", "card"):
                button(self.controls, "Ad_vanced controls…", self.on_advanced)
            button(self.controls, "_Details…", self.on_details)
            self.controls.show_all()

        def sync(self, row):
            self.updating = True
            try:
                if self.heading.get_text() != row["title"]:
                    self.heading.set_text(row["title"])
                if hasattr(self, "route"):
                    options = [(r["name"], r["title"]) for r in self.window.rows.values() if r["kind"] == self.routeKind]
                    if self.kind == "restore":
                        options.insert(0, (FOLLOW_DEFAULT, "Follow the current default device"))
                    if options != self.routeOptions:
                        selected = self.route.get_active_id()
                        self.route.remove_all()
                        for key, title in options:
                            self.route.append(key, title)
                        self.route.set_active_id(selected)
                        self.routeOptions = options
                if self.volumeSpins and "volume" not in self.drafts:
                    for control, value in zip(self.volumeSpins, row["volumes"]):
                        if value * 100 > control.get_adjustment().get_upper():
                            self.boost.set_active(True)
                        control.set_value(value * 100)
                        if control.get_accessible().get_description() != volume_text(value):
                            control.get_accessible().set_description(volume_text(value))
                    self.master.set_value(max(row["volumes"]) * 100)
                if self.volumeSpins and "mute" not in self.drafts:
                    self.mute.set_active(row["mute"])
                for field in ("route", "profile", "port"):
                    if field not in self.drafts and hasattr(self, field):
                        value = row.get(field)
                        if field == "route" and self.kind == "restore" and not value:
                            value = FOLLOW_DEFAULT
                        getattr(self, field).set_active_id(value)
                if hasattr(self, "offset") and "offset" not in self.drafts and row["offset"] is not None:
                    self.offset.set_value(row["offset"])
                    self.offsetPort = row.get("port")
            finally:
                self.updating = False

        def mark_dirty(self, field):
            if not self.updating:
                self.drafts.add(field)
                self.editVersions[field] = self.editVersions.get(field, 0) + 1

        def on_boost(self, control):
            # Unchecking boost is an explicit edit and can reduce pending values.
            upper = 153 if control.get_active() else 100
            for widget in [self.master] + self.volumeSpins:
                widget.set_range(0, upper)

        def on_master(self, control):
            if self.updating:
                return
            self.updating = True
            values = scale_channels([s.get_value() / 100 for s in self.volumeSpins],
                                    control.get_value(), self.link.get_active())
            for widget, value in zip(self.volumeSpins, values):
                widget.set_value(value * 100)
            self.updating = False
            self.mark_dirty("volume")

        def on_channel(self, control, index):
            if self.updating:
                return
            self.updating = True
            if self.link.get_active():
                for widget in self.volumeSpins:
                    widget.set_value(control.get_value())
            self.master.set_value(max(s.get_value() for s in self.volumeSpins))
            self.updating = False
            self.mark_dirty("volume")

        def on_apply_volume(self, button):
            for control in self.volumeSpins:
                control.update()
            self.submit("volume", [control.get_value() / 100 for control in self.volumeSpins])

        def on_discard(self, button):
            self.drafts.discard("volume")
            self.editVersions["volume"] = self.editVersions.get("volume", 0) + 1
            if self.selected():
                self.sync(self.selected())

        def submit(self, action, value=None, completion=None, rowOverride=None):
            row = rowOverride if rowOverride is not None else self.selected()
            if row is None or self.window.backend is None:
                return
            if action == "offset" and row.get("port") != self.offsetPort:
                self.window.set_status("The active port changed. Select another device, then return before setting its offset.", True)
                return
            originalSchema = self.schema
            editVersion = self.editVersions.get(action, 0)
            self.window.set_status("Working…")

            def done(success, result):
                if self.window.closed:
                    return
                self.window.set_status(("Advanced controls loaded." if action == "advanced" else str(result))
                                       if success else "Operation failed: " + str(result), True)
                if success and self.schema == originalSchema and self.editVersions.get(action, 0) == editVersion:
                    self.drafts.discard(action)
                if success and completion:
                    completion(result, row)
            self.window.backend.request(dict(row), action, value, done)

        def on_kill(self, button):
            row = self.selected()
            if row is None:
                return
            dialog = Gtk.MessageDialog(transient_for=self.window, modal=True,
                message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.OK_CANCEL,
                text="Terminate {}?".format(row["title"]))
            dialog.format_secondary_text("This disconnects this audio stream. The application may start another stream.")
            dialog.set_default_response(Gtk.ResponseType.CANCEL)
            response = dialog.run()
            dialog.destroy()
            if response == Gtk.ResponseType.OK:
                self.submit("kill", rowOverride=row)

        def on_rename(self, button):
            row = self.selected()
            if row is None:
                return
            dialog = Gtk.Dialog(title="Rename device", transient_for=self.window, modal=True)
            dialog.add_buttons("_Cancel", Gtk.ResponseType.CANCEL, "_Rename", Gtk.ResponseType.OK)
            dialog.set_default_response(Gtk.ResponseType.OK)
            entry = Gtk.Entry()
            entry.set_text(row["title"])
            entry.set_activates_default(True)
            labeled(dialog.get_content_area(), "Device _name:", entry)
            dialog.show_all()
            response = dialog.run()
            name = entry.get_text()
            dialog.destroy()
            if response == Gtk.ResponseType.OK:
                self.submit("rename", name, rowOverride=row)

        def on_details(self, button):
            row = self.selected()
            if row is None:
                return
            lines = [row["title"], "Name: " + row["name"], "State: " + row["state"],
                     "Muted: " + str(row["mute"]), "Default: " + str(row["default"])]
            if row["routeTitle"]:
                lines.append("Device: " + row["routeTitle"])
            for index, value in enumerate(row["volumes"]):
                name = row["channels"][index] if index < len(row["channels"]) else str(index + 1)
                lines.append("{}: {}".format(name, volume_text(value)))
            lines.append("Base volume: " + volume_text(row["base"]))
            lines.extend("{}: {}".format(key, value) for key, value in sorted(row["properties"].items()))
            dialog = Gtk.Dialog(title="Sound details", transient_for=self.window, modal=True)
            dialog.add_button("_Close", Gtk.ResponseType.CLOSE)
            dialog.set_default_size(650, 450)
            view = Gtk.TextView()
            view.set_editable(False)
            view.set_cursor_visible(True)
            view.set_accepts_tab(False)
            view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            view.get_accessible().set_name("Sound details")
            view.get_buffer().set_text("\n".join(lines))
            scroll = Gtk.ScrolledWindow()
            scroll.add(view)
            dialog.get_content_area().pack_start(scroll, True, True, 0)
            dialog.show_all()
            view.grab_focus()
            dialog.run()
            dialog.destroy()

        def on_advanced(self, button):
            self.submit("advanced", completion=self.show_advanced)

        def show_advanced(self, result, row):
            dialog = Gtk.Dialog(title="Advanced sound controls", transient_for=self.window, modal=True)
            dialog.add_buttons("_Close", Gtk.ResponseType.CLOSE)
            box = dialog.get_content_area()
            box.set_spacing(8)
            box.set_border_width(12)
            resultStatus = Gtk.Entry()
            resultStatus.set_editable(False)
            resultStatus.set_text("Changes apply only when their Apply button is activated.")
            labeled(box, "_Result:", resultStatus)

            def apply(action, value):
                # Bind the original identity, even if the main list changes.
                def done(success, text):
                    text = str(text) if success else "Operation failed: " + str(text)
                    if dialog.get_visible():
                        resultStatus.set_text(text)
                        resultStatus.grab_focus()
                    else:
                        self.window.set_status(text, True)
                self.window.backend.request(row, action, value, done)

            if result.get("codecs"):
                control = combo(box, "Bluetooth _codec:", result["codecs"], result.get("codec"))
                button(box, "Apply codec", lambda b: apply("codec", control.get_active_id()))
            if "sticky" in result:
                sticky = Gtk.CheckButton.new_with_mnemonic("_Lock card profile")
                sticky.set_active(result["sticky"])
                box.add(sticky)
                button(box, "Apply profile lock", lambda b: apply("sticky", sticky.get_active()))
            if "formats" in result:
                box.add(Gtk.Label(label="Digital passthrough encodings accepted by the receiver:"))
                formats = []
                current = [name.split(",", 1)[0] for name in result["formats"]]
                for name, description in ENCODINGS:
                    control = Gtk.CheckButton(label=description)
                    control.set_active(name in current)
                    box.add(control)
                    formats.append((name, control))
                button(box, "Apply digital formats", lambda b: apply("formats", [name for name, control in formats if control.get_active()]))
            if not result:
                text = Gtk.Label(label="The audio server reports no additional controls for this item.")
                text.set_line_wrap(True)
                box.add(text)
            dialog.show_all()
            dialog.run()
            dialog.destroy()

    class SoundWindow(Gtk.ApplicationWindow):
        def __init__(self, application, backendFactory=SoundBackend):
            super().__init__(application=application, title="I38 Sound Manager")
            self.set_default_size(940, 650)
            self.closed = False
            self.rows = {}
            self.restoreSupported = None
            self.backend = None
            self.connect("destroy", self.on_destroy)
            self.connect("key-press-event", self.on_key)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            box.set_border_width(8)
            self.add(box)
            self.server = Gtk.Label(label="Connecting to the audio server…")
            self.server.set_xalign(0)
            box.pack_start(self.server, False, False, 0)
            self.notebook = Gtk.Notebook()
            self.notebook.set_scrollable(True)
            self.pages = {}
            for kind, title in zip(KINDS, TITLES):
                page = SoundPage(self, kind, title)
                self.pages[kind] = page
                self.notebook.append_page(page, Gtk.Label(label=title))
            self.settingsBox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            self.settingsBox.set_border_width(12)
            self.notebook.append_page(self.settingsBox, Gtk.Label(label="Server settings"))
            self.settingControls = {}
            self.settingSchema = None
            self.settingDrafts = set()
            self.updatingSettings = False
            box.pack_start(self.notebook, True, True, 0)
            self.status = Gtk.Entry()
            self.status.set_editable(False)
            labeled(box, "_Status:", self.status)
            buttons = Gtk.Box(spacing=8)
            box.pack_start(buttons, False, False, 0)
            button(buttons, "_Refresh", lambda b: self.refresh())
            button(buttons, "_Help", self.on_help)
            button(buttons, "_Close", lambda b: self.close())
            self.show_all()
            self.backend = backendFactory(self.on_snapshot, self.set_status, GLib.idle_add)
            self.pages["sink_input"].tree.grab_focus()

        def set_status(self, text, focus=False):
            if self.closed:
                return False
            if self.status.get_text() != text:
                self.status.set_text(text)
            if focus:
                self.status.grab_focus()
                self.status.set_position(0)
            return False

        def on_snapshot(self, snapshot):
            if self.closed:
                return False
            if snapshot is None:
                self.rows = {}
                for page in self.pages.values():
                    page.update_rows({})
                self.settingsBox.set_sensitive(False)
                self.server.set_text("Audio server disconnected. Controls are unavailable until reconnection.")
                return False
            self.rows = snapshot["rows"]
            if self.restoreSupported != snapshot["restoreSupported"]:
                self.restoreSupported = snapshot["restoreSupported"]
                self.pages["restore"].schema = object()
            if self.server.get_text() != snapshot["server"]:
                self.server.set_text(snapshot["server"])
            for page in self.pages.values():
                page.update_rows(self.rows)
            self.settingsBox.set_sensitive(True)
            self.update_settings(snapshot["settings"])
            return False

        def update_settings(self, settings):
            schema = tuple(sorted(settings))
            if schema != self.settingSchema:
                for child in self.settingsBox.get_children():
                    child.destroy()
                self.settingControls = {}
                self.settingSchema = schema
                self.settingDrafts.intersection_update(settings)
                for message, label in SERVER_SETTINGS:
                    if message not in settings:
                        continue
                    control = Gtk.CheckButton.new_with_mnemonic(label)
                    control.set_active(settings[message])
                    control.connect("toggled", self.setting_changed, message)
                    self.settingsBox.add(control)
                    self.settingControls[message] = control
                if settings:
                    button(self.settingsBox, "_Apply server settings", self.apply_settings)
                else:
                    self.settingsBox.add(Gtk.Label(label="No supported server-wide settings were reported."))
                self.settingsBox.show_all()
            self.updatingSettings = True
            try:
                for message, control in self.settingControls.items():
                    if message not in self.settingDrafts:
                        control.set_active(settings[message])
            finally:
                self.updatingSettings = False

        def setting_changed(self, control, message):
            if not self.updatingSettings:
                self.settingDrafts.add(message)

        def apply_settings(self, button):
            for message, control in self.settingControls.items():
                if message not in self.settingDrafts:
                    continue
                enabled = control.get_active()
                def done(success, text, message=message, enabled=enabled):
                    current = self.settingControls.get(message)
                    if success and current and current.get_active() == enabled:
                        self.settingDrafts.discard(message)
                    self.set_status(str(text) if success else "Operation failed: " + str(text), True)
                self.backend.request(None, "setting", (message, enabled), done)

        def refresh(self):
            if self.backend:
                self.backend.request(None, "refresh")

        def on_key(self, widget, event):
            if event.state & Gdk.ModifierType.CONTROL_MASK and event.keyval in (Gdk.KEY_Page_Up, Gdk.KEY_Page_Down):
                step = -1 if event.keyval == Gdk.KEY_Page_Up else 1
                index = (self.notebook.get_current_page() + step) % self.notebook.get_n_pages()
                self.notebook.set_current_page(index)
                page = self.notebook.get_nth_page(index)
                if isinstance(page, SoundPage):
                    page.tree.grab_focus()
                else:
                    page.child_focus(Gtk.DirectionType.TAB_FORWARD)
                return True
            if event.keyval == Gdk.KEY_Escape:
                page = self.notebook.get_nth_page(self.notebook.get_current_page())
                if isinstance(page, SoundPage) and page.search.get_text():
                    page.search.set_text("")
                    page.tree.grab_focus()
                else:
                    self.close()
                return True
            if event.keyval == Gdk.KEY_F1:
                self.on_help(None)
                return True
            return False

        def on_help(self, button):
            dialog = Gtk.MessageDialog(transient_for=self, modal=True,
                message_type=Gtk.MessageType.INFO, buttons=Gtk.ButtonsType.CLOSE,
                text="I38 Sound Manager keyboard help")
            dialog.format_secondary_text(
                "Control+Page Up and Control+Page Down change tabs. Up and Down select an item. "
                "Tab and Shift+Tab move through native controls. Type in Find to filter items. "
                "Volume, mute, routing, ports and profiles change only when you activate their Apply buttons. "
                "Set as default takes effect immediately. Unlinked channels preserve balance when changing Volume. "
                "Measure level samples audio for 0.4 seconds and reports a numeric peak in Status; "
                "a recording stream reports its input device level. "
                "Explicit action results focus Status so they can be read without interrupting background speech. "
                "Details is selectable text. Escape clears a filter, or closes the window. "
                "Profiles, ports, routing and mute can interrupt screen-reader audio. "
                "Advanced controls depend on server support. Saved streams includes System sounds when the server has stored that role.")
            dialog.run()
            dialog.destroy()

        def on_destroy(self, *args):
            self.closed = True
            if self.backend:
                self.backend.close()

    class SoundApplication(Gtk.Application):
        def __init__(self):
            super().__init__(application_id="org.stormux.I38.SoundManager", flags=Gio.ApplicationFlags.FLAGS_NONE)
            self.window = None

        def do_activate(self):
            if self.window is None:
                self.window = SoundWindow(self)
            self.window.present()

    return SoundApplication, SoundWindow


def main():
    try:
        applicationClass, windowClass = build_application()
    except (ImportError, ValueError) as error:
        print("I38 Sound Manager requires Python GObject bindings and GTK3: {}".format(error), file=sys.stderr)
        return 1
    return applicationClass().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
