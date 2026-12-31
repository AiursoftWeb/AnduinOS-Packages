"""Encryption coverage using the same read-only facts as the navigation row."""

import gettext
import json
import re
import subprocess
import threading

from gi.repository import Adw, Gdk, Gio, GLib, Gtk
from anduinos_secureboot.grub import read_legacy_unlock_keyboard
from anduinos_secureboot.unlock_keymap import (
    detect_system_xkb_layout,
    format_layout_id,
    generate_recovery_key,
    inspect_passphrase_keymap,
    layout_differs_from_us,
    parse_layout_id,
)

from .encryption import EncryptionState
from .operation_ui import OperationWindow

_ = gettext.gettext
HELPER = "/usr/libexec/anduinos-driver-center/encryption-helper"
AUTO_DECRYPTION_DOC_URL = (
    "https://docs.anduinos.com/Skills/System-Management/Why-No-Automatic-Disk-Decryption.html"
)


def _legacy_boot_keyboard() -> str:
    try:
        return read_legacy_unlock_keyboard()
    except OSError:
        return ""


def _parse_gnome_xkb_source(value: str) -> tuple[str, str] | None:
    """Parse GNOME input-sources XKB id ('fr', 'de+nodeadkeys', or 'de(nodeadkeys)')."""
    if not isinstance(value, str) or not value:
        return None
    if "(" in value:
        layout, variant = parse_layout_id(value)
    elif "+" in value:
        parts = value.split("+")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            return None
        layout, variant = parts[0].strip(), parts[1].strip()
    else:
        layout, variant = value.strip(), ""
    if not layout:
        return None
    return layout, variant


def _gnome_input_source_layout() -> tuple[str, str] | None:
    """Read the user's active/primary XKB layout from GNOME Settings if available."""
    try:
        schema_source = Gio.SettingsSchemaSource.get_default()
        if schema_source is None or schema_source.lookup("org.gnome.desktop.input-sources", True) is None:
            return None
        settings = Gio.Settings.new("org.gnome.desktop.input-sources")
        sources = list(settings.get_value("sources").unpack())
        mru = list(settings.get_value("mru-sources").unpack())
    except Exception:
        return None

    xkb_sources = [value for kind, value in sources if kind == "xkb" and isinstance(value, str) and value]
    candidates: list[str] = []
    for kind, value in mru:
        if kind == "xkb" and isinstance(value, str) and value and (not sources or value in xkb_sources):
            candidates.append(value)
    candidates.extend(xkb_sources)

    for candidate in candidates:
        parsed = _parse_gnome_xkb_source(candidate)
        if parsed is None:
            continue
        layout, variant = parsed
        try:
            layout_differs_from_us(layout, variant)
        except ValueError:
            continue
        return layout, variant
    return None


def detect_user_xkb_layout() -> tuple[str, str]:
    """Prefer GNOME session input-sources over /etc/default/keyboard."""
    desktop_layout = _gnome_input_source_layout()
    if desktop_layout is not None:
        return desktop_layout
    return detect_system_xkb_layout()


def _valid_layout_payload(layout_pair: tuple[str, str]) -> dict[str, str]:
    layout, variant = layout_pair
    try:
        layout_differs_from_us(layout, variant)
    except ValueError:
        return {}
    layout_id = format_layout_id(layout, variant)
    return {"keyboard_layout": layout_id} if layout_id else {}


def _desktop_layout_payload() -> dict[str, str]:
    return _valid_layout_payload(detect_user_xkb_layout())


def _has_non_printable_ascii(text: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in text)


def _should_show_keymap_upgrade() -> bool:
    if _legacy_boot_keyboard():
        return True
    layout, variant = detect_user_xkb_layout()
    try:
        return layout_differs_from_us(layout, variant)
    except ValueError:
        return False


def _safe_inspect_passphrase(value: str, target_layout: tuple[str, str]):
    try:
        return inspect_passphrase_keymap(value, *target_layout)
    except ValueError:
        return inspect_passphrase_keymap(value, "us", "")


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
        if _should_show_keymap_upgrade():
            row = Adw.ActionRow(
                title=_("Upgrade boot keyboard compatibility"),
                subtitle=_("Allow unlocking with your current keyboard layout at startup without changing your password."),
            )
            button = Gtk.Button(label=_("Upgrade"), valign=Gtk.Align.CENTER)
            button.connect("clicked", lambda *_: KeymapMigrationDialog(window).present())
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


def _attach_escape_to_close(dialog):
    """Close a modal Adw.Window dialog on plain Escape unless a privileged operation is running."""
    controller = Gtk.EventControllerKey()
    controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

    def on_key_pressed(_controller, keyval, _keycode, state):
        modifiers = state & Gtk.accelerator_get_default_mod_mask()
        if keyval == Gdk.KEY_Escape and not modifiers:
            if dialog.busy:
                return True
            dialog.close()
            return True
        return False

    controller.connect("key-pressed", on_key_pressed)
    dialog.add_controller(controller)
    return controller


class KeymapMigrationDialog(Adw.Window):
    """Upgrade existing encrypted installations to layout-equivalent boot unlock."""

    def __init__(self, window):
        super().__init__(
            transient_for=window,
            modal=True,
            default_width=540,
            title=_("Upgrade boot keyboard compatibility"),
        )
        self.window = window
        self.busy = False
        self._dismissed = False
        self.operation = None
        self.legacy = False
        self.ready = False
        self.needs_migration = False
        self.needs_new_password = False
        self.target_layout = detect_user_xkb_layout()
        self.entries = {}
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
        self.current = self.entry("current", _("Current disk password"))
        self.recovery = self.entry("legacy_recovery", _("Current emergency recovery key"))
        self.recovery.set_visible(False)
        self.replacement = self.entry("replacement", _("New disk password"))
        self.replacement.set_visible(False)
        self.confirmation = self.entry("confirmation", _("Confirm new disk password"))
        self.confirmation.set_visible(False)
        self.validation_note = Gtk.Label(wrap=True, xalign=0)
        self.validation_note.add_css_class("error")
        self.validation_note.set_visible(False)
        box.append(self.validation_note)
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, halign=Gtk.Align.END)
        box.append(footer)
        self.cancel = Gtk.Button(label=_("Close"))
        self.cancel.connect("clicked", lambda *_: self.close())
        footer.append(self.cancel)
        self.apply = Gtk.Button(label=_("Upgrade"), sensitive=False)
        self.apply.add_css_class("suggested-action")
        self.apply.connect("clicked", self.submit)
        footer.append(self.apply)
        self.connect("close-request", self.close_requested)
        self._escape_controller = _attach_escape_to_close(self)
        self.request("inspect", _desktop_layout_payload() or None)

    def present(self):
        if self._dismissed:
            return
        super().present()

    def entry(self, key, title):
        row = Adw.PasswordEntryRow(title=title)
        self.entries[key] = row
        self.form.add(row)
        row.connect("changed", lambda *_: self.validate())
        return row

    def validate(self):
        if not hasattr(self, "apply"):
            return
        self.validation_note.set_visible(False)
        current = self.current.get_text()
        valid = self.ready and self.needs_migration and bool(re.fullmatch(r"[ -~]{8,128}", current))
        if current and _has_non_printable_ascii(current):
            self.validation_note.set_label(
                _("Disk password must contain 8 to 128 printable ASCII characters")
            )
            self.validation_note.set_visible(True)
            valid = False
        if self.legacy:
            valid = valid and bool(self.recovery.get_text())
        if self.needs_new_password:
            value = self.replacement.get_text()
            if value:
                if _has_non_printable_ascii(value):
                    self.validation_note.set_label(
                        _("Disk password must contain 8 to 128 printable ASCII characters")
                    )
                    self.validation_note.set_visible(True)
                    valid = False
                else:
                    analysis = _safe_inspect_passphrase(value, self.target_layout)
                    if analysis.unmappable_chars:
                        self.validation_note.set_label(
                            _("These characters cannot be used with your keyboard layout at startup: %s")
                            % " ".join(analysis.unmappable_chars)
                        )
                        self.validation_note.set_visible(True)
                        valid = False
            valid = valid and bool(re.fullmatch(r"[ -~]{8,128}", value)) and value == self.confirmation.get_text()
        self.apply.set_sensitive(valid and not self.busy)

    def submit(self, _button):
        layout_extra = _valid_layout_payload(self.target_layout)
        if self.needs_new_password:
            self.request("change", {
                "role": "password",
                "authentication": "password",
                "current": self.current.get_text(),
                "replacement": self.replacement.get_text(),
                "legacy_recovery": self.recovery.get_text() if self.legacy else "",
                **layout_extra,
            })
        else:
            self.request("migrate-keymap", {
                "current": self.current.get_text(),
                "legacy_recovery": self.recovery.get_text() if self.legacy else "",
                **layout_extra,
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
        self.message.set_label(
            _("Checking credential configuration…")
            if operation == "inspect"
            else _("Updating the disk credential. Keep the computer powered on.")
        )
        self.operation = OperationWindow(
            self, title=self.get_title(), message=self.message.get_label(), show_log=False,
        )
        self.operation.present()
        # Always close child stdin (never inherit parent stdin on inspect).
        data = "" if payload is None else json.dumps(payload) + "\n"

        def worker():
            try:
                cmd = ["pkexec", HELPER]
                if operation in {"migrate-keymap", "change"} and _bypass_payment_enabled(self.window):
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
        self.operation.finish(
            1 if "error" in result else 0, "", title=self.get_title(),
        )
        self.operation.destroy()
        self.operation = None
        self.busy = False
        self.window._operation_running = False
        self.window.disconnect(self.guard)
        if operation == "inspect" and result.get("error") == "authentication-cancelled":
            self._dismissed = True
            self.clear()
            self.close()
            return GLib.SOURCE_REMOVE
        self.form.set_sensitive(True)
        self.cancel.set_sensitive(True)
        if "error" in result:
            if result["error"] == "unmappable-characters":
                chars = result.get("unmappable_chars") or []
                self.needs_new_password = True
                self.replacement.set_visible(True)
                self.confirmation.set_visible(True)
                if chars:
                    self.message.set_label(
                        _("Your current password contains characters (%s) that cannot be mapped across keyboard layouts. Choose a new disk password below.")
                        % " ".join(chars)
                    )
                else:
                    self.message.set_label(credential_error("unmappable-characters"))
            else:
                self.message.set_label(credential_error(result["error"]))
                if result["error"] == "setup-required":
                    self.legacy = True
                    self.recovery.set_visible(True)
            self.validate()
            return GLib.SOURCE_REMOVE
        if operation == "inspect":
            self.ready = True
            target = result.get("target_layout") or ""
            if target:
                self.target_layout = parse_layout_id(target)
            self.needs_migration = bool(result.get("needs_keymap_migration"))
            if not self.needs_migration:
                self.form.set_visible(False)
                self.message.set_label(_("Boot keyboard compatibility is already up to date."))
                self.validate()
                return GLib.SOURCE_REMOVE
            self.legacy = not result["managed"]
            self.recovery.set_visible(self.legacy)
            self.message.set_label(
                _("This earlier preview needs the current emergency recovery key once to identify its credential roles.")
                if self.legacy else
                _("Enter your current disk password to enable startup unlock with your current keyboard layout.")
            )
            self.validate()
        else:
            self.window._toast(
                _("Disk password changed and boot keyboard compatibility upgraded.")
                if operation == "change"
                else _("Boot keyboard compatibility upgraded.")
            )
            self.clear()
            self.close()
            self.window.refresh()
        return GLib.SOURCE_REMOVE

    def clear(self):
        for entry in self.entries.values():
            entry.set_text("")

    def close_requested(self, *_):
        if self.busy:
            return True
        self.clear()
        return False


class CredentialDialog(Adw.Window):
    """Keep secrets in this dialog and the existing privileged helper's pipe."""

    def __init__(self, window, role, authentication="password"):
        super().__init__(transient_for=window, modal=True, default_width=540)
        self.window = window
        self.role = role
        self.authentication = authentication
        self.busy = False
        self._dismissed = False
        self.operation = None
        self.legacy = False
        self.ready = False
        self.target_layout = detect_user_xkb_layout()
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
        self.validation_note = Gtk.Label(wrap=True, xalign=0)
        self.validation_note.add_css_class("error")
        self.validation_note.set_visible(False)
        if role == "password":
            self.replacement = self.entry("replacement", _("New disk password"))
            self.confirmation = self.entry("confirmation", _("Confirm new disk password"))
            box.append(Gtk.Label(label=_("Use 8 to 128 printable ASCII characters. You can type your password with your current keyboard layout at startup."), wrap=True, xalign=0))
            box.append(self.validation_note)
        else:
            # Show the generated key before changing the disk, so the user can
            # save it even if the machine stops before the success response.
            self.replacement = Adw.EntryRow(title=_("New emergency recovery key"))
            self.replacement.set_text(generate_recovery_key())
            self.replacement.set_editable(False)
            self.form.add(self.replacement)
            self.saved = Gtk.CheckButton(label=_("I have saved the new emergency recovery key outside this computer."))
            self.saved.connect("toggled", lambda *_: self.validate())
            box.append(self.saved)
            box.append(self.validation_note)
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
        self._escape_controller = _attach_escape_to_close(self)
        self.request("inspect", _desktop_layout_payload() or None)

    def present(self):
        if self._dismissed:
            return
        super().present()

    def entry(self, key, title):
        row = Adw.PasswordEntryRow(title=title)
        self.entries[key] = row
        self.form.add(row)
        row.connect("changed", lambda *_: self.validate())
        return row

    def validate(self):
        if not hasattr(self, "apply"):
            return
        self.validation_note.set_visible(False)
        current = self.current.get_text()
        valid = self.ready and bool(re.fullmatch(r"[ -~]{8,128}", current))
        if current and _has_non_printable_ascii(current):
            self.validation_note.set_label(
                _("Disk password must contain 8 to 128 printable ASCII characters")
            )
            self.validation_note.set_visible(True)
            valid = False
        if self.legacy:
            valid = valid and bool(self.recovery.get_text())
        if self.role == "password":
            value = self.replacement.get_text()
            if value:
                if _has_non_printable_ascii(value):
                    self.validation_note.set_label(
                        _("Disk password must contain 8 to 128 printable ASCII characters")
                    )
                    self.validation_note.set_visible(True)
                    valid = False
                else:
                    analysis = _safe_inspect_passphrase(value, self.target_layout)
                    if analysis.unmappable_chars:
                        self.validation_note.set_label(
                            _("These characters cannot be used with your keyboard layout at startup: %s")
                            % " ".join(analysis.unmappable_chars)
                        )
                        self.validation_note.set_visible(True)
                        valid = False
            valid = valid and bool(re.fullmatch(r"[ -~]{8,128}", value)) and value == self.confirmation.get_text()
        else:
            valid = valid and self.saved.get_active()
        self.apply.set_sensitive(valid and not self.busy)

    def submit(self, _button):
        payload = {
            "role": self.role,
            "authentication": self.authentication,
            "current": self.current.get_text(),
            "replacement": self.replacement.get_text(),
            "legacy_recovery": self.recovery.get_text() if self.legacy else "",
        }
        if self.role == "password":
            payload.update(_valid_layout_payload(self.target_layout))
        self.request("change", payload)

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
        # an exception dialog or a persistent file. Always pass a closed stdin
        # pipe ("" when empty) so inspect never blocks on an inherited TTY.
        data = "" if payload is None else json.dumps(payload) + "\n"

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
        if operation == "inspect" and result.get("error") == "authentication-cancelled":
            self._dismissed = True
            self.clear()
            self.close()
            return GLib.SOURCE_REMOVE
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
            target = result.get("target_layout") or ""
            if target:
                self.target_layout = parse_layout_id(target)
            self.legacy = not result["managed"] and self.authentication == "password"
            self.recovery.set_visible(self.legacy)
            if self.legacy:
                self.message.set_label(
                    _("This earlier preview needs the current emergency recovery key once to identify its credential roles.")
                )
            elif self.authentication == "recovery":
                self.message.set_label(
                    _("Enter your emergency recovery key to set a new disk password. You do not need the forgotten password. Your emergency recovery key stays valid.")
                )
            elif (
                self.role == "recovery"
                and result.get("recovery_format") == "hex48"
                and result.get("layout_differs_from_us")
            ):
                self.message.set_label(
                    _("The internal startup credential stays unchanged. The old credential stops working after success. Replacing your legacy recovery key also makes it easier to type on non-US keyboards.")
                )
            else:
                self.message.set_label(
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
        "unmappable-characters": _("This password contains characters that cannot be mapped across keyboard layouts. Choose different characters."),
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
