"""GTK4 Obsidian Glass modal exit password dialog spawned on Ctrl+Shift+F9 over fullscreen Kiosk."""

from __future__ import annotations

import json
import socket

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from .i18n import _  # noqa: E402
from .runtime import CONTROL_SOCK  # noqa: E402

EXIT_DIALOG_CSS = """
window.kiosk-exit-dialog {
  --view-bg-color: transparent;
  background-image:
    radial-gradient(ellipse 75% 58% at 50% 0%, color-mix(in srgb, #c8a252 14%, transparent) 0%, transparent 72%),
    linear-gradient(155deg, #171d2a 0%, #111621 58%, #0c1018 100%);
  border: 1px solid rgba(212, 178, 106, 0.28);
  box-shadow: inset 0 1px 0 rgb(255 255 255 / 22%);
}
.kiosk-exit-eyebrow {
  font-size: 11px;
  font-weight: 800;
  letter-spacing: 0.08em;
  color: #e9cf93;
}
button.kiosk-exit-cancel {
  border-radius: 999px;
  background-color: rgb(255 255 255 / 8%);
  border: 1px solid rgb(255 255 255 / 16%);
}
button.kiosk-exit-cancel:hover {
  background-color: rgb(255 255 255 / 14%);
}
"""


class KioskExitDialogApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id="com.anduinos.Kiosk.ExitDialog")

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        provider = Gtk.CssProvider()
        provider.load_from_string(EXIT_DIALOG_CSS)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def do_activate(self) -> None:
        existing = self.get_active_window()
        if existing is not None:
            existing.present()
            return

        win = Adw.ApplicationWindow(application=self, title=_("Exit Kiosk Mode"))
        win.add_css_class("kiosk-exit-dialog")
        win.set_default_size(460, 320)
        win.set_resizable(False)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(26)
        box.set_margin_bottom(26)
        box.set_margin_start(28)
        box.set_margin_end(28)

        eyebrow = Gtk.Label(label=_("ANDUINOS 2 PRO · KIOSK"))
        eyebrow.add_css_class("kiosk-exit-eyebrow")
        box.append(eyebrow)

        title = Gtk.Label(label=_("Exit AnduinOS Kiosk Mode"))
        title.add_css_class("title-2")
        box.append(title)

        sub = Gtk.Label(
            label=_(
                "Enter the Kiosk exit password to disable Kiosk Mode and reboot cleanly into the normal desktop."
            )
        )
        sub.set_wrap(True)
        sub.add_css_class("dim-label")
        sub.set_justify(Gtk.Justification.CENTER)
        box.append(sub)

        entry = Gtk.PasswordEntry()
        entry.set_show_peek_icon(True)
        entry.set_property("placeholder-text", _("Kiosk exit password"))
        box.append(entry)

        status = Gtk.Label(label="")
        status.set_wrap(True)
        status.add_css_class("error")
        box.append(status)

        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, homogeneous=True)
        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.add_css_class("kiosk-exit-cancel")
        cancel_btn.add_css_class("pill")
        cancel_btn.connect("clicked", lambda *_: win.close())

        exit_btn = Gtk.Button(label=_("Exit Kiosk & Reboot"))
        exit_btn.add_css_class("destructive-action")
        exit_btn.add_css_class("pill")

        def on_submit(*_args) -> None:
            pw = entry.get_text()
            if not pw:
                status.set_text(_("Please enter the exit password."))
                return
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                    s.settimeout(10)
                    s.connect(str(CONTROL_SOCK))
                    payload = json.dumps({"action": "exit_reboot", "password": pw}) + "\n"
                    s.sendall(payload.encode("utf-8"))
                    resp = json.loads(s.recv(4096).decode("utf-8", "replace"))
                if resp.get("ok"):
                    status.remove_css_class("error")
                    status.add_css_class("success")
                    status.set_text(_("Verified. Rebooting into normal desktop…"))
                    exit_btn.set_sensitive(False)
                    cancel_btn.set_sensitive(False)
                else:
                    if resp.get("error_code") == "INVALID_PASSWORD" or resp.get("error") == "Incorrect exit password.":
                        status.set_text(_("Incorrect exit password."))
                    else:
                        status.set_text(resp.get("error") or _("Incorrect exit password."))
                    entry.set_text("")
                    entry.grab_focus()
            except Exception as exc:
                status.set_text(f"{_('Could not reach Kiosk exit service')}: {exc}")

        exit_btn.connect("clicked", on_submit)
        entry.connect("activate", on_submit)

        btns.append(cancel_btn)
        btns.append(exit_btn)
        box.append(btns)

        win.set_content(box)
        win.present()
        entry.grab_focus()


def main() -> int:
    app = KioskExitDialogApp()
    return app.run(None)


if __name__ == "__main__":
    raise SystemExit(main())
