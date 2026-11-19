#!/usr/bin/env python3
"""Run under private Xvfb/D-Bus; no host networking operations or reader changes."""

import os
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

if os.environ.get("I38_PRIVATE_NETWORK_GUI_TEST") != "1":
    raise SystemExit("Run this test with I38_PRIVATE_NETWORK_GUI_TEST=1 on a private display and bus.")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import network
from network_backend import NetworkRow
from gi.repository import Atk, Gdk, Gio, GLib, Gtk, NM

testApp = None


def get_test_app():
    global testApp
    if testApp is None:
        testApp = Gtk.Application(application_id="org.stormux.I38.NetworkTest", flags=Gio.ApplicationFlags.NON_UNIQUE)
        testApp.register(None)
    return testApp


def drain_events():
    context = GLib.MainContext.default()
    while context.pending():
        context.iteration(False)


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = get_test_app()

    def setUp(self):
        self.backend = mock.Mock()
        self.backend.client.wireless_get_enabled.return_value = True
        self.backend.client.wireless_hardware_get_enabled.return_value = True
        self.backend.client.get_nm_running.return_value = True
        self.backend.client.get_connectivity.return_value = NM.ConnectivityState.FULL
        self.backend.permission_problem.return_value = ""
        self.backend.authorize.return_value = True
        self.backend.agentReady = True
        self.backend.busy = False
        self.backend.secretRequest = None
        self.device = mock.Mock()
        self.device.get_iface.return_value = "wlan0"
        self.device.get_ip4_config.return_value = None
        self.device.get_ip6_config.return_value = None
        self.profile = mock.Mock()
        self.profile.get_uuid.return_value = "00000000-0000-4000-8000-000000000001"
        self.first = NetworkRow(("wifi", "example"), "Example Network", "Wi-Fi", "Connected", "70%",
                                "WPA Personal", self.device, self.profile, None, mock.Mock())
        self.second = self.first._replace(key=("wifi", "another"), name="Another Network", state="Disconnected", active=None)
        self.backend.rows.return_value = [self.second, self.first]
        self.window = network.NetworkWindow(self.app, lambda *args: self.backend)
        drain_events()

    def tearDown(self):
        self.window.destroy()
        drain_events()

    def test_active_selection_complete_accessible_row_and_explicit_actions(self):
        self.assertEqual(self.window.selected_row().key, self.first.key)
        accessible = self.window.tree.get_accessible()
        self.assertEqual(accessible.get_name(), "Network connections")
        cell = accessible.ref_at(1, 0)
        self.assertIn("Example Network", cell.get_name())
        self.assertIn("Connected", cell.get_name())
        self.assertNotIn("signal", cell.get_name())
        self.assertIn("signal 70%", self.window.row_text(self.first, includeSignal=True))
        self.assertFalse(self.window.connectButton.get_sensitive())
        self.assertTrue(self.window.disconnectButton.get_sensitive())
        self.window.tree.set_cursor(Gtk.TreePath.new_from_indices([0]))
        self.backend.connect_row.assert_not_called()
        self.backend.disconnect_row.assert_not_called()
        self.assertTrue(self.window.connectButton.get_sensitive())

    def test_scan_preserves_selection_focus_and_order(self):
        self.window.tree.set_cursor(Gtk.TreePath.new_from_indices([0]))
        self.window.search.grab_focus()
        drain_events()
        self.backend.rows.return_value = [self.first._replace(signal="30%"), self.second._replace(signal="90%")]
        self.window.refresh()
        self.assertEqual(self.window.selected_row().key, self.second.key)
        self.assertEqual(self.window.get_focus(), self.window.search)
        self.assertEqual([row[2] for row in self.window.store], ["Another Network", "Example Network"])

    def test_prefix_search_and_escape(self):
        self.window.search.set_text("EX")
        self.window.on_search(self.window.search)
        self.assertEqual(len(self.window.filtered), 1)
        self.assertEqual(self.window.selected_row().key, self.first.key)
        self.window.search.set_text("Network")
        self.window.on_search(self.window.search)
        self.assertEqual(len(self.window.filtered), 0)
        self.assertFalse(self.window.connectButton.get_sensitive())
        self.assertTrue(self.window.on_key(self.window, mock.Mock(keyval=Gdk.KEY_Escape)))
        self.assertEqual(self.window.search.get_text(), "")

    def test_all_restricted_controls_disabled_but_details_available(self):
        self.backend.permission_problem.return_value = "Managing connections requires membership in the network group."
        self.window.refresh()
        self.assertFalse(self.window.connectButton.get_sensitive())
        self.assertFalse(self.window.disconnectButton.get_sensitive())
        self.assertFalse(self.window.refreshButton.get_sensitive())
        self.assertFalse(self.window.wireless.get_sensitive())
        self.assertTrue(self.window.detailsButton.get_sensitive())
        self.assertIn("network group", self.window.permissionText.get_text())

    def test_password_labels_masking_validation_and_cancellation(self):
        callback = mock.Mock()
        self.window.request_password("Example Network", "wpa-psk", True, callback)
        dialog = self.window.passwordDialog
        self.assertFalse(dialog.entry.get_visibility())
        self.assertEqual(dialog.get_focus(), dialog.entry)
        self.assertFalse(dialog.connectButton.get_sensitive())
        relations = dialog.entry.get_accessible().ref_relation_set()
        self.assertIsNotNone(relations.get_relation_by_type(Atk.RelationType.LABELLED_BY))
        dialog.entry.set_text("ExamplePassword")
        self.assertTrue(dialog.connectButton.get_sensitive())
        dialog.response(Gtk.ResponseType.CANCEL)
        callback.assert_called_once_with(None, True)
        self.assertIsNone(self.window.passwordDialog)

    def test_password_success_and_no_permission_to_remember(self):
        callback = mock.Mock()
        self.window.request_password("Example Network", "sae", False, callback)
        dialog = self.window.passwordDialog
        self.assertFalse(dialog.remember.get_sensitive())
        self.assertFalse(dialog.remember.get_active())
        dialog.entry.set_text("ExamplePassword")
        dialog.response(Gtk.ResponseType.OK)
        callback.assert_called_once_with("ExamplePassword", False)

    def test_details_tab_exits_text_and_status_result_is_native_dialog(self):
        self.window.on_details(None)
        dialog = next(w for w in Gtk.Window.list_toplevels() if w.get_title() == "Connection details")
        scroll = dialog.get_content_area().get_children()[0]
        self.assertFalse(scroll.get_child().get_accepts_tab())
        dialog.response(Gtk.ResponseType.CLOSE)
        self.window.lastBusy = True
        self.window.on_status("Connected to Example Network.")
        self.assertIsInstance(self.window.resultDialog, Gtk.MessageDialog)
        self.assertEqual(self.window.statusEntry.get_text(), "Connected to Example Network.")


@unittest.skipUnless(os.environ.get("I38_NETWORK_LIVE_READONLY_TEST") == "1", "optional read-only system-service check")
class LiveBackendTests(unittest.TestCase):
    def wait_for(self, condition):
        deadline = time.monotonic() + 12
        while not condition() and time.monotonic() < deadline:
            drain_events()
            time.sleep(0.005)
        self.assertTrue(condition(), "System-service check timed out")

    def test_real_profiles_native_refresh_and_process_prompt_guard(self):
        app = get_test_app()
        window = network.NetworkWindow(app)
        backend = window.backend
        try:
            self.wait_for(lambda: backend.client and backend.guard and backend.guard.ready and backend.agentReady)
            # Repeated refreshes exercise profile lifetime and signal disconnection.
            window.refresh()
            window.refresh()
            replies = []

            def checked(bus, result, data):
                replies.append(bus.call_finish(result).unpack()[0])

            def check_authorization(flags):
                backend.bus.call(backend.guard.owner, "/org/freedesktop/PolicyKit1/Authority",
                    "org.freedesktop.PolicyKit1.Authority", "CheckAuthorization",
                    GLib.Variant("((sa{sv})sa{ss}us)", (backend.guard.subject, "org.freedesktop.policykit.exec", {}, flags, "")),
                    None, Gio.DBusCallFlags.NONE, 5000, None, checked, None)

            check_authorization(0)
            self.wait_for(lambda: bool(replies))
            if replies[0][1]:
                replies.clear()
                check_authorization(1)
                self.wait_for(lambda: bool(replies))
                self.assertFalse(replies[0][0])
                self.assertIn("no password dialog", window.statusEntry.get_text())
            else:
                # Custom policies may already allow or deny this action without a challenge.
                self.assertIsInstance(replies[0][0], bool)
        finally:
            window.destroy()
            drain_events()


if __name__ == "__main__":
    unittest.main()
