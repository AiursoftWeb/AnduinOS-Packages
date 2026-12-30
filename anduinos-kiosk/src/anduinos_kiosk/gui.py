"""GTK4 + Libadwaita Obsidian Glass Card v1.3 dual-mode Kiosk UI (OOBE-style Wizard + Active Status/Exit)."""

from __future__ import annotations

import json
from pathlib import Path
import shlex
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
    compile_recipe_to_primitives,
    hash_exit_password,
    is_steam_app,
    load_public_config,
)
from .i18n import N_, _  # noqa: E402
from .license_gate import PRO_REQUIRED_MESSAGE, is_pro_activated  # noqa: E402
from .system_ops import (  # noqa: E402
    detect_browser_installed,
    detect_libreoffice_installed,
    detect_mpv_installed,
    has_battery,
    has_separate_home_mount,
    is_btrfs_root,
    is_kiosk_active,
    is_kiosk_boot,
    list_installed_apps,
    list_non_sudo_users,
    list_system_avatars,
    read_grubenv,
)

# ── AnduinOS Glass Card v1.3 — Obsidian Pro Tier (Thin-Skin, Public Libadwaita Vars Only) ──
GLASS_CSS = """
window.kiosk-window {
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}
window.kiosk-window headerbar {
  background: transparent;
  box-shadow: none;
}
.kiosk-sidebar {
  background-color: transparent;
}

/* Obsidian Dark (Glass Card v1.3: 64% sidebar / 5% surface / 9% border / 25% top glint) */
window.kiosk-window.kiosk-dark {
  background-image:
    radial-gradient(ellipse 68% 52% at 62% 24%, color-mix(in srgb, #c8a252 13%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #446292 26%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #171d2a 0%, #111621 56%, #0c1018 100%);
  --sidebar-bg-color: rgb(0 0 0 / 64%);
  --sidebar-backdrop-color: rgb(0 0 0 / 56%);
  --sidebar-shade-color: rgb(0 0 0 / 34%);
  --sidebar-border-color: rgba(212, 178, 106, 0.16);
  --popover-bg-color: oklch(22% 0.024 255);
  --accent-bg-color: oklch(76% 0.095 82);
  --accent-color: oklch(83% 0.09 84);
  --accent-fg-color: #14120c;
  --kiosk-surface: rgb(255 255 255 / 5%);
  --kiosk-surface-hover: rgb(255 255 255 / 9%);
  --kiosk-border: rgb(255 255 255 / 9%);
  --kiosk-glint: inset 0 1px 0 rgb(255 255 255 / 25%);
  --kiosk-active-bg: color-mix(in srgb, #c8a252 14%, rgb(255 255 255 / 4%));
  --kiosk-active-border: rgba(212, 178, 106, 0.36);
  --kiosk-gold-bg: rgba(212, 178, 106, 0.16);
  --kiosk-gold-border: rgba(212, 178, 106, 0.42);
  --kiosk-gold-fg: #e9cf93;
  --kiosk-gold-solid: #d4b26a;
  --kiosk-gold-solid-hover: #dfc17f;
  --kiosk-gold-ink: #11151d;
  --kiosk-btn-sec-bg: rgb(255 255 255 / 8%);
  --kiosk-btn-sec-border: rgb(255 255 255 / 16%);
  --kiosk-well-bg: rgb(255 255 255 / 6%);
  --kiosk-well-border: rgb(255 255 255 / 9%);
  --kiosk-done-bg: rgba(46, 194, 126, 0.16);
  --kiosk-done-fg: #57e389;
  --kiosk-done-border: rgba(46, 194, 126, 0.34);
}

/* Obsidian Light (Glass Card v1.3: 74% ivory sidebar / 78% surface / 8% border / 14% elevation + 92% glint) */
window.kiosk-window.kiosk-light {
  background-image:
    radial-gradient(ellipse 68% 52% at 62% 22%, color-mix(in srgb, #d4b26a 15%, transparent) 0%, transparent 72%),
    linear-gradient(220deg, color-mix(in srgb, #cbd6e8 22%, transparent) 0%, transparent 56%),
    linear-gradient(155deg, #f3f1ec 0%, #f6f6f8 100%);
  --sidebar-bg-color: rgb(255 255 255 / 74%);
  --sidebar-backdrop-color: rgb(255 255 255 / 66%);
  --sidebar-shade-color: rgb(0 0 0 / 6%);
  --sidebar-border-color: rgba(154, 117, 42, 0.16);
  --popover-bg-color: oklch(99% 0.005 255);
  --accent-bg-color: oklch(54% 0.105 78);
  --accent-color: oklch(46% 0.105 78);
  --accent-fg-color: #ffffff;
  --kiosk-surface: rgb(255 255 255 / 78%);
  --kiosk-surface-hover: rgb(255 255 255 / 94%);
  --kiosk-border: rgb(15 23 42 / 8%);
  --kiosk-glint: 0 1px 3px rgb(15 23 42 / 14%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --kiosk-active-bg: color-mix(in srgb, #c8a252 14%, rgb(255 255 255 / 72%));
  --kiosk-active-border: rgba(154, 117, 42, 0.36);
  --kiosk-gold-bg: rgba(176, 132, 42, 0.14);
  --kiosk-gold-border: rgba(154, 117, 42, 0.40);
  --kiosk-gold-fg: #7c5b16;
  --kiosk-gold-solid: #9e7523;
  --kiosk-gold-solid-hover: #896319;
  --kiosk-gold-ink: #ffffff;
  --kiosk-btn-sec-bg: rgb(255 255 255 / 86%);
  --kiosk-btn-sec-border: rgb(15 23 42 / 12%);
  --kiosk-well-bg: rgb(15 23 42 / 5%);
  --kiosk-well-border: rgb(15 23 42 / 8%);
  --kiosk-done-bg: rgba(38, 162, 105, 0.14);
  --kiosk-done-fg: #1b8a57;
  --kiosk-done-border: rgba(22, 163, 74, 0.32);
}

/* Sidebar Brand Chrome & Native Gtk.ListBox (.navigation-sidebar) */
.kiosk-sidebar-title { font-size: 15.5px; font-weight: 800; }
.kiosk-sidebar-subtitle { font-size: 11.5px; opacity: 0.64; }
.kiosk-sidebar-footer { font-size: 11.5px; opacity: 0.56; }
.kiosk-pro-tag {
  font-size: 10px;
  font-weight: 800;
  letter-spacing: 0.08em;
  padding: 2px 7px;
  border-radius: 999px;
  background-color: var(--kiosk-gold-bg);
  border: 1px solid var(--kiosk-gold-border);
  color: var(--kiosk-gold-fg);
}
.kiosk-eyebrow {
  font-size: 13.5px;
  font-weight: 700;
  letter-spacing: 0.04em;
  color: var(--kiosk-gold-fg);
}
.kiosk-status-pill {
  border-radius: 999px;
  padding: 3px 12px;
  font-size: 12px;
  font-weight: 700;
  background-color: var(--kiosk-done-bg);
  border: 1px solid var(--kiosk-done-border);
  color: var(--kiosk-done-fg);
}

list.kiosk-nav-list { background-color: transparent; padding: 2px 0; }
list.kiosk-nav-list > row {
  border-radius: 12px;
  padding: 9px 10px;
  margin: 2px 0;
  border: 1px solid transparent;
  background-color: transparent;
  transition: background-color 150ms ease, border-color 150ms ease;
}
list.kiosk-nav-list > row:hover:not(:selected) { background-color: var(--kiosk-surface); }
list.kiosk-nav-list > row:selected {
  background-color: var(--kiosk-active-bg);
  border-color: var(--kiosk-active-border);
}
.kiosk-nav-icon {
  min-width: 30px;
  min-height: 30px;
  border-radius: 9px;
  background-color: var(--kiosk-well-bg);
}
.kiosk-nav-icon.is-done {
  background-color: var(--kiosk-done-bg);
  color: var(--kiosk-done-fg);
}
list.kiosk-nav-list > row:selected .kiosk-nav-icon {
  background-color: var(--kiosk-gold-solid);
  color: var(--kiosk-gold-ink);
}
.kiosk-step-title { font-size: 13.5px; font-weight: 700; }
.kiosk-step-sub { font-size: 11.5px; opacity: 0.68; }

/* Glass Cards, Hero Emblem, PreferencesGroup & Choice Cards */
.kiosk-card,
window.kiosk-window preferencesgroup list.boxed-list {
  background-color: var(--kiosk-surface);
  border: 1px solid var(--kiosk-border);
  box-shadow: var(--kiosk-glint);
  border-radius: 14px;
}
window.kiosk-window preferencesgroup list.boxed-list > row { background-color: transparent; }
.kiosk-card { padding: 13px 15px; }
.kiosk-hero-emblem {
  min-width: 68px;
  min-height: 68px;
  border-radius: 18px;
  background-color: var(--kiosk-surface);
  border: 1px solid var(--kiosk-active-border);
  box-shadow: var(--kiosk-glint);
  color: var(--kiosk-gold-fg);
}
.kiosk-icon-well {
  min-width: 38px;
  min-height: 38px;
  border-radius: 10px;
  background-color: var(--kiosk-well-bg);
  border: 1px solid var(--kiosk-well-border);
}

button.kiosk-choice-card {
  background-color: var(--kiosk-surface);
  border: 1.5px solid var(--kiosk-border);
  box-shadow: var(--kiosk-glint);
  border-radius: 14px;
  padding: 13px 15px;
  transition: background-color 150ms ease, border-color 150ms ease;
}
button.kiosk-choice-card:hover { background-color: var(--kiosk-surface-hover); }
button.kiosk-choice-card.is-selected {
  background-color: var(--kiosk-active-bg);
  border-color: var(--kiosk-gold-solid);
}
.kiosk-choice-check {
  min-width: 22px;
  min-height: 22px;
  border-radius: 999px;
  border: 1.5px solid alpha(@window_fg_color, 0.24);
  background-color: transparent;
}
button.kiosk-choice-card.is-selected .kiosk-choice-check {
  border-color: transparent;
  background-color: var(--kiosk-gold-solid);
  color: var(--kiosk-gold-ink);
}
.kiosk-behavior-tag {
  font-size: 10.5px;
  font-weight: 700;
  padding: 2px 7px;
  border-radius: 999px;
  background-color: var(--kiosk-well-bg);
  border: 1px solid var(--kiosk-well-border);
  opacity: 0.86;
}
button.kiosk-choice-card.is-selected .kiosk-behavior-tag {
  background-color: var(--kiosk-gold-bg);
  border-color: var(--kiosk-gold-border);
  color: var(--kiosk-gold-fg);
  opacity: 1.0;
}

/* Bottom Navigation Hairline & Pills */
.kiosk-bottom-bar { border-top: 1px solid alpha(@window_fg_color, 0.08); }
button.kiosk-btn-secondary {
  border-radius: 999px;
  min-height: 38px;
  padding: 0 20px;
  font-weight: 600;
  background-color: var(--kiosk-btn-sec-bg);
  border: 1px solid var(--kiosk-btn-sec-border);
}
button.kiosk-btn-secondary:hover { background-color: var(--kiosk-surface-hover); }
button.kiosk-btn-pro {
  border-radius: 999px;
  min-height: 38px;
  padding: 0 22px;
  font-weight: 700;
  background-color: var(--kiosk-gold-solid);
  color: var(--kiosk-gold-ink);
}
button.kiosk-btn-pro:hover { background-color: var(--kiosk-gold-solid-hover); }
window.kiosk-window.kiosk-dark .suggested-action { color: #14120c; }

.kiosk-avatar-btn {
  min-width: 0;
  min-height: 0;
  border-radius: 999px;
  padding: 3px;
  border: 2px solid transparent;
}
.kiosk-avatar-btn.selected-avatar {
  border-color: var(--kiosk-gold-solid);
  background-color: var(--kiosk-gold-bg);
}
.kiosk-ok-icon { color: var(--kiosk-done-fg); }
.kiosk-err-icon { color: var(--error-color, #f66151); }
.kiosk-ready-divider {
  border-top: 1px solid alpha(@window_fg_color, 0.08);
  padding-top: 10px;
}
"""

HELPER_PATH = "/usr/libexec/anduinos-kiosk/kiosk-helper"

WIZARD_STAGES: tuple[tuple[str, str, str], ...] = (
    ("intro", N_("Overview & Welcome"), "go-home-symbolic"),
    ("mode", N_("Protection & Mode"), "security-high-symbolic"),
    ("launch_type", N_("Launch Type"), "view-grid-symbolic"),
    ("launch_config", N_("Launch Details"), "preferences-system-symbolic"),
    ("finish", N_("Account & Launch"), "system-users-symbolic"),
)

# 8 launch branches arranged in a symmetrical 4x2 equal-height grid
LAUNCH_CARDS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "web",
        N_("Web Page / Dashboard"),
        N_("Firefox, Chrome or Chromium"),
        "launch-web.svg",
        "web-browser-symbolic",
    ),
    (
        "video",
        N_("Video Loop"),
        N_("Full-screen mpv playlist"),
        "launch-video.svg",
        "video-display-symbolic",
    ),
    (
        "photo",
        N_("Photo Slideshow"),
        N_("Timed full-screen gallery"),
        "launch-photo.svg",
        "image-x-generic-symbolic",
    ),
    (
        "music",
        N_("Music Loop"),
        N_("Background audio playback"),
        "launch-music.svg",
        "audio-x-generic-symbolic",
    ),
    (
        "ppt",
        N_("Presentation (PPT)"),
        N_("Auto-looping PowerPoint / ODP"),
        "launch-ppt.svg",
        "x-office-presentation-symbolic",
    ),
    (
        "app",
        N_("Single Application"),
        N_("Steam, Kodi or any app"),
        "launch-app.svg",
        "application-x-executable-symbolic",
    ),
    (
        "desktop",
        N_("Public Desktop"),
        N_("Clean restricted GNOME"),
        "launch-desktop.svg",
        "computer-symbolic",
    ),
    (
        "custom",
        N_("Custom Command"),
        N_("Shell, command and lifecycle"),
        "launch-custom.svg",
        "utilities-terminal-symbolic",
    ),
)

LAUNCH_CARD_BY_ID: dict[str, tuple[str, str, str, str, str]] = {
    item[0]: item for item in LAUNCH_CARDS
}

# Concise 2x2 card copy + colorful flat SVG icon + 3 orthogonal literal pills (System x Data x Sleep)
PRESET_CARDS: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "gaming_console": (
        N_("Gaming, Media & App Console"),
        N_("No disk locking. Auto-logs into a low-privilege user and launches your app; normal sleep works."),
        "preset-gaming.svg",
        (N_("Writable OS"), N_("Keep Data"), N_("Normal Sleep")),
    ),
    "digital_signage": (
        N_("TV, Signage & Dashboard"),
        N_("Disk locked (zero writes) while keeping user data & logins. Never sleeps; safe to unplug anytime."),
        "preset-signage.svg",
        (N_("System Locked"), N_("Keep Data"), N_("Never Sleep")),
    ),
    "public_terminal": (
        N_("Public Terminal / Classroom"),
        N_("System locked and user data wiped on every reboot. Never sleeps; safe to unplug anytime."),
        "preset-public.svg",
        (N_("System Locked"), N_("Discard Data"), N_("Never Sleep")),
    ),
    "advanced": (
        N_("Advanced Custom"),
        N_("Manually tune snapshots, OverlayFS, sleep policy & custom launch commands."),
        "preset-advanced.svg",
        (N_("Full Control"),),
    ),
}


def _find_icon_path(filename: str) -> Path | None:
    installed = Path("/usr/share/anduinos-kiosk/icons") / filename
    if installed.is_file():
        return installed
    local = Path(__file__).resolve().parents[2] / "data" / "icons" / filename
    if local.is_file():
        return local
    return None


def _load_svg_icon(filename: str, size: int, fallback_icon: str) -> Gtk.Image:
    path = _find_icon_path(filename)
    if path is not None:
        try:
            img = Gtk.Image.new_from_file(str(path))
            img.set_pixel_size(size)
            img.set_halign(Gtk.Align.CENTER)
            img.set_valign(Gtk.Align.CENTER)
            return img
        except Exception:
            pass
    img = Gtk.Image.new_from_icon_name(fallback_icon)
    img.set_pixel_size(size)
    img.set_halign(Gtk.Align.CENTER)
    img.set_valign(Gtk.Align.CENTER)
    return img


def _centered_icon_box(
    icon_name: str,
    pixel_size: int,
    box_size: int,
    *css_classes: str,
) -> Gtk.CenterBox:
    box = Gtk.CenterBox(
        width_request=box_size,
        height_request=box_size,
        halign=Gtk.Align.CENTER,
        valign=Gtk.Align.CENTER,
        hexpand=False,
        vexpand=False,
    )
    for cls in css_classes:
        box.add_css_class(cls)
    img = Gtk.Image.new_from_icon_name(icon_name)
    img.set_pixel_size(pixel_size)
    img.set_halign(Gtk.Align.CENTER)
    img.set_valign(Gtk.Align.CENTER)
    box.set_center_widget(img)
    return box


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

    hdr = Gtk.Label(label=title, xalign=0)
    hdr.add_css_class("heading")
    hdr.set_wrap(True)
    hdr.set_max_width_chars(36)
    box.append(hdr)

    lbl = Gtk.Label(label=body, xalign=0)
    lbl.set_wrap(True)
    lbl.set_max_width_chars(42)
    lbl.add_css_class("dim-label")
    box.append(lbl)

    clamp = Adw.Clamp(maximum_size=340, tightening_threshold=340)
    clamp.set_child(box)
    pop.set_child(clamp)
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
        self.add_css_class("kiosk-window")
        self._style_manager = Adw.StyleManager.get_default()
        self._style_manager.connect("notify::dark", lambda *_: self._sync_color_scheme())
        self._sync_color_scheme()

        self._bypass_payment = bypass_payment
        self._pro_ok = is_pro_activated(bypass_payment=bypass_payment)
        self._btrfs_ok = is_btrfs_root()
        self._separate_home_ok = has_separate_home_mount()
        self._overlayfs_ok = self._btrfs_ok or self._separate_home_ok
        self._has_battery = has_battery()
        self._active = is_kiosk_active() if force_active_view is None else force_active_view

        default_preset = "digital_signage" if self._overlayfs_ok else "gaming_console"
        self.cfg = apply_preset(KioskConfig(), default_preset)
        self._selected_avatar: str = ""
        self._selected_browser_guard = False
        self._mode_sync_guard = False
        self._prim_sync_guard = False
        self._manual_primitives = False
        self._step_index = 0
        self._step_names = tuple(stage[0] for stage in WIZARD_STAGES)
        self._nav_sync_guard = False

        self._toast_overlay = Adw.ToastOverlay()

        if self._active:
            self.set_default_size(760, 720)
            self.set_size_request(620, 560)
            self._toast_overlay.set_child(self._wrap_single_pane(self._build_active_kiosk_view()))
        elif not self._pro_ok:
            self.set_default_size(740, 560)
            self.set_size_request(600, 480)
            self._toast_overlay.set_child(self._wrap_single_pane(self._build_pro_gate_view()))
        else:
            self.set_default_size(980, 680)
            self.set_size_request(760, 560)
            self._toast_overlay.set_child(self._build_wizard_view())

        self.set_content(self._toast_overlay)

    def _sync_color_scheme(self, *, force_dark: bool | None = None) -> None:
        is_dark = self._style_manager.get_dark() if force_dark is None else force_dark
        if is_dark:
            self.add_css_class("kiosk-dark")
            self.remove_css_class("kiosk-light")
        else:
            self.add_css_class("kiosk-light")
            self.remove_css_class("kiosk-dark")

    def _build_brand_header_title(self) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, valign=Gtk.Align.CENTER)
        row.append(_load_svg_icon("kiosk-hero.svg", 22, "com.anduinos.Kiosk"))
        title = Gtk.Label(label=_("Kiosk Mode"))
        title.add_css_class("heading")
        row.append(title)
        tag = Gtk.Label(label="PRO")
        tag.add_css_class("kiosk-pro-tag")
        row.append(tag)
        return row

    def _wrap_single_pane(self, child: Gtk.Widget) -> Gtk.Widget:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(self._build_brand_header_title())
        toolbar.add_top_bar(header)
        toolbar.set_content(child)
        return toolbar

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
    # View 0: Obsidian Pro Gate (Unlicensed Free Edition)
    # ------------------------------------------------------------------
    def _build_pro_gate_view(self) -> Gtk.Widget:
        clamp = Adw.Clamp(maximum_size=540)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, valign=Gtk.Align.CENTER)
        box.set_margin_top(36)
        box.set_margin_bottom(36)
        box.set_margin_start(28)
        box.set_margin_end(28)

        emblem = _centered_icon_box("system-lock-screen-symbolic", 38, 80, "kiosk-hero-emblem")
        box.append(emblem)

        eyebrow = Gtk.Label(label=_("AnduinOS 2 Pro"))
        eyebrow.add_css_class("kiosk-eyebrow")
        box.append(eyebrow)

        title = Gtk.Label(label=_("AnduinOS 2 Pro Required"))
        title.add_css_class("title-1")
        title.set_wrap(True)
        title.set_justify(Gtk.Justification.CENTER)
        box.append(title)

        desc = Gtk.Label(label=_(PRO_REQUIRED_MESSAGE))
        desc.set_wrap(True)
        desc.add_css_class("dim-label")
        desc.set_justify(Gtk.Justification.CENTER)
        box.append(desc)

        btn = Gtk.Button(label=_("Open About AnduinOS"))
        btn.add_css_class("kiosk-btn-pro")
        btn.add_css_class("pill")
        btn.set_halign(Gtk.Align.CENTER)
        btn.set_margin_top(8)
        btn.connect("clicked", lambda *_: subprocess.Popen(["aosver"]))
        box.append(btn)

        clamp.set_child(box)
        return Gtk.ScrolledWindow(child=clamp)

    # ------------------------------------------------------------------
    # View 1: Active Kiosk Status & Exit View (Same App to Exit!)
    # ------------------------------------------------------------------
    def _build_active_kiosk_view(self) -> Gtk.Widget:
        clamp = Adw.Clamp(maximum_size=620)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(10)
        box.set_margin_bottom(20)
        box.set_margin_start(28)
        box.set_margin_end(28)

        kiosk_boot = is_kiosk_boot()
        pub = load_public_config()
        env = read_grubenv()

        emblem = _load_svg_icon("kiosk-hero.svg", 74, "video-display-symbolic")
        box.append(emblem)

        status_pill = Gtk.Label(label=_("Active Kiosk Session") if kiosk_boot else _("Kiosk Enabled (Bypassed)"))
        status_pill.add_css_class("kiosk-status-pill")
        status_pill.set_halign(Gtk.Align.CENTER)
        box.append(status_pill)

        heading = Gtk.Label(
            label=_("Kiosk Mode Is Active") if kiosk_boot else _("Kiosk Mode Enabled (Bypassed)")
        )
        heading.add_css_class("title-2")
        heading.set_wrap(True)
        heading.set_justify(Gtk.Justification.CENTER)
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
        card_meta = PRESET_CARDS.get(pub.preset) if pub else None
        preset_title = (
            _(card_meta[0])
            if card_meta
            else (
                _(PRESET_BY_ID[pub.preset].title)
                if pub and pub.preset in PRESET_BY_ID
                else (pub.preset if pub else _("Unknown"))
            )
        )
        user_name = pub.user if pub else _("Unknown")
        exec_summary = self._format_primitives_summary(pub) if pub else _("Unknown")
        prot = env.get("anduinos_kiosk_overlay") == "1"
        prot_label = (
            _("System Disk Locked (Safe to unplug)")
            if prot
            else (
                _("Reset System on Reboot")
                if env.get("anduinos_kiosk_rollback_root") == "1"
                else _("Writable System Disk")
            )
        )
        for title, val in (
            (_("Scenario"), preset_title),
            (_("Execution Mode"), exec_summary),
            (_("Dedicated User"), user_name),
            (_("System Disk Protection"), prot_label),
            (_("User Data Rollback"), _("Enabled") if env.get("anduinos_kiosk_rollback_home") == "1" else _("Disabled (Logins Preserved)")),
        ):
            row = Adw.ActionRow(title=title, subtitle=val, use_markup=False)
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
        btn_row.set_margin_top(4)
        exit_btn = Gtk.Button(label=_("Exit Kiosk Mode & Reboot"))
        exit_btn.add_css_class("destructive-action")
        exit_btn.add_css_class("pill")

        reconf_btn = Gtk.Button(label=_("Exit & Reconfigure"))
        reconf_btn.add_css_class("kiosk-btn-secondary")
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
        return Gtk.ScrolledWindow(child=clamp)

    # ------------------------------------------------------------------
    # View 2: OOBE-Style Obsidian Velvet Split Setup Wizard
    # ------------------------------------------------------------------
    def _build_wizard_sidebar(self) -> Gtk.Widget:
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        sidebar.add_css_class("kiosk-sidebar")
        sidebar.set_margin_top(10)
        sidebar.set_margin_bottom(14)
        sidebar.set_margin_start(14)
        sidebar.set_margin_end(14)

        # v1.3 guardrail: host left WindowControls inside WindowHandle bound to notify::empty
        self._start_controls = Gtk.WindowControls(side=Gtk.PackType.START)
        start_handle = Gtk.WindowHandle()
        start_handle.set_child(self._start_controls)

        def _sync_start_controls(*_args) -> None:
            start_handle.set_visible(not self._start_controls.get_empty())

        self._start_controls.connect("notify::empty", _sync_start_controls)
        _sync_start_controls()
        sidebar.append(start_handle)

        # Top brand row (AnduinOS + PRO badge + Kiosk Mode subtitle)
        brand_handle = Gtk.WindowHandle()
        brand_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, valign=Gtk.Align.CENTER)
        brand_row.set_margin_top(6)
        brand_row.set_margin_bottom(8)
        brand_row.set_margin_start(4)

        brand_icon = _load_svg_icon("kiosk-hero.svg", 34, "com.anduinos.Kiosk")
        brand_row.append(brand_icon)

        brand_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, valign=Gtk.Align.CENTER)
        brand_title = Gtk.Label(label="AnduinOS", xalign=0)
        brand_title.add_css_class("kiosk-sidebar-title")
        title_line.append(brand_title)
        pro_tag = Gtk.Label(label="PRO")
        pro_tag.add_css_class("kiosk-pro-tag")
        title_line.append(pro_tag)
        brand_text.append(title_line)

        brand_sub = Gtk.Label(label=_("Kiosk Mode"), xalign=0)
        brand_sub.add_css_class("kiosk-sidebar-subtitle")
        brand_text.append(brand_sub)
        brand_row.append(brand_text)
        brand_handle.set_child(brand_row)
        sidebar.append(brand_handle)

        # Standard Gtk.ListBox (.navigation-sidebar) — native keyboard navigation & a11y
        self._nav_list = Gtk.ListBox()
        self._nav_list.add_css_class("navigation-sidebar")
        self._nav_list.add_css_class("kiosk-nav-list")
        self._nav_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self._nav_list.set_vexpand(True)

        self._nav_rows: list[Gtk.ListBoxRow] = []
        self._nav_icons: list[Gtk.CenterBox] = []
        self._nav_subs: list[Gtk.Label] = []

        for idx, (_key, label, icon_name) in enumerate(WIZARD_STAGES):
            row = Gtk.ListBoxRow()
            inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, valign=Gtk.Align.CENTER)
            icon_box = _centered_icon_box(icon_name, 15, 30, "kiosk-nav-icon")
            inner.append(icon_box)

            tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, valign=Gtk.Align.CENTER)
            tlbl = Gtk.Label(label=_(label), xalign=0)
            tlbl.add_css_class("kiosk-step-title")
            tbox.append(tlbl)

            slbl = Gtk.Label(label="", xalign=0)
            slbl.add_css_class("kiosk-step-sub")
            slbl.set_visible(False)
            tbox.append(slbl)
            inner.append(tbox)

            row.set_child(inner)
            self._nav_list.append(row)
            self._nav_rows.append(row)
            self._nav_icons.append(icon_box)
            self._nav_subs.append(slbl)

        self._nav_list.connect("row-selected", self._on_sidebar_row_selected)
        sidebar.append(self._nav_list)

        footer = Gtk.Label(label=_("AnduinOS 2 Pro · Kiosk Mode"), xalign=0)
        footer.add_css_class("kiosk-sidebar-footer")
        footer.set_margin_start(6)
        sidebar.append(footer)
        return sidebar

    def _build_wizard_view(self) -> Gtk.Widget:
        self._split_view = Adw.OverlaySplitView()
        self._split_view.set_min_sidebar_width(248)
        self._split_view.set_max_sidebar_width(276)
        self._split_view.set_sidebar_width_fraction(0.28)
        self._split_view.set_enable_hide_gesture(False)
        self._split_view.set_enable_show_gesture(False)
        self._split_view.set_sidebar(self._build_wizard_sidebar())

        content_toolbar = Adw.ToolbarView()
        content_header = Adw.HeaderBar()
        content_header.set_show_start_title_buttons(False)
        content_header.set_show_end_title_buttons(True)
        content_header.set_title_widget(Gtk.Box())
        content_toolbar.add_top_bar(content_header)

        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self._stack.set_vexpand(True)

        self._stack.add_named(self._build_step1_intro(), "intro")
        self._stack.add_named(self._build_step2_mode(), "mode")
        self._stack.add_named(self._build_step3_launch_type(), "launch_type")
        self._stack.add_named(self._build_step4_launch_config(), "launch_config")
        self._stack.add_named(self._build_step5_finish(), "finish")
        content_box.append(self._stack)

        # OOBE-style bottom bar: outer hairline + inner CenterBox carrying native GTK margins
        bottom_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        bottom_wrap.add_css_class("kiosk-bottom-bar")

        nav = Gtk.CenterBox()
        nav.set_margin_top(14)
        nav.set_margin_bottom(16)
        nav.set_margin_start(28)
        nav.set_margin_end(28)

        self._back_btn = Gtk.Button(label=_("Back"))
        self._back_btn.add_css_class("kiosk-btn-secondary")
        self._back_btn.add_css_class("pill")
        self._back_btn.set_sensitive(False)
        self._back_btn.connect("clicked", self._on_back)
        nav.set_start_widget(self._back_btn)

        end_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self._next_btn = Gtk.Button(label=_("Next"))
        self._next_btn.add_css_class("kiosk-btn-pro")
        self._next_btn.add_css_class("pill")
        self._next_btn.connect("clicked", self._on_next)
        end_box.append(self._next_btn)

        self._enable_btn = Gtk.Button(label=_("Enable Kiosk Mode & Reboot"))
        self._enable_btn.add_css_class("kiosk-btn-pro")
        self._enable_btn.add_css_class("pill")
        self._enable_btn.set_visible(False)
        self._enable_btn.connect("clicked", self._on_enable_kiosk)
        end_box.append(self._enable_btn)
        nav.set_end_widget(end_box)

        bottom_wrap.append(nav)
        content_box.append(bottom_wrap)

        content_toolbar.set_content(content_box)
        self._split_view.set_content(content_toolbar)
        self._sync_mode_controls_from_cfg()
        self._highlight_launch_type(self.cfg.recipe.kind)
        self._sync_launch_config_page()
        self._sync_primitives_from_recipe()
        self._refresh_summary()
        self._sync_sidebar_stage(0)
        return self._split_view

    def _build_step1_intro(self) -> Gtk.Widget:
        clamp = Adw.Clamp(maximum_size=640, tightening_threshold=640)
        clamp.set_valign(Gtk.Align.CENTER)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, valign=Gtk.Align.CENTER, vexpand=False)
        box.set_margin_top(6)
        box.set_margin_bottom(10)
        box.set_margin_start(28)
        box.set_margin_end(28)

        emblem = _load_svg_icon("kiosk-hero.svg", 72, "video-display-symbolic")
        box.append(emblem)

        eyebrow = Gtk.Label(label=_("AnduinOS 2 Pro"))
        eyebrow.add_css_class("kiosk-eyebrow")
        box.append(eyebrow)

        title = Gtk.Label(label=_("Turn This PC Into a Dedicated Appliance"))
        title.add_css_class("title-1")
        title.set_wrap(True)
        title.set_justify(Gtk.Justification.CENTER)
        box.append(title)

        desc = Gtk.Label(
            label=_(
                "Boot directly into your chosen web dashboard, live TV, video signage, game console, "
                "simulator rig, or public terminal — without permanently altering your normal desktop. "
                "Press Ctrl+Shift+F9 anytime to return."
            )
        )
        desc.set_wrap(True)
        desc.add_css_class("dim-label")
        desc.set_justify(Gtk.Justification.CENTER)
        box.append(desc)

        grid = Gtk.Grid()
        grid.set_column_homogeneous(True)
        grid.set_row_homogeneous(True)
        grid.set_vexpand(False)
        grid.set_valign(Gtk.Align.START)
        grid.set_row_spacing(12)
        grid.set_column_spacing(12)
        grid.set_margin_top(10)

        for idx, (svg_name, fallback, head, sub) in enumerate(
            (
                (
                    "promise-safe.svg",
                    "computer-symbolic",
                    _("Never Alters Your Desktop"),
                    _("All locks run in RAM; exit restores everything untouched"),
                ),
                (
                    "promise-power.svg",
                    "system-reboot-symbolic",
                    _("Safe to Unplug Anytime"),
                    _("Locked system disk and snapshots protect your OS"),
                ),
                (
                    "promise-isolated.svg",
                    "security-high-symbolic",
                    _("Isolated Non-Sudo Account"),
                    _("Runs in a low-privilege account that cannot elevate"),
                ),
                (
                    "promise-exit.svg",
                    "system-log-out-symbolic",
                    _("Exit Anytime"),
                    _("Press Ctrl+Shift+F9, GRUB escape, or app menu (Desktop mode)"),
                ),
            )
        ):
            card = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=12,
                hexpand=True,
                halign=Gtk.Align.FILL,
                valign=Gtk.Align.FILL,
            )
            card.add_css_class("kiosk-card")
            icon = _load_svg_icon(svg_name, 38, fallback)
            icon.set_valign(Gtk.Align.CENTER)
            card.append(icon)
            tbox = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=3,
                hexpand=True,
                valign=Gtk.Align.CENTER,
            )
            hl = Gtk.Label(label=head, xalign=0)
            hl.add_css_class("heading")
            hl.set_wrap(True)
            sl = Gtk.Label(label=sub, xalign=0)
            sl.set_wrap(True)
            sl.add_css_class("dim-label")
            tbox.append(hl)
            tbox.append(sl)
            card.append(tbox)
            grid.attach(card, idx % 2, idx // 2, 1, 1)
        box.append(grid)

        clamp.set_child(box)
        return Gtk.ScrolledWindow(child=clamp)

    def _build_step2_mode(self) -> Gtk.Widget:
        clamp = Adw.Clamp(maximum_size=680, tightening_threshold=680)
        clamp.set_valign(Gtk.Align.START)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, valign=Gtk.Align.START, vexpand=False)
        box.set_margin_top(8)
        box.set_margin_bottom(24)
        box.set_margin_start(28)
        box.set_margin_end(28)

        hdr = Gtk.Label(label=_("Choose Protection & Operating Mode"), xalign=0)
        hdr.add_css_class("title-2")
        box.append(hdr)

        self._preset_buttons: dict[str, Gtk.Button] = {}
        self._preset_checks: dict[str, Gtk.Image] = {}

        def _make_preset_card(preset, *, compact: bool) -> Gtk.Button:
            short_title, short_sub, svg_name, pill_texts = PRESET_CARDS.get(
                preset.id, (preset.title, preset.subtitle, "preset-advanced.svg", ())
            )
            btn = Gtk.Button(hexpand=True, halign=Gtk.Align.FILL, valign=Gtk.Align.FILL)
            btn.add_css_class("flat")
            btn.add_css_class("kiosk-choice-card")

            unavailable_reason: str | None = None
            if preset.id == "public_terminal" and not self._btrfs_ok:
                unavailable_reason = _("Requires Btrfs to wipe user data on reboot")
            elif preset.id == "digital_signage" and not self._overlayfs_ok:
                unavailable_reason = _("Requires Btrfs or a separate /home partition")
            if unavailable_reason:
                btn.set_sensitive(False)
                btn.set_tooltip_text(unavailable_reason)

            if compact:
                vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, vexpand=True)
                top = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL,
                    spacing=10,
                    valign=Gtk.Align.START,
                    vexpand=True,
                )
                icon = _load_svg_icon(svg_name, 36, preset.icon_name)
                icon.set_valign(Gtk.Align.CENTER)
                top.append(icon)
                tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
                t1 = Gtk.Label(label=_(short_title), xalign=0)
                t1.add_css_class("heading")
                t2 = Gtk.Label(label=_(short_sub), xalign=0)
                t2.set_wrap(True)
                t2.add_css_class("dim-label")
                tbox.append(t1)
                tbox.append(t2)
                if unavailable_reason:
                    req_lbl = Gtk.Label(label=unavailable_reason, xalign=0)
                    req_lbl.set_wrap(True)
                    req_lbl.add_css_class("caption")
                    tbox.append(req_lbl)
                top.append(tbox)
                check_badge = _centered_icon_box("object-select-symbolic", 12, 22, "kiosk-choice-check")
                check_badge.set_valign(Gtk.Align.START)
                check_img = check_badge.get_center_widget()
                assert isinstance(check_img, Gtk.Image)
                check_img.set_opacity(0.0)
                top.append(check_badge)
                vbox.append(top)

                if pill_texts:
                    pills_box = Adw.WrapBox(
                        child_spacing=5,
                        line_spacing=5,
                        hexpand=True,
                        valign=Gtk.Align.END,
                    )
                    for pill_text in pill_texts:
                        effective_pill = (
                            "Never Sleep"
                            if (pill_text == "No AC Sleep" and not self._has_battery)
                            else pill_text
                        )
                        tag = Gtk.Label(label=_(effective_pill))
                        tag.add_css_class("kiosk-behavior-tag")
                        pills_box.append(tag)
                    vbox.append(pills_box)
                btn.set_child(vbox)
            else:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, valign=Gtk.Align.CENTER)
                row.append(_load_svg_icon(svg_name, 34, preset.icon_name))
                tb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
                t1 = Gtk.Label(label=_(short_title), xalign=0)
                t1.add_css_class("heading")
                t2 = Gtk.Label(label=_(short_sub), xalign=0)
                t2.set_wrap(True)
                t2.add_css_class("dim-label")
                tb.append(t1)
                tb.append(t2)
                row.append(tb)
                for pill_text in pill_texts:
                    tag = Gtk.Label(label=_(pill_text))
                    tag.add_css_class("kiosk-behavior-tag")
                    tag.set_valign(Gtk.Align.CENTER)
                    row.append(tag)
                check_badge = _centered_icon_box("object-select-symbolic", 12, 22, "kiosk-choice-check")
                check_img = check_badge.get_center_widget()
                assert isinstance(check_img, Gtk.Image)
                check_img.set_opacity(0.0)
                row.append(check_badge)
                btn.set_child(row)

            btn.connect("clicked", self._on_select_preset, preset.id)
            self._preset_buttons[preset.id] = btn
            self._preset_checks[preset.id] = check_img
            return btn

        preset_grid = Gtk.Grid()
        preset_grid.set_column_homogeneous(True)
        preset_grid.set_row_homogeneous(True)
        preset_grid.set_column_spacing(10)
        preset_grid.set_row_spacing(10)
        preset_grid.set_vexpand(False)
        preset_grid.set_valign(Gtk.Align.START)
        self._preset_grid = preset_grid

        for idx, preset in enumerate(PRESETS):
            card = _make_preset_card(preset, compact=True)
            preset_grid.attach(card, idx % 2, idx // 2, 1, 1)
        box.append(preset_grid)

        # Collapsible Storage Protection & Power Policy drawer (5 compact orthogonal rows)
        adv_grp = Adw.PreferencesGroup()
        self._adv_expander = Adw.ExpanderRow(
            title=_("Advanced Storage Protection and Power Policy"),
            subtitle=_("Automatically configured by your selected preset — expand to customize"),
            use_markup=False,
        )

        # Row 1: System Disk Policy (3-way on Btrfs, 2-way with separate /home, writable-only on single-partition ext4)
        if self._btrfs_ok:
            self._sys_prot_keys = ["none", "btrfs_rollback", "overlayfs"]
            sys_prot_labels = [
                _("Writable (Normal)"),
                _("Reset on reboot (Saves RAM)"),
                _("Read-only RAM (Safe to unplug)"),
            ]
        elif self._separate_home_ok:
            self._sys_prot_keys = ["none", "overlayfs"]
            sys_prot_labels = [
                _("Writable (Normal)"),
                _("Read-only RAM (Safe to unplug)"),
            ]
        else:
            self._sys_prot_keys = ["none"]
            sys_prot_labels = [
                _("Writable (Normal)"),
            ]
        self._sys_prot_combo = Adw.ComboRow(
            use_markup=False,
            title=_("System Disk Policy"),
        )
        self._sys_prot_combo.set_model(Gtk.StringList.new(sys_prot_labels))
        if not self._overlayfs_ok:
            self._sys_prot_combo.set_sensitive(False)
            self._sys_prot_combo.set_subtitle(_("Requires Btrfs or a separate /home partition"))
        self._sys_prot_combo.add_suffix(
            _make_info_button(
                _("System Disk Protection Modes"),
                _(
                    "Writable OS keeps installs and updates across reboots (best for gaming).\n\n"
                    "Roll back OS snapshot restores system files cleanly every reboot without erasing personal logins.\n\n"
                    "OverlayFS read-only sends all OS and /var/log writes to RAM so it is safe to unplug anytime."
                ),
            )
        )
        self._sys_prot_combo.connect("notify::selected", lambda *_: self._on_storage_controls_changed())
        self._adv_expander.add_row(self._sys_prot_combo)

        # Row 2: User Data Policy (2-way: Keep personal files & logins vs Wipe on boot)
        self._home_data_keys = ["keep", "wipe"]
        self._home_data_combo = Adw.ComboRow(
            use_markup=False,
            title=_("User Data Policy"),
        )
        self._home_data_combo.set_model(
            Gtk.StringList.new(
                [
                    _("Keep personal files and logins (Recommended)"),
                    _("Wipe personal files on boot (Public)"),
                ]
            )
        )
        self._home_data_combo.add_suffix(
            _make_info_button(
                _("Why Keep Personal Files and Logins by Default?"),
                _(
                    "Wiping user data on boot erases browser cookies, login tokens, and game saves on every reboot. "
                    "Services like Grafana, Home Assistant, and Steam will ask you to log in again after every power cut. "
                    "Only choose Wipe for public library or classroom terminals used by strangers."
                ),
            )
        )
        if not self._btrfs_ok:
            self._home_data_combo.set_sensitive(False)
            self._home_data_combo.set_subtitle(_("Requires a Btrfs root filesystem"))
        self._home_data_combo.connect("notify::selected", lambda *_: self._on_storage_controls_changed())
        self._adv_expander.add_row(self._home_data_combo)

        # Row 3: Sleep Policy (3-way with battery, 2-way on battery-less desktops)
        self._sleep_policy_keys = ["normal", "ac_only", "never"] if self._has_battery else ["normal", "never"]
        sleep_policy_labels = (
            [
                _("Normal sleep"),
                _("Sleep on battery, never on AC"),
                _("Never sleep"),
            ]
            if self._has_battery
            else [
                _("Normal sleep"),
                _("Never sleep"),
            ]
        )
        self._sleep_policy_combo = Adw.ComboRow(
            use_markup=False,
            title=_("Sleep Policy"),
        )
        self._sleep_policy_combo.set_model(Gtk.StringList.new(sleep_policy_labels))
        self._sleep_policy_combo.connect("notify::selected", lambda *_: self._on_storage_controls_changed())
        self._adv_expander.add_row(self._sleep_policy_combo)

        # Row 4: Quiet Mode (updates + notifications)
        self._pause_upd_switch = Adw.SwitchRow(
            title=_("Quiet Mode"),
            subtitle=_("Pause automatic system updates and notifications"),
            use_markup=False,
        )
        self._adv_expander.add_row(self._pause_upd_switch)

        # Row 5: Unified Window & Desktop Gesture Lock
        self._lock_ui_switch = Adw.SwitchRow(
            use_markup=False,
            title=_("Lock Window Buttons and Desktop Gestures"),
            subtitle=_("Hide — □ × buttons, hot corners, and overview via RAM overlay"),
        )
        self._adv_expander.add_row(self._lock_ui_switch)

        # Row 6: Auto-Hide Mouse Cursor After 3s Idle
        self._hide_cursor_switch = Adw.SwitchRow(use_markup=False)
        self._hide_cursor_switch.set_title(_("Auto-Hide Mouse Cursor"))
        self._hide_cursor_switch.set_subtitle(_("Hide the pointer after 3 seconds of inactivity"))
        self._hide_cursor_switch.connect("notify::active", lambda *_: self._on_storage_controls_changed())
        self._adv_expander.add_row(self._hide_cursor_switch)

        adv_grp.add(self._adv_expander)
        box.append(adv_grp)

        self._highlight_preset(self.cfg.preset)
        clamp.set_child(box)
        return Gtk.ScrolledWindow(child=clamp)

    def _build_step3_launch_type(self) -> Gtk.Widget:
        clamp = Adw.Clamp(maximum_size=680, tightening_threshold=680)
        clamp.set_valign(Gtk.Align.START)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14, valign=Gtk.Align.START, vexpand=False)
        box.set_margin_top(8)
        box.set_margin_bottom(20)
        box.set_margin_start(28)
        box.set_margin_end(28)

        hdr = Gtk.Label(label=_("What Should Run After Boot?"), xalign=0)
        hdr.add_css_class("title-2")
        box.append(hdr)

        self._launch_buttons: dict[str, Gtk.Button] = {}
        self._launch_checks: dict[str, Gtk.Image] = {}

        def _make_launch_card(
            key: str,
            title: str,
            subtitle: str,
            svg_name: str,
            fallback_icon: str,
            *,
            slim: bool = False,
        ) -> Gtk.Button:
            btn = Gtk.Button(hexpand=True, halign=Gtk.Align.FILL, valign=Gtk.Align.FILL)
            btn.add_css_class("flat")
            btn.add_css_class("kiosk-choice-card")

            row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=12,
                valign=Gtk.Align.CENTER,
                vexpand=not slim,
            )
            icon = _load_svg_icon(svg_name, 34 if slim else 38, fallback_icon)
            icon.set_valign(Gtk.Align.CENTER)
            row.append(icon)

            tbox = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=2,
                hexpand=True,
                valign=Gtk.Align.CENTER,
            )
            t1 = Gtk.Label(label=_(title), xalign=0)
            t1.add_css_class("heading")
            t1.set_wrap(True)
            t2 = Gtk.Label(label=_(subtitle), xalign=0)
            t2.set_wrap(True)
            t2.add_css_class("dim-label")
            tbox.append(t1)
            tbox.append(t2)
            row.append(tbox)

            check_badge = _centered_icon_box("object-select-symbolic", 12, 22, "kiosk-choice-check")
            check_badge.set_valign(Gtk.Align.CENTER if slim else Gtk.Align.START)
            check_img = check_badge.get_center_widget()
            assert isinstance(check_img, Gtk.Image)
            check_img.set_opacity(0.0)
            row.append(check_badge)

            btn.set_child(row)
            btn.connect("clicked", self._on_select_launch_type, key)
            self._launch_buttons[key] = btn
            self._launch_checks[key] = check_img
            return btn

        launch_grid = Gtk.Grid()
        launch_grid.set_column_homogeneous(True)
        launch_grid.set_row_homogeneous(True)
        launch_grid.set_column_spacing(10)
        launch_grid.set_row_spacing(10)
        launch_grid.set_vexpand(False)
        launch_grid.set_valign(Gtk.Align.START)
        self._launch_grid = launch_grid

        for idx, (key, title, subtitle, svg_name, fallback_icon) in enumerate(LAUNCH_CARDS):
            card = _make_launch_card(key, title, subtitle, svg_name, fallback_icon, slim=False)
            launch_grid.attach(card, idx % 2, idx // 2, 1, 1)
        box.append(launch_grid)

        clamp.set_child(box)
        return Gtk.ScrolledWindow(child=clamp)

    def _build_step4_launch_config(self) -> Gtk.Widget:
        clamp = Adw.Clamp(maximum_size=680, tightening_threshold=680)
        clamp.set_valign(Gtk.Align.START)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, valign=Gtk.Align.START, vexpand=False)
        box.set_margin_top(8)
        box.set_margin_bottom(24)
        box.set_margin_start(28)
        box.set_margin_end(28)

        # Dynamic header echoing the selected launch card from Step 3
        hdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, valign=Gtk.Align.CENTER)
        self._launch_cfg_icon_slot = Gtk.Box(valign=Gtk.Align.CENTER)
        hdr_row.append(self._launch_cfg_icon_slot)

        hdr_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        self._launch_cfg_hdr = Gtk.Label(label="", xalign=0)
        self._launch_cfg_hdr.add_css_class("title-2")
        self._launch_cfg_hdr.set_wrap(True)
        self._launch_cfg_sub = Gtk.Label(label="", xalign=0)
        self._launch_cfg_sub.add_css_class("dim-label")
        self._launch_cfg_sub.set_wrap(True)
        hdr_text.append(self._launch_cfg_hdr)
        hdr_text.append(self._launch_cfg_sub)
        hdr_row.append(hdr_text)
        box.append(hdr_row)

        # Dynamic recipe settings stack (hidden when Custom Command is chosen so Execution Primitives is the sole editor)
        self._target_stack = Gtk.Stack()
        self._target_stack.set_vhomogeneous(False)

        # Web page recipe
        web_grp = Adw.PreferencesGroup(title=_("Web Kiosk Settings"))
        self._url_row = Adw.EntryRow(title=_("Web URL (e.g. https://grafana.local)"), use_markup=False)
        self._url_row.connect("notify::text", lambda *_: (self._url_row.remove_css_class("error"), self._on_recipe_field_changed()))
        web_grp.add(self._url_row)

        browser_row = Adw.ActionRow(
            title=_("Web Browser Engine"),
            subtitle=_("Firefox preinstalled; Chrome / Chromium via Flatpak"),
            use_markup=False,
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

        self._web_fs_video_row = Adw.SwitchRow(use_markup=False)
        self._web_fs_video_row.set_title(_("Auto-Maximize Webpage Video"))
        self._web_fs_video_row.set_subtitle(
            _("Fill the entire screen with the video player (ideal for live TV & streaming)")
        )
        self._web_fs_video_row.set_active(False)
        self._web_fs_video_row.connect("notify::active", lambda *_: self._on_recipe_field_changed())
        web_grp.add(self._web_fs_video_row)
        self._target_stack.add_named(web_grp, "web")

        # Video / Photo / Music recipe (mpv)
        media_grp = Adw.PreferencesGroup(
            title=_("Media Playback Settings (mpv)"),
            description=_("Plays all supported media files recursively, including all subfolders."),
        )
        self._media_dir_row = Adw.EntryRow(
            title=_("Local Media Folder (recursive, e.g. /home/kiosk/Videos)"),
            use_markup=False,
        )
        self._media_dir_row.connect(
            "notify::text",
            lambda *_: (self._media_dir_row.remove_css_class("error"), self._on_recipe_field_changed()),
        )
        self._media_browse_btn = Gtk.Button(icon_name="folder-open-symbolic", valign=Gtk.Align.CENTER)
        self._media_browse_btn.add_css_class("flat")
        self._media_browse_btn.set_tooltip_text(_("Browse Folder…"))
        self._media_browse_btn.connect("clicked", self._on_browse_media_folder)
        self._media_dir_row.add_suffix(self._media_browse_btn)
        media_grp.add(self._media_dir_row)

        self._photo_seconds_row = Adw.SpinRow.new_with_range(1, 600, 1)
        self._photo_seconds_row.set_use_markup(False)
        self._photo_seconds_row.set_title(_("Seconds per Photo"))
        self._photo_seconds_row.set_subtitle(_("Display duration for each image in slideshow mode"))
        self._photo_seconds_row.set_value(8)
        self._photo_seconds_row.set_visible(False)
        self._photo_seconds_row.connect("notify::value", lambda *_: self._on_recipe_field_changed())
        media_grp.add(self._photo_seconds_row)

        self._media_shuffle_row = Adw.SwitchRow(title=_("Shuffle Playlist"), use_markup=False)
        self._media_shuffle_row.connect("notify::active", lambda *_: self._on_recipe_field_changed())
        media_grp.add(self._media_shuffle_row)

        self._media_mute_row = Adw.SwitchRow(title=_("Start Muted"), use_markup=False)
        self._media_mute_row.connect("notify::active", lambda *_: self._on_recipe_field_changed())
        media_grp.add(self._media_mute_row)
        self._target_stack.add_named(media_grp, "media")

        # Presentation (PPT / ODP) recipe (LibreOffice Impress via anduinos-kiosk-ppt)
        ppt_grp = Adw.PreferencesGroup(title=_("Presentation Settings (LibreOffice)"))
        self._ppt_file_row = Adw.EntryRow(use_markup=False, title=_("Presentation File (.pptx / .odp)"))
        self._ppt_file_row.connect(
            "notify::text",
            lambda *_: (self._ppt_file_row.remove_css_class("error"), self._on_recipe_field_changed()),
        )
        self._ppt_browse_btn = Gtk.Button(icon_name="document-open-symbolic", valign=Gtk.Align.CENTER)
        self._ppt_browse_btn.add_css_class("flat")
        self._ppt_browse_btn.set_tooltip_text(_("Browse Presentation File…"))
        self._ppt_browse_btn.connect("clicked", self._on_browse_ppt_file)
        self._ppt_file_row.add_suffix(self._ppt_browse_btn)
        ppt_grp.add(self._ppt_file_row)

        self._ppt_seconds_row = Adw.SpinRow.new_with_range(0, 600, 1)
        self._ppt_seconds_row.set_use_markup(False)
        self._ppt_seconds_row.set_title(_("Seconds per Slide"))
        self._ppt_seconds_row.set_subtitle(_("Auto-advance interval (0 keeps built-in timings)"))
        self._ppt_seconds_row.set_value(8)
        self._ppt_seconds_row.connect("notify::value", lambda *_: self._on_recipe_field_changed())
        ppt_grp.add(self._ppt_seconds_row)

        self._ppt_loop_row = Adw.SwitchRow(
            use_markup=False,
            title=_("Loop Continuously"),
            subtitle=_("Restart automatically from slide 1 with zero pause"),
        )
        self._ppt_loop_row.set_active(True)
        self._ppt_loop_row.connect("notify::active", lambda *_: self._on_recipe_field_changed())
        ppt_grp.add(self._ppt_loop_row)
        self._target_stack.add_named(ppt_grp, "ppt")

        # Single app recipe
        app_grp = Adw.PreferencesGroup(title=_("Application Settings"))
        self._installed_apps = list_installed_apps()
        self._app_combo = Adw.ComboRow(title=_("Installed Application"), use_markup=False)
        app_labels = [f"{a.name} ({a.desktop_id})" for a in self._installed_apps] or [_("No GUI apps found")]
        self._app_combo.set_model(Gtk.StringList.new(app_labels))
        self._app_combo.connect("notify::selected", lambda *_: self._on_app_selection_changed())
        app_grp.add(self._app_combo)
        self._steam_tenfoot_row = Adw.SwitchRow(
            title=_("Launch Steam in Big Picture Mode (-tenfoot)"),
            subtitle=_("Recommended for handhelds and living-room TVs"),
            use_markup=False,
        )
        self._steam_tenfoot_row.set_active(True)
        self._steam_tenfoot_row.connect("notify::active", lambda *_: self._on_recipe_field_changed())
        app_grp.add(self._steam_tenfoot_row)
        self._sync_app_specific_rows()
        self._target_stack.add_named(app_grp, "app")

        # Public Desktop recipe — clear ready confirmation card
        desk_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        desk_card.add_css_class("kiosk-card")

        desk_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12, valign=Gtk.Align.CENTER)
        desk_top.append(_centered_icon_box("object-select-symbolic", 15, 32, "kiosk-nav-icon", "is-done"))
        desk_hdr_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        desk_title = Gtk.Label(label=_("Public Desktop Is Ready"), xalign=0)
        desk_title.add_css_class("heading")
        desk_title.set_wrap(True)
        desk_sub = Gtk.Label(
            label=_("No extra settings needed — click Next to configure your account and exit password."),
            xalign=0,
        )
        desk_sub.add_css_class("dim-label")
        desk_sub.set_wrap(True)
        desk_hdr_box.append(desk_title)
        desk_hdr_box.append(desk_sub)
        desk_top.append(desk_hdr_box)
        desk_card.append(desk_top)

        bullets = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        bullets.add_css_class("kiosk-ready-divider")
        for line in (
            _("Auto-logs into a clean restricted GNOME desktop under the dedicated non-sudo account"),
            _("Visitors can use installed apps freely without admin or sudo access"),
            _("Press Ctrl+Shift+F9 or reopen Kiosk Mode from the app menu anytime to exit"),
        ):
            bl = Gtk.Label(label=f"• {line}", xalign=0)
            bl.set_wrap(True)
            bl.add_css_class("dim-label")
            bullets.append(bl)
        desk_card.append(bullets)
        self._target_stack.add_named(desk_card, "desktop")

        box.append(self._target_stack)

        # Collapsible Advanced Primitives Drawer: Has Desktop? / Command / Keep Alive?
        prim_grp = Adw.PreferencesGroup()
        self._primitives_expander = Adw.ExpanderRow(
            title=_("Advanced: Execution Primitives"),
            subtitle=_("Inspect or customize the exact session shell, command, and lifecycle"),
            use_markup=False,
        )

        self._session_keys = ["kiosk", "desktop"]
        self._session_combo = Adw.ComboRow(
            title=_("Desktop Environment"),
            use_markup=False,
        )
        self._session_combo.set_model(
            Gtk.StringList.new(
                [
                    _("Kiosk Fullscreen"),
                    _("Full Desktop"),
                ]
            )
        )
        self._session_combo.connect("notify::selected", lambda *_: self._on_primitive_edited())
        self._primitives_expander.add_row(self._session_combo)

        self._launch_mode_keys = ["keepalive", "once", "none"]
        self._launch_mode_combo = Adw.ComboRow(
            title=_("Command Lifecycle"),
            use_markup=False,
        )
        self._launch_mode_combo.set_model(
            Gtk.StringList.new(
                [
                    _("Keep Alive"),
                    _("Run Once"),
                    _("Desktop Only"),
                ]
            )
        )
        self._launch_mode_combo.connect("notify::selected", lambda *_: self._on_primitive_edited())
        self._primitives_expander.add_row(self._launch_mode_combo)

        self._prim_cmd_row = Adw.EntryRow(
            title=_("Command to Execute"),
            use_markup=False,
        )
        self._prim_cmd_row.connect(
            "notify::text",
            lambda *_: (self._prim_cmd_row.remove_css_class("error"), self._on_primitive_edited()),
        )
        self._primitives_expander.add_row(self._prim_cmd_row)

        prim_grp.add(self._primitives_expander)
        box.append(prim_grp)

        clamp.set_child(box)
        return Gtk.ScrolledWindow(child=clamp)

    def _build_step5_finish(self) -> Gtk.Widget:
        clamp = Adw.Clamp(maximum_size=680, tightening_threshold=680)
        clamp.set_valign(Gtk.Align.START)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, valign=Gtk.Align.START, vexpand=False)
        box.set_margin_top(4)
        box.set_margin_bottom(16)
        box.set_margin_start(28)
        box.set_margin_end(28)

        hdr = Gtk.Label(label=_("Account Isolation, Exit Password & Launch"), xalign=0)
        hdr.add_css_class("title-2")
        box.append(hdr)

        # Live Summary Card right at the top of Step 5
        self._summary_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._summary_card.add_css_class("kiosk-card")
        self._summary_title = Gtk.Label(label="", xalign=0)
        self._summary_title.add_css_class("title-3")
        self._summary_body = Gtk.Label(label="", xalign=0)
        self._summary_body.set_wrap(True)
        self._summary_body.add_css_class("dim-label")
        self._summary_card.append(self._summary_title)
        self._summary_card.append(self._summary_body)
        box.append(self._summary_card)

        acct_grp = Adw.PreferencesGroup(
            title=_("Dedicated Non-Sudo Kiosk User"),
            description=_("Runs under an isolated non-sudo user (admin accounts are excluded)."),
        )
        self._user_combo = Adw.ComboRow(title=_("Select Existing Non-Sudo User"), use_markup=False)
        self._user_combo.connect("notify::selected", lambda *_: self._on_user_or_pw_changed())
        acct_grp.add(self._user_combo)

        self._create_user_expander = Adw.ExpanderRow(
            title=_("Create a New Passwordless Kiosk User"),
            subtitle=_("Pick a name and avatar — no login password required"),
            use_markup=False,
        )
        self._new_username_row = Adw.EntryRow(title=_("Username (lowercase, e.g. kiosk or chess)"), use_markup=False)
        self._new_username_row.set_text("kiosk")
        self._create_user_expander.add_row(self._new_username_row)

        self._new_display_row = Adw.EntryRow(title=_("Display Name (e.g. Kiosk Display)"), use_markup=False)
        self._new_display_row.set_text("Kiosk")
        self._create_user_expander.add_row(self._new_display_row)

        avatar_grid = Gtk.Grid()
        avatar_grid.set_column_spacing(12)
        avatar_grid.set_row_spacing(10)
        avatar_grid.set_halign(Gtk.Align.CENTER)
        avatar_grid.set_margin_top(10)
        avatar_grid.set_margin_bottom(10)
        avatar_grid.set_margin_start(12)
        avatar_grid.set_margin_end(12)
        self._avatar_buttons: dict[str, Gtk.Button] = {}
        avatars = list_system_avatars()[:12]
        for idx, apath in enumerate(avatars):
            abtn = Gtk.Button(
                halign=Gtk.Align.CENTER,
                valign=Gtk.Align.CENTER,
                hexpand=False,
                vexpand=False,
            )
            abtn.add_css_class("flat")
            abtn.add_css_class("circular")
            abtn.add_css_class("kiosk-avatar-btn")
            avatar_widget = Adw.Avatar(size=44, text=apath.stem, show_initials=False)
            try:
                avatar_widget.set_custom_image(Gdk.Texture.new_from_filename(str(apath)))
            except Exception:
                pass
            abtn.set_child(avatar_widget)
            abtn.set_tooltip_text(apath.stem)
            abtn.connect("clicked", self._on_select_avatar, str(apath))
            avatar_grid.attach(abtn, idx % 6, idx // 6, 1, 1)
            self._avatar_buttons[str(apath)] = abtn
            if idx == 0:
                self._on_select_avatar(abtn, str(apath))

        if avatars:
            av_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            av_lbl = Gtk.Label(label=_("Choose Avatar"), xalign=0)
            av_lbl.add_css_class("dim-label")
            av_lbl.set_margin_top(8)
            av_lbl.set_margin_start(14)
            av_wrap.append(av_lbl)
            av_wrap.append(avatar_grid)
            self._create_user_expander.add_row(Adw.PreferencesRow(child=av_wrap))

        create_btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        create_btn_box.set_margin_top(8)
        create_btn_box.set_margin_bottom(8)
        create_btn_box.set_margin_start(12)
        create_btn_box.set_margin_end(12)
        self._create_user_btn = Gtk.Button(label=_("Create Non-Sudo User"))
        self._create_user_btn.add_css_class("kiosk-btn-pro")
        self._create_user_btn.add_css_class("pill")
        self._create_user_btn.connect("clicked", self._on_create_user)
        create_btn_box.append(self._create_user_btn)
        self._create_user_expander.add_row(Adw.PreferencesRow(child=create_btn_box))

        acct_grp.add(self._create_user_expander)
        box.append(acct_grp)

        self._pw_grp = Adw.PreferencesGroup(
            title=_("Kiosk Exit Password"),
            description=_(
                "Connect a keyboard to exit — press Ctrl+Shift+F9 anytime and enter this password to return to your normal desktop."
            ),
        )
        self._exit_pw_row = Adw.PasswordEntryRow(title=_("Exit Password (at least 4 characters)"), use_markup=False)
        self._pw_len_icon = Gtk.Image(pixel_size=16, valign=Gtk.Align.CENTER)
        self._pw_len_icon.set_visible(False)
        self._exit_pw_row.add_suffix(self._pw_len_icon)
        self._exit_pw_row.connect("notify::text", lambda *_: self._on_user_or_pw_changed())
        self._pw_grp.add(self._exit_pw_row)

        self._exit_pw_confirm_row = Adw.PasswordEntryRow(title=_("Confirm Exit Password"), use_markup=False)
        self._pw_match_icon = Gtk.Image(pixel_size=16, valign=Gtk.Align.CENTER)
        self._pw_match_icon.set_visible(False)
        self._exit_pw_confirm_row.add_suffix(self._pw_match_icon)
        self._exit_pw_confirm_row.connect("notify::text", lambda *_: self._on_user_or_pw_changed())
        self._pw_grp.add(self._exit_pw_confirm_row)
        box.append(self._pw_grp)

        self._refresh_non_sudo_users()
        clamp.set_child(box)
        return Gtk.ScrolledWindow(child=clamp)

    # ------------------------------------------------------------------
    # Event Handlers & Primitive Compiler Sync
    # ------------------------------------------------------------------
    def _format_primitives_summary(self, cfg: KioskConfig) -> str:
        sess_txt = _("Kiosk Fullscreen") if cfg.session == "kiosk" else _("Full Desktop")
        mode_labels = {
            "keepalive": _("Keep Alive"),
            "once": _("Run Once"),
            "none": _("Desktop Only"),
        }
        mode_txt = mode_labels.get(cfg.launch_mode, cfg.launch_mode)
        if cfg.launch_mode == "none" or not cfg.command:
            return f"{sess_txt} · {mode_txt}"
        cmd_str = shlex.join(cfg.command)
        if len(cmd_str) > 54:
            cmd_str = cmd_str[:51] + "…"
        return f"{sess_txt} · {mode_txt} · {cmd_str}"

    def _highlight_preset(self, preset_id: str) -> None:
        for pid, btn in self._preset_buttons.items():
            check_img = self._preset_checks[pid]
            if pid == preset_id:
                btn.add_css_class("is-selected")
                check_img.set_opacity(1.0)
            else:
                btn.remove_css_class("is-selected")
                check_img.set_opacity(0.0)

    def _highlight_launch_type(self, kind: str) -> None:
        for lid, btn in self._launch_buttons.items():
            check_img = self._launch_checks[lid]
            if lid == kind:
                btn.add_css_class("is-selected")
                check_img.set_opacity(1.0)
            else:
                btn.remove_css_class("is-selected")
                check_img.set_opacity(0.0)

    def _on_select_preset(self, _btn: Gtk.Button, preset_id: str) -> None:
        if preset_id == "public_terminal" and not self._btrfs_ok:
            return
        if preset_id == "digital_signage" and not self._overlayfs_ok:
            return
        apply_preset(self.cfg, preset_id)
        self._manual_primitives = False
        self._highlight_preset(preset_id)
        self._sync_mode_controls_from_cfg()
        expand = PRESET_BY_ID[preset_id].expand_advanced
        if expand:
            self._adv_expander.set_expanded(True)

        if preset_id == "gaming_console":
            for idx, app_info in enumerate(self._installed_apps):
                if is_steam_app(app_info.desktop_id, app_info.exec_argv):
                    self._app_combo.set_selected(idx)
                    break

        self._select_launch_type(self.cfg.recipe.kind, prompt_install=False)
        if expand or self.cfg.recipe.kind == "custom":
            self._primitives_expander.set_expanded(True)
        self._refresh_summary()

    def _on_select_launch_type(self, _btn: Gtk.Button, kind: str) -> None:
        self._select_launch_type(kind, prompt_install=True)

    def _select_launch_type(self, kind: str, *, prompt_install: bool) -> None:
        prev_kind = self.cfg.recipe.kind
        self.cfg.recipe.kind = kind
        self._manual_primitives = False
        self._highlight_launch_type(kind)
        self._sync_launch_config_page()
        self._sync_primitives_from_recipe()
        if prompt_install and kind in ("video", "photo", "music") and not detect_mpv_installed():
            self._prompt_install_dep("mpv", "mpv", revert_kind=prev_kind if prev_kind != kind else "web")
        elif prompt_install and kind == "ppt" and not detect_libreoffice_installed():
            self._prompt_install_dep(
                "libreoffice",
                "LibreOffice Impress",
                revert_kind=prev_kind if prev_kind != kind else "web",
            )

    def _sync_launch_config_page(self) -> None:
        kind = self.cfg.recipe.kind
        card = LAUNCH_CARD_BY_ID.get(kind)
        if card is not None:
            _key, title, subtitle, svg_name, fallback_icon = card
            while (child := self._launch_cfg_icon_slot.get_first_child()) is not None:
                self._launch_cfg_icon_slot.remove(child)
            self._launch_cfg_icon_slot.append(_load_svg_icon(svg_name, 38, fallback_icon))
            self._launch_cfg_hdr.set_text(_(title))
            self._launch_cfg_sub.set_text(_(subtitle))

        if kind == "custom":
            self._target_stack.set_visible(False)
            self._primitives_expander.set_expanded(True)
        else:
            self._target_stack.set_visible(True)
            page = "media" if kind in ("video", "photo", "music") else kind
            self._target_stack.set_visible_child_name(page)
            if page == "media":
                self._photo_seconds_row.set_visible(kind == "photo")
                self._media_mute_row.set_visible(kind in ("video", "music"))
            elif page == "app":
                self._sync_app_specific_rows()

    def _sync_app_specific_rows(self) -> None:
        is_steam = False
        if self._installed_apps:
            sel = self._app_combo.get_selected()
            if 0 <= sel < len(self._installed_apps):
                app_info = self._installed_apps[sel]
                is_steam = is_steam_app(app_info.desktop_id, app_info.exec_argv)
        self._steam_tenfoot_row.set_visible(is_steam)

    def _on_app_selection_changed(self) -> None:
        self._sync_app_specific_rows()
        self._on_recipe_field_changed()

    def _read_recipe_fields_into_cfg(self) -> None:
        kind = self.cfg.recipe.kind
        if kind == "web":
            self.cfg.recipe.urls = [self._url_row.get_text().strip()]
            self.cfg.recipe.web_fullscreen_video = self._web_fs_video_row.get_active()
        elif kind in ("video", "photo", "music"):
            self.cfg.recipe.media_dir = self._media_dir_row.get_text().strip()
            self.cfg.recipe.media_shuffle = self._media_shuffle_row.get_active()
            self.cfg.recipe.media_mute = self._media_mute_row.get_active()
            self.cfg.recipe.image_seconds = int(self._photo_seconds_row.get_value())
        elif kind == "ppt":
            self.cfg.recipe.ppt_file = self._ppt_file_row.get_text().strip()
            self.cfg.recipe.ppt_seconds = int(self._ppt_seconds_row.get_value())
            self.cfg.recipe.ppt_loop = self._ppt_loop_row.get_active()
        elif kind == "app" and self._installed_apps:
            sel = self._app_combo.get_selected()
            if 0 <= sel < len(self._installed_apps):
                app_info = self._installed_apps[sel]
                self.cfg.recipe.desktop_id = app_info.desktop_id
                self.cfg.recipe.exec_argv = list(app_info.exec_argv)
                self.cfg.recipe.steam_big_picture = self._steam_tenfoot_row.get_active()
        elif kind == "custom":
            self.cfg.recipe.exec_argv = []

    def _sync_primitives_from_recipe(self) -> None:
        """Compile beginner recipe -> (session, launch_mode, command) and reflect into Advanced drawer."""
        self._read_recipe_fields_into_cfg()
        preset = PRESET_BY_ID.get(self.cfg.preset)
        default_sess = preset.session if preset else "kiosk"
        default_mode = preset.launch_mode if preset else "keepalive"
        if self.cfg.recipe.kind == "app" and default_mode == "none":
            default_mode = "once"
        if self.cfg.recipe.kind == "custom" and default_mode == "none":
            default_mode = "keepalive"

        sess, mode, argv = compile_recipe_to_primitives(
            self.cfg.recipe,
            default_session=default_sess,
            default_launch_mode=default_mode,
        )
        self.cfg.session = sess
        self.cfg.launch_mode = mode
        self.cfg.command = argv
        self._push_primitives_to_widgets()
        self._refresh_summary()

    def _push_primitives_to_widgets(self) -> None:
        self._prim_sync_guard = True
        try:
            if self.cfg.session in self._session_keys:
                self._session_combo.set_selected(self._session_keys.index(self.cfg.session))
            if self.cfg.launch_mode in self._launch_mode_keys:
                self._launch_mode_combo.set_selected(self._launch_mode_keys.index(self.cfg.launch_mode))
            cmd_str = shlex.join(self.cfg.command) if self.cfg.command else ""
            if self._prim_cmd_row.get_text() != cmd_str:
                self._prim_cmd_row.set_text(cmd_str)
            self._prim_cmd_row.set_sensitive(self.cfg.launch_mode != "none")
            self._primitives_expander.set_subtitle(self._format_primitives_summary(self.cfg))
        finally:
            self._prim_sync_guard = False

    def _on_recipe_field_changed(self) -> None:
        if self._prim_sync_guard:
            return
        self._manual_primitives = False
        self._sync_primitives_from_recipe()

    def _on_primitive_edited(self) -> None:
        if self._prim_sync_guard:
            return
        self._manual_primitives = True
        s_idx = self._session_combo.get_selected()
        m_idx = self._launch_mode_combo.get_selected()
        if 0 <= s_idx < len(self._session_keys):
            self.cfg.session = self._session_keys[s_idx]
        if 0 <= m_idx < len(self._launch_mode_keys):
            self.cfg.launch_mode = self._launch_mode_keys[m_idx]

        # Desktop Only (none) requires desktop session
        if self.cfg.launch_mode == "none":
            self.cfg.session = "desktop"
            self.cfg.command = []
            self._prim_sync_guard = True
            try:
                self._session_combo.set_selected(self._session_keys.index("desktop"))
                self._prim_cmd_row.set_sensitive(False)
            finally:
                self._prim_sync_guard = False
        else:
            self._prim_cmd_row.set_sensitive(True)
            raw_cmd = self._prim_cmd_row.get_text().strip()
            if self.cfg.recipe.kind == "custom":
                self.cfg.recipe.custom_command = raw_cmd
            try:
                self.cfg.command = shlex.split(raw_cmd) if raw_cmd else []
            except ValueError:
                self.cfg.command = raw_cmd.split() if raw_cmd else []

        self._primitives_expander.set_subtitle(self._format_primitives_summary(self.cfg))
        self._refresh_summary()

    def _on_browser_toggled(self, btn: Gtk.ToggleButton, browser: str) -> None:
        if self._selected_browser_guard or not btn.get_active():
            return
        if detect_browser_installed(browser):
            self.cfg.recipe.browser = browser
            self._on_recipe_field_changed()
            return
        prev = self.cfg.recipe.browser
        self._prompt_install_dep(browser, browser.capitalize(), revert_browser=prev)

    def _prompt_install_dep(
        self,
        dep: str,
        label: str,
        *,
        revert_browser: str | None = None,
        revert_kind: str | None = None,
    ) -> None:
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

        def _revert() -> None:
            if revert_browser and revert_browser in self._browser_btns:
                self._selected_browser_guard = True
                self._browser_btns[revert_browser].set_active(True)
                self._selected_browser_guard = False
            if revert_kind and revert_kind in self._launch_buttons:
                self._select_launch_type(revert_kind, prompt_install=False)

        def on_resp(_d, response: str) -> None:
            if response != "yes":
                _revert()
                return
            self._toast(_("Installing {name}…").format(name=label))

            def on_done(res: dict) -> None:
                if res.get("ok"):
                    if dep in ("firefox", "chrome", "chromium"):
                        self.cfg.recipe.browser = dep
                        self._on_recipe_field_changed()
                    self._toast(_("{name} installed successfully.").format(name=label))
                else:
                    self._toast(res.get("error", _("Installation failed.")))
                    _revert()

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

    def _on_browse_media_folder(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog(title=_("Select Media Folder"))
        current = self._media_dir_row.get_text().strip()
        if current and Path(current).is_dir():
            dialog.set_initial_folder(Gio.File.new_for_path(current))

        def _on_selected(dlg: Gtk.FileDialog, res) -> None:
            try:
                folder = dlg.select_folder_finish(res)
            except GLib.Error:
                return
            if folder is not None and folder.get_path():
                self._media_dir_row.set_text(folder.get_path())

        dialog.select_folder(self, None, _on_selected)

    def _on_browse_ppt_file(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileDialog(title=_("Select Presentation File"))
        ppt_filter = Gtk.FileFilter()
        ppt_filter.set_name(_("Presentations (.pptx, .ppsx, .odp, .ppt)"))
        for pattern in ("*.pptx", "*.ppsx", "*.odp", "*.ppt", "*.PPTX", "*.PPSX", "*.ODP", "*.PPT"):
            ppt_filter.add_pattern(pattern)
        all_filter = Gtk.FileFilter()
        all_filter.set_name(_("All Files"))
        all_filter.add_pattern("*")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(ppt_filter)
        filters.append(all_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(ppt_filter)
        current = self._ppt_file_row.get_text().strip()
        if current and Path(current).parent.is_dir():
            dialog.set_initial_folder(Gio.File.new_for_path(str(Path(current).parent)))

        def _on_selected(dlg: Gtk.FileDialog, res) -> None:
            try:
                chosen = dlg.open_finish(res)
            except GLib.Error:
                return
            if chosen is not None and chosen.get_path():
                self._ppt_file_row.set_text(chosen.get_path())

        dialog.open(self, None, _on_selected)

    def _refresh_non_sudo_users(self, select_username: str | None = None) -> None:
        self._users = list_non_sudo_users()
        if self._users:
            labels = [f"{u.display_name} ({u.username})" for u in self._users]
            self._user_combo.set_model(Gtk.StringList.new(labels))
            self._user_combo.set_visible(True)
            self._user_combo.set_sensitive(True)
            self._create_user_expander.set_expanded(False)
            selected_idx = 0
            if select_username:
                for idx, u in enumerate(self._users):
                    if u.username == select_username:
                        selected_idx = idx
                        break
            self._user_combo.set_selected(selected_idx)
            self.cfg.user = self._users[selected_idx].username
        else:
            self._user_combo.set_visible(False)
            self._user_combo.set_sensitive(False)
            self._create_user_expander.set_expanded(True)
            self.cfg.user = ""

    def _on_create_user(self, _btn: Gtk.Button) -> None:
        uname = self._new_username_row.get_text().strip()
        dname = self._new_display_row.get_text().strip() or uname
        self._create_user_btn.set_sensitive(False)

        def on_done(res: dict) -> None:
            self._create_user_btn.set_sensitive(True)
            if res.get("ok"):
                self._toast(_("Created non-sudo user '{u}'.").format(u=res["username"]))
                self._refresh_non_sudo_users(select_username=res["username"])
                self._refresh_summary()
            else:
                self._toast(res.get("error", _("Could not create user.")))

        args = ["create-user", "--username", uname, "--display-name", dname]
        if self._selected_avatar:
            args.extend(["--avatar", self._selected_avatar])
        self._run_helper(args, on_done=on_done)

    def _sync_mode_controls_from_cfg(self) -> None:
        self._mode_sync_guard = True
        try:
            sp = self.cfg.storage.system_protection
            if sp not in self._sys_prot_keys:
                sp = "overlayfs" if "overlayfs" in self._sys_prot_keys else self._sys_prot_keys[0]
                self.cfg.storage.system_protection = sp
            self._sys_prot_combo.set_selected(self._sys_prot_keys.index(sp))

            home_key = "wipe" if (self.cfg.storage.rollback_home and self._btrfs_ok) else "keep"
            self.cfg.storage.rollback_home = home_key == "wipe"
            self._home_data_combo.set_selected(self._home_data_keys.index(home_key))

            if not self.cfg.power.inhibit_idle_ac:
                sleep_key = "normal"
            elif self.cfg.power.allow_battery_sleep and self._has_battery:
                sleep_key = "ac_only"
            else:
                sleep_key = "never"
            self._sleep_policy_combo.set_selected(self._sleep_policy_keys.index(sleep_key))

            self._pause_upd_switch.set_active(self.cfg.behavior.updates_paused)
            self._lock_ui_switch.set_active(
                self.cfg.behavior.hide_window_buttons or self.cfg.behavior.block_shortcuts
            )
            self._hide_cursor_switch.set_active(self.cfg.behavior.hide_cursor)
        finally:
            self._mode_sync_guard = False

    def _read_mode_controls_into_cfg(self) -> None:
        sp_idx = self._sys_prot_combo.get_selected()
        if 0 <= sp_idx < len(self._sys_prot_keys):
            self.cfg.storage.system_protection = self._sys_prot_keys[sp_idx]
        home_idx = self._home_data_combo.get_selected()
        if 0 <= home_idx < len(self._home_data_keys):
            self.cfg.storage.rollback_home = (self._home_data_keys[home_idx] == "wipe") and self._btrfs_ok
        sl_idx = self._sleep_policy_combo.get_selected()
        sleep_key = self._sleep_policy_keys[sl_idx] if 0 <= sl_idx < len(self._sleep_policy_keys) else "never"
        if sleep_key == "normal":
            self.cfg.power.inhibit_idle_ac = False
            self.cfg.power.allow_battery_sleep = True
        elif sleep_key == "ac_only":
            self.cfg.power.inhibit_idle_ac = True
            self.cfg.power.allow_battery_sleep = True
        else:
            self.cfg.power.inhibit_idle_ac = True
            self.cfg.power.allow_battery_sleep = False
        self.cfg.behavior.updates_paused = self._pause_upd_switch.get_active()
        lock_ui = self._lock_ui_switch.get_active()
        self.cfg.behavior.hide_window_buttons = lock_ui
        self.cfg.behavior.block_shortcuts = lock_ui
        self.cfg.behavior.hide_cursor = self._hide_cursor_switch.get_active()

    def _collect_cfg_from_ui(self, *, require_pw: bool = True) -> KioskConfig:
        if not self._manual_primitives:
            self._sync_primitives_from_recipe()
        else:
            self._on_primitive_edited()

        if self._users:
            sel_u = self._user_combo.get_selected()
            if 0 <= sel_u < len(self._users):
                self.cfg.user = self._users[sel_u].username

        self._read_mode_controls_into_cfg()

        if require_pw:
            pw1 = self._exit_pw_row.get_text()
            pw2 = self._exit_pw_confirm_row.get_text()
            if pw1 != pw2:
                raise ValueError(_("Exit passwords do not match."))
            salt, digest = hash_exit_password(pw1)
            self.cfg.exit_password_salt = salt
            self.cfg.exit_password_hash = digest
        return self.cfg

    def _on_storage_controls_changed(self) -> None:
        if self._mode_sync_guard:
            return
        self._read_mode_controls_into_cfg()
        if hasattr(self, "_summary_title"):
            self._refresh_summary()

    def _sync_password_indicators(self) -> None:
        pw1 = self._exit_pw_row.get_text()
        pw2 = self._exit_pw_confirm_row.get_text()
        if not pw1:
            self._pw_len_icon.set_visible(False)
        elif len(pw1) >= 4:
            self._pw_len_icon.set_from_icon_name("object-select-symbolic")
            self._pw_len_icon.remove_css_class("kiosk-err-icon")
            self._pw_len_icon.add_css_class("kiosk-ok-icon")
            self._pw_len_icon.set_tooltip_text(_("Password length OK"))
            self._pw_len_icon.set_visible(True)
        else:
            self._pw_len_icon.set_from_icon_name("dialog-warning-symbolic")
            self._pw_len_icon.remove_css_class("kiosk-ok-icon")
            self._pw_len_icon.add_css_class("kiosk-err-icon")
            self._pw_len_icon.set_tooltip_text(_("At least 4 characters required"))
            self._pw_len_icon.set_visible(True)

        if not pw2:
            self._pw_match_icon.set_visible(False)
        elif len(pw1) >= 4 and pw1 == pw2:
            self._pw_match_icon.set_from_icon_name("object-select-symbolic")
            self._pw_match_icon.remove_css_class("kiosk-err-icon")
            self._pw_match_icon.add_css_class("kiosk-ok-icon")
            self._pw_match_icon.set_tooltip_text(_("Passwords match"))
            self._pw_match_icon.set_visible(True)
        else:
            self._pw_match_icon.set_from_icon_name("dialog-warning-symbolic")
            self._pw_match_icon.remove_css_class("kiosk-ok-icon")
            self._pw_match_icon.add_css_class("kiosk-err-icon")
            self._pw_match_icon.set_tooltip_text(_("Exit passwords do not match."))
            self._pw_match_icon.set_visible(True)

    def _on_user_or_pw_changed(self) -> None:
        if self._users:
            sel_u = self._user_combo.get_selected()
            if 0 <= sel_u < len(self._users):
                self.cfg.user = self._users[sel_u].username
        self._sync_password_indicators()
        if hasattr(self, "_summary_title"):
            self._refresh_summary()

    def _refresh_summary(self) -> None:
        if not hasattr(self, "_summary_title"):
            return
        card_meta = PRESET_CARDS.get(self.cfg.preset)
        if card_meta:
            title_txt = _(card_meta[0])
        else:
            preset = PRESET_BY_ID.get(self.cfg.preset)
            title_txt = _(preset.title) if preset else self.cfg.preset
        self._summary_title.set_text(title_txt)

        prot_labels = {
            "overlayfs": _("System Disk Locked (Safe to unplug)"),
            "btrfs_rollback": _("Reset System on Reboot"),
            "none": _("Writable System Disk"),
        }
        prot_txt = prot_labels.get(self.cfg.storage.system_protection, self.cfg.storage.system_protection)

        user_data_txt = (
            _("User Data: Wiped on every reboot")
            if self.cfg.storage.rollback_home
            else _("User Data: Kept across reboots")
        )
        snaps = self.cfg.planned_snapshots(btrfs_available=self._btrfs_ok)
        snap_note = (
            _("Snapshots on enable: {s}").format(s=", ".join(snaps))
            if snaps
            else _("No snapshots needed")
        )
        pw_ok = len(self._exit_pw_row.get_text()) >= 4 and (
            self._exit_pw_row.get_text() == self._exit_pw_confirm_row.get_text()
        )
        pw_note = _("Exit password ready") if pw_ok else _("Set exit password below")
        exec_note = self._format_primitives_summary(self.cfg)
        self._summary_body.set_text(
            _("{e}\nUser: {u} · {p}\n{ud}\n{s} · {pw}").format(
                e=exec_note,
                u=self.cfg.user or _("Not selected"),
                p=prot_txt,
                ud=user_data_txt,
                s=snap_note,
                pw=pw_note,
            )
        )
        if hasattr(self, "_pw_grp"):
            if self.cfg.session == "desktop":
                self._pw_grp.set_description(
                    _(
                        "Press Ctrl+Shift+F9 (or reopen Kiosk Mode from the app menu) and enter this password to exit."
                    )
                )
            else:
                self._pw_grp.set_description(
                    _(
                        "Connect a keyboard to exit — press Ctrl+Shift+F9 anytime and enter this password to return to your normal desktop."
                    )
                )

    def _sync_sidebar_stage(self, active_idx: int) -> None:
        self._nav_sync_guard = True
        try:
            self._nav_list.select_row(self._nav_rows[active_idx])
            for idx, (icon_box, sub_lbl) in enumerate(zip(self._nav_icons, self._nav_subs)):
                img = icon_box.get_center_widget()
                if idx < active_idx:
                    icon_box.add_css_class("is-done")
                    if isinstance(img, Gtk.Image):
                        img.set_from_icon_name("object-select-symbolic")
                    sub_lbl.set_text(_("Completed"))
                    sub_lbl.set_visible(True)
                elif idx == active_idx:
                    icon_box.remove_css_class("is-done")
                    if isinstance(img, Gtk.Image):
                        img.set_from_icon_name(WIZARD_STAGES[idx][2])
                    sub_lbl.set_text(_("Current step"))
                    sub_lbl.set_visible(True)
                else:
                    icon_box.remove_css_class("is-done")
                    if isinstance(img, Gtk.Image):
                        img.set_from_icon_name(WIZARD_STAGES[idx][2])
                    sub_lbl.set_visible(False)
        finally:
            self._nav_sync_guard = False

    def _on_sidebar_row_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if self._nav_sync_guard or row is None:
            return
        idx = row.get_index()
        if 0 <= idx < len(self._step_names) and idx != self._step_index:
            self._go_step(idx)

    def _go_step(self, new_index: int) -> None:
        self._step_index = new_index
        self._stack.set_visible_child_name(self._step_names[new_index])
        self._sync_sidebar_stage(new_index)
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

    def _validate_step4_launch_config(self) -> bool:
        self._url_row.remove_css_class("error")
        self._media_dir_row.remove_css_class("error")
        self._ppt_file_row.remove_css_class("error")
        self._prim_cmd_row.remove_css_class("error")

        kind = self.cfg.recipe.kind
        if not self._manual_primitives:
            if kind == "web":
                raw = self._url_row.get_text().strip()
                if not raw:
                    self._url_row.add_css_class("error")
                    self._url_row.grab_focus()
                    self._toast(_("Please enter a web URL before continuing."))
                    return False
                if "://" not in raw and not raw.startswith("file:"):
                    self._url_row.set_text(f"https://{raw}")
            elif kind in ("video", "photo", "music"):
                if not self._media_dir_row.get_text().strip():
                    self._media_dir_row.add_css_class("error")
                    self._media_dir_row.grab_focus()
                    self._toast(_("Please choose a local media folder before continuing."))
                    return False
            elif kind == "ppt":
                if not self._ppt_file_row.get_text().strip():
                    self._ppt_file_row.add_css_class("error")
                    self._ppt_file_row.grab_focus()
                    self._toast(_("Please choose a presentation file before continuing."))
                    return False
            elif kind == "custom":
                if not self._prim_cmd_row.get_text().strip():
                    self._primitives_expander.set_expanded(True)
                    self._prim_cmd_row.add_css_class("error")
                    self._prim_cmd_row.grab_focus()
                    self._toast(_("Please enter a command to execute before continuing."))
                    return False
        elif self.cfg.launch_mode != "none" and not self._prim_cmd_row.get_text().strip():
            self._primitives_expander.set_expanded(True)
            self._prim_cmd_row.add_css_class("error")
            self._prim_cmd_row.grab_focus()
            self._toast(_("Please enter a command to execute before continuing."))
            return False
        return True

    def _on_next(self, _btn: Gtk.Button) -> None:
        if self._step_names[self._step_index] == "launch_config":
            if not self._validate_step4_launch_config():
                return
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
            application_id=APP_ID,
            flags=(
                Gio.ApplicationFlags.NON_UNIQUE
                if bypass_payment
                else Gio.ApplicationFlags.FLAGS_NONE
            ),
        )
        self._bypass_payment = bypass_payment

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        Gtk.Window.set_default_icon_name(APP_ID)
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
