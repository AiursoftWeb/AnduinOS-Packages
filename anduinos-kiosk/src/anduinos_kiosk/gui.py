"""GTK4 + Libadwaita Glass Card dual-mode Kiosk UI (4-Step Wizard + Active Status/Exit View)."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID  # noqa: E402
from .config import (  # noqa: E402
    PRESET_BY_ID,
    PRESETS,
    KioskConfig,
    apply_preset,
    hash_exit_password,
    load_public_config,
)
from .i18n import _  # noqa: E402
from .license_gate import PRO_REQUIRED_MESSAGE, is_pro_activated  # noqa: E402
from .system_ops import (  # noqa: E402
    build_target_exec,
    detect_browser_installed,
    detect_mpv_installed,
    is_btrfs_root,
    is_kiosk_active,
    is_kiosk_boot,
    list_installed_apps,
    list_non_sudo_users,
    list_system_avatars,
    read_grubenv,
)

GLASS_CSS = """
.kiosk-card {
    background: alpha(@card_bg_color, 0.88);
    border: 1px solid alpha(@window_fg_color, 0.12);
    border-radius: 16px;
    padding: 16px;
}
.kiosk-preset-btn {
    border-radius: 14px;
    padding: 14px 16px;
    border: 1px solid alpha(@window_fg_color, 0.14);
    background: alpha(@card_bg_color, 0.72);
}
.kiosk-preset-btn.selected-preset {
    border: 2px solid @accent_bg_color;
    background: alpha(@accent_bg_color, 0.14);
}
.kiosk-pro-pill {
    border-radius: 999px;
    padding: 4px 12px;
    font-weight: 700;
    font-size: 12px;
    background: alpha(#10b981, 0.18);
    color: #10b981;
}
.kiosk-step-pill {
    border-radius: 999px;
    padding: 4px 12px;
    font-size: 12px;
    font-weight: 600;
    background: alpha(@window_fg_color, 0.08);
}
.kiosk-step-pill.active-step {
    background: @accent_bg_color;
    color: @accent_fg_color;
}
.kiosk-avatar-btn {
    border-radius: 999px;
    padding: 4px;
    border: 2px solid transparent;
}
.kiosk-avatar-btn.selected-avatar {
    border-color: @accent_bg_color;
    background: alpha(@accent_bg_color, 0.16);
}
"""

HELPER_PATH = "/usr/libexec/anduinos-kiosk/kiosk-helper"


def _make_info_button(title: str, body: str) -> Gtk.MenuButton:
    btn = Gtk.MenuButton()
    btn.set_icon_name("dialog-information-symbolic")
    btn.add_css_class("flat")
    btn.add_css_class("circular")
    btn.set_valign(Gtk.Align.CENTER)
    btn.set_tooltip_text(title)

    pop = Gtk.Popover()
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.set_margin_top(12)
    box.set_margin_bottom(12)
    box.set_margin_start(14)
    box.set_margin_end(14)
    box.set_size_request(340, -1)

    hdr = Gtk.Label(label=title, xalign=0)
    hdr.add_css_class("heading")
    hdr.set_wrap(True)
    box.append(hdr)

    lbl = Gtk.Label(label=body, xalign=0)
    lbl.set_wrap(True)
    lbl.add_css_class("dim-label")
    box.append(lbl)

    pop.set_child(box)
    btn.set_popover(pop)
    return btn


class KioskWindow(Adw.ApplicationWindow):
    def __init__(
        self,
        app: Adw.Application,
        *,
        bypass_payment: bool = False,
        force_active_view: bool | None = None,
    ):
        super().__init__(application=app, title=_("Kiosk Mode"))
        self.set_default_size(860, 680)
        self.set_size_request(680, 560)
        self._bypass_payment = bypass_payment
        self._pro_ok = is_pro_activated(bypass_payment=bypass_payment)
        self._btrfs_ok = is_btrfs_root()
        self._active = is_kiosk_active() if force_active_view is None else force_active_view

        self.cfg = apply_preset(KioskConfig(), "personal_dashboard")
        self._selected_avatar: str = ""
        self._selected_browser_guard = False
        self._step_index = 0
        self._step_names = ("intro", "scenario", "account", "protect")

        self._toast_overlay = Adw.ToastOverlay()
        toolbar_view = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self._title_widget = Adw.WindowTitle(title=_("Kiosk Mode"), subtitle=_("AnduinOS 2 Pro"))
        header.set_title_widget(self._title_widget)
        toolbar_view.add_top_bar(header)

        if self._active:
            toolbar_view.set_content(self._build_active_kiosk_view())
        elif not self._pro_ok:
            toolbar_view.set_content(self._build_pro_gate_view())
        else:
            toolbar_view.set_content(self._build_wizard_view())

        self._toast_overlay.set_child(toolbar_view)
        self.set_content(self._toast_overlay)

    def _toast(self, msg: str) -> None:
        self._toast_overlay.add_toast(Adw.Toast.new(msg))

    def _run_helper(
        self,
        args: list[str],
        *,
        stdin_text: str | None = None,
        on_done=None,
    ) -> None:
        def worker() -> None:
            cmd = ["pkexec", HELPER_PATH, *args]
            proc = subprocess.run(
                cmd,
                input=stdin_text,
                capture_output=True,
                text=True,
                check=False,
            )
            payload: dict = {"ok": False, "error": proc.stderr.strip() or proc.stdout.strip() or f"Exit {proc.returncode}"}
            for line in reversed(proc.stdout.splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        payload = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        pass
            if on_done is not None:
                GLib.idle_add(on_done, payload)

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # View 0: Non-Pro Gate
    # ------------------------------------------------------------------
    def _build_pro_gate_view(self) -> Gtk.Widget:
        page = Adw.StatusPage()
        page.set_icon_name("system-lock-screen-symbolic")
        page.set_title(_("AnduinOS 2 Pro Required"))
        page.set_description(_(PRO_REQUIRED_MESSAGE))

        btn = Gtk.Button(label=_("Open About AnduinOS"))
        btn.add_css_class("suggested-action")
        btn.add_css_class("pill")
        btn.set_halign(Gtk.Align.CENTER)
        btn.connect("clicked", lambda *_: subprocess.Popen(["aosver"]))
        page.set_child(btn)
        return page

    # ------------------------------------------------------------------
    # View 1: Active Kiosk Status & Exit View (Same App to Exit!)
    # ------------------------------------------------------------------
    def _build_active_kiosk_view(self) -> Gtk.Widget:
        clamp = Adw.Clamp(maximum_size=640)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.set_margin_top(28)
        box.set_margin_bottom(28)
        box.set_margin_start(24)
        box.set_margin_end(24)

        kiosk_boot = is_kiosk_boot()
        pub = load_public_config()
        env = read_grubenv()

        status_icon = Gtk.Image.new_from_icon_name("video-display-symbolic")
        status_icon.set_pixel_size(56)
        box.append(status_icon)

        heading = Gtk.Label(
            label=_("Kiosk Mode Is Active") if kiosk_boot else _("Kiosk Mode Enabled (Bypassed on This Boot)")
        )
        heading.add_css_class("title-1")
        box.append(heading)

        sub = Gtk.Label(
            label=_(
                "Enter your Kiosk exit password below to disable Kiosk Mode and reboot cleanly into the normal desktop."
            )
        )
        sub.set_wrap(True)
        sub.add_css_class("dim-label")
        sub.set_justify(Gtk.Justification.CENTER)
        box.append(sub)

        group = Adw.PreferencesGroup(title=_("Current Kiosk Configuration"))
        preset_title = PRESET_BY_ID[pub.preset].title if pub and pub.preset in PRESET_BY_ID else (pub.preset if pub else _("Unknown"))
        user_name = pub.user if pub else _("Unknown")
        prot = env.get("anduinos_kiosk_overlay") == "1"
        prot_label = (
            _("OverlayFS Read-Only (0 Disk Write)")
            if prot
            else (
                _("Btrfs System Golden Snapshot Rollback")
                if env.get("anduinos_kiosk_rollback_root") == "1"
                else _("Writable System Disk")
            )
        )
        for title, val in (
            (_("Scenario"), preset_title),
            (_("Dedicated User"), user_name),
            (_("System Disk Protection"), prot_label),
            (_("Home Rollback"), _("Enabled") if env.get("anduinos_kiosk_rollback_home") == "1" else _("Disabled (Logins Preserved)")),
        ):
            row = Adw.ActionRow(title=title, subtitle=val)
            group.add(row)
        box.append(group)

        pw_entry = Gtk.PasswordEntry()
        pw_entry.set_show_peek_icon(True)
        pw_entry.set_property("placeholder-text", _("Enter Kiosk exit password"))
        box.append(pw_entry)

        err_lbl = Gtk.Label(label="")
        err_lbl.add_css_class("error")
        err_lbl.set_wrap(True)
        box.append(err_lbl)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, homogeneous=True)
        exit_btn = Gtk.Button(label=_("Exit Kiosk Mode & Reboot"))
        exit_btn.add_css_class("destructive-action")
        exit_btn.add_css_class("pill")

        reconf_btn = Gtk.Button(label=_("Exit & Reconfigure"))
        reconf_btn.add_css_class("pill")

        def trigger_disable(reconfigure: bool) -> None:
            pw = pw_entry.get_text()
            if not pw:
                err_lbl.set_text(_("Please enter the Kiosk exit password."))
                return
            exit_btn.set_sensitive(False)
            reconf_btn.set_sensitive(False)
            err_lbl.set_text("")
            args = ["disable", "--reboot"]
            if reconfigure:
                args.append("--reconfigure")

            def done(res: dict) -> None:
                if res.get("ok"):
                    self._toast(_("Kiosk Mode disabled. Rebooting…"))
                else:
                    exit_btn.set_sensitive(True)
                    reconf_btn.set_sensitive(True)
                    err_lbl.set_text(res.get("error", _("Failed to exit Kiosk Mode.")))

            self._run_helper(args, stdin_text=pw + "\n", on_done=done)

        exit_btn.connect("clicked", lambda *_: trigger_disable(False))
        reconf_btn.connect("clicked", lambda *_: trigger_disable(True))
        pw_entry.connect("activate", lambda *_: trigger_disable(False))

        btn_row.append(reconf_btn)
        btn_row.append(exit_btn)
        box.append(btn_row)

        clamp.set_child(box)
        scroll = Gtk.ScrolledWindow(child=clamp)
        return scroll

    # ------------------------------------------------------------------
    # View 2: 4-Step Declarative Setup Wizard
    # ------------------------------------------------------------------
    def _build_wizard_view(self) -> Gtk.Widget:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        # Step indicator bar
        step_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        step_bar.set_halign(Gtk.Align.CENTER)
        step_bar.set_margin_top(12)
        step_bar.set_margin_bottom(8)
        self._step_pills: list[Gtk.Label] = []
        for idx, label in enumerate(
            (
                _("1. Overview"),
                _("2. Scenario & Target"),
                _("3. Account & Password"),
                _("4. Protection & Launch"),
            )
        ):
            pill = Gtk.Label(label=label)
            pill.add_css_class("kiosk-step-pill")
            if idx == 0:
                pill.add_css_class("active-step")
            step_bar.append(pill)
            self._step_pills.append(pill)
        root.append(step_bar)

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self._stack.set_vexpand(True)

        self._stack.add_named(self._build_step1_intro(), "intro")
        self._stack.add_named(self._build_step2_scenario(), "scenario")
        self._stack.add_named(self._build_step3_account(), "account")
        self._stack.add_named(self._build_step4_protect(), "protect")
        root.append(self._stack)

        # Bottom navigation bar
        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        nav.set_margin_top(10)
        nav.set_margin_bottom(14)
        nav.set_margin_start(20)
        nav.set_margin_end(20)

        self._back_btn = Gtk.Button(label=_("Back"))
        self._back_btn.set_sensitive(False)
        self._back_btn.connect("clicked", self._on_back)
        nav.append(self._back_btn)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        nav.append(spacer)

        self._next_btn = Gtk.Button(label=_("Next"))
        self._next_btn.add_css_class("suggested-action")
        self._next_btn.add_css_class("pill")
        self._next_btn.connect("clicked", self._on_next)
        nav.append(self._next_btn)

        self._enable_btn = Gtk.Button(label=_("Enable Kiosk Mode & Reboot"))
        self._enable_btn.add_css_class("suggested-action")
        self._enable_btn.add_css_class("pill")
        self._enable_btn.set_visible(False)
        self._enable_btn.connect("clicked", self._on_enable_kiosk)
        nav.append(self._enable_btn)

        root.append(nav)
        return root

    def _build_step1_intro(self) -> Gtk.Widget:
        clamp = Adw.Clamp(maximum_size=720)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        box.set_margin_start(24)
        box.set_margin_end(24)

        pill = Gtk.Label(label=_("AnduinOS 2 Pro · Active"))
        pill.add_css_class("kiosk-pro-pill")
        pill.set_halign(Gtk.Align.START)
        box.append(pill)

        title = Gtk.Label(label=_("Turn This PC Into a Dedicated Appliance"), xalign=0)
        title.add_css_class("title-1")
        title.set_wrap(True)
        box.append(title)

        desc = Gtk.Label(
            label=_(
                "Kiosk Mode boots directly into your chosen web dashboard, video signage, game console, "
                "simulator rig, or public terminal — without permanently altering your normal desktop. "
                "Press Ctrl+Shift+F9 (or reopen Kiosk Mode from the menu) and enter your exit password anytime to return."
            ),
            xalign=0,
        )
        desc.set_wrap(True)
        desc.add_css_class("dim-label")
        box.append(desc)

        grid = Gtk.FlowBox()
        grid.set_max_children_per_line(2)
        grid.set_min_children_per_line(2)
        grid.set_selection_mode(Gtk.SelectionMode.NONE)
        grid.set_row_spacing(12)
        grid.set_column_spacing(12)

        for icon, head, sub in (
            ("input-gaming-symbolic", _("Gaming & Simulators"), _("Steam Big Picture, flight & train sim rigs, Kodi")),
            ("video-display-symbolic", _("Dashboards & Fridge Screens"), _("Home Assistant, Grafana, always-on displays")),
            ("applications-multimedia-symbolic", _("Digital Signage & Music"), _("Looping video folders, menus, zero-write SSD safety")),
            ("computer-symbolic", _("Public & Classroom Terminals"), _("Dedicated non-sudo account, instant reset on reboot")),
        ):
            card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            card.add_css_class("kiosk-card")
            img = Gtk.Image.new_from_icon_name(icon)
            img.set_pixel_size(28)
            card.append(img)
            tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            hl = Gtk.Label(label=head, xalign=0)
            hl.add_css_class("heading")
            sl = Gtk.Label(label=sub, xalign=0)
            sl.set_wrap(True)
            sl.add_css_class("dim-label")
            tbox.append(hl)
            tbox.append(sl)
            card.append(tbox)
            grid.append(card)
        box.append(grid)

        clamp.set_child(box)
        return Gtk.ScrolledWindow(child=clamp)

    def _build_step2_scenario(self) -> Gtk.Widget:
        clamp = Adw.Clamp(maximum_size=760)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(16)
        box.set_margin_bottom(20)
        box.set_margin_start(24)
        box.set_margin_end(24)

        hdr = Gtk.Label(label=_("Choose a Scenario Preset"), xalign=0)
        hdr.add_css_class("title-3")
        box.append(hdr)

        self._preset_buttons: dict[str, Gtk.Button] = {}
        preset_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for preset in PRESETS:
            btn = Gtk.Button()
            btn.add_css_class("kiosk-preset-btn")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            ic = Gtk.Image.new_from_icon_name(preset.icon_name)
            ic.set_pixel_size(24)
            row.append(ic)
            tb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            t1 = Gtk.Label(label=_(preset.title), xalign=0)
            t1.add_css_class("heading")
            t2 = Gtk.Label(label=_(preset.subtitle), xalign=0)
            t2.set_wrap(True)
            t2.add_css_class("dim-label")
            tb.append(t1)
            tb.append(t2)
            row.append(tb)
            btn.set_child(row)
            btn.connect("clicked", self._on_select_preset, preset.id)
            preset_box.append(btn)
            self._preset_buttons[preset.id] = btn
        box.append(preset_box)

        # Target Configuration Group
        target_grp = Adw.PreferencesGroup(title=_("What Should Launch Automatically?"))
        self._target_type_row = Adw.ComboRow(title=_("Launch Type"))
        self._target_type_keys = ["web", "video", "music", "app", "desktop", "custom"]
        self._target_type_row.set_model(
            Gtk.StringList.new(
                [
                    _("Full-Screen Web Page / Dashboard"),
                    _("Looping Video / Photo Folder (mpv)"),
                    _("Looping Music Player (mpv)"),
                    _("Single Application (e.g., GNOME Chess, Steam)"),
                    _("Restricted Public Desktop"),
                    _("Custom Command (Advanced)"),
                ]
            )
        )
        self._target_type_row.connect("notify::selected", self._on_target_type_changed)
        target_grp.add(self._target_type_row)
        box.append(target_grp)

        # Dynamic Target Stack
        self._target_stack = Gtk.Stack()

        # Web page target
        web_grp = Adw.PreferencesGroup(title=_("Web Kiosk Settings"))
        self._url_row = Adw.EntryRow(title=_("Web URL (e.g. https://grafana.local or http://homeassistant.local:8123)"))
        web_grp.add(self._url_row)

        browser_row = Adw.ActionRow(
            title=_("Web Browser Engine"),
            subtitle=_("Firefox is preinstalled; Chrome / Chromium install via system Flatpak if needed."),
        )
        bbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        bbox.set_valign(Gtk.Align.CENTER)
        self._browser_btns: dict[str, Gtk.ToggleButton] = {}
        first_btn: Gtk.ToggleButton | None = None
        for bkey, blabel in (("firefox", "Firefox"), ("chrome", "Chrome"), ("chromium", "Chromium")):
            tb = Gtk.ToggleButton(label=blabel)
            if first_btn is None:
                first_btn = tb
                tb.set_active(True)
            else:
                tb.set_group(first_btn)
            tb.connect("toggled", self._on_browser_toggled, bkey)
            bbox.append(tb)
            self._browser_btns[bkey] = tb
        browser_row.add_suffix(bbox)
        web_grp.add(browser_row)
        self._target_stack.add_named(web_grp, "web")

        # Media target (video / music)
        media_grp = Adw.PreferencesGroup(title=_("Media Playback Settings (mpv)"))
        self._media_dir_row = Adw.EntryRow(title=_("Local Media Folder Path (e.g. /home/kiosk/Videos)"))
        media_grp.add(self._media_dir_row)
        self._media_shuffle_row = Adw.SwitchRow(title=_("Shuffle Playlist"))
        media_grp.add(self._media_shuffle_row)
        self._media_mute_row = Adw.SwitchRow(title=_("Start Muted"))
        media_grp.add(self._media_mute_row)
        self._target_stack.add_named(media_grp, "media")

        # Single app target
        app_grp = Adw.PreferencesGroup(title=_("Application Settings"))
        self._installed_apps = list_installed_apps()
        self._app_combo = Adw.ComboRow(title=_("Installed Application"))
        app_labels = [f"{a.name} ({a.desktop_id})" for a in self._installed_apps] or [_("No GUI apps found")]
        self._app_combo.set_model(Gtk.StringList.new(app_labels))
        app_grp.add(self._app_combo)
        self._steam_tenfoot_row = Adw.SwitchRow(
            title=_("Launch Steam in Big Picture Mode (-tenfoot)"),
            subtitle=_("Recommended for handhelds and living-room TVs"),
        )
        app_grp.add(self._steam_tenfoot_row)
        self._target_stack.add_named(app_grp, "app")

        # Desktop target
        desk_grp = Adw.PreferencesGroup(title=_("Restricted Public Desktop"))
        desk_grp.add(
            Adw.ActionRow(
                title=_("Standard Desktop Session"),
                subtitle=_("Auto-logs into the dedicated non-sudo user. Reopen Kiosk Mode from the app menu anytime to exit."),
            )
        )
        self._target_stack.add_named(desk_grp, "desktop")

        # Custom target
        cust_grp = Adw.PreferencesGroup(title=_("Custom Command"))
        self._custom_cmd_row = Adw.EntryRow(title=_("Command Line (e.g. /usr/games/gnome-chess)"))
        cust_grp.add(self._custom_cmd_row)
        self._target_stack.add_named(cust_grp, "custom")

        box.append(self._target_stack)
        self._highlight_preset("personal_dashboard")

        clamp.set_child(box)
        return Gtk.ScrolledWindow(child=clamp)

    def _build_step3_account(self) -> Gtk.Widget:
        clamp = Adw.Clamp(maximum_size=720)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(16)
        box.set_margin_bottom(20)
        box.set_margin_start(24)
        box.set_margin_end(24)

        acct_grp = Adw.PreferencesGroup(
            title=_("Dedicated Non-Sudo Kiosk User"),
            description=_(
                "Kiosk Mode always runs under an isolated non-sudo user. Privileged admin accounts are strictly excluded."
            ),
        )
        self._user_combo = Adw.ComboRow(title=_("Select Existing Non-Sudo User"))
        acct_grp.add(self._user_combo)

        self._create_user_expander = Adw.ExpanderRow(
            title=_("Create a New Passwordless Kiosk User"),
            subtitle=_("Pick a name and avatar — no login password required"),
        )
        self._new_username_row = Adw.EntryRow(title=_("Username (lowercase, e.g. kiosk or chess)"))
        self._new_username_row.set_text("kiosk")
        self._create_user_expander.add_row(self._new_username_row)

        self._new_display_row = Adw.EntryRow(title=_("Display Name (e.g. Kiosk Display)"))
        self._new_display_row.set_text("Kiosk")
        self._create_user_expander.add_row(self._new_display_row)

        # Avatar picker from /usr/share/pixmaps/faces/
        avatar_flow = Gtk.FlowBox()
        avatar_flow.set_max_children_per_line(6)
        avatar_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        avatar_flow.set_margin_top(8)
        avatar_flow.set_margin_bottom(8)
        avatar_flow.set_margin_start(12)
        avatar_flow.set_margin_end(12)
        self._avatar_buttons: dict[str, Gtk.Button] = {}
        avatars = list_system_avatars()[:12]
        for idx, apath in enumerate(avatars):
            abtn = Gtk.Button()
            abtn.add_css_class("kiosk-avatar-btn")
            pic = Gtk.Picture.new_for_filename(str(apath))
            pic.set_size_request(44, 44)
            abtn.set_child(pic)
            abtn.set_tooltip_text(apath.stem)
            abtn.connect("clicked", self._on_select_avatar, str(apath))
            avatar_flow.append(abtn)
            self._avatar_buttons[str(apath)] = abtn
            if idx == 0:
                self._on_select_avatar(abtn, str(apath))

        if avatars:
            av_row = Adw.PreferencesRow(child=avatar_flow)
            self._create_user_expander.add_row(av_row)

        create_btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        create_btn_box.set_margin_top(8)
        create_btn_box.set_margin_bottom(8)
        create_btn_box.set_margin_start(12)
        create_btn_box.set_margin_end(12)
        self._create_user_btn = Gtk.Button(label=_("Create Non-Sudo User"))
        self._create_user_btn.add_css_class("suggested-action")
        self._create_user_btn.connect("clicked", self._on_create_user)
        create_btn_box.append(self._create_user_btn)
        self._create_user_expander.add_row(Adw.PreferencesRow(child=create_btn_box))

        acct_grp.add(self._create_user_expander)
        box.append(acct_grp)

        # Exit password group
        pw_grp = Adw.PreferencesGroup(
            title=_("Kiosk Exit Password"),
            description=_(
                "Press Ctrl+Shift+F9 anywhere in Kiosk Mode (or open Kiosk Mode from the app menu) and enter this password to exit."
            ),
        )
        self._exit_pw_row = Adw.PasswordEntryRow(title=_("Exit Password (at least 4 characters)"))
        pw_grp.add(self._exit_pw_row)
        self._exit_pw_confirm_row = Adw.PasswordEntryRow(title=_("Confirm Exit Password"))
        pw_grp.add(self._exit_pw_confirm_row)
        box.append(pw_grp)

        self._refresh_non_sudo_users()
        clamp.set_child(box)
        return Gtk.ScrolledWindow(child=clamp)

    def _build_step4_protect(self) -> Gtk.Widget:
        clamp = Adw.Clamp(maximum_size=740)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(16)
        box.set_margin_bottom(20)
        box.set_margin_start(24)
        box.set_margin_end(24)

        self._summary_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._summary_card.add_css_class("kiosk-card")
        self._summary_title = Gtk.Label(label="", xalign=0)
        self._summary_title.add_css_class("title-3")
        self._summary_body = Gtk.Label(label="", xalign=0)
        self._summary_body.set_wrap(True)
        self._summary_body.add_css_class("dim-label")
        self._summary_card.append(self._summary_title)
        self._summary_card.append(self._summary_body)
        box.append(self._summary_card)

        adv_grp = Adw.PreferencesGroup()
        self._adv_expander = Adw.ExpanderRow(
            title=_("Advanced Storage Protection and Power Policy"),
            subtitle=_("Automatically configured by your selected preset — expand to customize"),
        )

        # 3-way Radio: System Disk Protection
        self._sys_radio_none = Gtk.CheckButton()
        row_none = Adw.ActionRow(
            title=_("Do not reset system disk (Writable)"),
            subtitle=_("Keeps game installs, updates, and drivers across reboots"),
        )
        row_none.add_prefix(self._sys_radio_none)
        row_none.set_activatable_widget(self._sys_radio_none)
        self._adv_expander.add_row(row_none)

        self._sys_radio_rb = Gtk.CheckButton(group=self._sys_radio_none)
        row_rb = Adw.ActionRow(
            title=_("Roll back system golden snapshot on boot (Recommended)"),
            subtitle=_("Automatically snapshots /@root when enabling; resets cleanly every boot"),
        )
        row_rb.add_prefix(self._sys_radio_rb)
        row_rb.add_suffix(
            _make_info_button(
                _("Why is System Golden Snapshot recommended?"),
                _(
                    "Restores system files, drivers, and system configuration to your golden snapshot on every reboot or power recovery. "
                    "Does NOT erase your web or app login sessions (Grafana, Home Assistant, Steam)."
                ),
            )
        )
        row_rb.set_activatable_widget(self._sys_radio_rb)
        if not self._btrfs_ok:
            row_rb.set_sensitive(False)
            row_rb.set_subtitle(_("Requires a Btrfs root filesystem"))
        self._adv_expander.add_row(row_rb)

        self._sys_radio_ovl = Gtk.CheckButton(group=self._sys_radio_none)
        row_ovl = Adw.ActionRow(
            title=_("Prevent system disk writes (OverlayFS read-only · 0 SSD write)"),
            subtitle=_("Mounts read-only golden snapshot + RAM tmpfs for / and /var/log; survives power plug pull"),
        )
        row_ovl.add_prefix(self._sys_radio_ovl)
        row_ovl.add_suffix(
            _make_info_button(
                _("Zero-Write OverlayFS Protection"),
                _(
                    "Freezes your system into a read-only golden snapshot mounted directly as OverlayFS lowerdir, "
                    "sending all runtime system and /var/log writes to RAM. Ideal for 24/7 signage and power-cut safety."
                ),
            )
        )
        row_ovl.set_activatable_widget(self._sys_radio_ovl)
        self._adv_expander.add_row(row_ovl)

        # Independent CheckBox: Home Rollback (Not recommended)
        self._home_rb_switch = Adw.SwitchRow(
            title=_("Roll back user home golden snapshot on boot (Not recommended)"),
            subtitle=_("Wipes browser cookies, saved logins, and downloads on every reboot"),
        )
        self._home_rb_switch.add_suffix(
            _make_info_button(
                _("Why is User Home Rollback not recommended by default?"),
                _(
                    "Enabling this wipes browser cookies, login tokens, and game saves on every reboot. "
                    "Services like Grafana, Home Assistant, and Steam will require logging in again after every power cut "
                    "(modern OAuth refresh token rotation also invalidates rolled-back cookies). "
                    "Only enable this for public library/exhibit terminals used by strangers."
                ),
            )
        )
        if not self._btrfs_ok:
            self._home_rb_switch.set_sensitive(False)
        self._adv_expander.add_row(self._home_rb_switch)

        # Power & Behavior switches
        self._ac_nosleep_switch = Adw.SwitchRow(
            title=_("Never sleep or blank screen on AC power"),
            subtitle=_("Essential for flight/train simulators, projectors, dashboards, and signage"),
        )
        self._adv_expander.add_row(self._ac_nosleep_switch)

        self._bat_sleep_switch = Adw.SwitchRow(
            title=_("Allow sleep on battery power"),
            subtitle=_("Protects gaming handhelds and laptops when unplugged"),
        )
        self._adv_expander.add_row(self._bat_sleep_switch)

        self._pause_upd_switch = Adw.SwitchRow(
            title=_("Pause automatic system updates and notifications"),
        )
        self._adv_expander.add_row(self._pause_upd_switch)

        self._watchdog_switch = Adw.SwitchRow(
            title=_("Auto-relaunch application if closed or crashed (Watchdog)"),
        )
        self._adv_expander.add_row(self._watchdog_switch)

        self._hide_wm_btns_switch = Adw.SwitchRow(
            title=_("Hide window minimize/maximize/close buttons (— □ ×)"),
            subtitle=_("Applied via non-mutating RAM DCONF_PROFILE overlay"),
        )
        self._adv_expander.add_row(self._hide_wm_btns_switch)

        self._block_keys_switch = Adw.SwitchRow(
            title=_("Disable hot corners and overview shortcut"),
        )
        self._adv_expander.add_row(self._block_keys_switch)

        adv_grp.add(self._adv_expander)
        box.append(adv_grp)

        self._sync_step4_controls_from_cfg()
        clamp.set_child(box)
        return Gtk.ScrolledWindow(child=clamp)

    # ------------------------------------------------------------------
    # Event Handlers
    # ------------------------------------------------------------------
    def _highlight_preset(self, preset_id: str) -> None:
        for pid, btn in self._preset_buttons.items():
            if pid == preset_id:
                btn.add_css_class("selected-preset")
            else:
                btn.remove_css_class("selected-preset")

    def _on_select_preset(self, _btn: Gtk.Button, preset_id: str) -> None:
        apply_preset(self.cfg, preset_id)
        self._highlight_preset(preset_id)
        idx = self._target_type_keys.index(self.cfg.target.type)
        self._target_type_row.set_selected(idx)
        self._sync_target_stack()
        self._sync_step4_controls_from_cfg()
        self._adv_expander.set_expanded(PRESET_BY_ID[preset_id].expand_advanced)

    def _on_target_type_changed(self, _row, _pspec) -> None:
        idx = self._target_type_row.get_selected()
        if 0 <= idx < len(self._target_type_keys):
            ttype = self._target_type_keys[idx]
            self.cfg.target.type = ttype
            self.cfg.session_mode = "desktop" if ttype == "desktop" else "single_app"
            self._sync_target_stack()
            if ttype in ("video", "music") and not detect_mpv_installed():
                self._prompt_install_dep("mpv", "mpv")

    def _sync_target_stack(self) -> None:
        ttype = self.cfg.target.type
        page = "media" if ttype in ("video", "music") else ttype
        self._target_stack.set_visible_child_name(page)

    def _on_browser_toggled(self, btn: Gtk.ToggleButton, browser: str) -> None:
        if self._selected_browser_guard or not btn.get_active():
            return
        if detect_browser_installed(browser):
            self.cfg.target.browser = browser
            return
        prev = self.cfg.target.browser
        self._prompt_install_dep(browser, browser.capitalize(), revert_browser=prev)

    def _prompt_install_dep(self, dep: str, label: str, *, revert_browser: str | None = None) -> None:
        dlg = Adw.AlertDialog(
            heading=_("Install Required Software?"),
            body=_(
                "{name} is not installed on this computer yet. Download and install it now so Kiosk Mode can run 100% offline?"
            ).format(name=label),
        )
        dlg.add_response("no", _("No"))
        dlg.add_response("yes", _("Yes, Install Now"))
        dlg.set_response_appearance("yes", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("yes")

        def on_resp(_d, response: str) -> None:
            if response != "yes":
                if revert_browser and revert_browser in self._browser_btns:
                    self._selected_browser_guard = True
                    self._browser_btns[revert_browser].set_active(True)
                    self._selected_browser_guard = False
                return
            self._toast(_("Installing {name}…").format(name=label))

            def on_done(res: dict) -> None:
                if res.get("ok"):
                    if dep in ("firefox", "chrome", "chromium"):
                        self.cfg.target.browser = dep
                    self._toast(_("{name} installed successfully.").format(name=label))
                else:
                    self._toast(res.get("error", _("Installation failed.")))
                    if revert_browser and revert_browser in self._browser_btns:
                        self._selected_browser_guard = True
                        self._browser_btns[revert_browser].set_active(True)
                        self._selected_browser_guard = False

            self._run_helper(["install-dep", "--dep", dep], on_done=on_done)

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _on_select_avatar(self, _btn: Gtk.Button, path_str: str) -> None:
        self._selected_avatar = path_str
        for p, b in self._avatar_buttons.items():
            if p == path_str:
                b.add_css_class("selected-avatar")
            else:
                b.remove_css_class("selected-avatar")

    def _refresh_non_sudo_users(self, select_username: str | None = None) -> None:
        self._users = list_non_sudo_users()
        if self._users:
            labels = [f"{u.display_name} ({u.username})" for u in self._users]
            self._user_combo.set_model(Gtk.StringList.new(labels))
            self._user_combo.set_sensitive(True)
            self._create_user_expander.set_expanded(False)
            if select_username:
                for idx, u in enumerate(self._users):
                    if u.username == select_username:
                        self._user_combo.set_selected(idx)
                        break
        else:
            self._user_combo.set_model(Gtk.StringList.new([_("No non-sudo users yet — create one below")]))
            self._user_combo.set_sensitive(False)
            self._create_user_expander.set_expanded(True)

    def _on_create_user(self, _btn: Gtk.Button) -> None:
        uname = self._new_username_row.get_text().strip()
        dname = self._new_display_row.get_text().strip() or uname
        self._create_user_btn.set_sensitive(False)

        def on_done(res: dict) -> None:
            self._create_user_btn.set_sensitive(True)
            if res.get("ok"):
                self._toast(_("Created non-sudo user '{u}'.").format(u=res["username"]))
                self._refresh_non_sudo_users(select_username=res["username"])
            else:
                self._toast(res.get("error", _("Could not create user.")))

        args = ["create-user", "--username", uname, "--display-name", dname]
        if self._selected_avatar:
            args.extend(["--avatar", self._selected_avatar])
        self._run_helper(args, on_done=on_done)

    def _sync_step4_controls_from_cfg(self) -> None:
        sp = self.cfg.storage.system_protection
        if not self._btrfs_ok and sp == "btrfs_rollback":
            sp = "overlayfs"
        self._sys_radio_none.set_active(sp == "none")
        self._sys_radio_rb.set_active(sp == "btrfs_rollback")
        self._sys_radio_ovl.set_active(sp == "overlayfs")
        self._home_rb_switch.set_active(self.cfg.storage.rollback_home and self._btrfs_ok)
        self._ac_nosleep_switch.set_active(self.cfg.power.inhibit_idle_ac)
        self._bat_sleep_switch.set_active(self.cfg.power.allow_battery_sleep)
        self._pause_upd_switch.set_active(self.cfg.behavior.updates_paused)
        self._watchdog_switch.set_active(self.cfg.behavior.watchdog_restart)
        self._hide_wm_btns_switch.set_active(self.cfg.behavior.hide_window_buttons)
        self._block_keys_switch.set_active(self.cfg.behavior.block_shortcuts)
        self._refresh_summary()

    def _collect_cfg_from_ui(self, *, require_pw: bool = True) -> KioskConfig:
        # Target
        ttype = self.cfg.target.type
        if ttype == "web":
            self.cfg.target.urls = [self._url_row.get_text().strip()]
        elif ttype in ("video", "music"):
            self.cfg.target.media_dir = self._media_dir_row.get_text().strip()
            self.cfg.target.media_shuffle = self._media_shuffle_row.get_active()
            self.cfg.target.media_mute = self._media_mute_row.get_active()
        elif ttype == "app" and self._installed_apps:
            sel = self._app_combo.get_selected()
            if 0 <= sel < len(self._installed_apps):
                app_info = self._installed_apps[sel]
                self.cfg.target.desktop_id = app_info.desktop_id
                argv = list(app_info.exec_argv)
                if app_info.is_steam and self._steam_tenfoot_row.get_active() and "-tenfoot" not in argv:
                    argv.append("-tenfoot")
                self.cfg.target.exec_argv = argv
        elif ttype == "custom":
            self.cfg.target.custom_command = self._custom_cmd_row.get_text().strip()

        # User
        if self._users:
            sel_u = self._user_combo.get_selected()
            if 0 <= sel_u < len(self._users):
                self.cfg.user = self._users[sel_u].username

        # Protection & Power
        if self._sys_radio_ovl.get_active():
            self.cfg.storage.system_protection = "overlayfs"
        elif self._sys_radio_rb.get_active():
            self.cfg.storage.system_protection = "btrfs_rollback"
        else:
            self.cfg.storage.system_protection = "none"
        self.cfg.storage.rollback_home = self._home_rb_switch.get_active()
        self.cfg.power.inhibit_idle_ac = self._ac_nosleep_switch.get_active()
        self.cfg.power.allow_battery_sleep = self._bat_sleep_switch.get_active()
        self.cfg.behavior.updates_paused = self._pause_upd_switch.get_active()
        self.cfg.behavior.watchdog_restart = self._watchdog_switch.get_active()
        self.cfg.behavior.hide_window_buttons = self._hide_wm_btns_switch.get_active()
        self.cfg.behavior.block_shortcuts = self._block_keys_switch.get_active()

        if require_pw:
            pw1 = self._exit_pw_row.get_text()
            pw2 = self._exit_pw_confirm_row.get_text()
            if pw1 != pw2:
                raise ValueError(_("Exit passwords do not match."))
            salt, digest = hash_exit_password(pw1)
            self.cfg.exit_password_salt = salt
            self.cfg.exit_password_hash = digest
        return self.cfg

    def _refresh_summary(self) -> None:
        preset = PRESET_BY_ID.get(self.cfg.preset)
        self._summary_title.set_text(_(preset.title) if preset else self.cfg.preset)
        snaps = self.cfg.planned_snapshots(btrfs_available=self._btrfs_ok)
        snap_note = (
            _("Golden snapshots created on enable: {s}").format(s=", ".join(snaps))
            if snaps
            else _("No snapshots needed for this mode.")
        )
        self._summary_body.set_text(
            _("User: {u} · Protection: {p} · {s}").format(
                u=self.cfg.user or _("Not selected"),
                p=self.cfg.storage.system_protection,
                s=snap_note,
            )
        )

    def _go_step(self, new_index: int) -> None:
        self._step_index = new_index
        self._stack.set_visible_child_name(self._step_names[new_index])
        for idx, pill in enumerate(self._step_pills):
            if idx == new_index:
                pill.add_css_class("active-step")
            else:
                pill.remove_css_class("active-step")
        self._back_btn.set_sensitive(new_index > 0)
        is_last = new_index == len(self._step_names) - 1
        self._next_btn.set_visible(not is_last)
        self._enable_btn.set_visible(is_last)
        if is_last:
            self._collect_cfg_from_ui(require_pw=False)
            self._refresh_summary()

    def _on_back(self, _btn: Gtk.Button) -> None:
        if self._step_index > 0:
            self._go_step(self._step_index - 1)

    def _on_next(self, _btn: Gtk.Button) -> None:
        if self._step_index < len(self._step_names) - 1:
            self._go_step(self._step_index + 1)

    def _on_enable_kiosk(self, _btn: Gtk.Button) -> None:
        try:
            cfg = self._collect_cfg_from_ui(require_pw=True)
            cfg.validate(require_password_hash=True)
        except ValueError as exc:
            self._toast(str(exc))
            return

        self._enable_btn.set_sensitive(False)
        args = ["enable", "--reboot"]
        if self._bypass_payment:
            args.append("--bypass-payment")

        def on_done(res: dict) -> None:
            if res.get("ok"):
                self._toast(_("Kiosk Mode enabled! Rebooting…"))
            else:
                self._enable_btn.set_sensitive(True)
                self._toast(res.get("error", _("Failed to enable Kiosk Mode.")))

        self._run_helper(
            args,
            stdin_text=json.dumps(cfg.to_dict(include_secrets=True)),
            on_done=on_done,
        )


class KioskApplication(Adw.Application):
    def __init__(self, *, bypass_payment: bool = False):
        super().__init__(
            application_id=f"{APP_ID}.ProTest" if bypass_payment else APP_ID,
            flags=Gio.ApplicationFlags.FLAGS_NONE,
        )
        self._bypass_payment = bypass_payment

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        provider = Gtk.CssProvider()
        provider.load_from_string(GLASS_CSS)
        display = Gdk.Display.get_default()
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def do_activate(self) -> None:
        win = self.get_active_window() or KioskWindow(self, bypass_payment=self._bypass_payment)
        win.present()


def launch_gui(*, bypass_payment: bool = False) -> int:
    app = KioskApplication(bypass_payment=bypass_payment)
    return app.run(None)
