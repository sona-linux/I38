"""Focused networking tests; never change the host's connections or policy."""

import os
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

import gi
gi.require_version("NM", "1.0")
from gi.repository import Gio, GLib, NM


scriptsPath = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(scriptsPath))
import network_backend as network


class FakeAp:
    def __init__(self, name=b"Example Network", flags=0, wpa=0, rsn=0, strength=70, path="/ap/1"):
        self.name = name
        self.flags = flags
        self.wpa = wpa
        self.rsn = rsn
        self.strength = strength
        self.path = path

    def get_ssid(self):
        return GLib.Bytes.new(self.name)

    def get_flags(self):
        return self.flags

    def get_wpa_flags(self):
        return self.wpa

    def get_rsn_flags(self):
        return self.rsn

    def get_strength(self):
        return self.strength

    def get_path(self):
        return self.path

    def connection_valid(self, connection):
        return bytes(connection.get_setting_wireless().get_ssid().get_data()) == self.name


def wifi_row(ap=None):
    ap = ap or FakeAp(rsn=network.ApSecurityFlags.KEY_MGMT_PSK)
    device = mock.Mock()
    device.get_path.return_value = "/devices/wifi1"
    device.get_iface.return_value = "wlan0"
    return network.NetworkRow(("device", "network"), "Example Network", "Wi-Fi", "Disconnected",
                              "70%", "WPA Personal", device, None, ap, None)


def make_backend():
    with mock.patch.object(NM.Client, "new_async"), mock.patch.object(network, "network_group_member", return_value=True):
        backend = network.NetworkBackend(mock.Mock(), mock.Mock(), mock.Mock())
    backend.client = mock.Mock()
    backend.client.get_nm_running.return_value = True
    backend.client.get_permissions_state.return_value = NM.Ternary.TRUE
    backend.client.get_permission_result.return_value = NM.ClientPermissionResult.YES
    backend.guard = mock.Mock(ready=True, error="")
    backend.agentReady = True
    backend.bus = mock.Mock()
    return backend


class PermissionTests(unittest.TestCase):
    def test_session_groups_include_primary_and_supplementary(self):
        with mock.patch.object(network.grp, "getgrnam", return_value=mock.Mock(gr_gid=42)), \
                mock.patch.object(network.os, "getgroups", return_value=[42]), \
                mock.patch.object(network.os, "getgid", return_value=7):
            self.assertTrue(network.network_group_member())
        with mock.patch.object(network.grp, "getgrnam", return_value=mock.Mock(gr_gid=42)), \
                mock.patch.object(network.os, "getgroups", return_value=[]), \
                mock.patch.object(network.os, "getgid", return_value=42):
            self.assertTrue(network.network_group_member())
        with mock.patch.object(network.grp, "getgrnam", side_effect=KeyError):
            self.assertFalse(network.network_group_member())

    def test_no_mutations_without_group_guard_or_current_permissions(self):
        for condition in ("group", "guard", "pending", "auth", "no", "unknown"):
            with self.subTest(condition=condition):
                backend = make_backend()
                if condition == "group":
                    backend.member = False
                elif condition == "guard":
                    backend.guard.ready = False
                elif condition == "pending":
                    backend.client.get_permissions_state.return_value = NM.Ternary.DEFAULT
                else:
                    backend.client.get_permission_result.return_value = {
                        "auth": NM.ClientPermissionResult.AUTH, "no": NM.ClientPermissionResult.NO,
                        "unknown": NM.ClientPermissionResult.UNKNOWN}[condition]
                row = wifi_row()._replace(active=mock.Mock())
                backend.connect_row(row, "ExamplePassword", True)
                backend.disconnect_row(row)
                backend.set_wireless(False)
                backend.scan()
                backend.client.add_and_activate_connection_async.assert_not_called()
                backend.client.activate_connection_async.assert_not_called()
                backend.client.deactivate_connection_async.assert_not_called()
                backend.bus.call.assert_not_called()
                self.assertTrue(backend.status.called)

    def test_rechecks_permissions_after_password_dialog(self):
        backend = make_backend()
        self.assertTrue(backend.authorize([network.NETWORK_CONTROL, network.MODIFY_SYSTEM]))
        backend.client.get_permission_result.return_value = NM.ClientPermissionResult.AUTH
        backend.connect_row(wifi_row(), "ExamplePassword", True)
        backend.client.add_and_activate_connection_async.assert_not_called()

    def test_saved_profile_does_not_require_modification_permission(self):
        backend = make_backend()
        backend.client.get_permission_result.side_effect = lambda permission: (
            NM.ClientPermissionResult.YES if permission == network.NETWORK_CONTROL else NM.ClientPermissionResult.NO)
        profile = mock.Mock()
        profile.get_uuid.return_value = "00000000-0000-4000-8000-000000000001"
        backend.connect_row(wifi_row()._replace(profile=profile))
        backend.client.activate_connection_async.assert_called_once()
        self.assertTrue(backend.busy)


class ProfileTests(unittest.TestCase):
    def test_scan_deduplicates_access_points_and_preserves_saved_profiles(self):
        backend = make_backend()
        backend.watch = mock.Mock()
        device = wifi_row().device
        device.get_device_type.return_value = NM.DeviceType.WIFI
        device.get_managed.return_value = True
        device.connection_valid.return_value = True
        weak = FakeAp(strength=30, rsn=network.ApSecurityFlags.KEY_MGMT_PSK)
        strong = FakeAp(strength=90, path="/ap/2", rsn=network.ApSecurityFlags.KEY_MGMT_PSK)
        firstProfile = network.new_wifi_connection(wifi_row(weak), "ExamplePassword", True)
        secondProfile = network.new_wifi_connection(wifi_row(weak), "ExamplePassword", True)
        active = mock.Mock()
        active.get_connection.return_value = firstProfile
        active.get_state.return_value = NM.ActiveConnectionState.ACTIVATED
        device.get_active_connection.return_value = active
        device.get_active_access_point.return_value = weak
        device.get_access_points.return_value = [weak, strong]
        backend.client.get_devices.return_value = [device]
        backend.client.get_connections.return_value = [firstProfile, secondProfile]
        rows = backend.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual({row.profile.get_uuid() for row in rows}, {firstProfile.get_uuid(), secondProfile.get_uuid()})
        self.assertEqual(sum(row.state == "Connected" for row in rows), 1)
        self.assertTrue(all(row.ap == weak for row in rows))
        device.filter_connections.assert_not_called()

    def test_personal_security_and_no_enterprise_downgrade(self):
        flags = network.ApSecurityFlags
        cases = [(0, 0, ""), (int(network.ApFlags.PRIVACY), 0, None),
                 (0, flags.KEY_MGMT_PSK, "wpa-psk"), (0, flags.KEY_MGMT_SAE, "sae"),
                 (0, flags.KEY_MGMT_OWE, "owe"),
                 (0, flags.KEY_MGMT_802_1X | flags.KEY_MGMT_PSK, None)]
        for apFlags, securityFlags, expected in cases:
            self.assertEqual(network.security_type(FakeAp(flags=apFlags, rsn=securityFlags))[1], expected)

    def test_saved_password_belongs_to_networkmanager(self):
        connection = network.new_wifi_connection(wifi_row(), "ExamplePassword", True)
        connection.verify()
        security = connection.get_setting_wireless_security()
        self.assertEqual(security.get_psk_flags(), NM.SettingSecretFlags.NONE)
        self.assertEqual(security.get_key_mgmt(), "wpa-psk")
        self.assertEqual(connection.get_setting_connection().get_num_permissions(), 0)
        self.assertTrue(connection.get_setting_connection().get_autoconnect())

    def test_unremembered_password_not_persistent_or_autoconnected(self):
        connection = network.new_wifi_connection(wifi_row(), "ExamplePassword", False)
        connection.verify()
        self.assertEqual(connection.get_setting_wireless_security().get_psk_flags(), NM.SettingSecretFlags.NOT_SAVED)
        self.assertFalse(connection.get_setting_connection().get_autoconnect())

    def test_ssid_bytes_and_special_characters_are_preserved(self):
        ssid = b"Example:'\\: Wi-Fi \xff"
        row = wifi_row(FakeAp(name=ssid))
        connection = network.new_wifi_connection(row, "", True)
        self.assertEqual(bytes(connection.get_setting_wireless().get_ssid().get_data()), ssid)
        self.assertIsNone(connection.get_setting_wireless_security())

    def test_invalid_passwords_and_unsupported_security_rejected(self):
        for password in ("", "short", "g" * 64):
            with self.assertRaises(ValueError):
                network.new_wifi_connection(wifi_row(), password, True)
        self.assertTrue(network.valid_password("a" * 64, "wpa-psk"))
        with self.assertRaises(ValueError):
            network.new_wifi_connection(wifi_row(FakeAp(rsn=network.ApSecurityFlags.KEY_MGMT_802_1X)), "ExamplePassword", True)

    def test_activation_acknowledgement_is_not_connection_success(self):
        backend = make_backend()
        active = mock.Mock()
        active.get_state.return_value = NM.ActiveConnectionState.ACTIVATING
        backend.client.activate_connection_finish.return_value = active
        backend.pending = {"active": None, "name": "Example Network"}
        backend.busy = True
        backend.on_activated(backend.client, object(), False)
        self.assertTrue(backend.busy)
        backend.status.assert_not_called()
        active.get_state.return_value = NM.ActiveConnectionState.ACTIVATED
        backend.check_activation(active)
        self.assertFalse(backend.busy)
        backend.status.assert_called_with("Connected to Example Network.")

    def test_secret_agent_rejects_unrelated_and_noninteractive_requests(self):
        backend = make_backend()
        backend.client.get_dbus_name_owner.return_value = ":1.20"
        backend.pending = {"uuid": "00000000-0000-4000-8000-000000000001"}
        for sender, requestedUuid, flags in ((":1.21", backend.pending["uuid"], 1),
                                             (":1.20", "00000000-0000-4000-8000-000000000002", 1),
                                             (":1.20", backend.pending["uuid"], 0)):
            invocation = mock.Mock()
            settings = {"connection": {"uuid": GLib.Variant("s", requestedUuid)},
                        network.SECURITY_SETTING: {"key-mgmt": GLib.Variant("s", "wpa-psk")}}
            backend.handle_secret(None, sender, network.SECRET_PATH, network.SECRET_INTERFACE, "GetSecrets",
                                  GLib.Variant("(a{sa{sv}}osasu)", (settings, "/profile/1", network.SECURITY_SETTING, [], flags)), invocation)
            invocation.return_dbus_error.assert_called_once()
        backend.password.assert_not_called()

    def test_cancelled_password_returns_error_and_releases_request(self):
        backend = make_backend()
        invocation = mock.Mock()
        backend.secretRequest = ("/profile/1", invocation)
        backend.cancel_secret()
        invocation.return_dbus_error.assert_called_once()
        self.assertIsNone(backend.secretRequest)


AUTHORITY_XML = """<node><interface name="org.freedesktop.PolicyKit1.Authority">
<method name="RegisterAuthenticationAgent"><arg type="(sa{sv})" direction="in"/>
<arg type="s" direction="in"/><arg type="s" direction="in"/></method>
<method name="UnregisterAuthenticationAgent"><arg type="(sa{sv})" direction="in"/>
<arg type="s" direction="in"/></method></interface></node>"""


@unittest.skipUnless(os.environ.get("I38_PRIVATE_NETWORK_TEST") == "1", "run with a private session bus")
class PromptGuardTests(unittest.TestCase):
    def setUp(self):
        address = os.environ["DBUS_SESSION_BUS_ADDRESS"]
        flags = Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
        self.service = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
        self.client = Gio.DBusConnection.new_for_address_sync(address, flags, None, None)
        self.calls = []
        self.service.register_object(network.POLKIT_PATH, Gio.DBusNodeInfo.new_for_xml(AUTHORITY_XML).interfaces[0],
                                      self.authority_call, None, None)
        self.service.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                               GLib.Variant("(su)", (network.POLKIT_NAME, 0)), None, Gio.DBusCallFlags.NONE, 2000, None)
        self.status = mock.Mock()
        self.guard = network.PromptGuard(self.client, mock.Mock(), self.status)
        self.wait_for(lambda: self.guard.ready)

    def authority_call(self, bus, sender, path, interface, method, parameters, invocation):
        self.calls.append((method, parameters.unpack()))
        invocation.return_value(GLib.Variant("()", ()))

    def wait_for(self, condition):
        context = GLib.MainContext.default()
        deadline = time.monotonic() + 4
        while not condition() and time.monotonic() < deadline:
            while context.pending():
                context.iteration(False)
            time.sleep(0.002)
        self.assertTrue(condition(), "D-Bus operation timed out")

    def tearDown(self):
        self.guard.close()
        self.wait_for(lambda: any(call[0] == "UnregisterAuthenticationAgent" for call in self.calls))
        self.client.close_sync(None)
        self.service.close_sync(None)

    def test_registration_is_only_for_this_process_and_late_challenge_is_declined(self):
        method, args = self.calls[0]
        subject = args[0]
        self.assertEqual(subject[0], "unix-process")
        self.assertEqual(subject[1]["pid"], os.getpid())
        self.assertEqual(subject[1]["uid"], os.getuid())
        self.assertGreater(subject[1]["start-time"], 0)
        replies = []

        def replied(bus, result, data):
            try:
                bus.call_finish(result)
                replies.append("unexpected success")
            except GLib.Error as error:
                replies.append(Gio.DBusError.get_remote_error(error))

        self.service.call(self.client.get_unique_name(), network.AUTH_PATH,
                           network.POLKIT_NAME + ".AuthenticationAgent", "BeginAuthentication",
                           GLib.Variant("(sssa{ss}sa(sa{sv}))", ("org.example.network", "Authenticate", "", {}, "cookie", [])),
                           None, Gio.DBusCallFlags.NONE, 2000, None, replied, None)
        self.wait_for(lambda: bool(replies))
        self.assertEqual(replies, [network.POLKIT_NAME + ".Error.Cancelled"])
        self.assertIn("no password dialog", self.status.call_args[0][0])

    def test_wifi_password_request_and_reply_use_real_dbus(self):
        backend = make_backend()
        backend.client.get_dbus_name_owner.return_value = self.service.get_unique_name()
        profile = network.new_wifi_connection(wifi_row(), "ExamplePassword", True)
        backend.client.get_connection_by_uuid.return_value = profile
        backend.pending = {"uuid": profile.get_uuid(), "name": "Example Network"}
        requests = []

        def password(name, keyMgmt, canRemember, answered):
            requests.append((name, keyMgmt, canRemember))
            answered("ReplacementPassword", False)

        backend.password = password
        objectId = self.client.register_object(network.SECRET_PATH,
            Gio.DBusNodeInfo.new_for_xml(network.SECRET_XML).interfaces[0], backend.handle_secret, None, None)
        replies = []

        def replied(bus, result, data):
            replies.append(bus.call_finish(result).unpack()[0])

        settings = {"connection": {"uuid": GLib.Variant("s", profile.get_uuid())},
                    network.SECURITY_SETTING: {"key-mgmt": GLib.Variant("s", "wpa-psk")}}
        self.service.call(self.client.get_unique_name(), network.SECRET_PATH, network.SECRET_INTERFACE, "GetSecrets",
            GLib.Variant("(a{sa{sv}}osasu)", (settings, "/profile/1", network.SECURITY_SETTING, [], 1)),
            None, Gio.DBusCallFlags.NONE, 2000, None, replied, None)
        try:
            self.wait_for(lambda: bool(replies))
            self.assertEqual(requests, [("Example Network", "wpa-psk", True)])
            self.assertEqual(replies[0][network.SECURITY_SETTING]["psk"], "ReplacementPassword")
            self.assertIsNone(backend.secretRequest)
        finally:
            self.client.unregister_object(objectId)


if __name__ == "__main__":
    unittest.main()
