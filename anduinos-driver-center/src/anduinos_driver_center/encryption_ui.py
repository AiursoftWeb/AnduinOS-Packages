"""Encryption coverage using the same read-only facts as the navigation row."""

import gettext
import json
import re
import secrets
import subprocess
import threading

from gi.repository import Adw, GLib, Gtk
from anduinos_secureboot.boot_chain import unlock_keyboards

from .encryption import EncryptionState
from .operation_ui import OperationWindow

_ = gettext.gettext
HELPER = "/usr/libexec/anduinos-driver-center/encryption-helper"
AUTO_DECRYPTION_DOC_URL = (
    "https://docs.anduinos.com/Skills/System-Management/Why-No-Automatic-Disk-Decryption.html"
)


def _open_uri(window, url: str) -> None:
    launcher = Gtk.UriLauncher.new(url)
    launcher.launch(window if isinstance(window, Gtk.Window) else None, None, None)


def confirm_open_auto_decryption_doc(window) -> Adw.MessageDialog:
    dialog = Adw.MessageDialog(
        transient_for=window if isinstance(window, Gtk.Window) else None,
        heading=_("Open documentation in browser?"),
        body=_(
            "AnduinOS requires a disk password at boot instead of passwordless "
            "automatic decryption to keep your encrypted data protected against "
            "pre-boot and recovery tampering.\n\n"
            "Open the documentation page below in your web browser?\n%s"
        ) % AUTO_DECRYPTION_DOC_URL,
    )
    dialog.add_response("cancel", _("Cancel"))
    dialog.add_response("open", _("Yes, Open Documentation"))
    dialog.set_default_response("open")
    dialog.set_close_response("cancel")
    dialog.set_response_appearance("open", Adw.ResponseAppearance.SUGGESTED)
    dialog.connect(
        "response",
        lambda _dialog, response: _open_uri(window, AUTO_DECRYPTION_DOC_URL)
        if response == "open"
        else None,
    )
    dialog.present()
    return dialog


def _encryption_coverage(state: EncryptionState) -> str:
    if state.root.encrypted is True:
        if state.home.encrypted is False or state.disk_swap == "plaintext":
            return "partial"
        if state.home.encrypted is True and state.disk_swap in {"encrypted", "none"}:
            return "full"
        return "unknown"
    if state.root.encrypted is False:
        if state.home.encrypted is True or state.disk_swap == "encrypted":
            return "partial"
        return "unencrypted"
    return "unknown"


def encryption_summary(state: EncryptionState) -> str:
    coverage = _encryption_coverage(state)
    if coverage == "full":
        return _("Encrypted")
    if coverage == "partial":
        return _("Partially encrypted")
    if coverage == "unencrypted":
        return _("Not encrypted")
    return _("Unknown")


def encryption_pill_class(state: EncryptionState) -> str:
    coverage = _encryption_coverage(state)
    if coverage == "full":
        return "success-pill"
    if coverage == "partial":
        return "warning-pill"
    return "installed-pill"


def create_encryption_page(window, state: EncryptionState, recovery):
    page, content = window._page_shell(
        _("Disk Encryption"),
        _("Check encryption for system files, personal files and swap."),
    )
    volumes = Adw.PreferencesGroup(title=_("Encryption coverage"))
    content.append(volumes)
    for title, volume in (
        (_("System files"), state.root),
        (_("Personal files (Home)"), state.home),
    ):
        if volume.encrypted is True:
            description = _("Encrypted")
        elif volume.encrypted is False:
            description = _("Not encrypted")
        else:
            description = _("Unknown")
        if volume.filesystem:
            description += " · " + volume.filesystem
        # Encryption is optional. A plaintext installation is not a fault.
        window._add_state_row(
            volumes, title, description,
            True if volume.encrypted is True else None,
        )

    swap_labels = {
        "encrypted": _("Encrypted"),
        "plaintext": _("Unencrypted disk swap is active"),
        "none": _("No disk swap is active"),
        "unknown": _("Unknown"),
    }
    window._add_state_row(
        volumes, _("Disk swap"), swap_labels[state.disk_swap],
        True if state.disk_swap == "encrypted" else None,
    )
    if any(item.memory for item in state.swaps):
        window._add_state_row(
            volumes, "zram", _("Memory-based swap; not a disk partition"), None,
        )
    if state.root.encrypted is True and state.disk_swap == "plaintext":
        note = Gtk.Label(
            label=_("Unencrypted swap can store personal data from memory."),
            wrap=True, xalign=0,
        )
        note.add_css_class("dim-label")
        content.append(note)

    restore = Adw.PreferencesGroup(title=_("System recovery"))
    content.append(restore)
    if state.root.filesystem == "ext4":
        window._add_state_row(
            restore, _("Snapshot Recovery Environment"),
            _("Not applicable to ext4. Use Rescue Center from the Live USB."),
            None,
        )
    elif state.root.filesystem == "btrfs":
        # These are configuration facts, not evidence of a recovery boot.
        configured = (
            recovery.partition is True
            and recovery.package.installed
            and recovery.grub_entry is True
        )
        window._add_state_row(
            restore, _("Snapshot Recovery Environment"),
            _("Configured") if configured else _("Check recovery configuration"),
            True if configured else None,
            _("Recovery Environment"),
            lambda _button: window._select_page("recovery"),
        )
    else:
        window._add_state_row(
            restore, _("Snapshot Recovery Environment"), _("Unknown"), None,
        )
    if state.root.encrypted is False:
        note = Gtk.Label(
            label=_("Enabling disk encryption on an existing installation is not supported yet. Reinstall using the latest AnduinOS ISO to enable disk encryption."),
            wrap=True, xalign=0,
        )
        note.add_css_class("dim-label")
        content.append(note)
    if state.root.encrypted is True and state.root.filesystem in {"btrfs", "ext4"}:
        management = Adw.PreferencesGroup(title=_("Unlock credentials"))
        management.set_description(_(
            "The emergency recovery key is generated by the system. Like your disk "
            "password, it unlocks the disk. Use your password normally; use the "
            "key in an emergency. Keep it outside this computer."
        ))
        content.append(management)
        if unlock_keyboards():
            row = Adw.ActionRow(title=_("Boot unlock keyboard layout"))
            button = Gtk.Button(label=_("Open"), valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda *_: BootKeyboardDialog(window).present())
            row.add_suffix(button)
            management.add(row)
        for role, authentication, label in (
            ("password", "password", _("Change disk password")),
            ("recovery", "password", _("Replace emergency recovery key")),
            ("password", "recovery", _("Reset forgotten disk password")),
        ):
            row = Adw.ActionRow(title=label)
            button = Gtk.Button(label=_("Open"), valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda _button, selected=role, using=authentication:
                           CredentialDialog(window, selected, using).present())
            row.add_suffix(button)
            management.add(row)

    info_group = Adw.PreferencesGroup()
    info_row = Adw.ActionRow(
        title=_("Why doesn't AnduinOS offer automatic decryption?"),
        subtitle=_(
            "Learn why full-disk encryption requires a boot password instead of "
            "passwordless TPM unlock."
        ),
        activatable=True,
        use_markup=False,
    )
    info_icon = Gtk.Image.new_from_icon_name("dialog-information-symbolic")
    info_icon.set_valign(Gtk.Align.CENTER)
    info_row.add_prefix(info_icon)
    arrow_icon = Gtk.Image.new_from_icon_name("go-next-symbolic")
    arrow_icon.set_valign(Gtk.Align.CENTER)
    info_row.add_suffix(arrow_icon)
    info_row.connect("activated", lambda *_: confirm_open_auto_decryption_doc(window))
    info_group.add(info_row)
    content.append(info_group)
    return page


def _bypass_payment_enabled(window) -> bool:
    if getattr(window, "_bypass_payment", False) is True:
        return True
    app_obj = window.get_application() if hasattr(window, "get_application") else None
    return app_obj is not None and getattr(app_obj, "_bypass_payment", False) is True


class BootKeyboardDialog(Adw.Window):
    def __init__(self, window):
        super().__init__(transient_for=window, modal=True, default_width=480,
                         title=_("Boot unlock keyboard layout"))
        self.window = window
        self.busy = False
        self.selected = ""
        self.layouts = []
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        for edge in ("top", "bottom", "start", "end"):
            getattr(box, "set_margin_" + edge)(24)
        self.set_content(box)
        heading = Gtk.Label(label=self.get_title(), xalign=0)
        heading.add_css_class("title-2")
        box.append(heading)
        self.message = Gtk.Label(wrap=True, xalign=0)
        box.append(self.message)
        group = Adw.PreferencesGroup()
        self.combo = Adw.ComboRow(title=_("Keyboard"))
        group.add(self.combo)
        box.append(group)
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, halign=Gtk.Align.END)
        box.append(footer)
        cancel = Gtk.Button(label=_("Close"))
        cancel.connect("clicked", lambda *_: self.close())
        footer.append(cancel)
        self.apply = Gtk.Button(label=_("Apply"), sensitive=False)
        self.apply.add_css_class("suggested-action")
        self.apply.connect("clicked", lambda *_: self.request(self.layouts[self.combo.get_selected()]))
        footer.append(self.apply)
        self.combo.connect("notify::selected", lambda *_: self.update_apply())
        self.connect("close-request", lambda *_: self.busy)
        self.request()

    def update_apply(self):
        index = self.combo.get_selected()
        self.apply.set_sensitive(not self.busy and index < len(self.layouts)
                                 and self.layouts[index] != self.selected)

    def request(self, layout=None):
        if self.busy or getattr(self.window, "_operation_running", False):
            return
        self.busy = True
        self.window._operation_running = True
        self.combo.set_sensitive(False)
        self.update_apply()
        self.message.set_label(_("Waiting for authentication…") if layout is None
                               else _("Please wait. Do not restart while this operation is running."))
        args = ["pkexec", HELPER]
        if layout is not None and _bypass_payment_enabled(self.window):
            args.append("--bypass-payment")
        args.append("encryption-keyboard")
        if layout is not None:
            args.append(layout)

        def worker():
            error_code = None
            try:
                result = subprocess.run(args, capture_output=True, text=True, check=False)
                if result.returncode == 0:
                    data = json.loads(result.stdout)
                else:
                    data = None
                    if isinstance(result.stderr, str) and "Pro activation is required" in result.stderr:
                        error_code = "pro-license-required"
            except (OSError, ValueError):
                data = None
            GLib.idle_add(self.done, data, error_code)

        threading.Thread(target=worker, daemon=True).start()

    def done(self, data, error_code=None):
        self.busy = False
        self.window._operation_running = False
        if not data:
            self.message.set_label(
                credential_error("pro-license-required")
                if error_code == "pro-license-required"
                else _("Operation Failed")
            )
            self.combo.set_sensitive(bool(self.layouts))
            self.update_apply()
            return GLib.SOURCE_REMOVE
        translations = {"de": _("German"), "fr": _("French"), "gb": _("English (UK)"), "it": _("Italian")}
        labels = {"": _("Firmware default (usually US)"),
                  **{key: translations.get(key, name) for key, name in data["layouts"].items()}}
        self.selected = data["selected"]
        self.layouts = list(labels)
        self.combo.set_model(Gtk.StringList.new(list(labels.values())))
        self.combo.set_selected(self.layouts.index(self.selected) if self.selected in self.layouts else 0)
        self.combo.set_sensitive(True)
        self.update_apply()
        self.message.set_label(_("Boot unlock will offer the selected keyboard layout and the firmware keyboard."))
        return GLib.SOURCE_REMOVE


class CredentialDialog(Adw.Window):
    """Keep secrets in this dialog and the existing privileged helper's pipe."""

    def __init__(self, window, role, authentication="password"):
        super().__init__(transient_for=window, modal=True, default_width=540)
        self.window = window
        self.role = role
        self.authentication = authentication
        self.busy = False
        self.operation = None
        self.legacy = False
        self.ready = False
        self.entries = {}
        self.set_title(
            _("Reset forgotten disk password") if authentication == "recovery"
            else _("Change disk password") if role == "password"
            else _("Replace emergency recovery key")
        )
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        for edge in ("top", "bottom", "start", "end"):
            getattr(box, "set_margin_" + edge)(24)
        self.set_content(box)
        heading = Gtk.Label(label=self.get_title(), xalign=0)
        heading.add_css_class("title-2")
        box.append(heading)
        self.message = Gtk.Label(label=_("Checking credential configuration…"), wrap=True, xalign=0)
        box.append(self.message)
        self.form = Adw.PreferencesGroup()
        box.append(self.form)
        self.current = self.entry(
            "current", _("Emergency recovery key") if authentication == "recovery"
            else _("Current disk password"),
        )
        self.recovery = self.entry("legacy_recovery", _("Current emergency recovery key"))
        self.recovery.set_visible(False)
        if role == "password":
            self.replacement = self.entry("replacement", _("New disk password"))
            self.confirmation = self.entry("confirmation", _("Confirm new disk password"))
            box.append(Gtk.Label(label=_("Use 8 to 128 printable ASCII characters. The unlock screen shows the keyboard layout in use."), wrap=True, xalign=0))
        else:
            # Show the generated key before changing the disk, so the user can
            # save it even if the machine stops before the success response.
            self.replacement = Adw.EntryRow(title=_("New emergency recovery key"))
            self.replacement.set_text(secrets.token_hex(24))
            self.replacement.set_editable(False)
            self.form.add(self.replacement)
            self.saved = Gtk.CheckButton(label=_("I have saved the new emergency recovery key outside this computer."))
            self.saved.connect("toggled", lambda *_: self.validate())
            box.append(self.saved)
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, halign=Gtk.Align.END)
        box.append(footer)
        self.cancel = Gtk.Button(label=_("Cancel"))
        self.cancel.connect("clicked", lambda *_: self.close())
        footer.append(self.cancel)
        self.apply = Gtk.Button(label=_("Apply"), sensitive=False)
        self.apply.add_css_class("suggested-action")
        self.apply.connect("clicked", self.submit)
        footer.append(self.apply)
        self.connect("close-request", self.close_requested)
        self.request("inspect")

    def entry(self, key, title):
        row = Adw.PasswordEntryRow(title=title)
        self.entries[key] = row
        self.form.add(row)
        row.connect("changed", lambda *_: self.validate())
        return row

    def validate(self):
        if not hasattr(self, "apply"):
            return
        current = self.current.get_text()
        valid = self.ready and bool(re.fullmatch(r"[ -~]{8,128}", current))
        if self.legacy:
            valid = valid and bool(self.recovery.get_text())
        if self.role == "password":
            value = self.replacement.get_text()
            valid = valid and bool(re.fullmatch(r"[ -~]{8,128}", value)) and value == self.confirmation.get_text()
        else:
            valid = valid and self.saved.get_active()
        self.apply.set_sensitive(valid and not self.busy)

    def submit(self, _button):
        self.request("change", {
            "role": self.role,
            "authentication": self.authentication,
            "current": self.current.get_text(),
            "replacement": self.replacement.get_text(),
            "legacy_recovery": self.recovery.get_text() if self.legacy else "",
        })

    def request(self, operation, payload=None):
        if self.busy or getattr(self.window, "_operation_running", False):
            self.message.set_label(credential_error("busy"))
            return
        self.busy = True
        self.window._operation_running = True
        self.guard = self.window.connect("close-request", lambda *_: self.busy)
        self.form.set_sensitive(False)
        self.cancel.set_sensitive(False)
        self.apply.set_sensitive(False)
        self.message.set_label(_("Checking credential configuration…") if operation == "inspect" else _("Updating the disk credential. Keep the computer powered on."))
        # The helper performs multiple expensive key derivations. Pulse until
        # its response arrives; it does not expose a truthful percentage.
        self.operation = OperationWindow(
            self, title=self.get_title(), message=self.message.get_label(), show_log=False,
        )
        self.operation.present()
        # Serialized input is never put in argv, environment, an operation log,
        # an exception dialog or a persistent file.
        data = None if payload is None else json.dumps(payload) + "\n"

        def worker():
            try:
                cmd = ["pkexec", HELPER]
                if operation == "change" and _bypass_payment_enabled(self.window):
                    cmd.append("--bypass-payment")
                cmd.append("encryption-" + operation)
                result = subprocess.run(
                    cmd,
                    input=data, capture_output=True, text=True, check=False,
                )
                if result.returncode in (126, 127):
                    response = {"error": "authentication-cancelled"}
                elif result.returncode != 0 and isinstance(result.stderr, str) and "Pro activation is required" in result.stderr:
                    response = {"error": "pro-license-required"}
                else:
                    response = json.loads(result.stdout)
                    if not isinstance(response, dict) or (result.returncode != 0 and "error" not in response):
                        response = {"error": "operation-failed"}
            except Exception:
                response = {"error": "operation-failed"}
            GLib.idle_add(self.done, operation, response)

        threading.Thread(target=worker, daemon=True).start()

    def done(self, operation, result):
        # Do not forward helper output to the shared operation log: this
        # response belongs to a credential transaction and may contain secrets.
        self.operation.finish(
            1 if "error" in result else 0, "", title=self.get_title(),
        )
        self.operation.destroy()
        self.operation = None
        self.busy = False
        self.window._operation_running = False
        self.window.disconnect(self.guard)
        self.form.set_sensitive(True)
        self.cancel.set_sensitive(True)
        if "error" in result:
            self.message.set_label(credential_error(result["error"]))
            if result["error"] == "setup-required":
                self.legacy = True
                self.recovery.set_visible(True)
            self.validate()
            return GLib.SOURCE_REMOVE
        if operation == "inspect":
            self.ready = True
            self.legacy = not result["managed"] and self.authentication == "password"
            self.recovery.set_visible(self.legacy)
            self.message.set_label(
                _("This earlier preview needs the current emergency recovery key once to identify its credential roles.")
                if self.legacy else
                _("Enter your emergency recovery key to set a new disk password. You do not need the forgotten password. Your emergency recovery key stays valid.")
                if self.authentication == "recovery" else
                _("The internal startup credential stays unchanged. The old credential stops working after success.")
            )
            self.validate()
        else:
            self.window._toast(_("Disk password changed.") if self.role == "password" else _("Emergency recovery key replaced."))
            self.clear()
            self.close()
            self.window.refresh()
        return GLib.SOURCE_REMOVE

    def clear(self):
        for entry in self.entries.values():
            entry.set_text("")
        self.replacement.set_text("")

    def close_requested(self, *_):
        if self.busy:
            return True
        self.clear()
        return False


def credential_error(code):
    return {
        "wrong-password": _("The current disk password is incorrect. No credential was changed."),
        "wrong-recovery-key": _("The emergency recovery key is incorrect. No credential was changed."),
        "setup-required": _("Enter the current emergency recovery key once to identify this preview's credential roles."),
        "credential-reused": _("Choose a new credential that is not already used by this disk."),
        "invalid-request": _("Check the password length, characters and confirmation."),
        "machine-unavailable": _("The internal startup credential could not be verified. Use Rescue Center from the Live USB."),
        "unsupported-layout": _("This credential layout cannot be managed automatically. No existing credential was removed."),
        "layout-changed": _("The disk configuration changed. Stop other disk tools and try again."),
        "busy": _("Another disk credential operation is running. Wait and try again."),
        "authentication-cancelled": _("Administrator authentication was cancelled."),
        "no-free-slot": _("There is no free credential slot. Existing credentials remain available."),
        "verification-failed": _("The new credential could not be verified. Keep your existing credentials and try again."),
        "pro-license-required": _("No valid online activation was found (if you replaced your motherboard, please activate online again). Open About AnduinOS to enter your activation code, or purchase AnduinOS 2 Pro."),
    }.get(code, _("The credential operation did not finish. Keep your old and new credentials, then try again using your disk password or emergency recovery key."))
