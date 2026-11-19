#!/usr/bin/env python3

# This file is part of I38.

# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.

# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.

# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.

"""NetworkManager operations for I38; no elevated GUI or private password store.

Copyright (C) 2026 I38 contributors
SPDX-License-Identifier: GPL-3.0-or-later
"""

import grp
import locale
import os
from collections import namedtuple
from pathlib import Path
import uuid

import gi

gi.require_version("NM", "1.0")
from gi.repository import Gio, GLib, GObject, NM

if (NM.MAJOR_VERSION, NM.MINOR_VERSION) < (1, 30):
    raise ValueError("I38 Network requires libnm 1.30 or newer.")


NM_NAME = "org.freedesktop.NetworkManager"
NM_PATH = "/org/freedesktop/NetworkManager"
POLKIT_NAME = "org.freedesktop.PolicyKit1"
POLKIT_PATH = "/org/freedesktop/PolicyKit1/Authority"
AUTH_PATH = "/org/stormux/I38/NetworkAuthentication"
SECRET_PATH = NM_PATH + "/SecretAgent"
SECRET_INTERFACE = NM_NAME + ".SecretAgent"
SECURITY_SETTING = "802-11-wireless-security"
NETWORK_CONTROL = NM.ClientPermission.NETWORK_CONTROL
MODIFY_SYSTEM = NM.ClientPermission.SETTINGS_MODIFY_SYSTEM
MODIFY_OWN = NM.ClientPermission.SETTINGS_MODIFY_OWN
ApFlags = getattr(NM, "80211ApFlags")
ApSecurityFlags = getattr(NM, "80211ApSecurityFlags")

NetworkRow = namedtuple("NetworkRow", "key name kind state signal security device profile ap active")

AUTH_XML = """<node><interface name="org.freedesktop.PolicyKit1.AuthenticationAgent">
<method name="BeginAuthentication"><arg type="s" direction="in"/>
<arg type="s" direction="in"/><arg type="s" direction="in"/>
<arg type="a{ss}" direction="in"/><arg type="s" direction="in"/>
<arg type="a(sa{sv})" direction="in"/></method>
<method name="CancelAuthentication"><arg type="s" direction="in"/></method>
</interface></node>"""

SECRET_XML = """<node><interface name="org.freedesktop.NetworkManager.SecretAgent">
<method name="GetSecrets"><arg type="a{sa{sv}}" direction="in"/>
<arg type="o" direction="in"/><arg type="s" direction="in"/>
<arg type="as" direction="in"/><arg type="u" direction="in"/>
<arg type="a{sa{sv}}" direction="out"/></method>
<method name="CancelGetSecrets"><arg type="o" direction="in"/>
<arg type="s" direction="in"/></method>
<method name="SaveSecrets"><arg type="a{sa{sv}}" direction="in"/>
<arg type="o" direction="in"/></method>
<method name="DeleteSecrets"><arg type="a{sa{sv}}" direction="in"/>
<arg type="o" direction="in"/></method>
</interface></node>"""


def network_group_member():
    """Check the groups of this session, not newly edited account records."""
    try:
        groupId = grp.getgrnam("network").gr_gid
    except KeyError:
        return False
    return groupId in set(os.getgroups()) | {os.getgid()}


def security_type(ap):
    flags = ap.get_wpa_flags() | ap.get_rsn_flags()
    if flags & (ApSecurityFlags.KEY_MGMT_802_1X | ApSecurityFlags.KEY_MGMT_EAP_SUITE_B_192):
        return "Enterprise", None
    if flags & ApSecurityFlags.KEY_MGMT_PSK:
        return "WPA Personal", "wpa-psk"
    if flags & ApSecurityFlags.KEY_MGMT_SAE:
        return "WPA3 Personal", "sae"
    if flags & (ApSecurityFlags.KEY_MGMT_OWE | ApSecurityFlags.KEY_MGMT_OWE_TM):
        return "Enhanced open", "owe"
    if ap.get_flags() & ApFlags.PRIVACY:
        return "WEP (unsupported)", None
    return "Open", ""


def valid_password(password, keyMgmt):
    if keyMgmt == "wpa-psk":
        return NM.utils_wpa_psk_valid(password)
    return keyMgmt == "sae" and 1 <= len(password.encode("utf-8")) <= 63


def new_wifi_connection(row, password, remember):
    connection = NM.SimpleConnection.new()
    setting = NM.SettingConnection.new()
    setting.props.id = row.name
    setting.props.uuid = str(uuid.uuid4())
    setting.props.type = "802-11-wireless"
    setting.props.autoconnect = remember
    connection.add_setting(setting)
    wireless = NM.SettingWireless.new()
    wireless.props.ssid = row.ap.get_ssid()
    wireless.props.mode = "infrastructure"
    connection.add_setting(wireless)
    keyMgmt = security_type(row.ap)[1]
    if keyMgmt is None:
        raise ValueError("This Wi-Fi security type is not supported by I38 Network.")
    if keyMgmt:
        security = NM.SettingWirelessSecurity.new()
        security.props.key_mgmt = keyMgmt
        if keyMgmt in ("wpa-psk", "sae"):
            if not valid_password(password, keyMgmt):
                raise ValueError("The Wi-Fi password has an invalid length or format.")
            security.props.psk = password
            security.props.psk_flags = NM.SettingSecretFlags.NONE if remember else NM.SettingSecretFlags.NOT_SAVED
        connection.add_setting(security)
    connection.normalize()
    return connection


class PromptGuard:
    """Decline polkit challenges for this process, without replacing the session agent.

    NetworkManager permits interactive authorization internally. Preflight checks
    cannot prevent a late challenge after a policy change. A unix-process agent
    takes precedence over the session agent and closes that race.
    """

    def __init__(self, bus, changed, status):
        self.bus = bus
        self.changed = changed
        self.status = status
        self.ready = False
        self.error = ""
        self.owner = None
        self.closed = False
        self.objectId = bus.register_object(
            AUTH_PATH, Gio.DBusNodeInfo.new_for_xml(AUTH_XML).interfaces[0], self.handle_call, None, None)
        self.watchId = Gio.bus_watch_name_on_connection(
            bus, POLKIT_NAME, Gio.BusNameWatcherFlags.NONE, self.on_appeared, self.on_vanished)

    def on_appeared(self, bus, name, owner):
        self.owner = owner
        startTime = int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])
        self.subject = ("unix-process", {"pid": GLib.Variant("u", os.getpid()),
                                       "start-time": GLib.Variant("t", startTime),
                                       "uid": GLib.Variant("i", os.getuid())})
        bus.call(owner, POLKIT_PATH, POLKIT_NAME + ".Authority", "RegisterAuthenticationAgent",
                 GLib.Variant("((sa{sv})ss)", (self.subject, locale.setlocale(locale.LC_MESSAGES), AUTH_PATH)),
                 None, Gio.DBusCallFlags.NONE, 10000, None, self.on_registered, owner)

    def on_registered(self, bus, result, owner):
        try:
            bus.call_finish(result)
            self.ready = not self.closed and self.owner == owner
        except GLib.Error as error:
            self.ready = False
            self.error = error.message
            self.status("Cannot protect against administrator password prompts. Connection changes are disabled.")
        self.changed()

    def on_vanished(self, bus, name):
        self.owner = None
        self.ready = False
        self.changed()

    def handle_call(self, bus, sender, path, interface, method, parameters, invocation):
        if sender != self.owner:
            invocation.return_dbus_error(POLKIT_NAME + ".Error.NotAuthorized", "Unexpected sender")
        elif method == "BeginAuthentication":
            invocation.return_dbus_error(POLKIT_NAME + ".Error.Cancelled", "I38 does not request administrator passwords")
            self.status("System policy requires administrator authorization. This operation was declined; no password dialog was opened.")
        else:
            invocation.return_value(GLib.Variant("()", ()))

    def close(self):
        self.closed = True
        self.ready = False
        Gio.bus_unwatch_name(self.watchId)
        if self.owner and hasattr(self, "subject"):
            self.bus.call(self.owner, POLKIT_PATH, POLKIT_NAME + ".Authority", "UnregisterAuthenticationAgent",
                          GLib.Variant("((sa{sv})s)", (self.subject, AUTH_PATH)), None,
                          Gio.DBusCallFlags.NONE, 5000, None, None, None)
        self.bus.unregister_object(self.objectId)


class NetworkBackend:
    def __init__(self, changed, status, password):
        self.changed = changed
        self.status = status
        self.password = password
        self.client = None
        self.guard = None
        self.agentReady = False
        self.closed = False
        self.busy = False
        self.pending = None
        self.secretRequest = None
        self.signalHandlers = []
        self.cancellable = Gio.Cancellable()
        self.refreshSource = 0
        self.member = network_group_member()
        NM.Client.new_async(self.cancellable, self.on_client_ready, None)

    def on_client_ready(self, source, result, data):
        try:
            self.client = NM.Client.new_finish(result)
        except GLib.Error:
            self.status("Cannot contact NetworkManager. Check that the NetworkManager service is running.")
            return
        if self.closed:
            return
        self.bus = self.client.get_dbus_connection()
        self.guard = PromptGuard(self.bus, self.changed, self.status)
        self.secretObjectId = self.bus.register_object(
            SECRET_PATH, Gio.DBusNodeInfo.new_for_xml(SECRET_XML).interfaces[0], self.handle_secret, None, None)
        self.client.connect("notify", self.on_notify)
        self.register_agent()
        self.changed()

    def register_agent(self):
        self.agentReady = False
        owner = self.client.get_dbus_name_owner()
        if not owner:
            return
        self.bus.call(owner, NM_PATH + "/AgentManager", NM_NAME + ".AgentManager", "RegisterWithCapabilities",
                      GLib.Variant("(su)", ("org.stormux.I38.Network", 0)), None,
                      Gio.DBusCallFlags.NONE, 10000, self.cancellable, self.on_agent_registered, owner)

    def on_agent_registered(self, bus, result, owner):
        try:
            bus.call_finish(result)
            self.agentReady = not self.closed and self.client.get_dbus_name_owner() == owner
        except GLib.Error:
            self.status("Cannot register I38's Wi-Fi password dialog. Connecting is disabled.")
        self.changed()

    def on_notify(self, obj, prop):
        if self.closed:
            return
        if prop.name == "dbus-name-owner":
            self.finish_operation("NetworkManager restarted. Review the connection state before trying again.")
            self.register_agent()
        self.schedule_refresh()

    def schedule_refresh(self, *args):
        if not self.closed and not self.refreshSource:
            self.refreshSource = GLib.timeout_add(250, self.flush_refresh)

    def flush_refresh(self):
        self.refreshSource = 0
        self.changed()
        return GLib.SOURCE_REMOVE

    def permission_problem(self, permissions):
        if not self.client or not self.client.get_nm_running():
            return "NetworkManager is not running."
        if not self.member:
            return ("Managing connections requires membership in the network group on Stormux. "
                    "Ask your administrator to add your account, then log out and back in.")
        if not self.guard or not self.guard.ready:
            if self.guard and self.guard.error:
                return "Connection changes are disabled: " + self.guard.error
            return "Connection changes are disabled until protection against administrator prompts is ready."
        if self.client.get_permissions_state() != NM.Ternary.TRUE:
            return "Waiting for NetworkManager permissions."
        for permission in permissions:
            result = self.client.get_permission_result(permission)
            if result != NM.ClientPermissionResult.YES:
                action = permission.value_nick.replace("-", " ")
                if result == NM.ClientPermissionResult.AUTH:
                    return "System policy requires administrator authorization for {}. Ask your administrator to check the network group policy.".format(action)
                if result == NM.ClientPermissionResult.UNKNOWN:
                    return "NetworkManager has not provided permission for {}.".format(action)
                return "System policy denies {} for this account.".format(action)
        return ""

    def authorize(self, permissions):
        problem = self.permission_problem(permissions)
        if problem:
            self.status(problem)
            return False
        return not self.closed

    def modification_permission(self, profile):
        setting = profile.get_setting_connection()
        return MODIFY_OWN if setting.get_num_permissions() else MODIFY_SYSTEM

    def rows(self):
        for obj, handler in self.signalHandlers:
            GObject.signal_handler_disconnect(obj, handler)
        self.signalHandlers = []
        if not self.client or not self.client.get_nm_running():
            return []
        rows = []
        for device in self.client.get_devices():
            if device.get_device_type() not in (NM.DeviceType.WIFI, NM.DeviceType.ETHERNET):
                continue
            self.watch(device)
            # filter_connections() has a documented GI ownership bug. Validate
            # individually so Python never unrefs NetworkManager's profiles.
            profiles = [p for p in self.client.get_connections() if device.connection_valid(p)]
            for profile in profiles:
                self.watch(profile)
            active = device.get_active_connection()
            activeProfile = active.get_connection() if active else None
            if active:
                self.watch(active)
            if device.get_device_type() == NM.DeviceType.WIFI:
                groups = {}
                activeAp = device.get_active_access_point()
                for ap in device.get_access_points():
                    self.watch(ap)
                    ssid = ap.get_ssid()
                    if not ssid or not ssid.get_data():
                        continue
                    groupKey = (bytes(ssid.get_data()), security_type(ap)[1], security_type(ap)[0])
                    previous = groups.get(groupKey)
                    if previous is None or ap == activeAp or (previous != activeAp and ap.get_strength() > previous.get_strength()):
                        groups[groupKey] = ap
                represented = set()
                for groupKey, ap in groups.items():
                    matches = [p for p in profiles if ap.connection_valid(p)]
                    if activeProfile in matches:
                        matches.remove(activeProfile)
                        matches.insert(0, activeProfile)
                    # Keep distinct saved profiles selectable even for identical SSIDs.
                    for profile in matches or [None]:
                        if profile:
                            represented.add(profile.get_uuid())
                        connected = active if profile and activeProfile == profile else None
                        rows.append(self.make_row(device, profile, ap, connected))
                for profile in profiles:
                    if profile.get_uuid() not in represented:
                        rows.append(self.make_row(device, profile, None, active if profile == activeProfile else None))
            else:
                for profile in profiles:
                    rows.append(self.make_row(device, profile, None, active if profile == activeProfile else None))
        return sorted(rows, key=lambda row: (row.name.casefold(), row.kind, row.key))

    def watch(self, obj):
        self.signalHandlers.append((obj, obj.connect("notify", self.schedule_refresh)))

    def make_row(self, device, profile, ap, active):
        wifi = device.get_device_type() == NM.DeviceType.WIFI
        name = profile.get_id() if profile else NM.utils_ssid_to_utf8(ap.get_ssid().get_data())
        key = (device.get_path(), profile.get_uuid() if profile else bytes(ap.get_ssid().get_data()).hex() + ":" + security_type(ap)[0])
        state = "Connected" if active and active.get_state() == NM.ActiveConnectionState.ACTIVATED else "Disconnected"
        if active and active.get_state() == NM.ActiveConnectionState.ACTIVATING:
            state = "Connecting"
        elif active and active.get_state() == NM.ActiveConnectionState.DEACTIVATING:
            state = "Disconnecting"
        elif wifi and not ap and not active:
            state = "Unavailable"
        elif not device.get_managed():
            state = "Unmanaged"
        elif wifi and not self.client.wireless_hardware_get_enabled():
            state = "Hardware blocked"
        elif wifi and not self.client.wireless_get_enabled():
            state = "Wi-Fi disabled"
        elif not wifi and not device.get_carrier():
            state = "Cable unplugged"
        security = security_type(ap)[0] if ap else ""
        return NetworkRow(key, name, "Wi-Fi" if wifi else "Ethernet", state,
                          "{}%".format(ap.get_strength()) if ap else "", security,
                          device, profile, ap, active)

    def connect_row(self, row, password="", remember=True):
        permissions = [NETWORK_CONTROL] + ([] if row.profile else [MODIFY_SYSTEM])
        if self.busy or not self.authorize(permissions):
            return
        if not self.agentReady:
            self.status("The Wi-Fi password dialog is not ready. Try again shortly.")
            return
        try:
            connection = row.profile or new_wifi_connection(row, password, remember)
        except (ValueError, GLib.Error) as error:
            self.status(str(error))
            return
        self.busy = True
        self.pending = {"uuid": connection.get_uuid(), "profile": row.profile, "device": row.device,
                        "active": None, "name": row.name}
        self.status("Connecting to {}…".format(row.name))
        if row.profile:
            self.client.activate_connection_async(connection, row.device, row.ap.get_path() if row.ap else None,
                                                   self.cancellable, self.on_activated, False)
        else:
            self.client.add_and_activate_connection_async(connection, row.device, row.ap.get_path(),
                                                          self.cancellable, self.on_activated, True)
        self.changed()

    def on_activated(self, client, result, isNew):
        try:
            active = client.add_and_activate_connection_finish(result) if isNew else client.activate_connection_finish(result)
        except GLib.Error:
            self.finish_operation("Connection could not be started. Check permissions, availability, and the Wi-Fi password.")
            return
        if not self.pending or self.closed:
            return
        self.pending["active"] = active
        active.connect("state-changed", self.on_activation_state)
        self.activationTimeout = GLib.timeout_add_seconds(120, self.on_activation_timeout)
        self.check_activation(active)

    def on_activation_state(self, active, state, reason):
        self.check_activation(active, reason)

    def check_activation(self, active, reason=0):
        if not self.pending or self.pending["active"] != active:
            return
        state = active.get_state()
        if state == NM.ActiveConnectionState.ACTIVATED:
            self.finish_operation("Connected to {}.".format(self.pending["name"]))
        elif state == NM.ActiveConnectionState.DEACTIVATED:
            detail = reason.value_nick.replace("-", " ") if hasattr(reason, "value_nick") else "unknown reason"
            self.finish_operation("Connection failed or was cancelled: {}. Check the password and network availability.".format(detail))

    def on_activation_timeout(self):
        self.activationTimeout = 0
        self.finish_operation("Connection is taking longer than expected. NetworkManager may still be trying; review its current state.")
        return GLib.SOURCE_REMOVE

    def finish_operation(self, message):
        if getattr(self, "activationTimeout", 0):
            GLib.source_remove(self.activationTimeout)
            self.activationTimeout = 0
        self.cancel_secret()
        self.pending = None
        self.busy = False
        if not self.closed:
            self.status(message)
            self.changed()

    def handle_secret(self, bus, sender, path, interface, method, parameters, invocation):
        if sender != self.client.get_dbus_name_owner():
            invocation.return_dbus_error(SECRET_INTERFACE + ".PermissionDenied", "Unexpected sender")
            return
        args = parameters.unpack()
        if method == "CancelGetSecrets":
            if self.secretRequest and self.secretRequest[0] == args[0]:
                self.cancel_secret()
            invocation.return_value(GLib.Variant("()", ()))
            return
        if method in ("SaveSecrets", "DeleteSecrets"):
            # This agent never owns or stores passwords. NetworkManager owns saved secrets.
            invocation.return_value(GLib.Variant("()", ()))
            return
        settings, connectionPath, settingName, hints, flags = args
        connectionId = settings.get("connection", {}).get("uuid")
        keyMgmt = settings.get(SECURITY_SETTING, {}).get("key-mgmt")
        if (not self.pending or connectionId != self.pending["uuid"] or
                settingName != SECURITY_SETTING or keyMgmt not in ("wpa-psk", "sae") or
                not flags & int(NM.SecretAgentGetSecretsFlags.ALLOW_INTERACTION)):
            invocation.return_dbus_error(SECRET_INTERFACE + ".NoSecrets", "No credentials available for this request")
            return
        self.cancel_secret()
        self.secretRequest = (connectionPath, invocation)
        profile = self.client.get_connection_by_uuid(connectionId)
        canRemember = bool(profile and not self.permission_problem([self.modification_permission(profile)]))

        def answered(password, remember):
            if not self.secretRequest or self.secretRequest[1] != invocation:
                return
            if password is None:
                self.cancel_secret()
                return
            if not valid_password(password, keyMgmt):
                self.cancel_secret()
                self.status("The Wi-Fi password has an invalid length or format.")
                return
            if remember and profile:
                if not self.authorize([self.modification_permission(profile)]):
                    self.cancel_secret()
                    return
                clone = NM.SimpleConnection.new_clone(profile)
                security = clone.get_setting_wireless_security()
                security.props.psk = password
                security.props.psk_flags = NM.SettingSecretFlags.NONE
                profile.update2(clone.to_dbus(NM.ConnectionSerializationFlags.ALL), NM.SettingsUpdate2Flags.TO_DISK,
                                GLib.Variant("a{sv}", {}), self.cancellable, saved, password)
            else:
                reply(password)

        def saved(profile, result, password):
            try:
                profile.update2_finish(result)
            except GLib.Error:
                self.cancel_secret()
                self.status("The password could not be saved. Check your connection permissions.")
                return
            reply(password)

        def reply(password):
            if self.secretRequest and self.secretRequest[1] == invocation:
                self.secretRequest = None
                invocation.return_value(GLib.Variant("(a{sa{sv}})", ({SECURITY_SETTING: {"psk": GLib.Variant("s", password)}},)))

        self.password(self.pending["name"], keyMgmt, canRemember, answered)

    def cancel_secret(self):
        if self.secretRequest:
            request = self.secretRequest
            self.secretRequest = None
            request[1].return_dbus_error(SECRET_INTERFACE + ".UserCanceled", "Password entry cancelled")

    def disconnect_row(self, row):
        if self.busy or not row.active or not self.authorize([NETWORK_CONTROL]):
            return
        self.busy = True
        self.client.deactivate_connection_async(row.active, self.cancellable, self.on_disconnected, None)
        self.changed()

    def on_disconnected(self, client, result, data):
        try:
            client.deactivate_connection_finish(result)
            self.finish_operation("Disconnected. NetworkManager may automatically activate another saved connection.")
        except GLib.Error:
            self.finish_operation("Could not disconnect. Check your network permissions.")

    def set_wireless(self, enabled):
        if self.busy or not self.authorize([NM.ClientPermission.ENABLE_DISABLE_WIFI]):
            return
        self.busy = True
        self.bus.call(self.client.get_dbus_name_owner(), NM_PATH, "org.freedesktop.DBus.Properties", "Set",
                      GLib.Variant("(ssv)", (NM_NAME, "WirelessEnabled", GLib.Variant("b", enabled))), None,
                      Gio.DBusCallFlags.NONE, 10000, self.cancellable, self.on_wireless_set, enabled)
        self.changed()

    def on_wireless_set(self, bus, result, enabled):
        try:
            bus.call_finish(result)
            self.finish_operation("Wi-Fi enabled." if enabled else "Wi-Fi disabled.")
        except GLib.Error:
            self.finish_operation("Could not change Wi-Fi state. Check permissions and the hardware wireless switch.")

    def scan(self):
        if not self.authorize([NM.ClientPermission.WIFI_SCAN]):
            return
        devices = [d for d in self.client.get_devices() if isinstance(d, NM.DeviceWifi) and d.get_managed()]
        if not devices or not self.client.wireless_get_enabled():
            self.status("No enabled Wi-Fi adapter is available.")
            return
        self.status("Refreshing Wi-Fi networks…")
        for device in devices:
            device.request_scan_async(self.cancellable, self.on_scanned, None)

    def on_scanned(self, device, result, data):
        try:
            device.request_scan_finish(result)
            self.status("Wi-Fi scan requested. The list will update as results arrive.")
        except GLib.Error:
            self.status("Wi-Fi scan could not be requested. Try again shortly.")
        self.changed()

    def close(self):
        self.closed = True
        self.cancellable.cancel()
        self.cancel_secret()
        if self.refreshSource:
            GLib.source_remove(self.refreshSource)
        if getattr(self, "activationTimeout", 0):
            GLib.source_remove(self.activationTimeout)
        for obj, handler in self.signalHandlers:
            GObject.signal_handler_disconnect(obj, handler)
        if self.client and hasattr(self, "secretObjectId"):
            owner = self.client.get_dbus_name_owner()
            if owner:
                self.bus.call(owner, NM_PATH + "/AgentManager", NM_NAME + ".AgentManager", "Unregister", None,
                              None, Gio.DBusCallFlags.NONE, 5000, None, None, None)
            self.bus.unregister_object(self.secretObjectId)
        if self.guard:
            self.guard.close()
