#!/usr/bin/env python3

# This file is part of I38.

# I38 is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation,
# either version 3 of the License, or (at your option) any later version.

# I38 is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR
# PURPOSE. See the GNU General Public License for more details.

# You should have received a copy of the GNU General Public License along with I38. If not, see <https://www.gnu.org/licenses/>.

"""Accessible, ordinary-user NetworkManager panel for I38.

Copyright (C) 2026 I38 contributors
SPDX-License-Identifier: GPL-3.0-or-later
"""

import sys

import gi

gi.require_version("Atk", "1.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Atk, Gdk, Gio, Gtk

try:
    from network_backend import (MODIFY_SYSTEM, NETWORK_CONTROL, NM, NetworkBackend,
                                 security_type, valid_password)
except (ImportError, ValueError):
    NetworkBackend = None


def labeled_entry(labelText, entry):
    label = Gtk.Label.new_with_mnemonic(labelText)
    label.set_xalign(0)
    label.set_mnemonic_widget(entry)
    return label


class PasswordDialog(Gtk.Dialog):
    def __init__(self, parent, name, keyMgmt, canRemember):
        super().__init__(title="Wi-Fi password", transient_for=parent, modal=True)
        self.keyMgmt = keyMgmt
        self.add_button("_Cancel", Gtk.ResponseType.CANCEL)
        self.connectButton = self.add_button("_Connect", Gtk.ResponseType.OK)
        self.set_default_response(Gtk.ResponseType.OK)
        box = self.get_content_area()
        box.set_spacing(10)
        box.set_border_width(12)
        heading = Gtk.Label(label="Enter the Wi-Fi password for {}.".format(name))
        heading.set_line_wrap(True)
        box.add(heading)
        self.entry = Gtk.Entry()
        self.entry.set_visibility(False)
        self.entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        self.entry.set_activates_default(True)
        box.add(labeled_entry("_Password:", self.entry))
        box.add(self.entry)
        show = Gtk.CheckButton.new_with_mnemonic("_Show password")
        show.connect("toggled", lambda button: self.entry.set_visibility(button.get_active()))
        box.add(show)
        self.remember = Gtk.CheckButton.new_with_mnemonic("_Remember password")
        self.remember.set_active(canRemember)
        self.remember.set_sensitive(canRemember)
        self.remember.get_accessible().set_description(
            "NetworkManager saves the password with this connection for system users."
            if canRemember else "Saving this password is not authorized. It will only be used for this attempt.")
        box.add(self.remember)
        self.validation = Gtk.Label(label="")
        self.validation.set_xalign(0)
        box.add(self.validation)
        self.entry.connect("changed", self.on_changed)
        self.on_changed(self.entry)
        self.connect("key-press-event", self.on_key)
        self.show_all()
        self.entry.grab_focus()

    def on_changed(self, entry):
        valid = valid_password(entry.get_text(), self.keyMgmt)
        self.connectButton.set_sensitive(valid)
        self.validation.set_text("" if valid else (
            "Use 8–63 characters or 64 hexadecimal digits." if self.keyMgmt == "wpa-psk"
            else "Enter a password of 1–63 UTF-8 bytes."))

    def on_key(self, widget, event):
        if event.keyval == Gdk.KEY_Escape:
            self.response(Gtk.ResponseType.CANCEL)
            return True
        return False


class NetworkWindow(Gtk.ApplicationWindow):
    def __init__(self, application, backendFactory=None):
        super().__init__(application=application, title="I38 Network")
        self.set_default_size(850, 500)
        self.backend = None
        self.passwordDialog = None
        self.resultDialog = None
        self.lastBusy = False
        self.updating = False
        self.rowsByKey = {}
        self.connect("destroy", self.on_destroy)
        self.connect("key-press-event", self.on_key)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(12)
        self.add(box)

        self.summary = Gtk.Label(label="Loading NetworkManager…")
        self.summary.set_xalign(0)
        self.summary.set_line_wrap(True)
        box.pack_start(self.summary, False, False, 0)
        self.wireless = Gtk.CheckButton.new_with_mnemonic("_Enable Wi-Fi")
        self.wireless.connect("toggled", self.on_wireless)
        box.pack_start(self.wireless, False, False, 0)

        self.search = Gtk.SearchEntry()
        self.search.get_accessible().set_name("Find connection by name prefix")
        box.pack_start(labeled_entry("_Find connection:", self.search), False, False, 0)
        box.pack_start(self.search, False, False, 0)
        # A single text column keeps a row's complete state in one accessible cell.
        self.store = Gtk.ListStore(object, str, str)
        self.filtered = self.store.filter_new()
        self.filtered.set_visible_func(self.row_visible)
        self.tree = Gtk.TreeView(model=self.filtered)
        self.tree.set_headers_visible(False)
        self.tree.set_enable_search(False)
        self.tree.get_accessible().set_name("Network connections")
        self.tree.get_accessible().set_description(
            "Use Up and Down to select a connection, then Tab to Connect, Disconnect, or Details. Selection does not change the network.")
        self.tree.append_column(Gtk.TreeViewColumn("Connection", Gtk.CellRendererText(), text=1))
        self.tree.get_selection().connect("changed", self.on_selection)
        self.tree.connect("key-press-event", self.on_list_key)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.tree)
        box.pack_start(scroll, True, True, 0)
        self.search.connect("search-changed", self.on_search)

        self.permissionText = Gtk.Label(label="Checking network permissions…")
        self.permissionText.set_xalign(0)
        self.permissionText.set_line_wrap(True)
        self.permissionText.set_selectable(True)
        box.pack_start(self.permissionText, False, False, 0)
        self.statusEntry = Gtk.Entry()
        self.statusEntry.set_editable(False)
        self.statusEntry.set_text("Loading connections…")
        self.statusEntry.get_accessible().set_role(Atk.Role.STATUSBAR)
        box.pack_start(labeled_entry("_Status:", self.statusEntry), False, False, 0)
        box.pack_start(self.statusEntry, False, False, 0)
        buttons = Gtk.Box(spacing=8)
        box.pack_start(buttons, False, False, 0)
        self.connectButton = self.add_button(buttons, "_Connect", self.on_connect)
        self.disconnectButton = self.add_button(buttons, "_Disconnect", self.on_disconnect)
        self.refreshButton = self.add_button(buttons, "_Refresh", lambda button: self.backend.scan())
        self.detailsButton = self.add_button(buttons, "De_tails", self.on_details)
        self.add_button(buttons, "Cl_ose", lambda button: self.close())
        self.show_all()
        if backendFactory is None:
            backendFactory = NetworkBackend
        if backendFactory:
            self.backend = backendFactory(self.refresh, self.on_status, self.request_password)
            self.refresh()
        else:
            self.on_status("NetworkManager's Python bindings are unavailable. Install NetworkManager/libnm 1.30 or newer and its GObject introspection data.")
            self.permissionText.set_text("Connection management is unavailable.")
            for button in (self.connectButton, self.disconnectButton, self.refreshButton, self.wireless):
                button.set_sensitive(False)
        self.tree.grab_focus()

    def add_button(self, box, text, handler):
        button = Gtk.Button.new_with_mnemonic(text)
        button.connect("clicked", handler)
        box.add(button)
        return button

    def selected_row(self):
        model, treeIter = self.tree.get_selection().get_selected()
        return self.rowsByKey.get(model[treeIter][0]) if treeIter is not None else None

    def row_visible(self, model, treeIter, data):
        return model[treeIter][2].casefold().startswith(self.search.get_text().casefold())

    def on_search(self, entry):
        self.filtered.refilter()
        if self.selected_row() is None and len(self.filtered):
            self.tree.set_cursor(Gtk.TreePath.new_first())
        self.on_selection()

    def on_list_key(self, widget, event):
        if event.state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.MOD1_MASK):
            return False
        character = Gdk.keyval_to_unicode(event.keyval)
        if character and chr(character).isprintable():
            self.search.set_text(self.search.get_text() + chr(character))
            self.search.set_position(-1)
            return True
        if event.keyval == Gdk.KEY_BackSpace:
            self.search.set_text(self.search.get_text()[:-1])
            return True
        return False

    def on_key(self, widget, event):
        if event.keyval == Gdk.KEY_Escape:
            if self.search.get_text():
                self.search.set_text("")
                self.tree.grab_focus()
            else:
                self.close()
            return True
        return False

    def refresh(self):
        if self.backend is None:
            return
        oldRow = self.selected_row()
        oldKey = oldRow.key if oldRow else None
        rows = self.backend.rows()
        self.rowsByKey = {row.key: row for row in rows}
        desiredKeys = set(self.rowsByKey)
        # Update in place: scans and signal changes never rebuild the focused list.
        treeIter = self.store.get_iter_first()
        existing = set()
        while treeIter is not None:
            key = self.store[treeIter][0]
            if key not in desiredKeys:
                if not self.store.remove(treeIter):
                    break
                continue
            existing.add(key)
            row = self.rowsByKey[key]
            text = self.row_text(row)
            if self.store[treeIter][1] != text:
                self.store[treeIter][1] = text
            if self.store[treeIter][2] != row.name:
                self.store[treeIter][2] = row.name
            treeIter = self.store.iter_next(treeIter)
        for row in rows:
            if row.key not in existing:
                self.store.append((row.key, self.row_text(row), row.name))
        selected = self.selected_row()
        if selected is None:
            firstPath = None
            for modelRow in self.filtered:
                row = self.rowsByKey[modelRow[0]]
                if firstPath is None:
                    firstPath = modelRow.path
                if row.key == oldKey or (oldKey is None and row.active):
                    firstPath = modelRow.path
                    break
            if firstPath is not None:
                self.tree.set_cursor(firstPath)
        client = self.backend.client
        self.updating = True
        self.wireless.set_active(bool(client and client.wireless_get_enabled()))
        self.updating = False
        if not client or not client.get_nm_running():
            self.summary.set_text("NetworkManager is unavailable.")
        else:
            if self.statusEntry.get_text() == "Loading connections…":
                self.statusEntry.set_text("Select a connection, then choose Connect or Disconnect.")
            connectivity = client.get_connectivity()
            descriptions = {NM.ConnectivityState.FULL: "Internet connectivity confirmed",
                            NM.ConnectivityState.PORTAL: "Network sign-in may be required",
                            NM.ConnectivityState.LIMITED: "Limited connectivity",
                            NM.ConnectivityState.NONE: "No Internet connectivity",
                            NM.ConnectivityState.UNKNOWN: "Internet connectivity not checked"}
            activeNames = [row.name for row in rows if row.state == "Connected"]
            self.summary.set_text("{}. {}. {} connections listed.".format(
                "Connected: " + ", ".join(activeNames) if activeNames else "No active wired or Wi-Fi connection",
                descriptions.get(connectivity, "Internet connectivity unknown"), len(rows)))
        self.on_selection()
        self.refreshButton.set_sensitive(bool(client and not self.backend.busy and
                                               not self.backend.permission_problem([NM.ClientPermission.WIFI_SCAN])))
        self.wireless.set_sensitive(bool(client and not self.backend.busy and client.wireless_hardware_get_enabled() and
                                        not self.backend.permission_problem([NM.ClientPermission.ENABLE_DISABLE_WIFI])))
        self.lastBusy = self.backend.busy
        if not self.backend.secretRequest and self.passwordDialog is not None and self.backend.busy:
            self.passwordDialog.response(Gtk.ResponseType.CANCEL)

    def row_text(self, row, includeSignal=False):
        parts = [row.name, row.kind, row.device.get_iface(), row.state]
        if includeSignal and row.signal:
            parts.append("signal " + row.signal)
        if row.security:
            parts.append(row.security)
        if row.profile:
            parts.append("saved")
        return ", ".join(parts)

    def on_selection(self, *args):
        if not self.backend:
            return
        row = self.selected_row()
        permissions = [NETWORK_CONTROL] + ([MODIFY_SYSTEM] if row and not row.profile else [])
        problem = self.backend.permission_problem(permissions)
        self.permissionText.set_text(problem or "Connection management is authorized. Administrator passwords are never requested.")
        available = bool(row and row.state not in ("Unavailable", "Unmanaged", "Cable unplugged", "Hardware blocked", "Wi-Fi disabled"))
        supported = bool(row and (row.profile or security_type(row.ap)[1] is not None))
        self.connectButton.set_sensitive(bool(available and supported and not row.active and
                                             not problem and self.backend.agentReady and not self.backend.busy))
        self.disconnectButton.set_sensitive(bool(row and row.active and not self.backend.busy and
                                                not self.backend.permission_problem([NETWORK_CONTROL])))
        self.detailsButton.set_sensitive(row is not None)

    def on_status(self, message):
        self.statusEntry.set_text(message)
        self.statusEntry.set_tooltip_text(message)
        if self.backend and self.lastBusy and not self.backend.busy:
            self.lastBusy = False
            if self.passwordDialog:
                self.passwordDialog.response(Gtk.ResponseType.CANCEL)
            self.show_message("Network operation", message)

    def show_message(self, title, message):
        if self.resultDialog:
            self.resultDialog.destroy()
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.INFO,
                                   buttons=Gtk.ButtonsType.CLOSE, text=title)
        dialog.format_secondary_text(message)
        dialog.connect("response", lambda widget, response: widget.destroy())
        dialog.connect("destroy", self.on_result_closed)
        self.resultDialog = dialog
        dialog.show_all()

    def on_result_closed(self, dialog):
        if self.resultDialog == dialog:
            self.resultDialog = None

    def request_password(self, name, keyMgmt, canRemember, callback):
        if self.passwordDialog:
            self.passwordDialog.response(Gtk.ResponseType.CANCEL)
        dialog = PasswordDialog(self, name, keyMgmt, canRemember)
        self.passwordDialog = dialog

        def responded(widget, response):
            password = widget.entry.get_text() if response == Gtk.ResponseType.OK else None
            remember = widget.remember.get_active()
            widget.entry.set_text("")
            self.passwordDialog = None
            widget.destroy()
            callback(password, remember)

        dialog.connect("response", responded)

    def on_connect(self, button):
        row = self.selected_row()
        if not row:
            return
        permissions = [NETWORK_CONTROL] + ([] if row.profile else [MODIFY_SYSTEM])
        if not self.backend.authorize(permissions):
            return
        if row.profile or security_type(row.ap)[1] not in ("wpa-psk", "sae"):
            self.backend.connect_row(row)
            return

        def answered(password, remember):
            if password is not None:
                self.backend.connect_row(row, password, remember)

        self.request_password(row.name, security_type(row.ap)[1], True, answered)

    def on_disconnect(self, button):
        row = self.selected_row()
        if row:
            self.backend.disconnect_row(row)

    def on_wireless(self, button):
        if not self.updating and self.backend:
            self.backend.set_wireless(button.get_active())
            self.refresh()

    def on_details(self, button):
        row = self.selected_row()
        if not row:
            return
        lines = [self.row_text(row, includeSignal=True)]
        if row.profile:
            lines.append("Profile UUID: " + row.profile.get_uuid())
            lines.append("Connect automatically: " + ("Yes" if row.profile.get_setting_connection().get_autoconnect() else "No"))
        if row.ap and security_type(row.ap)[1] is None:
            lines.append("Creating profiles for this security type is not supported. Existing profiles can be activated.")
        if row.active:
            for version, config in (("IPv4", row.device.get_ip4_config()), ("IPv6", row.device.get_ip6_config())):
                if config:
                    lines.extend("{} address: {}/{}".format(version, address.get_address(), address.get_prefix()) for address in config.get_addresses())
                    if config.get_gateway():
                        lines.append("{} gateway: {}".format(version, config.get_gateway()))
                    lines.append("{} DNS: {}".format(version, ", ".join(config.get_nameservers())))
        dialog = Gtk.Dialog(title="Connection details", transient_for=self, modal=True)
        dialog.add_button("_Close", Gtk.ResponseType.CLOSE)
        view = Gtk.TextView()
        view.set_editable(False)
        view.set_accepts_tab(False)
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.get_accessible().set_name("Connection details")
        view.get_buffer().set_text("\n".join(lines))
        scroll = Gtk.ScrolledWindow()
        scroll.add(view)
        dialog.get_content_area().add(scroll)
        dialog.set_default_size(600, 350)
        dialog.connect("response", lambda widget, response: widget.destroy())
        dialog.show_all()
        view.grab_focus()

    def on_destroy(self, widget):
        if self.backend:
            self.backend.close()
        if self.passwordDialog:
            self.passwordDialog.response(Gtk.ResponseType.CANCEL)
        if self.resultDialog:
            self.resultDialog.destroy()


class NetworkApplication(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="org.stormux.I38.Network", flags=Gio.ApplicationFlags.FLAGS_NONE)

    def do_activate(self):
        window = self.get_active_window()
        if window is None:
            window = NetworkWindow(self)
        window.present()


if __name__ == "__main__":
    sys.exit(NetworkApplication().run(sys.argv))
