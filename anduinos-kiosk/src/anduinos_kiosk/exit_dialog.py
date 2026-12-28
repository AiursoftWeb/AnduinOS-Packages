"""GTK4 modal exit password dialog spawned on Ctrl+Shift+F9 over fullscreen Kiosk."""

from __future__ import annotations

import json
import socket

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from .i18n import _  # noqa: E402
from .runtime import CONTROL_SOCK  # noqa: E402


class KioskExitDialogApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id="com.anduinos.Kiosk.ExitDialog")

    def do_activate(self) -> None:
        existing = self.get_active_window()
        if existing is not None:
            existing.present()
            return

        win = Adw.ApplicationWindow(application=self, title=_("Exit Kiosk Mode"))
        win.set_default_size(460, 310)
        win.set_resizable(False)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(28)
        box.set_margin_bottom(28)
        box.set_margin_start(28)
        box.set_margin_end(28)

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
        cancel_btn.connect("clicked", lambda *_: win.close())

        exit_btn = Gtk.Button(label=_("Exit Kiosk & Reboot"))
        exit_btn.add_css_class("destructive-action")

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
                    status.set_text(resp.get("error", _("Incorrect exit password.")))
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
