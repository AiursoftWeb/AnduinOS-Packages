"""GTK4/libadwaita frontend for AnduinOS Driver Center."""

from __future__ import annotations

import gettext
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk, Pango  # noqa: E402

from .computer_ui import ComputerPage
from .intel_graphics_ui import IntelGraphicsPage
from .recovery import RecoveryState, bootloader_status, recovery_state, repair_step
from .encryption import EncryptionState, encryption_state
from .encryption_ui import create_encryption_page, encryption_pill_class, encryption_summary
from .displays import DisplaysState, displays_state
from .displays_ui import (
    create_displays_page,
    displays_navigation_summary,
    displays_navigation_tone,
    displays_overview_description,
)
from .fingerprint import FingerprintState, fingerprint_state
from .fingerprint_ui import (
    create_fingerprint_page,
    fingerprint_navigation_summary,
    fingerprint_navigation_tone,
)

from .core import (
    AudioState,
    DeviceKind,
    DkmsState,
    GraphicsScan,
    HardwareDevice,
    PackageState,
    PrintingState,
    SecureBootState,
    SoftwareRenderingState,
    XboxState,
    XboxStatus,
    scan_system,
)
from .firmware import (
    FirmwareDevice,
    FirmwareManager,
    FirmwareSnapshot,
)
from .firmware_notify import clear_firmware_notification

try:
    from anduinos_secureboot.ui import create_secure_boot_page
except ModuleNotFoundError:
    _toolkit_src = Path(__file__).resolve().parents[3] / "anduinos-secureboot-toolkit" / "src"
    sys.path.insert(0, str(_toolkit_src))
    from anduinos_secureboot.ui import create_secure_boot_page

from anduinos_secureboot.model import SecureBootStatus
from anduinos_secureboot.decision import Facts, decide

try:
    from anduinos_license.state import SystemLicenseState, is_system_licensed, read_system_license
except ModuleNotFoundError:
    _license_src = Path(__file__).resolve().parents[3] / "anduinos-about" / "src"
    if str(_license_src) not in sys.path:
        sys.path.insert(0, str(_license_src))
    from anduinos_license.state import SystemLicenseState, is_system_licensed, read_system_license


APP_ID = "com.anduinos.DriverCenter"
PRO_URL = "https://www.anduinos.com/pro"
HELPER = "/usr/libexec/anduinos-driver-center/driver-helper"
RECOVERY_HELPER = "/usr/libexec/anduinos-driver-center/recovery-helper"
RECOVERY_ACTIONS = frozenset({"recovery-prepare", "recovery-install", "recovery-boot"})
HELPER_SUCCESS_MESSAGE = "Driver operation completed successfully."

# AnduinOS Glass Card v1.3 (Tier 2: Focus — serious hardware/system management).
# Strictly official Libadwaita variables, zero private selectors, zero hardcoded accent.
GLASS_CARD_CSS = """
window.dc-glass-window {
  --headerbar-bg-color: transparent;
  --headerbar-backdrop-color: transparent;
  --headerbar-shade-color: transparent;
  --headerbar-border-color: transparent;
  --view-bg-color: transparent;
  --card-shade-color: transparent;
}
window.dc-glass-window headerbar { background: transparent; box-shadow: none; }
.dc-sidebar { background-color: transparent; }

window.dc-glass-window.is-dark {
  background-image:
    radial-gradient(circle at 86% 6%, color-mix(in srgb, #2d7a9c 18%, transparent) 0%, transparent 48%),
    linear-gradient(225deg, color-mix(in srgb, #2e5d8c 16%, transparent) 0%, transparent 54%),
    linear-gradient(155deg, #16202e 0%, #111824 56%, #0e141f 100%);
  --sidebar-bg-color: rgb(0 0 0 / 44%);
  --sidebar-backdrop-color: rgb(0 0 0 / 38%);
  --sidebar-shade-color: rgb(0 0 0 / 26%);
  --sidebar-border-color: rgb(255 255 255 / 8%);
  --popover-bg-color: oklch(22% 0.024 255);
  --dc-surface: rgb(255 255 255 / 5%);
  --dc-surface-hover: rgb(255 255 255 / 9%);
  --dc-surface-border: rgb(255 255 255 / 9%);
  --dc-glint: inset 0 1px 0 rgb(255 255 255 / 11%);
  --dc-active-bg: color-mix(in srgb, var(--accent-bg-color) 22%, rgb(255 255 255 / 4%));
  --dc-active-border: color-mix(in srgb, var(--accent-color) 32%, transparent);
}
window.dc-glass-window.is-light {
  background-image:
    radial-gradient(circle at 86% 6%, color-mix(in srgb, #b8daf0 22%, transparent) 0%, transparent 48%),
    linear-gradient(155deg, #eef3f8 0%, #f5f7fb 58%, #ecf1f7 100%);
  --sidebar-bg-color: rgb(15 23 42 / 8%);
  --sidebar-backdrop-color: rgb(15 23 42 / 6%);
  --sidebar-shade-color: rgb(15 23 42 / 9%);
  --sidebar-border-color: rgb(15 23 42 / 10%);
  --popover-bg-color: oklch(99% 0.005 255);
  --dc-surface: rgb(255 255 255 / 78%);
  --dc-surface-hover: rgb(255 255 255 / 94%);
  --dc-surface-border: rgb(15 23 42 / 8%);
  --dc-glint: 0 1px 3px rgb(15 23 42 / 9%), inset 0 1px 0 rgb(255 255 255 / 92%);
  --dc-active-bg: color-mix(in srgb, var(--accent-bg-color) 13%, rgb(255 255 255 / 78%));
  --dc-active-border: color-mix(in srgb, var(--accent-bg-color) 28%, transparent);
}

window.dc-glass-window .card,
window.dc-glass-window preferencesgroup list.boxed-list {
  background-color: var(--dc-surface);
  border: 1px solid var(--dc-surface-border);
  border-radius: 14px;
  box-shadow: var(--dc-glint);
}
window.dc-glass-window preferencesgroup list.boxed-list > row {
  background-color: transparent;
}
window.dc-glass-window button.overview-card {
  padding: 0;
  transition: background-color 140ms ease, border-color 140ms ease;
}
window.dc-glass-window button.overview-card:hover {
  background-color: var(--dc-surface-hover);
  border-color: color-mix(in srgb, var(--accent-color) 32%, var(--dc-surface-border));
}
window.dc-glass-window .hero-card { padding: 0; }
window.dc-glass-window .hero-card.hero-warning {
  background-color: color-mix(in srgb, @warning_color 8%, var(--dc-surface));
  border-color: alpha(@warning_color, 0.30);
}
window.dc-glass-window .hero-card.hero-accent {
  background-color: color-mix(in srgb, var(--accent-bg-color) 8%, var(--dc-surface));
  border-color: color-mix(in srgb, var(--accent-color) 30%, var(--dc-surface-border));
}
window.dc-glass-window .hero-card.hero-healthy {
  background-color: color-mix(in srgb, @success_color 9%, var(--dc-surface));
  border-color: alpha(@success_color, 0.32);
}
.dc-hero-badge { border-radius: 16px; }
.dc-issue-chip {
  border-radius: 999px;
  padding: 2px 10px;
  min-height: 26px;
  background-color: alpha(@window_fg_color, 0.08);
  border: 1px solid var(--dc-surface-border);
}
.dc-issue-chip:hover {
  background-color: var(--dc-surface-hover);
  border-color: color-mix(in srgb, var(--accent-color) 32%, var(--dc-surface-border));
}
window.dc-glass-window list.navigation-sidebar { background: transparent; }
window.dc-glass-window list.navigation-sidebar > row {
  border-radius: 12px;
  border: 1px solid transparent;
  margin: 1px 0;
}
window.dc-glass-window list.navigation-sidebar > row:selected {
  background-color: var(--dc-active-bg);
  border-color: var(--dc-active-border);
}
.dc-nav-section { letter-spacing: 0.04em; font-weight: 700; }
.dc-icon-tray {
  border-radius: 10px;
  background-color: color-mix(in srgb, var(--accent-bg-color) 14%, transparent);
  color: var(--accent-color);
}
.dc-icon-tray.tone-success {
  background-color: alpha(@success_color, 0.14);
  color: @success_color;
}
.dc-icon-tray.tone-warning {
  background-color: alpha(@warning_color, 0.16);
  color: @warning_color;
}
.dc-icon-tray.tone-neutral {
  background-color: alpha(@window_fg_color, 0.09);
  color: @window_fg_color;
}
.status-pill { border-radius: 999px; padding: 3px 10px; font-weight: 600; }
.recommended-pill { color: var(--accent-color); background-color: color-mix(in srgb, var(--accent-bg-color) 16%, transparent); }
.in-use-pill, .success-pill { color: @success_color; background-color: alpha(@success_color, 0.15); }
.installed-pill { color: @window_fg_color; background-color: alpha(@window_fg_color, 0.10); }
.pro-pill, .warning-pill { color: @warning_color; background-color: alpha(@warning_color, 0.16); }
.driver-footer { border-top: 1px solid var(--dc-surface-border); background-color: var(--dc-surface); }
"""


def _command_output_summary(output: str, marker: str) -> str | None:
    """Return the last output line emitted by one command in the helper log."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    marker_indexes = [index for index, line in enumerate(lines) if line == marker]
    if not marker_indexes:
        return None
    command_output = lines[marker_indexes[-1] + 1:]
    if command_output and command_output[-1] == HELPER_SUCCESS_MESSAGE:
        command_output.pop()
    return command_output[-1] if command_output else None


def _secure_boot_summary(state: SecureBootState, dkms: DkmsState) -> tuple[str, str, str]:
    """One presentation policy for the sidebar and overview card."""
    if state.status is SecureBootStatus.UNSUPPORTED:
        return _("Not available"), _("Firmware does not support Secure Boot"), "installed-pill"
    if state.status is SecureBootStatus.UNKNOWN:
        return _("Unknown"), _("Secure Boot state could not be determined"), "warning-pill"
    decision = decide(Facts(state, dkms, drivers_checked=True))
    if any(row.tone in {"warning", "error"} for row in decision.rows):
        return _("Action required"), _("Support needs attention"), "warning-pill"
    if state.enabled:
        return _("Trusted"), _("Trust established"), "success-pill"
    return _("Disabled"), _("Secure Boot is disabled"), "installed-pill"


LOCALE_DIR = "/usr/share/locale"
gettext.bindtextdomain("anduinos-driver-center", LOCALE_DIR)
gettext.textdomain("anduinos-driver-center")
_ = gettext.gettext


def _resource_path(name: str) -> Path:
    installed = Path("/usr/share/anduinos-driver-center/illustrations", name)
    if installed.is_file():
        return installed
    return Path(__file__).resolve().parents[2] / "resources" / name


_BUNDLED_SYMBOLIC_ICONS = frozenset({
    "graphics-card-symbolic",
    "processor-symbolic",
    "memory-symbolic",
    "motherboard-symbolic",
})


def _symbolic_image(name: str, pixel_size: int) -> Gtk.Image:
    if name in _BUNDLED_SYMBOLIC_ICONS:
        path = _resource_path(f"{name}.svg")
        if path.is_file():
            icon = Gtk.Image.new_from_gicon(Gio.FileIcon.new(Gio.File.new_for_path(str(path))))
            icon.set_pixel_size(pixel_size)
            return icon
    icon = Gtk.Image.new_from_icon_name(name)
    icon.set_pixel_size(pixel_size)
    return icon


def _status_icon(name: str, css_class: str) -> Gtk.Image:
    icon = _symbolic_image(name, 16)
    icon.add_css_class(css_class)
    return icon


def _pill(text: str, css_class: str) -> Gtk.Label:
    label = Gtk.Label(label=text)
    label.set_halign(Gtk.Align.END)
    label.set_valign(Gtk.Align.CENTER)
    label.set_vexpand(False)
    label.add_css_class("caption")
    label.add_css_class("status-pill")
    label.add_css_class(css_class)
    return label


def _illustration(name: str) -> Gtk.Picture:
    picture = Gtk.Picture.new_for_filename(str(_resource_path(name)))
    picture.set_content_fit(Gtk.ContentFit.CONTAIN)
    picture.set_can_shrink(True)
    picture.set_size_request(96, 96)
    picture.set_halign(Gtk.Align.END)
    picture.set_valign(Gtk.Align.CENTER)
    return picture


def _large_app_icon(width: int = 88, height: int = 88) -> Gtk.Image:
    icon = Gtk.Image.new_from_icon_name(APP_ID)
    icon.set_pixel_size(min(width, height))
    icon.set_size_request(width, height)
    icon.set_halign(Gtk.Align.CENTER)
    icon.set_valign(Gtk.Align.CENTER)
    return icon


def _scrolled_window(**properties) -> Gtk.ScrolledWindow:
    """Return a vertical scroller whose scrollbar stays visible when needed."""

    properties.setdefault("hscrollbar_policy", Gtk.PolicyType.NEVER)
    properties.setdefault("vscrollbar_policy", Gtk.PolicyType.AUTOMATIC)
    scroll = Gtk.ScrolledWindow(**properties)
    scroll.set_overlay_scrolling(False)
    return scroll


class DriverCenterWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, initial_page: str = "home",
                 *, has_pro_entitlement: bool = False,
                 license_state: SystemLicenseState | None = None):
        super().__init__(application=app, title=_("AnduinOS Driver Center"))
        if license_state is not None:
            self.license_state = license_state
        else:
            self.license_state = (
                SystemLicenseState.PRO_ACTIVATED
                if has_pro_entitlement
                else SystemLicenseState.COMMUNITY
            )
        self.has_pro_entitlement = bool(
            has_pro_entitlement or self.license_state is SystemLicenseState.PRO_ACTIVATED
        )
        self.set_default_size(1250, 810)
        self.set_size_request(380, 500)
        self._computer_page: ComputerPage | None = None
        self._graphics: list[HardwareDevice] = []
        self._secure_boot: SecureBootState | None = None
        self._xbox: XboxState | None = None
        self._dkms: DkmsState | None = None
        self._audio: AudioState | None = None
        self._printing: PrintingState | None = None
        self._recovery: RecoveryState | None = None
        self._encryption = EncryptionState()
        self._graphics_scan = GraphicsScan()
        self._selected_package: str | None = None
        self._selected_page_name: str | None = initial_page
        self._rebuilding_navigation = False
        self._firmware_row: Gtk.ListBoxRow | None = None
        self._firmware_progress: Gtk.ProgressBar | None = None
        self._firmware_progress_label: Gtk.Label | None = None
        self._firmware_request_label: Gtk.Label | None = None
        self._firmware_manager = FirmwareManager(
            self._firmware_state_changed,
            self._firmware_progress_changed,
            self._firmware_operation_done,
            self._firmware_request_received,
        )

        self.add_css_class("dc-glass-window")
        css = Gtk.CssProvider()
        css.load_from_data(GLASS_CARD_CSS.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self._style_manager = Adw.StyleManager.get_default()
        self._style_manager.connect("notify::dark", self._sync_theme_classes)
        self._sync_theme_classes()

        self.split = Adw.OverlaySplitView()
        self.split.set_min_sidebar_width(236)
        self.split.set_max_sidebar_width(288)
        self.split.set_sidebar_width_fraction(0.24)
        self.set_content(self.split)

        sidebar_toolbar = Adw.ToolbarView()
        sidebar_toolbar.add_css_class("dc-sidebar")

        brand_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        brand_bar.set_margin_top(14)
        brand_bar.set_margin_bottom(8)
        brand_bar.set_margin_start(14)
        brand_bar.set_margin_end(14)
        start_controls = Gtk.WindowControls(side=Gtk.PackType.START)
        start_controls.set_visible(not start_controls.get_empty())
        start_controls.connect(
            "notify::empty",
            lambda ctrl, _p: ctrl.set_visible(not ctrl.get_empty()),
        )
        brand_bar.append(start_controls)
        brand_icon = Gtk.Image.new_from_icon_name(APP_ID)
        brand_icon.set_pixel_size(28)
        brand_bar.append(brand_icon)
        brand_titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        brand_titles.set_valign(Gtk.Align.CENTER)
        brand_name = Gtk.Label(label=_("Driver Center"), xalign=0)
        brand_name.add_css_class("heading")
        brand_sub = Gtk.Label(label="AnduinOS", xalign=0)
        brand_sub.add_css_class("caption")
        brand_sub.add_css_class("dim-label")
        brand_titles.append(brand_name)
        brand_titles.append(brand_sub)
        brand_bar.append(brand_titles)
        brand_handle = Gtk.WindowHandle()
        brand_handle.set_child(brand_bar)
        sidebar_toolbar.add_top_bar(brand_handle)

        self.sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.sidebar.set_margin_top(4)
        self.sidebar.set_margin_bottom(14)
        self.sidebar.set_margin_start(10)
        self.sidebar.set_margin_end(10)
        self.device_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.device_list.add_css_class("navigation-sidebar")
        self.device_list.set_header_func(self._sidebar_header_func)
        self.device_list.connect("row-selected", self._row_selected)
        self.sidebar.append(self.device_list)
        sidebar_scroll = _scrolled_window()
        sidebar_scroll.set_child(self.sidebar)
        sidebar_toolbar.set_content(sidebar_scroll)
        self.split.set_sidebar(sidebar_toolbar)

        content_toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.page_title = Adw.WindowTitle.new(_("Home"), "")
        header.set_title_widget(self.page_title)
        menu = Gio.Menu()
        menu.append(_("About Driver Center"), "app.about")
        menu_button = Gtk.MenuButton(icon_name="open-menu-symbolic")
        menu_button.set_tooltip_text(_("Main Menu"))
        menu_button.set_menu_model(menu)
        header.pack_end(menu_button)
        self.refresh_button = Gtk.Button(
            icon_name="view-refresh-symbolic", tooltip_text=_("Scan again")
        )
        self.refresh_button.connect("clicked", lambda _button: self.refresh())
        header.pack_end(self.refresh_button)
        self.sidebar_toggle = Gtk.ToggleButton(icon_name="sidebar-show-symbolic")
        self.sidebar_toggle.connect(
            "toggled",
            lambda button: self.split.set_show_sidebar(button.get_active()),
        )
        header.pack_start(self.sidebar_toggle)
        content_toolbar.add_top_bar(header)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_hhomogeneous(False)
        self.stack.set_vexpand(True)
        content_toolbar.set_content(self.stack)
        self.split.set_content(content_toolbar)
        self.split.connect("notify::show-sidebar", self._sync_sidebar_controls)
        self.split.connect("notify::collapsed", self._sync_sidebar_controls)
        self._sync_sidebar_controls()

        compact = Adw.Breakpoint.new(
            Adw.BreakpointCondition.parse("max-width: 700px")
        )
        compact.add_setter(self.split, "collapsed", True)
        compact.add_setter(self.split, "show-sidebar", False)
        self.add_breakpoint(compact)
        self._show_loading()
        self.refresh()
        self._firmware_manager.start()

    def _sync_theme_classes(self, *_args) -> None:
        is_dark = self._style_manager.get_dark()
        self.remove_css_class("is-dark" if not is_dark else "is-light")
        self.add_css_class("is-dark" if is_dark else "is-light")

    @staticmethod
    def _sidebar_header_func(row: Gtk.ListBoxRow, before: Gtk.ListBoxRow | None) -> None:
        section = getattr(row, "section_title", None)
        prev_section = getattr(before, "section_title", None) if before is not None else None
        if section and section != prev_section:
            label = Gtk.Label(label=section, xalign=0)
            label.add_css_class("caption")
            label.add_css_class("dim-label")
            label.add_css_class("dc-nav-section")
            label.set_margin_top(14 if before is not None else 4)
            label.set_margin_bottom(4)
            label.set_margin_start(10)
            label.set_margin_end(10)
            row.set_header(label)
        else:
            row.set_header(None)

    def _sync_sidebar_controls(self, *_args) -> None:
        self.sidebar_toggle.set_visible(self.split.get_collapsed())
        if self.sidebar_toggle.get_active() != self.split.get_show_sidebar():
            self.sidebar_toggle.set_active(self.split.get_show_sidebar())

    def _clear(self, widget: Gtk.Widget) -> None:
        if isinstance(widget, Gtk.ListBox):
            while (row := widget.get_row_at_index(0)) is not None:
                widget.remove(row)
            return
        child = widget.get_first_child()
        while child:
            next_child = child.get_next_sibling()
            widget.remove(child)
            child = next_child

    def _show_loading(self) -> None:
        self._clear(self.stack)
        self.page_title.set_title(_("AnduinOS Driver Center"))
        self.page_title.set_subtitle("")
        status = Adw.StatusPage(
            title=_("Scanning for drivers"),
            description=_("Checking hardware and Secure Boot status…"),
        )
        spinner = Gtk.Spinner(spinning=True)
        spinner.set_size_request(48, 48)
        status.set_child(spinner)
        self.stack.add_named(status, "loading")
        self.stack.set_visible_child_name("loading")

    def refresh(self) -> None:
        self.refresh_button.set_sensitive(False)
        self.device_list.set_sensitive(False)
        self._rebuilding_navigation = True
        self._show_loading()

        app_obj = self.get_application()
        if app_obj is not None and not getattr(app_obj, "_bypass_payment", False):
            refreshed = read_system_license()
            self.license_state = refreshed.state
            self.has_pro_entitlement = refreshed.licensed
            if hasattr(app_obj, "license_state"):
                app_obj.license_state = refreshed.state
            if hasattr(app_obj, "has_pro_entitlement"):
                app_obj.has_pro_entitlement = refreshed.licensed

        def worker() -> None:
            result = scan_system()
            fingerprint = fingerprint_state()
            displays = displays_state()
            recovery = RecoveryState(None, (), PackageState("anduinos-recovery-env", False, None),
                                     None, None, None)
            encryption = EncryptionState()
            if self.has_pro_entitlement:
                recovery, encryption = recovery_state(), encryption_state()
            GLib.idle_add(self._apply_scan, *result, recovery, encryption, fingerprint, displays)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_scan(
        self,
        graphics_scan: GraphicsScan,
        secure_boot: SecureBootState,
        xbox: XboxState,
        dkms: DkmsState,
        audio: AudioState,
        printing: PrintingState,
        recovery: RecoveryState,
        encryption: EncryptionState | None = None,
        fingerprint: FingerprintState | None = None,
        displays: DisplaysState | None = None,
    ) -> bool:
        graphics = list(graphics_scan.devices)
        self._graphics_scan = graphics_scan
        self._graphics = graphics
        self._secure_boot = secure_boot
        self._xbox = xbox
        self._dkms = dkms
        self._audio = audio
        self._printing = printing
        self._recovery = recovery
        self._encryption = encryption or EncryptionState()
        self._fingerprint = fingerprint or FingerprintState()
        self._displays = displays or DisplaysState()
        self.refresh_button.set_sensitive(True)
        self.device_list.set_sensitive(True)
        self._clear(self.device_list)
        self._clear(self.stack)

        section_overview = _("Overview")
        section_hardware = _("Hardware & Drivers")
        section_system = _("Firmware & Security")

        home_row = self._device_row(
            "go-home-symbolic", _("Home"), _("System status"),
            section=section_overview,
        )
        home_row.page_name = "home"
        home_row.page_title = _("Home")
        self.device_list.append(home_row)
        self.stack.add_named(
            self._home_page(graphics_scan, secure_boot, xbox, audio, printing, dkms,
                            recovery, self._encryption, self._fingerprint, self._displays),
            "home",
        )

        computer_row = self._device_row(
            "preferences-system-details-symbolic", _("About This Computer"), _("Hardware overview"),
            section=section_overview,
        )
        computer_row.page_name = "computer"
        computer_row.page_title = _("About This Computer")
        self.device_list.append(computer_row)
        if self._computer_page is None:
            self._computer_page = ComputerPage()
        else:
            self._computer_page.reload()
        self.stack.add_named(self._computer_page, "computer")

        def add_hardware_device_row(index: int, device: HardwareDevice) -> None:
            label = device.title
            subtitle = self._graphics_navigation_summary(device)
            recommended = self._recommended_driver(device)
            has_update = any(
                option.installed and option.update_available
                for option in device.options
            )
            uninstalled_only = bool(
                device.options and not any(option.installed for option in device.options)
            )
            if device.restart_required or device.active_driver_healthy is False:
                gfx_tone = "warning"
            elif (
                (recommended and (not recommended.installed or recommended.update_available))
                or has_update
                or uninstalled_only
            ):
                gfx_tone = "accent"
            else:
                gfx_tone = None
            row = self._device_row(
                device.icon_name, label, subtitle,
                section=section_hardware, tone=gfx_tone,
            )
            row.page_name = f"graphics-{index}"
            row.page_title = device.title
            self.device_list.append(row)
            page_widget = (
                self._single_driver_page(device, secure_boot)
                if (len(device.options) == 1 and not device.is_nvidia)
                or (device.device_kind is DeviceKind.SYSTEM and bool(device.options))
                else self._graphics_page(device, secure_boot)
            )
            self.stack.add_named(page_widget, row.page_name)

        non_graphics_devices: list[tuple[int, HardwareDevice]] = []
        for index, device in enumerate(graphics):
            if graphics_scan.intel and any(
                intel.address in device.identifier for intel in graphics_scan.intel.devices
            ):
                continue
            if device.device_kind is DeviceKind.GRAPHICS:
                add_hardware_device_row(index, device)
            else:
                non_graphics_devices.append((index, device))

        if graphics_scan.intel and graphics_scan.intel.devices:
            row = self._device_row(
                "graphics-card-symbolic", "Intel Graphics", _("Kernel module"),
                section=section_hardware,
            )
            row.page_name = "intel-graphics"
            row.page_title = "Intel Graphics"
            self.device_list.append(row)
            self.stack.add_named(
                IntelGraphicsPage(
                    self, graphics_scan.intel, graphics_scan.intel_acceleration_packages,
                ),
                row.page_name,
            )

        for index, device in non_graphics_devices:
            add_hardware_device_row(index, device)

        audio_row = self._device_row(
            "audio-card-symbolic", _("Audio"),
            _("Audio support ready") if audio.ready else _("Support needs attention"),
            section=section_hardware,
            tone=None if audio.ready else "warning",
        )
        audio_row.page_name = "audio"
        audio_row.page_title = _("Audio")
        self.device_list.append(audio_row)
        self.stack.add_named(self._audio_page(audio), "audio")

        printer_count = len(printing.printers)
        printing_tone: str | None = None
        if not printing.service_running:
            printing_subtitle = (
                _("Printing service stopped")
                if printing.startup_enabled
                else _("Printing support disabled.")
            )
            if printing.startup_enabled:
                printing_tone = "warning"
        elif printing.missing_required_packages:
            printing_subtitle = _("Support needs attention")
            printing_tone = "warning"
        elif printing.disabled_printers:
            printing_subtitle = _("Some queues are paused")
            printing_tone = "warning"
        elif not printing.printers:
            printing_subtitle = _("No printers configured")
        else:
            printing_subtitle = gettext.ngettext(
                "%d printer configured",
                "%d printers configured",
                printer_count,
            ) % printer_count
        printing_row = self._device_row(
            "printer-symbolic", _("Printing Support"), printing_subtitle,
            section=section_hardware, tone=printing_tone,
        )
        printing_row.page_name = "printing"
        printing_row.page_title = _("Printing Support")
        self.device_list.append(printing_row)
        self.stack.add_named(self._printing_page(printing), "printing")

        xbox_tone = (
            None
            if xbox.status in {XboxStatus.LOADED, XboxStatus.READY, XboxStatus.NOT_INSTALLED}
            else "warning"
        )
        xbox_row = self._device_row(
            "input-gaming-symbolic", _("Xbox Controller"),
            (
                _("xpadneo installed")
                if xbox.status in {XboxStatus.LOADED, XboxStatus.READY}
                else (
                    _("Optional Bluetooth driver")
                    if xbox.status is XboxStatus.NOT_INSTALLED
                    else _("Support needs attention")
                )
            ),
            section=section_hardware, tone=xbox_tone,
        )
        xbox_row.page_name = "xbox"
        xbox_row.page_title = _("Xbox Controller")
        self.device_list.append(xbox_row)
        self.stack.add_named(self._xbox_page(xbox, secure_boot), "xbox")

        if self._displays.displays:
            displays_row = self._device_row(
                "video-display-symbolic",
                _("Displays"),
                displays_navigation_summary(self._displays),
                section=section_hardware,
                tone=displays_navigation_tone(self._displays),
            )
            displays_row.page_name = "displays"
            displays_row.page_title = _("Displays")
            self.device_list.append(displays_row)
            self.stack.add_named(
                create_displays_page(self, self._displays),
                "displays",
            )

        if self._fingerprint.detected:
            fingerprint_row = self._device_row(
                "auth-fingerprint-symbolic",
                _("Fingerprint Reader"),
                fingerprint_navigation_summary(self._fingerprint),
                section=section_hardware,
                tone=fingerprint_navigation_tone(self._fingerprint),
            )
            fingerprint_row.page_name = "fingerprint"
            fingerprint_row.page_title = _("Fingerprint Reader")
            self.device_list.append(fingerprint_row)
            self.stack.add_named(
                create_fingerprint_page(self, self._fingerprint),
                "fingerprint",
            )

        firmware_snapshot = self._firmware_manager.snapshot
        firmware_row = self._device_row(
            "application-x-firmware-symbolic",
            _("Device Firmware"),
            self._firmware_navigation_summary(firmware_snapshot),
            section=section_system,
            tone=self._firmware_navigation_tone(firmware_snapshot),
        )
        firmware_row.page_name = "firmware"
        firmware_row.page_title = _("Device Firmware")
        self._firmware_row = firmware_row
        self.device_list.append(firmware_row)
        self.stack.add_named(self._firmware_page(firmware_snapshot), "firmware")

        secure_boot_label, _sb_sub, secure_boot_class = _secure_boot_summary(secure_boot, dkms)
        secure_row = self._device_row(
            "security-high-symbolic", _("Secure Boot"),
            secure_boot_label,
            section=section_system,
            tone="warning" if secure_boot_class == "warning-pill" else None,
        )
        secure_row.page_name = "secure-boot"
        secure_row.page_title = _("Secure Boot")
        self.device_list.append(secure_row)
        self.stack.add_named(self._secure_boot_page(secure_boot, dkms), "secure-boot")

        if self.has_pro_entitlement:
            encryption = self._encryption
            encryption_row = self._device_row(
                "changes-prevent-symbolic", _("Disk Encryption"), encryption_summary(encryption),
                section=section_system,
            )
            encryption_row.page_name = "encryption"
            encryption_row.page_title = _("Disk Encryption")
            self.device_list.append(encryption_row)
            self.stack.add_named(create_encryption_page(self, encryption, recovery), "encryption")

            recovery_reason = repair_step(recovery, secure_boot)[1]
            recovery_tone = (
                "warning"
                if encryption.root.filesystem != "ext4"
                and recovery_reason not in {"healthy", "bootloader-unsupported", "bootloader-unknown"}
                and not (recovery.partition is False and not recovery.devices)
                else None
            )
            recovery_row = self._device_row(
                "drive-harddisk-symbolic", _("Recovery Environment"), _("System status"),
                section=section_system, tone=recovery_tone,
            )
            recovery_row.page_name = "recovery"
            recovery_row.page_title = _("Recovery Environment")
            self.device_list.append(recovery_row)
            self.stack.add_named(self._recovery_page(recovery, secure_boot), "recovery")

        selected = None
        row = self.device_list.get_row_at_index(0)
        while row:
            if getattr(row, "page_name", None) == self._selected_page_name:
                selected = row
                break
            row = self.device_list.get_row_at_index(row.get_index() + 1)
        selected = selected or self.device_list.get_row_at_index(0)
        self._rebuilding_navigation = False
        if selected:
            self.device_list.select_row(selected)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _firmware_navigation_tone(state: FirmwareSnapshot) -> str | None:
        if state.error or state.shutdown_required or state.restart_required:
            return "warning"
        if state.updates:
            return "accent"
        return None

    @staticmethod
    def _apply_row_tone(indicator: Gtk.Image, tone: str | None) -> None:
        for css_name in ("warning", "accent"):
            indicator.remove_css_class(css_name)
        if tone == "warning":
            indicator.set_from_icon_name("dialog-warning-symbolic")
            indicator.add_css_class("warning")
            indicator.set_visible(True)
        elif tone == "accent":
            indicator.set_from_icon_name("software-update-available-symbolic")
            indicator.add_css_class("accent")
            indicator.set_visible(True)
        else:
            indicator.set_visible(False)

    def _device_row(
        self,
        icon_name: str,
        title: str,
        subtitle: str,
        *,
        section: str | None = None,
        tone: str | None = None,
    ) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.set_margin_top(7)
        box.set_margin_bottom(7)
        box.set_margin_start(10)
        box.set_margin_end(10)
        icon = _symbolic_image(icon_name, 16)
        name = Gtk.Label(label=title, xalign=0, ellipsize=Pango.EllipsizeMode.END, hexpand=True)
        indicator = Gtk.Image()
        indicator.set_pixel_size(14)
        indicator.set_valign(Gtk.Align.CENTER)
        self._apply_row_tone(indicator, tone)
        detail = Gtk.Label(label=subtitle, xalign=0, ellipsize=Pango.EllipsizeMode.END)
        detail.set_visible(False)
        box.append(icon)
        box.append(name)
        box.append(indicator)
        box.append(detail)
        row.set_child(box)
        row.set_tooltip_text(subtitle)
        row.section_title = section
        row.subtitle_label = detail
        row._status_indicator = indicator
        return row

    def _row_selected(self, _list: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if self._rebuilding_navigation:
            return
        if row and hasattr(row, "page_name"):
            self._selected_page_name = row.page_name
            self.stack.set_visible_child_name(row.page_name)
            self.page_title.set_title(getattr(row, "page_title", row.page_name))
            subtitle_widget = getattr(row, "subtitle_label", None)
            subtitle = (
                ""
                if row.page_name == "home" or subtitle_widget is None
                else subtitle_widget.get_label()
            )
            self.page_title.set_subtitle(subtitle)
            if self.split.get_collapsed():
                self.split.set_show_sidebar(False)

    def _open_about_anduinos(self) -> None:
        try:
            Gio.Subprocess.new(["aosver"], Gio.SubprocessFlags.NONE)
        except GLib.Error as error:
            self._toast(str(error))

    def _select_page(self, page_name: str) -> None:
        if page_name in {"encryption", "recovery"} and not self.has_pro_entitlement:
            self._open_about_anduinos()
            return
        row = self.device_list.get_row_at_index(0)
        while row:
            if getattr(row, "page_name", None) == page_name:
                self.device_list.select_row(row)
                return
            row = self.device_list.get_row_at_index(row.get_index() + 1)

    def _replace_stack_page(self, name: str, page: Gtk.Widget) -> None:
        old_page = self.stack.get_child_by_name(name)
        if old_page is None:
            return
        was_visible = self.stack.get_visible_child_name() == name
        self.stack.remove(old_page)
        self.stack.add_named(page, name)
        if was_visible:
            self.stack.set_visible_child_name(name)

    def _firmware_navigation_summary(self, state: FirmwareSnapshot) -> str:
        if state.loading and not state.devices:
            return _("Checking for updates…")
        if state.error:
            return _("Support needs attention")
        if state.shutdown_required:
            return _("Shutdown Required")
        if state.restart_required:
            return _("Reboot Required")
        update_count = len(state.updates)
        if update_count:
            return gettext.ngettext(
                "%d firmware update available",
                "%d firmware updates available",
                update_count,
            ) % update_count
        if not state.devices:
            return _("No supported devices")
        return _("Firmware is up to date")

    def _firmware_card_state(
        self, state: FirmwareSnapshot
    ) -> tuple[str, str, str]:
        if state.loading and not state.devices:
            return _("Checking…"), _("Contacting the firmware service"), "installed-pill"
        if state.error:
            return _("Needs attention"), state.error, "warning-pill"
        if state.shutdown_required:
            return _("Shutdown Required"), _("Shutdown required after installation"), "warning-pill"
        if state.restart_required:
            return _("Reboot Required"), _("Restart to finish the firmware update"), "warning-pill"
        update_count = len(state.updates)
        if update_count:
            subtitle = gettext.ngettext(
                "%d firmware update available",
                "%d firmware updates available",
                update_count,
            ) % update_count
            return _("Update available"), subtitle, "recommended-pill"
        if not state.devices:
            return _("Not detected"), _("No supported firmware devices"), "installed-pill"
        device_count = len(state.devices)
        subtitle = gettext.ngettext(
            "%d device is up to date",
            "%d devices are up to date",
            device_count,
        ) % device_count
        return _("Ready"), subtitle, "success-pill"

    def _firmware_state_changed(self, state: FirmwareSnapshot) -> None:
        if state.connected and not state.loading and state.error is None and len(state.updates) == 0:
            clear_firmware_notification()
        if self._firmware_row is not None:
            summary = self._firmware_navigation_summary(state)
            self._firmware_row.subtitle_label.set_label(summary)
            self._firmware_row.set_tooltip_text(summary)
            indicator = getattr(self._firmware_row, "_status_indicator", None)
            if indicator is not None:
                self._apply_row_tone(indicator, self._firmware_navigation_tone(state))
            if self._selected_page_name == "firmware":
                self.page_title.set_subtitle(summary)
        if self.stack.get_child_by_name("firmware") is not None:
            self._replace_stack_page("firmware", self._firmware_page(state))
        if (
            self.stack.get_child_by_name("home") is not None
            and self._secure_boot is not None
            and self._xbox is not None
            and self._audio is not None
            and self._printing is not None
            and self._dkms is not None
            and self._recovery is not None
        ):
            self._replace_stack_page(
                "home",
                self._home_page(
                    self._graphics_scan,
                    self._secure_boot,
                    self._xbox,
                    self._audio,
                    self._printing,
                    self._dkms,
                    self._recovery,
                    self._encryption,
                    self._fingerprint,
                    self._displays,
                ),
            )

    def _firmware_progress_changed(self, status: int, percentage: int) -> None:
        status_messages = {
            7: _("Scheduling firmware update…"),
            8: _("Downloading firmware…"),
            5: _("Installing firmware…"),
            6: _("Verifying firmware…"),
            11: _("Waiting for authentication…"),
            14: _("Waiting for user action…"),
        }
        if self._firmware_progress_label is not None:
            self._firmware_progress_label.set_label(
                status_messages.get(status, _("Updating firmware…"))
            )
        if self._firmware_progress is not None:
            self._firmware_progress.set_fraction(max(0, min(percentage, 100)) / 100)
            self._firmware_progress.set_text(f"{percentage}%")

    def _firmware_request_received(self, message: str) -> None:
        if self._firmware_request_label is not None:
            self._firmware_request_label.set_label(message)
            self._firmware_request_label.set_visible(True)
        self._toast(message)

    def _firmware_operation_done(
        self,
        action: str,
        success: bool,
        message: str | None,
        restart_required: bool,
        shutdown_required: bool,
    ) -> None:
        if not success:
            body = message or _("unknown error")
            if action == "update" and (restart_required or shutdown_required):
                body += "\n\n" + (
                    _("Shutdown required after installation")
                    if shutdown_required
                    else _("Restart required after installation")
                )
            dialog = Adw.MessageDialog(
                transient_for=self,
                heading=_("Firmware operation failed"),
                body=body,
            )
            dialog.add_response("ok", _("OK"))
            if action == "update" and (restart_required or shutdown_required):
                dialog.connect(
                    "response",
                    lambda *_args: self._firmware_restart_dialog(
                        shutdown_required
                    ),
                )
            dialog.present()
            return
        if action == "refresh":
            self._toast(_("Firmware metadata refreshed."))
            return
        if action == "check":
            update_count = len(self._firmware_manager.snapshot.updates)
            self._toast(
                gettext.ngettext(
                    "%d firmware update available",
                    "%d firmware updates available",
                    update_count,
                ) % update_count
                if update_count
                else _("No firmware updates are available.")
            )
            return
        if action == "update" and (restart_required or shutdown_required):
            self._firmware_restart_dialog(shutdown_required)
            return
        if action == "update":
            self._toast(_("Firmware update completed."))

    def _firmware_restart_dialog(self, shutdown_required: bool) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=_("Shutdown Required") if shutdown_required else _("Restart Required"),
            body=(
                _(
                    "The firmware update has been prepared. Save your work and shut "
                    "down the computer to finish installing it."
                )
                if shutdown_required
                else _(
                    "The firmware update has been prepared. Save your work and restart "
                    "the computer to finish installing it."
                )
            ),
        )
        dialog.add_response("later", _("Later"))
        dialog.add_response(
            "restart",
            _("Shut Down Now") if shutdown_required else _("Restart Now"),
        )
        dialog.set_default_response("later")
        dialog.set_response_appearance("restart", Adw.ResponseAppearance.SUGGESTED)
        dialog.connect(
            "response",
            lambda _dialog, response: self._firmware_power_action(shutdown_required)
            if response == "restart"
            else None,
        )
        dialog.present()

    def _firmware_power_action(self, shutdown_required: bool) -> None:
        try:
            process = Gio.Subprocess.new(
                ["systemctl", "poweroff" if shutdown_required else "reboot"],
                Gio.SubprocessFlags.NONE,
            )
            process.wait_check_async(None, self._firmware_power_action_done)
        except GLib.Error as error:
            self._toast(_("Firmware operation failed") + ": " + str(error))

    def _firmware_power_action_done(self, process, result) -> None:
        try:
            process.wait_check_finish(result)
        except GLib.Error as error:
            self._toast(_("Firmware operation failed") + ": " + str(error))

    def _page_shell(
        self, title: str, description: str, illustration: str | None = None
    ) -> tuple[Gtk.ScrolledWindow, Gtk.Box]:
        scroll = _scrolled_window()
        clamp = Adw.Clamp(maximum_size=900, tightening_threshold=680)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        content.set_margin_top(22); content.set_margin_bottom(28)
        content.set_margin_start(24); content.set_margin_end(24)
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
        hero_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        hero_text.set_hexpand(True)
        hero_text.set_valign(Gtk.Align.CENTER)
        heading = Gtk.Label(label=title, xalign=0, wrap=True)
        heading.add_css_class("title-1")
        intro = Gtk.Label(label=description, xalign=0, wrap=True)
        intro.add_css_class("dim-label")
        hero_text.append(heading)
        hero_text.append(intro)
        hero.append(hero_text)
        if illustration:
            hero.append(_illustration(illustration))
        content.append(hero)
        clamp.set_child(content); scroll.set_child(clamp)
        return scroll, content

    @staticmethod
    def _recommended_driver(device: HardwareDevice):
        return next((option for option in device.options if option.recommended), None)

    @staticmethod
    def _localized_nvidia_error(device: HardwareDevice) -> str:
        if device.nvidia_load_issue == "secure-boot-pending":
            return _("NVIDIA kernel module is waiting for Secure Boot key enrollment")
        if device.nvidia_load_issue == "secure-boot-blocked":
            return _("NVIDIA kernel module is blocked by Secure Boot")
        if device.nvidia_load_issue == "unbound-driver":
            return _("NVIDIA driver is installed, but no kernel driver is bound to this device")
        if device.missing_module:
            return _("%s kernel module is missing for the running kernel") % device.missing_module
        if device.active_driver_error == "No kernel driver is bound to this device":
            return f'{_("Kernel module")}: {_("Not detected")}'
        return device.active_driver_error or _("Support needs attention")

    @staticmethod
    def _is_broken_nvidia(device: HardwareDevice) -> bool:
        return (
            device.active_driver_healthy is False
            and not device.restart_required
            and (
                device.nvidia_module_available is False
                or device.nvidia_load_issue
                in {
                    "module-missing",
                    "secure-boot-blocked",
                    "secure-boot-pending",
                    "unbound-driver",
                }
                or bool(
                    device.active_driver
                    and device.active_driver.lower().replace("_", "-").startswith("nvidia")
                )
            )
        )

    @classmethod
    def _graphics_navigation_summary(cls, device: HardwareDevice) -> str:
        recommended = cls._recommended_driver(device)
        if device.restart_required:
            status = _("Reboot Required")
        elif cls._is_broken_nvidia(device):
            status = _("Support needs attention")
        elif recommended and not recommended.installed:
            status = _("Not installed")
        elif not device.driver_state_known:
            status = _("Unknown")
        elif device.active_driver_healthy is False:
            status = _("Support needs attention")
        elif (recommended and recommended.update_available) or any(
            option.installed and option.update_available for option in device.options
        ):
            status = _("Update available")
        elif device.options and not any(option.installed for option in device.options):
            status = _("Not installed")
        elif device.active_driver_healthy is True:
            status = _("Ready")
        else:
            status = _("Unknown")
        return f'{_("Driver status")}: {status}'

    def _home_page(
        self,
        graphics_scan: GraphicsScan,
        secure_boot: SecureBootState,
        xbox: XboxState,
        audio: AudioState,
        printing: PrintingState,
        dkms: DkmsState,
        recovery: RecoveryState,
        encryption: EncryptionState,
        fingerprint: FingerprintState | None = None,
        displays: DisplaysState | None = None,
    ) -> Gtk.Widget:
        scroll = _scrolled_window()
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        content.set_margin_top(20)
        content.set_margin_bottom(28)
        content.set_margin_start(24)
        content.set_margin_end(24)
        clamp = Adw.Clamp(maximum_size=900, tightening_threshold=680)
        clamp.set_child(content)
        scroll.set_child(clamp)

        recommendations = [
            (device, option)
            for device in graphics_scan.devices
            if (option := self._recommended_driver(device)) is not None
        ]
        missing = [
            item
            for item in recommendations
            if not item[1].installed and not item[0].restart_required
        ]
        updates = [item for item in recommendations if item[1].update_available]
        seen_update_devices = {item[0] for item in updates}
        for device in graphics_scan.devices:
            if device in seen_update_devices:
                continue
            updatable = next(
                (opt for opt in device.options if opt.installed and opt.update_available),
                None,
            )
            if updatable is not None:
                updates.append((device, updatable))
                seen_update_devices.add(device)
        waiting_for_restart = [
            (device, self._recommended_driver(device))
            for device in graphics_scan.devices
            if device.restart_required
        ]
        restart_devices = {item[0] for item in waiting_for_restart}
        waiting_for_restart.extend(
            item
            for item in recommendations
            if item[0] not in restart_devices
            and item[1].installed
            and not item[1].update_available
            and not item[1].active
            and item[0].driver_state_known
            and not self._is_broken_nvidia(item[0])
            and item[0].nvidia_module_available is not False
            and not (
                item[0].active_driver
                and item[0].active_driver.lower().replace("_", "-").startswith("nvidia")
            )
        )
        unhealthy = [
            device
            for device in graphics_scan.devices
            if device.active_driver_healthy is False and not device.restart_required
        ]
        nvidia_broken = [
            device for device in unhealthy if self._is_broken_nvidia(device)
        ]

        def graphics_page_name(device: HardwareDevice) -> str:
            if graphics_scan.intel and any(intel.address in device.identifier for intel in graphics_scan.intel.devices):
                return "intel-graphics"
            return f"graphics-{graphics_scan.devices.index(device)}"

        version_summary = self._driver_version_summary
        fw_snapshot = self._firmware_manager.snapshot
        secure_boot_label, secure_boot_subtitle, secure_boot_class = _secure_boot_summary(secure_boot, dkms)
        firmware_state, firmware_subtitle, firmware_class = self._firmware_card_state(fw_snapshot)
        printing_driver_fault = (
            printing.startup_enabled
            and (not printing.service_running or bool(printing.missing_required_packages))
        )
        xbox_ready = xbox.status in {XboxStatus.LOADED, XboxStatus.READY}
        xbox_optional = xbox.status is XboxStatus.NOT_INSTALLED
        intel_missing_packages = [
            pkg for pkg in graphics_scan.intel_acceleration_packages if not pkg.installed
        ]

        recovery_reason = repair_step(recovery, secure_boot)[1] if self.has_pro_entitlement else "healthy"
        recovery_broken = (
            self.has_pro_entitlement
            and encryption.root.filesystem != "ext4"
            and recovery_reason not in {"healthy", "bootloader-unsupported", "bootloader-unknown"}
            and not (recovery.partition is False and not recovery.devices)
        )

        # Build prioritized system health spotlight list (most severe first).
        # Community (free) editions NEVER surface Pro-only Recovery/Encryption here.
        issues: list[dict] = []
        seen_targets: set[str] = set()

        def add_issue(
            *,
            tone: str,
            icon: str,
            badge_text: str,
            badge_class: str,
            title: str,
            description: str,
            chip_label: str,
            target: str | None = None,
            button_label: str | None = None,
            on_click: Callable[[Gtk.Button], None] | None = None,
            suggested: bool = False,
        ) -> None:
            if target and target in seen_targets:
                return
            if target:
                seen_targets.add(target)
            issues.append({
                "tone": tone,
                "icon": icon,
                "badge_text": badge_text,
                "badge_class": badge_class,
                "title": title,
                "description": description,
                "chip_label": chip_label,
                "target": target,
                "button_label": button_label,
                "on_click": on_click,
                "suggested": suggested,
            })

        if graphics_scan.error:
            add_issue(
                tone="warning",
                icon="dialog-warning-symbolic",
                badge_text=_("Action required"),
                badge_class="warning-pill",
                title=_("Driver status"),
                description=_("Driver operation failed: ") + graphics_scan.error,
                chip_label=_("Driver status"),
                button_label=_("Scan again"),
                on_click=lambda _b: self.refresh(),
            )
        if waiting_for_restart:
            dev = waiting_for_restart[0][0]
            add_issue(
                tone="warning",
                icon="system-reboot-symbolic",
                badge_text=_("Reboot Required"),
                badge_class="warning-pill",
                title=dev.title,
                description=_("Driver changes completed. Restart may be required."),
                chip_label=dev.title,
                target=graphics_page_name(dev),
            )
        if fw_snapshot.shutdown_required or fw_snapshot.restart_required:
            add_issue(
                tone="warning",
                icon="application-x-firmware-symbolic",
                badge_text=firmware_state,
                badge_class="warning-pill",
                title=_("Device Firmware"),
                description=firmware_subtitle,
                chip_label=_("Device Firmware"),
                target="firmware",
                button_label=_("Device Firmware"),
                on_click=lambda _b: self._select_page("firmware"),
            )
        if nvidia_broken:
            dev = nvidia_broken[0]
            page_id = graphics_page_name(dev)
            add_issue(
                tone="warning",
                icon=dev.icon_name,
                badge_text=_("Support needs attention"),
                badge_class="warning-pill",
                title=dev.title,
                description=self._localized_nvidia_error(dev),
                chip_label=dev.title,
                target=page_id,
                button_label=_("Available drivers"),
                on_click=lambda _b, page=page_id: self._select_page(page),
                suggested=True,
            )
        sw_render = getattr(graphics_scan, "software_rendering", None)
        if isinstance(sw_render, SoftwareRenderingState) and sw_render.active:
            primary_gpu = next(
                (dev for dev in graphics_scan.devices if dev.device_kind is DeviceKind.GRAPHICS),
                None,
            )
            if primary_gpu is not None:
                sw_page = graphics_page_name(primary_gpu)
                sw_btn_label = _("Open graphics drivers")
                sw_on_click: Callable[[Gtk.Button], None] = lambda _b, page=sw_page: self._select_page(page)
            elif graphics_scan.intel and graphics_scan.intel.devices:
                sw_btn_label = _("Open graphics drivers")
                sw_on_click = lambda _b: self._select_page("intel-graphics")
            else:
                sw_btn_label = _("Scan again")
                sw_on_click = lambda _b: self.refresh()
            add_issue(
                tone="warning",
                icon="graphics-card-symbolic",
                badge_text=_("Software rendering"),
                badge_class="warning-pill",
                title=_("Graphics acceleration unavailable"),
                description=(
                    _(
                        "This computer is currently using software rendering (%(renderer)s). "
                        "Install a graphics driver for hardware acceleration."
                    )
                    % {"renderer": sw_render.renderer or "llvmpipe"}
                ),
                chip_label=_("Software rendering"),
                target="software-rendering",
                button_label=sw_btn_label,
                on_click=sw_on_click,
                suggested=True,
            )
        sb_gated_actions = any(
            opt.requires_secure_boot and not (opt.free and opt.builtin)
            for _dev, opt in (*missing, *updates)
        )
        if sb_gated_actions and not secure_boot.ready:
            add_issue(
                tone="warning",
                icon="security-high-symbolic",
                badge_text=_("Action required"),
                badge_class="warning-pill",
                title=_("Secure Boot"),
                description=_(
                    "Secure Boot status or trust must be resolved before installing a third-party driver."
                ),
                chip_label=_("Secure Boot"),
                target="secure-boot",
                button_label=_("Secure Boot"),
                on_click=lambda _b: self._select_page("secure-boot"),
                suggested=True,
            )
        for dev in unhealthy:
            page_id = graphics_page_name(dev)
            add_issue(
                tone="warning",
                icon=dev.icon_name,
                badge_text=_("Support needs attention"),
                badge_class="warning-pill",
                title=dev.title,
                description=self._localized_nvidia_error(dev),
                chip_label=dev.title,
                target=page_id,
                button_label=_("Available drivers"),
                on_click=lambda _b, page=page_id: self._select_page(page),
                suggested=True,
            )
        if secure_boot_class == "warning-pill":
            add_issue(
                tone="warning",
                icon="security-high-symbolic",
                badge_text=secure_boot_label,
                badge_class="warning-pill",
                title=_("Secure Boot"),
                description=secure_boot_subtitle,
                chip_label=_("Secure Boot"),
                target="secure-boot",
                button_label=_("Secure Boot"),
                on_click=lambda _b: self._select_page("secure-boot"),
                suggested=True,
            )
        if displays and displays.has_refresh_rate_warning:
            add_issue(
                tone="warning",
                icon="video-display-symbolic",
                badge_text=_("Refresh rate"),
                badge_class="warning-pill",
                title=_("Displays"),
                description=displays_overview_description(displays),
                chip_label=_("Displays"),
                target="displays",
                button_label=_("Displays"),
                on_click=lambda _b: self._select_page("displays"),
                suggested=True,
            )
        if recovery_broken:
            add_issue(
                tone="warning",
                icon="drive-harddisk-symbolic",
                badge_text=_("Action required") if recovery_reason == "bootloader-required" else _("Needs attention"),
                badge_class="warning-pill",
                title=_("Recovery Environment"),
                description=(
                    _("Switch to AnduinOS Bootloader in Secure Boot")
                    if recovery_reason == "bootloader-required"
                    else _("Check recovery configuration")
                ),
                chip_label=_("Recovery Environment"),
                target="recovery",
                button_label=_("Recovery Environment"),
                on_click=lambda _b: self._select_page("recovery"),
                suggested=True,
            )
        if not audio.ready:
            add_issue(
                tone="warning",
                icon="audio-card-symbolic",
                badge_text=_("Needs attention"),
                badge_class="warning-pill",
                title=_("Audio Support"),
                description=_("Support needs attention"),
                chip_label=_("Audio Support"),
                target="audio",
                button_label=_("Audio Support"),
                on_click=lambda _b: self._select_page("audio"),
                suggested=True,
            )
        if printing_driver_fault:
            add_issue(
                tone="warning",
                icon="printer-symbolic",
                badge_text=_("Needs attention"),
                badge_class="warning-pill",
                title=_("Printing Support"),
                description=_("Support needs attention"),
                chip_label=_("Printing Support"),
                target="printing",
                button_label=_("Printing Support"),
                on_click=lambda _b: self._select_page("printing"),
                suggested=True,
            )
        if not xbox_ready and not xbox_optional:
            add_issue(
                tone="warning",
                icon="input-gaming-symbolic",
                badge_text=_("Needs attention"),
                badge_class="warning-pill",
                title=_("Xbox Controller Support"),
                description=_("Support needs attention"),
                chip_label=_("Xbox Controller"),
                target="xbox",
                button_label=_("Xbox Controller"),
                on_click=lambda _b: self._select_page("xbox"),
                suggested=True,
            )
        if fingerprint is not None and fingerprint.needs_attention:
            add_issue(
                tone="warning",
                icon="auth-fingerprint-symbolic",
                badge_text=_("Needs attention"),
                badge_class="warning-pill",
                title=_("Fingerprint Reader"),
                description=_("Support needs attention"),
                chip_label=_("Fingerprint Reader"),
                target="fingerprint",
                button_label=_("Fingerprint Reader"),
                on_click=lambda _b: self._select_page("fingerprint"),
                suggested=True,
            )
        if fw_snapshot.error:
            add_issue(
                tone="warning",
                icon="application-x-firmware-symbolic",
                badge_text=_("Needs attention"),
                badge_class="warning-pill",
                title=_("Device Firmware"),
                description=fw_snapshot.error,
                chip_label=_("Device Firmware"),
                target="firmware",
                button_label=_("Device Firmware"),
                on_click=lambda _b: self._select_page("firmware"),
            )
        if missing:
            dev, opt = missing[0]
            summary = version_summary(opt)
            add_issue(
                tone="accent",
                icon=dev.icon_name,
                badge_text=_("Recommended"),
                badge_class="recommended-pill",
                title=dev.title,
                description=(
                    f"{summary} · "
                    + _("Choose the driver used by this device. The recommended option is matched to your hardware.")
                    if summary
                    else _("Choose the driver used by this device. The recommended option is matched to your hardware.")
                ),
                chip_label=dev.title,
                target=graphics_page_name(dev),
                button_label=_("Apply Changes"),
                on_click=lambda button: self._confirm_recommended_install(button),
                suggested=True,
            )
        if updates:
            dev, opt = updates[0]
            add_issue(
                tone="accent",
                icon=dev.icon_name,
                badge_text=_("Update available"),
                badge_class="recommended-pill",
                title=dev.title,
                description=version_summary(opt),
                chip_label=dev.title,
                target=graphics_page_name(dev),
                button_label=_("Update"),
                on_click=lambda button, option=opt: self._confirm_driver_update(button, option),
                suggested=True,
            )
        if graphics_scan.intel and graphics_scan.intel.devices and intel_missing_packages:
            add_issue(
                tone="accent",
                icon="graphics-card-symbolic",
                badge_text=_("Recommended"),
                badge_class="recommended-pill",
                title="Intel Graphics",
                description=_("Optional Intel acceleration packages are incomplete."),
                chip_label="Intel Graphics",
                target="intel-graphics",
                button_label="Intel Graphics",
                on_click=lambda _b: self._select_page("intel-graphics"),
                suggested=True,
            )
        if fw_snapshot.updates:
            add_issue(
                tone="accent",
                icon="application-x-firmware-symbolic",
                badge_text=_("Update available"),
                badge_class="recommended-pill",
                title=_("Device Firmware"),
                description=firmware_subtitle,
                chip_label=_("Device Firmware"),
                target="firmware",
                button_label=_("Device Firmware"),
                on_click=lambda _b: self._select_page("firmware"),
                suggested=True,
            )

        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20)
        hero.add_css_class("card")
        hero.add_css_class("hero-card")

        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        details.set_margin_start(4)
        details.set_margin_end(24)
        details.set_margin_top(20)
        details.set_margin_bottom(20)
        details.set_valign(Gtk.Align.CENTER)
        details.set_hexpand(True)

        hero_badge = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        hero_badge.set_hexpand(False)
        hero_badge.set_vexpand(False)
        hero_badge.set_size_request(68, 68)
        hero_badge.set_margin_start(24)
        hero_badge.set_margin_end(4)
        hero_badge.set_margin_top(20)
        hero_badge.set_margin_bottom(20)
        hero_badge.add_css_class("dc-icon-tray")
        hero_badge.add_css_class("dc-hero-badge")

        action: Gtk.Button | None = None
        if issues:
            primary = issues[0]
            hero.add_css_class("hero-warning" if primary["tone"] == "warning" else "hero-accent")
            if primary["tone"] == "warning":
                hero_badge.add_css_class("tone-warning")
            hero_icon = _symbolic_image(primary["icon"], 34)
            hero_icon.set_margin_start(17)
            hero_icon.set_margin_end(17)
            hero_icon.set_margin_top(17)
            hero_icon.set_margin_bottom(17)
            hero_badge.append(hero_icon)
            badge_text = primary["badge_text"]
            badge_class = primary["badge_class"]
            title = primary["title"]
            description = primary["description"]
            if primary["button_label"] and primary["on_click"]:
                action = Gtk.Button(label=primary["button_label"])
                if primary["suggested"]:
                    action.add_css_class("suggested-action")
                action.add_css_class("pill")
                action.connect("clicked", primary["on_click"])
        else:
            hero.add_css_class("hero-healthy")
            hero_badge.add_css_class("tone-success")
            hero_icon = Gtk.Image.new_from_icon_name("object-select-symbolic")
            hero_icon.set_pixel_size(34)
            hero_icon.set_margin_start(17)
            hero_icon.set_margin_end(17)
            hero_icon.set_margin_top(17)
            hero_icon.set_margin_bottom(17)
            hero_badge.append(hero_icon)
            badge_text = _("Ready")
            badge_class = "success-pill"
            title = _("No Action Needed")
            description = _(
                "No pending driver, firmware, or configuration issues were detected."
            )

        hero.append(hero_badge)
        badge = _pill(badge_text, badge_class)
        badge.set_halign(Gtk.Align.START)
        details.append(badge)
        heading = Gtk.Label(label=title, xalign=0, wrap=True)
        heading.add_css_class("title-1")
        details.append(heading)
        intro = Gtk.Label(label=description, xalign=0, wrap=True)
        intro.add_css_class("dim-label")
        details.append(intro)
        if action:
            action.set_halign(Gtk.Align.START)
            action.set_margin_top(8)
            details.append(action)

        secondary_issues = [item for item in issues[1:5] if item["target"]]
        if secondary_issues:
            more_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            more_row.set_margin_top(10)
            more_label = Gtk.Label(label=_("Also needs attention:"), xalign=0)
            more_label.add_css_class("caption")
            more_label.add_css_class("dim-label")
            more_label.set_valign(Gtk.Align.CENTER)
            more_row.append(more_label)
            for item in secondary_issues:
                chip_btn = Gtk.Button()
                chip_btn.add_css_class("flat")
                chip_btn.add_css_class("dc-issue-chip")
                chip_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                chip_icon = Gtk.Image.new_from_icon_name(
                    "dialog-warning-symbolic" if item["tone"] == "warning" else "software-update-available-symbolic"
                )
                chip_icon.set_pixel_size(12)
                chip_icon.add_css_class("warning" if item["tone"] == "warning" else "accent")
                chip_text = Gtk.Label(label=item["chip_label"])
                chip_text.add_css_class("caption")
                chip_box.append(chip_icon)
                chip_box.append(chip_text)
                chip_btn.set_child(chip_box)
                chip_btn.connect("clicked", lambda _b, page=item["target"]: self._select_page(page))
                more_row.append(chip_btn)
            details.append(more_row)

        hero.append(details)
        content.append(hero)

        section_title = Gtk.Label(label=_("System status"), xalign=0)
        section_title.add_css_class("title-2")
        content.append(section_title)

        cards = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.NONE,
            max_children_per_line=2,
            min_children_per_line=1,
            column_spacing=12,
            row_spacing=12,
            homogeneous=True,
        )

        graphics_icon = "graphics-card-symbolic"
        if graphics_scan.error:
            graphics_state = _("Action required")
            graphics_subtitle = _("Not detected")
            graphics_class = "warning-pill"
            graphics_target = None
        elif waiting_for_restart:
            graphics_icon = waiting_for_restart[0][0].icon_name
            graphics_state = _("Reboot Required")
            graphics_subtitle = waiting_for_restart[0][0].title
            graphics_class = "warning-pill"
            graphics_target = graphics_page_name(waiting_for_restart[0][0])
        elif nvidia_broken:
            graphics_icon = nvidia_broken[0].icon_name
            graphics_state = _("Support needs attention")
            graphics_subtitle = nvidia_broken[0].title
            graphics_class = "warning-pill"
            graphics_target = graphics_page_name(nvidia_broken[0])
        elif missing:
            graphics_icon = missing[0][0].icon_name
            graphics_state = _("Recommended")
            graphics_subtitle = missing[0][0].title
            graphics_class = "recommended-pill"
            graphics_target = graphics_page_name(missing[0][0])
        elif unhealthy:
            graphics_icon = unhealthy[0].icon_name
            graphics_state = _("Support needs attention")
            graphics_subtitle = unhealthy[0].title
            graphics_class = "warning-pill"
            graphics_target = graphics_page_name(unhealthy[0])
        elif updates:
            graphics_icon = updates[0][0].icon_name
            graphics_state = _("Update available")
            graphics_subtitle = version_summary(updates[0][1])
            graphics_class = "recommended-pill"
            graphics_target = graphics_page_name(updates[0][0])
        else:
            graphics_state = _("Ready")
            graphics_class = "success-pill"
            gpu_devices = [
                dev for dev in graphics_scan.devices
                if dev.device_kind is DeviceKind.GRAPHICS
            ]
            other_devices = [
                dev for dev in graphics_scan.devices
                if dev.device_kind is not DeviceKind.GRAPHICS
            ]
            if gpu_devices:
                graphics_subtitle = gpu_devices[0].title
                graphics_target = graphics_page_name(gpu_devices[0])
            elif graphics_scan.intel and graphics_scan.intel.devices:
                graphics_target = "intel-graphics"
                graphics_subtitle = (
                    "Intel Graphics"
                    if not other_devices
                    else " · ".join(["Intel Graphics", *(dev.title for dev in other_devices)])
                )
                if not all(device.driver in {"i915", "xe"} for device in graphics_scan.intel.devices):
                    graphics_state = _("Kernel module")
                    graphics_class = "installed-pill"
            elif other_devices:
                graphics_icon = other_devices[0].icon_name
                graphics_subtitle = " · ".join(dev.title for dev in other_devices)
                graphics_target = graphics_page_name(other_devices[0])
                if not any(opt.installed for dev in other_devices for opt in dev.options):
                    graphics_state = _("Not installed")
                    graphics_class = "installed-pill"
            else:
                graphics_subtitle = _("No additional drivers are needed.")
                graphics_target = None
        cards.insert(
            self._overview_card(
                graphics_icon,
                _("Available drivers"),
                graphics_state,
                graphics_subtitle,
                graphics_class,
                graphics_target,
            ),
            -1,
        )
        if displays and displays.displays:
            cards.insert(
                self._overview_card(
                    "video-display-symbolic",
                    _("Displays"),
                    _("Refresh rate") if displays.has_refresh_rate_warning else _("Ready"),
                    displays_navigation_summary(displays),
                    "warning-pill" if displays.has_refresh_rate_warning else "success-pill",
                    "displays",
                ),
                -1,
            )

        cards.insert(
            self._overview_card(
                "audio-card-symbolic",
                _("Audio Support"),
                _("Ready") if audio.ready else _("Needs attention"),
                _("Audio support ready") if audio.ready else _("Support needs attention"),
                "success-pill" if audio.ready else "warning-pill",
                "audio",
            ),
            -1,
        )

        printing_ready = (
            printing.service_running
            and not printing.missing_required_packages
            and not printing.disabled_printers
        )
        if not printing.startup_enabled:
            printing_state = _("Disabled")
            printing_subtitle = _("Printing support disabled.")
            printing_class = "installed-pill"
        elif printing_ready:
            printing_state = _("Ready")
            printing_subtitle = (
                gettext.ngettext(
                    "%d printer configured",
                    "%d printers configured",
                    len(printing.printers),
                ) % len(printing.printers)
                if printing.printers
                else _("No printers configured")
            )
            printing_class = "success-pill"
        else:
            printing_state = _("Needs attention")
            printing_subtitle = _("Support needs attention")
            printing_class = "warning-pill"
        cards.insert(
            self._overview_card(
                "printer-symbolic",
                _("Printing Support"),
                printing_state,
                printing_subtitle,
                printing_class,
                "printing",
            ),
            -1,
        )

        xbox_ready = xbox.status in {XboxStatus.LOADED, XboxStatus.READY}
        xbox_optional = xbox.status is XboxStatus.NOT_INSTALLED
        cards.insert(
            self._overview_card(
                "input-gaming-symbolic",
                _("Xbox Controller Support"),
                _("Ready") if xbox_ready else (
                    _("Not installed") if xbox_optional else _("Needs attention")
                ),
                _("xpadneo installed") if xbox_ready else (
                    _("Optional Bluetooth driver") if xbox_optional
                    else _("Support needs attention")
                ),
                "success-pill" if xbox_ready else (
                    "installed-pill" if xbox_optional else "warning-pill"
                ),
                "xbox",
            ),
            -1,
        )

        secure_boot_label, secure_boot_subtitle, secure_boot_class = _secure_boot_summary(secure_boot, dkms)
        cards.insert(
            self._overview_card(
                "security-high-symbolic",
                _("Secure Boot"),
                secure_boot_label,
                secure_boot_subtitle,
                secure_boot_class,
                "secure-boot",
            ),
            -1,
        )
        firmware_state, firmware_subtitle, firmware_class = (
            self._firmware_card_state(self._firmware_manager.snapshot)
        )
        cards.insert(
            self._overview_card(
                "application-x-firmware-symbolic",
                _("Device Firmware"),
                firmware_state,
                firmware_subtitle,
                firmware_class,
                "firmware",
            ),
            -1,
        )
        if self.has_pro_entitlement:
            # Reuse this scan's read-only facts. Rendering a home card must not
            # prompt for authorization or start another storage scan.
            recovery_reason = repair_step(recovery, secure_boot)[1]
            if encryption.root.filesystem == "ext4":
                recovery_label = _("Not available")
                recovery_subtitle = _("Not applicable to ext4. Use Rescue Center from the Live USB.")
                recovery_class = "installed-pill"
            elif recovery_reason == "healthy":
                recovery_label = _("Ready")
                recovery_subtitle = _("Configured")
                recovery_class = "success-pill"
            elif recovery_reason == "bootloader-required":
                recovery_label = _("Action required")
                recovery_subtitle = _("Switch to AnduinOS Bootloader in Secure Boot")
                recovery_class = "warning-pill"
            elif recovery_reason == "bootloader-unsupported":
                recovery_label = _("Not available")
                recovery_subtitle = _("AnduinOS Bootloader")
                recovery_class = "installed-pill"
            elif recovery_reason == "bootloader-unknown":
                recovery_label = _("Unknown")
                recovery_subtitle = _("Check recovery configuration")
                recovery_class = "installed-pill"
            elif recovery.partition is False and not recovery.devices:
                recovery_label = _("Not installed")
                recovery_subtitle = _("Recovery partition not found")
                recovery_class = "installed-pill"
            else:
                recovery_label = _("Unknown") if recovery.partition is None else _("Needs attention")
                recovery_subtitle = _("Check recovery configuration")
                recovery_class = "installed-pill" if recovery.partition is None else "warning-pill"
            cards.insert(
                self._overview_card(
                    "drive-harddisk-symbolic", _("Recovery Environment"),
                    recovery_label, recovery_subtitle, recovery_class, "recovery",
                ), -1,
            )
            cards.insert(
                self._overview_card(
                    "changes-prevent-symbolic", _("Disk Encryption"),
                    encryption_summary(encryption), _("Encryption coverage"),
                    encryption_pill_class(encryption),
                    "encryption",
                ), -1,
            )
        else:
            subtitle = (
                _("Purchase AnduinOS 2 Pro")
                if getattr(self, "license_state", SystemLicenseState.COMMUNITY) is SystemLicenseState.COMMUNITY
                else _("Activate AnduinOS 2 Pro")
            )
            for icon, title, pro_target in (
                ("drive-harddisk-symbolic", _("Recovery Environment"), "recovery"),
                ("changes-prevent-symbolic", _("Disk Encryption"), "encryption"),
            ):
                cards.insert(self._overview_card(
                    icon, title, "👑 " + _("Pro feature"), subtitle,
                    "pro-pill", pro_target,
                ), -1)
        content.append(cards)

        if len(recommendations) > 1:
            group = Adw.PreferencesGroup(title=_("Available drivers"))
            for device, option in recommendations:
                row = Adw.ActionRow(
                    title=device.title,
                    subtitle=version_summary(option),
                )
                icon = _symbolic_image(device.icon_name, 24)
                row.add_prefix(icon)
                if not option.installed:
                    state = _("Recommended")
                    state_class = "recommended-pill"
                elif option.update_available:
                    state = _("Update available")
                    state_class = "recommended-pill"
                elif (device, option) in waiting_for_restart:
                    state = _("Reboot Required")
                    state_class = "warning-pill"
                else:
                    state = _("Ready")
                    state_class = "success-pill"
                row.add_suffix(
                    _pill(state, state_class)
                )
                group.add(row)
            content.append(group)

        actions = Adw.PreferencesGroup(title=_("Quick actions"))
        refresh_row = Adw.ActionRow(
            title=_("Check for Driver Updates"),
            subtitle=_(
                "Refresh software sources and compare the recommended driver version."
            ),
        )
        refresh_icon = Gtk.Image.new_from_icon_name("view-refresh-symbolic")
        refresh_icon.set_pixel_size(20)
        refresh_row.add_prefix(refresh_icon)
        refresh_button = Gtk.Button(label=_("Refresh sources"), valign=Gtk.Align.CENTER)
        refresh_button.connect(
            "clicked",
            lambda button: self._run_action(
                button,
                ["refresh-driver-info"],
                success_message=_("Driver information updated."),
            ),
        )
        refresh_row.add_suffix(refresh_button)
        actions.add(refresh_row)

        install_row = Adw.ActionRow(
            title=_("Install Recommended Drivers"),
            subtitle=_(
                "AnduinOS will update software sources and install the drivers "
                "recommended for this hardware."
            ),
        )
        install_icon = Gtk.Image.new_from_icon_name("system-run-symbolic")
        install_icon.set_pixel_size(20)
        install_row.add_prefix(install_icon)
        if secure_boot.ready:
            install_button = Gtk.Button(
                label=_("Apply Changes"), valign=Gtk.Align.CENTER
            )
            if missing or updates:
                install_button.add_css_class("suggested-action")
            install_button.connect(
                "clicked", self._confirm_recommended_install
            )
        else:
            install_button = Gtk.Button(
                label=_("Secure Boot"), valign=Gtk.Align.CENTER
            )
            install_button.connect(
                "clicked", lambda _button: self._select_page("secure-boot")
            )
        install_row.add_suffix(install_button)
        actions.add(install_row)
        content.append(actions)

        return scroll

    def _overview_card(
        self,
        icon_name: str,
        title: str,
        state: str,
        subtitle: str,
        state_class: str,
        target: str | None,
    ) -> Gtk.Widget:
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        content.set_hexpand(True)
        content.set_halign(Gtk.Align.FILL)
        content.set_margin_start(16)
        content.set_margin_end(16)
        content.set_margin_top(14)
        content.set_margin_bottom(14)
        content.set_size_request(280, -1)
        icon_tray = Gtk.Box(halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
        icon_tray.set_hexpand(False)
        icon_tray.set_vexpand(False)
        icon_tray.set_size_request(38, 38)
        icon_tray.add_css_class("dc-icon-tray")
        if state_class in {"success-pill", "in-use-pill"}:
            icon_tray.add_css_class("tone-success")
        elif state_class in {"warning-pill", "pro-pill"}:
            icon_tray.add_css_class("tone-warning")
        elif state_class == "installed-pill":
            icon_tray.add_css_class("tone-neutral")
        icon = _symbolic_image(icon_name, 16)
        icon.set_margin_start(11)
        icon.set_margin_end(11)
        icon.set_margin_top(11)
        icon.set_margin_bottom(11)
        icon.set_halign(Gtk.Align.CENTER)
        icon.set_valign(Gtk.Align.CENTER)
        icon_tray.append(icon)
        content.append(icon_tray)

        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        labels.set_hexpand(True)
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        heading = Gtk.Label(label=title, xalign=0, wrap=True)
        heading.add_css_class("heading")
        heading.set_hexpand(True)
        title_row.append(heading)
        title_row.append(_pill(state, state_class))
        labels.append(title_row)
        detail = Gtk.Label(label=subtitle, xalign=0, wrap=True)
        detail.add_css_class("caption")
        detail.add_css_class("dim-label")
        labels.append(detail)
        content.append(labels)

        if target:
            arrow = Gtk.Image.new_from_icon_name("go-next-symbolic")
            arrow.add_css_class("dim-label")
            content.append(arrow)
            card = Gtk.Button(has_frame=False)
            card.add_css_class("card")
            card.add_css_class("overview-card")
            card.set_hexpand(True)
            card.set_child(content)
            card.connect("clicked", lambda _button: self._select_page(target))
            return card

        card = Gtk.Box()
        card.add_css_class("card")
        card.set_hexpand(True)
        card.append(content)
        return card

    def _firmware_page(self, state: FirmwareSnapshot) -> Gtk.Widget:
        page, content = self._page_shell(
            _("Device Firmware"),
            _(
                "Keep system firmware and supported hardware up to date through "
                "the Linux Vendor Firmware Service."
            ),
            "firmware.svg",
        )
        self._firmware_progress = None
        self._firmware_progress_label = None
        self._firmware_request_label = None

        if state.error:
            content.append(
                self._warning_banner(
                    _("Firmware operation failed: ") + state.error,
                    _("Check Again"),
                    self._firmware_manager.check_updates,
                )
            )

        if state.busy or state.loading:
            progress_group = Adw.PreferencesGroup(title=_("Firmware operation"))
            progress_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=8,
            )
            progress_box.set_margin_top(12)
            progress_box.set_margin_bottom(12)
            progress_box.set_margin_start(12)
            progress_box.set_margin_end(12)
            self._firmware_progress_label = Gtk.Label(
                label=_("Checking for updates…"), xalign=0
            )
            self._firmware_progress = Gtk.ProgressBar(show_text=True)
            self._firmware_request_label = Gtk.Label(
                xalign=0, wrap=True, visible=False
            )
            self._firmware_request_label.add_css_class("warning")
            progress_box.append(self._firmware_progress_label)
            progress_box.append(self._firmware_progress)
            progress_box.append(self._firmware_request_label)
            progress_row = Adw.PreferencesRow()
            progress_row.set_child(progress_box)
            progress_group.add(progress_row)
            content.append(progress_group)

        overview = Adw.PreferencesGroup(title=_("System status"))
        service_row = Adw.ActionRow(
            title=_("Firmware service"),
            subtitle=(
                f'fwupd {state.daemon_version}'
                if state.connected and state.daemon_version
                else _("Not available")
            ),
        )
        service_row.add_suffix(
            _status_icon(
                "object-select-symbolic" if state.connected else "dialog-warning-symbolic",
                "success" if state.connected else "warning",
            )
        )
        overview.add(service_row)

        checked = (
            time.strftime("%Y-%m-%d %H:%M", time.localtime(state.last_refresh))
            if state.last_refresh
            else _("Not refreshed in this session")
        )
        checked_row = Adw.ActionRow(
            title=_("Firmware metadata"), subtitle=checked
        )
        checked_row.add_suffix(
            _status_icon("dialog-information-symbolic", "dim-label")
        )
        overview.add(checked_row)

        device_count = len(state.devices)
        devices_row = Adw.ActionRow(
            title=_("Supported devices"),
            subtitle=gettext.ngettext(
                "%d device detected", "%d devices detected", device_count
            ) % device_count,
        )
        devices_row.add_suffix(
            _status_icon("dialog-information-symbolic", "dim-label")
        )
        overview.add(devices_row)

        update_count = len(state.updates)
        updates_row = Adw.ActionRow(
            title=_("Available firmware updates"),
            subtitle=gettext.ngettext(
                "%d update available", "%d updates available", update_count
            ) % update_count,
        )
        updates_row.add_suffix(
            _pill(
                _("Update available") if update_count else _("Ready"),
                "recommended-pill" if update_count else "success-pill",
            )
        )
        overview.add(updates_row)
        content.append(overview)

        actions = Adw.PreferencesGroup(title=_("Firmware actions"))
        refresh_row = Adw.ActionRow(
            title=_("Refresh Firmware Metadata"),
            subtitle=_("Download the latest metadata from enabled firmware sources."),
        )
        refresh_button = Gtk.Button(
            label=_("Refresh"), valign=Gtk.Align.CENTER
        )
        refresh_button.set_sensitive(state.connected and not state.busy)
        refresh_button.connect(
            "clicked", lambda _button: self._firmware_manager.refresh_metadata()
        )
        refresh_row.add_suffix(refresh_button)
        actions.add(refresh_row)

        check_row = Adw.ActionRow(
            title=_("Check for Firmware Updates"),
            subtitle=_("Compare connected devices with the available metadata."),
        )
        check_button = Gtk.Button(
            label=_("Check Again"), valign=Gtk.Align.CENTER
        )
        check_button.set_sensitive(state.connected and not state.busy)
        check_button.connect(
            "clicked", lambda _button: self._firmware_manager.check_updates()
        )
        check_row.add_suffix(check_button)
        actions.add(check_row)

        if update_count:
            update_all_row = Adw.ActionRow(
                title=_("Update All Firmware"),
                subtitle=gettext.ngettext(
                    "Install %d available update.",
                    "Install all %d available updates.",
                    update_count,
                ) % update_count,
            )
            update_all_button = Gtk.Button(
                label=_("Update All"), valign=Gtk.Align.CENTER
            )
            update_all_button.add_css_class("suggested-action")
            update_all_button.set_sensitive(not state.busy)
            update_all_button.connect(
                "clicked",
                lambda _button: self._confirm_firmware_update(
                    [device.device_id for device in state.updates]
                ),
            )
            update_all_row.add_suffix(update_all_button)
            actions.add(update_all_row)
        content.append(actions)

        devices = Adw.PreferencesGroup(
            title=_("Firmware Devices"),
            description=_(
                "Expand a device to inspect installed and available firmware versions."
            ),
        )
        if state.devices:
            for device in state.devices:
                devices.add(self._firmware_device_row(device, state.busy))
        else:
            devices.add(
                Adw.ActionRow(
                    title=_("No supported firmware devices"),
                    subtitle=_("The firmware service did not report any manageable devices."),
                )
            )
        content.append(devices)

        history = Adw.PreferencesGroup(
            title=_("Firmware Update History"),
            description=_("Results reported by the fwupd service."),
        )
        if state.history:
            for entry in state.history[:20]:
                state_text, state_class = self._firmware_history_state(entry.state)
                timestamp = (
                    time.strftime("%Y-%m-%d %H:%M", time.localtime(entry.timestamp))
                    if entry.timestamp
                    else _("Unknown time")
                )
                details = [timestamp]
                if entry.version:
                    details.append(f'{_("Installed")}: {entry.version}')
                if entry.error:
                    details.append(entry.error)
                row = Adw.ActionRow(
                    title=entry.name or _("Firmware device"),
                    subtitle=" · ".join(details),
                )
                row.add_suffix(_pill(state_text, state_class))
                history.add(row)
        else:
            history.add(
                Adw.ActionRow(
                    title=_("No firmware update history"),
                    subtitle=_("Completed firmware operations will appear here."),
                )
            )
        content.append(history)
        return page

    def _firmware_device_row(
        self, device: FirmwareDevice, busy: bool
    ) -> Adw.ExpanderRow:
        subtitle_parts = []
        if device.vendor:
            subtitle_parts.append(device.vendor)
        subtitle_parts.append(
            f'{_("Installed")}: {device.version or _("Unknown")}'
        )
        row = Adw.ExpanderRow(
            title=device.name or _("Firmware device"),
            subtitle=" · ".join(subtitle_parts),
        )
        icon = Gtk.Image.new_from_icon_name("application-x-firmware-symbolic")
        icon.set_pixel_size(24)
        row.add_prefix(icon)

        current = Adw.ActionRow(
            title=_("Current version"),
            subtitle=device.version or _("Unknown"),
        )
        row.add_row(current)

        if device.release:
            row.add_suffix(_pill(_("Update available"), "recommended-pill"))
            update_button = Gtk.Button(label=_("Update"), valign=Gtk.Align.CENTER)
            update_button.add_css_class("suggested-action")
            update_button.set_sensitive(not busy)
            update_button.connect(
                "clicked",
                lambda _button: self._confirm_firmware_update([device.device_id]),
            )
            row.add_suffix(update_button)
            available = Adw.ActionRow(
                title=_("Available version"),
                subtitle=device.release.version or _("Unknown"),
            )
            row.add_row(available)
            urgency_names = {
                1: _("Low"),
                2: _("Medium"),
                3: _("High"),
                4: _("Critical"),
            }
            urgency = Adw.ActionRow(
                title=_("Update urgency"),
                subtitle=urgency_names.get(device.release.urgency, _("Unknown")),
            )
            row.add_row(urgency)
            release_notes = []
            for notes in (device.release.summary, device.release.description):
                if notes and notes not in release_notes:
                    release_notes.append(notes)
            for notes in release_notes:
                row.add_row(
                    Adw.ActionRow(
                        title=_("Release notes"), subtitle=notes
                    )
                )
        elif device.update_error:
            row.add_suffix(_pill(_("Needs attention"), "warning-pill"))
            row.add_row(
                Adw.ActionRow(
                    title=_("Firmware status"), subtitle=device.update_error
                )
            )
        else:
            row.add_suffix(_pill(_("Up to date"), "success-pill"))

        requirements = []
        if device.require_ac:
            requirements.append(_("Connect the computer to AC power"))
        if device.needs_shutdown:
            requirements.append(_("Shutdown required after installation"))
        elif device.needs_reboot:
            requirements.append(_("Restart required after installation"))
        if requirements:
            row.add_row(
                Adw.ActionRow(
                    title=_("Installation requirements"),
                    subtitle=" · ".join(requirements),
                )
            )
        return row

    @staticmethod
    def _firmware_history_state(state: int) -> tuple[str, str]:
        return {
            1: (_("Pending"), "installed-pill"),
            2: (_("Success"), "success-pill"),
            3: (_("Failed"), "warning-pill"),
            4: (_("Reboot Required"), "warning-pill"),
            5: (_("Failed"), "warning-pill"),
        }.get(state, (_("Unknown"), "installed-pill"))

    def _confirm_firmware_update(self, device_ids: list[str]) -> None:
        selected = [
            device
            for device in self._firmware_manager.snapshot.updates
            if device.device_id in device_ids
        ]
        if not selected:
            return
        if len(selected) == 1:
            device = selected[0]
            body = _(
                "Install firmware for %(device)s from %(current)s to %(available)s?"
            ) % {
                "device": device.name or _("Firmware device"),
                "current": device.version or _("Unknown"),
                "available": device.release.version if device.release else _("Unknown"),
            }
        else:
            body = gettext.ngettext(
                "Install %d available firmware update?",
                "Install all %d available firmware updates?",
                len(selected),
            ) % len(selected)
        requirements = []
        if any(device.require_ac for device in selected):
            requirements.append(_("Keep the computer connected to AC power."))
        if any(device.affects_fde for device in selected):
            requirements.append(
                _(
                    "This update may invalidate full-disk encryption secrets. Make "
                    "sure you have the volume recovery key before continuing."
                )
            )
        if any(device.needs_reboot or device.needs_shutdown for device in selected):
            requirements.append(_("A restart may be required to finish installation."))
        requirements.append(_("Do not disconnect devices or turn off the computer."))
        body = body + "\n\n" + "\n".join(requirements)
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=_("Install Firmware Update"),
            body=body,
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("update", _("Update"))
        dialog.set_close_response("cancel")
        dialog.set_default_response("update")
        dialog.set_response_appearance("update", Adw.ResponseAppearance.SUGGESTED)
        dialog.connect(
            "response",
            lambda _dialog, response: self._firmware_manager.install(device_ids)
            if response == "update"
            else None,
        )
        dialog.present()

    @staticmethod
    def _driver_version_summary(option) -> str:
        details = [option.package]
        if option.installed_version:
            details.append(f'{_("Installed")}: {option.installed_version}')
        if option.candidate_version:
            details.append(f'{_("Available")}: {option.candidate_version}')
        return " · ".join(details)

    def _confirm_driver_update(self, button, option) -> None:
        from .driver_update import preview
        button.set_sensitive(False)
        def worker():
            try:
                transaction = preview(option.package)
            except Exception as error:
                GLib.idle_add(self._update_preview_done, button, None, str(error))
            else:
                GLib.idle_add(self._update_preview_done, button, transaction, None)
        threading.Thread(target=worker, daemon=True).start()

    def _update_preview_done(self, button, transaction, error):
        button.set_sensitive(True)
        if error:
            self._action_error(error)
            return GLib.SOURCE_REMOVE
        import json
        removed = [c for c in transaction['changes'] if c['after'] is None]
        dialog = Adw.MessageDialog(
            transient_for=self, heading=_("Update"),
            body=transaction['package'] + '\n' + transaction['before'] + ' → ' + transaction['after'],
        )
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        if removed:
            warning = Gtk.Label(label=_("Packages marked − will be removed. Older kernels may lose NVIDIA graphics support. Restart after updating."), wrap=True, xalign=0)
            warning.add_css_class('warning')
            warning.set_max_width_chars(65)
            content.append(warning)
        details = Gtk.TextView(editable=False, cursor_visible=False,
                               monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        lines = []
        for change in sorted(transaction['changes'], key=lambda c: (c['after'] is not None, c['package'])):
            symbol = '−' if change['after'] is None else '+' if change['before'] is None else '↑'
            lines.append(f"{symbol} {change['package']}\n    {change['before'] or '—'} → {change['after'] or '—'}")
        details.get_buffer().set_text('\n\n'.join(lines))
        scroll = _scrolled_window(min_content_height=260, max_content_height=360,
                                  propagate_natural_height=True)
        scroll.set_size_request(620, -1)
        scroll.set_child(details)
        content.append(scroll)
        dialog.set_extra_child(content)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("update", _("Update"))
        dialog.set_close_response("cancel")
        dialog.set_default_response("cancel")
        dialog.set_response_appearance("update", Adw.ResponseAppearance.DESTRUCTIVE if removed else Adw.ResponseAppearance.SUGGESTED)
        dialog.connect("response", lambda _dialog, response: self._run_action(
            button, ["update", transaction['package']], stdin=json.dumps(transaction),
            success_message=_("Restart required after installation"),
        ) if response == "update" else None)
        dialog.present()
        return GLib.SOURCE_REMOVE

    def _confirm_recommended_install(self, button: Gtk.Button) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=_("Apply Changes"),
            body=_(
                "AnduinOS will update software sources and install the drivers "
                "recommended for this hardware."
            ),
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("install", _("Apply"))
        dialog.set_close_response("cancel")
        dialog.set_default_response("install")
        dialog.set_response_appearance("install", Adw.ResponseAppearance.SUGGESTED)
        dialog.connect(
            "response",
            lambda _dialog, response: self._run_action(
                button,
                ["install-recommended"],
                success_output_marker="+ ubuntu-drivers install",
            ) if response == "install" else None,
        )
        dialog.present()

    def _single_driver_page(
        self, device: HardwareDevice, secure_boot: SecureBootState
    ) -> Gtk.Widget:
        """Clean state-card page for single-package non-NVIDIA and DMI OEM devices."""
        scroll, content = self._page_shell(
            device.title,
            _("Additional hardware driver detected for this device."),
            None,
        )
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        scroll.set_vexpand(True)
        page.append(scroll)

        any_installed = any(option.installed for option in device.options)
        any_needs_sb = any(
            option.requires_secure_boot and not (option.free and option.builtin)
            for option in device.options
        )
        row_handles_sb = (
            device.device_kind is not DeviceKind.SYSTEM
            and any_installed
            and device.active_driver_healthy is False
            and any_needs_sb
            and not secure_boot.ready
        )

        if any_needs_sb and not secure_boot.ready and not row_handles_sb:
            content.append(
                self._warning_banner(
                    _(
                        "Secure Boot status or trust must be resolved before installing a third-party driver."
                    ),
                    _("Secure Boot"),
                    lambda: self._select_page("secure-boot"),
                )
            )
        elif device.restart_required:
            content.append(
                Adw.Banner(title=_("Restart required after installation"), revealed=True)
            )

        group = Adw.PreferencesGroup(title=_("Driver status"))
        content.append(group)

        multi_package = len(device.options) > 1
        for option in device.options:
            needs_sb = option.requires_secure_boot and not (option.free and option.builtin)
            sb_ok = (not needs_sb) or secure_boot.ready
            traits = [_("open source") if option.free else _("proprietary")]
            if option.installed_version:
                traits.append(option.installed_version)

            row_title = option.package if multi_package else _("Driver package")
            prefix = "" if multi_package else f"{option.package} · "

            if option.installed and option.update_available:
                self._add_state_row(
                    group,
                    row_title,
                    f"{prefix}{self._driver_version_summary(option)}",
                    True,
                    _("Update") if sb_ok else None,
                    (lambda btn, opt=option: self._confirm_driver_update(btn, opt)) if sb_ok else None,
                )
            elif option.active and device.active_driver_healthy is not False:
                self._add_state_row(
                    group,
                    row_title,
                    f"{prefix}{' · '.join(traits)} · {_('In use')}",
                    True,
                )
            elif not option.installed:
                self._add_state_row(
                    group,
                    row_title,
                    f"{prefix}{' · '.join(traits)} · {_('Not installed')}",
                    None,
                    _("Install Driver") if sb_ok else None,
                    (
                        lambda btn, pkg=option.package: self._run_action(
                            btn, ["install", pkg]
                        )
                    )
                    if sb_ok
                    else None,
                )
            else:
                self._add_state_row(
                    group,
                    row_title,
                    f"{prefix}{' · '.join(traits)} · {_('Installed')}",
                    True,
                )

        if device.device_kind is not DeviceKind.SYSTEM:
            primary_option = device.options[0]
            primary_needs_sb = primary_option.requires_secure_boot and not (
                primary_option.free and primary_option.builtin
            )
            if any_installed and device.active_driver_healthy is False:
                error_detail = self._localized_nvidia_error(device)
                drv_subtitle = (
                    f"{device.active_driver} · {error_detail}"
                    if device.active_driver
                    else error_detail
                )
                if primary_needs_sb and not secure_boot.ready:
                    action_label = _("Secure Boot")
                    action = lambda _btn: self._select_page("secure-boot")
                else:
                    action_label = _("Repair & Reinstall")
                    action = lambda btn, pkg=primary_option.package: self._run_action(
                        btn,
                        ["install", pkg],
                        success_message=_("Restart required after installation"),
                    )
                self._add_state_row(
                    group, _("Kernel module"), drv_subtitle, False, action_label, action
                )
            elif not device.driver_state_known:
                self._add_state_row(
                    group,
                    _("Kernel module"),
                    _("Not detected"),
                    None,
                    _("Scan again"),
                    lambda _btn: self.refresh(),
                )
            else:
                self._add_state_row(
                    group,
                    _("Kernel module"),
                    device.active_driver or _("Not detected"),
                    True if device.active_driver else None,
                )

        return page

    def _graphics_page(self, device: HardwareDevice, secure_boot: SecureBootState) -> Gtk.Widget:
        scroll, content = self._page_shell(
            device.title,
            _("Choose the driver used by this device. The recommended option is matched to your hardware."),
            "nvidia.svg" if device.is_nvidia else None,
        )
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        scroll.set_vexpand(True)
        page.append(scroll)
        group = Adw.PreferencesGroup(title=_("Available drivers"))
        content.append(group)
        sw_render = getattr(self._graphics_scan, "software_rendering", None)
        if (
            device.device_kind is DeviceKind.GRAPHICS
            and isinstance(sw_render, SoftwareRenderingState)
            and sw_render.active
        ):
            sw_banner = Adw.Banner(
                title=(
                    _(
                        "This computer is currently using software rendering (%(renderer)s). "
                        "Install a graphics driver for hardware acceleration."
                    )
                    % {"renderer": sw_render.renderer or "llvmpipe"}
                )
            )
            sw_banner.set_revealed(True)
            content.append(sw_banner)
        needs_secure_boot = (
            not device.options
            or any(
                option.requires_secure_boot and not (option.free and option.builtin)
                for option in device.options
            )
        )
        if needs_secure_boot and not secure_boot.ready and device.nvidia_load_issue not in {
            "secure-boot-blocked",
            "secure-boot-pending",
        }:
            warning = self._warning_banner(
                _(
                    "Secure Boot status or trust must be resolved before installing a third-party driver."
                ),
                _("Secure Boot"),
                lambda: self._select_page("secure-boot"),
            )
            content.append(warning)
        selection: dict[str, str | None] = {"package": None}
        active_package = next(
            (option.package for option in device.options if option.active), None
        )
        open_source_option = next(
            (option for option in device.options if option.free and option.builtin),
            None,
        )
        installed_nvidia = [
            option.package
            for option in device.options
            if option.installed and option.package.startswith("nvidia-driver-")
        ]
        recommended_nvidia = next(
            (
                option.package
                for option in device.options
                if option.recommended and option.package.startswith("nvidia-driver-")
            ),
            None,
        )
        repairable_nvidia = (
            active_package
            if active_package and active_package.startswith("nvidia-driver-")
            else installed_nvidia[0]
            if len(installed_nvidia) == 1
            else recommended_nvidia
            if not installed_nvidia and device.nvidia_module_available is False
            else None
        )
        button = Gtk.Button(label=_("Apply Changes"))
        button.add_css_class("suggested-action")
        button.set_sensitive(False)
        if button.get_child() and isinstance(button.get_child(), Gtk.Label):
            button.get_child().set_wrap(True)

        first_check: Gtk.CheckButton | None = None

        def build_row(option) -> Adw.ActionRow:
            nonlocal first_check
            traits = []
            traits.append(_("open source") if option.free else _("proprietary"))
            if option.builtin:
                traits.append(_("built in"))
            row = Adw.ActionRow(title=option.package, subtitle=" · ".join(traits))
            if option.installed and option.update_available:
                row.set_subtitle(self._driver_version_summary(option))
                update = Gtk.Button(label=_("Update"), valign=Gtk.Align.CENTER)
                update.set_sensitive(secure_boot.ready)
                update.connect("clicked", lambda btn: self._confirm_driver_update(btn, option))
                row.add_suffix(update)
            check = Gtk.CheckButton()
            if first_check:
                check.set_group(first_check)
            else:
                first_check = check
            check.connect(
                "toggled",
                self._driver_selected,
                selection,
                option.package,
                active_package,
                secure_boot.ready,
                button,
                (option.free and option.builtin) or not option.requires_secure_boot,
            )
            if option.active or (
                active_package is None
                and selection["package"] is None
                and option.recommended
            ):
                check.set_active(True)
            row.add_prefix(check)
            if option.active:
                row.add_suffix(_pill(_("In use"), "in-use-pill"))
            else:
                if option.installed:
                    row.add_suffix(_pill(_("Installed"), "installed-pill"))
                if option.recommended:
                    row.add_suffix(_pill(_("Recommended"), "recommended-pill"))
            return row

        primary = [
            option for option in device.options
            if option.installed or option.recommended or option.builtin
        ]
        if not primary or len(device.options) <= 2:
            primary = list(device.options)
        advanced = [option for option in device.options if option not in primary]
        primary.sort(
            key=lambda option: (
                not option.active,
                not option.installed,
                not option.recommended,
                option.package,
            )
        )
        advanced.sort(key=lambda option: option.package, reverse=True)
        for option in primary:
            group.add(build_row(option))

        if not device.driver_state_known:
            warning = self._warning_banner(
                f'{_("Kernel module")}: {_("Not detected")}',
                _("Scan again"),
                self.refresh,
            )
            content.append(warning)
        elif device.restart_required:
            content.append(Adw.Banner(title=_("Restart required after installation"), revealed=True))
        elif (
            device.active_driver
            and device.active_driver.lower().replace("_", "-").startswith("nvidia")
            and device.active_driver_healthy is False
        ):
            warning = self._warning_banner(
                f'{_("Kernel module")}: nvidia · '
                f'{_("Driver operation failed: ")}'
                f'{device.active_driver_error or "nvidia-smi"}',
                _("Repair & Reinstall") if active_package else _("Apply Changes"),
                (
                    lambda: self._run_action(
                        button, ["repair-nvidia", active_package]
                    )
                    if active_package
                    else lambda: button.emit("clicked")
                ),
            )
            content.append(warning)
        elif (
            device.active_driver_healthy is False
            and device.nvidia_load_issue == "secure-boot-pending"
        ):
            warning = self._warning_banner(
                f'{_("Kernel module")}: {_("Blocked")} · '
                f'{_("NVIDIA kernel module is waiting for Secure Boot key enrollment")}',
                _("Secure Boot"),
                lambda: self._select_page("secure-boot"),
            )
            content.append(warning)
        elif (
            device.active_driver_healthy is False
            and device.nvidia_load_issue == "secure-boot-blocked"
        ):
            warning = self._warning_banner(
                f'{_("Kernel module")}: {_("Blocked")} · '
                f'{_("NVIDIA kernel module is blocked by Secure Boot")}',
                _("Secure Boot"),
                lambda: self._select_page("secure-boot"),
            )
            content.append(warning)
        elif (
            device.active_driver_healthy is False
            and device.nvidia_module_available is False
            and repairable_nvidia
        ):
            warning = self._warning_banner(
                f'{_("Kernel module")}: {_("Missing")} · '
                f'{device.active_driver_error or repairable_nvidia}',
                _("Repair & Reinstall"),
                lambda: self._run_action(
                    button,
                    ["repair-nvidia", repairable_nvidia],
                    success_message=_("Restart required after installation"),
                ),
            )
            content.append(warning)
        elif (
            device.active_driver_healthy is False
            and device.nvidia_load_issue == "unbound-driver"
            and (repairable_nvidia or open_source_option)
        ):
            if repairable_nvidia and secure_boot.ready:
                banner_label = _("Repair & Reinstall")
                banner_action = lambda: self._run_action(
                    button,
                    ["repair-nvidia", repairable_nvidia],
                    success_message=_("Restart required after installation"),
                )
            elif open_source_option:
                banner_label = _("Switch to Open Source")
                banner_action = lambda pkg=open_source_option.package: self._run_action(
                    button,
                    ["install", pkg],
                    success_message=_("Restart required after installation"),
                )
            else:
                banner_label = _("Repair & Reinstall")
                banner_action = lambda: self._run_action(
                    button,
                    ["repair-nvidia", repairable_nvidia],
                    success_message=_("Restart required after installation"),
                )
            warning = self._warning_banner(
                f'{_("Kernel module")}: {_("Not loaded")} · '
                f'{_("NVIDIA driver is installed, but no kernel driver is bound to this device")}',
                banner_label,
                banner_action,
            )
            content.append(warning)
        elif active_package is None and (
            any(option.installed for option in device.options)
            or device.active_driver_healthy is False
        ):
            warning = self._warning_banner(
                f'{_("Kernel module")}: {device.active_driver or _("Not detected")}',
                _("Apply Changes"),
                lambda: button.emit("clicked") if button.get_sensitive() else None,
            )
            content.append(warning)

        if advanced:
            advanced_group = Adw.PreferencesGroup()
            advanced_row = Adw.ExpanderRow(
                title=_("Advanced driver versions"),
                subtitle=_("Older, newer, and server-oriented packages"),
            )
            for option in advanced:
                advanced_row.add_row(build_row(option))
            advanced_group.add(advanced_row)
            content.append(advanced_group)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        footer.add_css_class("driver-footer")
        footer.set_halign(Gtk.Align.FILL)
        footer.set_margin_top(0)
        footer.set_margin_bottom(0)
        footer.set_margin_start(0)
        footer.set_margin_end(0)
        footer.set_size_request(-1, 68)
        footer_content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        footer_content.set_hexpand(True)
        footer_content.set_halign(Gtk.Align.FILL)
        footer_content.set_valign(Gtk.Align.CENTER)
        footer_content.set_margin_start(24)
        footer_content.set_margin_end(24)
        status = Gtk.Label(
            label=_("Select another driver to apply changes."),
            xalign=0,
            wrap=True,
            ellipsize=Pango.EllipsizeMode.END,
        )
        status.add_css_class("dim-label")
        status.set_hexpand(True)
        footer_content.append(status)
        footer_content.append(button)
        footer.append(footer_content)
        page.append(footer)

        button.connect(
            "clicked",
            lambda btn: self._run_action(
                btn,
                ["install", selection["package"]]
                if selection["package"] else [],
                success_message=(
                    _("Restart required after installation")
                    if open_source_option
                    and selection["package"] == open_source_option.package
                    else None
                ),
            ),
        )
        return page

    def _driver_selected(
        self,
        radio: Gtk.CheckButton,
        selection: dict[str, str | None],
        package: str,
        active_package: str | None,
        secure_boot_ready: bool,
        apply_button: Gtk.Button,
        allow_without_secure_boot: bool = False,
    ) -> None:
        if radio.get_active():
            selection["package"] = package
            apply_button.set_sensitive(
                (secure_boot_ready or allow_without_secure_boot)
                and package != active_package
            )
        elif selection["package"] == package:
            selection["package"] = None
            apply_button.set_sensitive(False)

    def _xbox_page(self, state: XboxState, secure_boot: SecureBootState) -> Gtk.Widget:
        page, content = self._page_shell(
            _("Xbox Controller Support"),
            _("xpadneo improves Bluetooth mapping, rumble, battery reporting and compatibility for modern Xbox controllers."),
            "input-gaming.svg",
        )
        group = Adw.PreferencesGroup(title=_("Driver status"))
        content.append(group)
        self._add_state_row(
            group,
            _("Driver package"),
            _("Installed") if state.installed else _("Not installed"),
            state.installed,
            _("Install Driver") if not state.installed else None,
            (lambda button: self._run_action(button, ["install-xbox"]))
            if not state.installed else None,
        )
        if not secure_boot.enforcement_inactive:
            signature_good: bool | None = True
            signature_text = _("Trusted")
            signature_action = None
            signature_action_label = None
            if state.status in {
                XboxStatus.NOT_INSTALLED,
                XboxStatus.MODULE_MISSING,
            }:
                signature_good = None
                signature_text = _("Not detected")
            elif state.status is XboxStatus.SECURE_BOOT_UNKNOWN:
                signature_good = False
                signature_text = _("Secure Boot state could not be determined")
                signature_action_label = _("Secure Boot")
                signature_action = lambda _button: self._select_page("secure-boot")
            elif state.status is XboxStatus.ENROLLMENT_PENDING:
                signature_good = False
                signature_text = _("Pending enrollment in blue screen (MOKManager)")
                signature_action_label = _("Secure Boot")
                signature_action = lambda _button: self._select_page("secure-boot")
            elif state.status is XboxStatus.TRUST_SETUP_REQUIRED:
                signature_good = False
                signature_text = _("Certificate is not trusted by motherboard")
                signature_action_label = _("Secure Boot")
                signature_action = lambda _button: self._select_page("secure-boot")
            elif state.status is XboxStatus.SIGNATURE_MISMATCH:
                signature_good = False
                signature_text = _("Some DKMS modules need to be re-signed")
                if secure_boot.configuration_present:
                    signature_action_label = _("Repair & Reinstall")
                    signature_action = lambda button: self._run_action(
                        button, ["repair-xbox"]
                    )
                else:
                    signature_action_label = _("Secure Boot")
                    signature_action = lambda _button: self._select_page("secure-boot")
            self._add_state_row(
                group,
                _("Module signature"),
                signature_text,
                signature_good,
                signature_action_label,
                signature_action,
            )

        if state.status is XboxStatus.MODULE_MISSING:
            module_text = _("Missing")
            module_good: bool | None = False
            module_action_label = _("Repair & Reinstall")
            module_action = lambda button: self._run_action(
                button, ["repair-xbox"]
            )
        elif state.status is XboxStatus.LOAD_STATE_UNKNOWN:
            module_text = _("Not detected")
            module_good = False
            module_action_label = _("Scan again")
            module_action = lambda _button: self.refresh()
        elif state.status is XboxStatus.LOADED:
            module_text = _("Loaded")
            module_good = True
            module_action_label = None
            module_action = None
        elif state.module_available:
            module_text = _("Standing by")
            module_good = (
                None
                if state.status in {
                    XboxStatus.SECURE_BOOT_UNKNOWN,
                    XboxStatus.ENROLLMENT_PENDING,
                    XboxStatus.TRUST_SETUP_REQUIRED,
                    XboxStatus.SIGNATURE_MISMATCH,
                }
                else True
            )
            module_action_label = None
            module_action = None
        else:
            module_text = _("Not installed")
            module_good = None
            module_action_label = None
            module_action = None
        self._add_state_row(
            group,
            _("Kernel module"),
            module_text,
            module_good,
            module_action_label,
            module_action,
        )
        rules_group = Adw.PreferencesGroup(
            title=_("Universal controller permissions"),
            description=_(
                "udev rules (steam-devices) for PlayStation, Nintendo Switch, "
                "Valve, VR, and Flatpak Steam controllers. No kernel module "
                "or Secure Boot signing is required."
            ),
        )
        content.append(rules_group)
        self._add_state_row(
            rules_group,
            _("Controller udev rules"),
            _("Installed") if state.controller_rules_installed else _("Not installed"),
            state.controller_rules_installed,
            _("Install Rules") if not state.controller_rules_installed else None,
            (lambda button: self._run_action(button, ["install-controller-rules"]))
            if not state.controller_rules_installed else None,
        )
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10, halign=Gtk.Align.END)
        bluetooth = Gtk.Button(label=_("Bluetooth Settings"))
        bluetooth.connect("clicked", lambda _b: subprocess.Popen(["gnome-control-center", "bluetooth"]))
        actions.append(bluetooth)
        content.append(actions)
        return page

    def _audio_page(self, state: AudioState) -> Gtk.Widget:
        page, content = self._page_shell(
            _("Audio Support"),
            _("AnduinOS provides Intel SOF firmware and ALSA UCM profiles for reliable audio initialization and routing."),
            "audio.svg",
        )
        packages = Adw.PreferencesGroup(title=_("Support packages"))
        content.append(packages)
        audio_action = (
            ["install-audio"]
            if not state.packages_installed
            else ["repair-audio"]
        )
        audio_action_label = (
            _("Install Audio Support")
            if not state.packages_installed
            else _("Repair & Reinstall")
        )

        def repair_audio(button: Gtk.Button) -> None:
            self._run_action(button, audio_action)

        self._add_state_row(
            packages,
            _("Intel SOF firmware"),
            state.sof_package.version if state.sof_package.installed else _("Not installed"),
            state.sof_package.installed,
            audio_action_label if not state.sof_package.installed else None,
            repair_audio if not state.sof_package.installed else None,
        )
        self._add_state_row(
            packages,
            _("ALSA UCM profiles"),
            state.ucm_package.version if state.ucm_package.installed else _("Not installed"),
            state.ucm_package.installed,
            audio_action_label if not state.ucm_package.installed else None,
            repair_audio if not state.ucm_package.installed else None,
        )

        runtime = Adw.PreferencesGroup(title=_("Runtime status"))
        content.append(runtime)
        self._add_state_row(
            runtime,
            _("SOF firmware files"),
            _("Available") if state.firmware_present else _("Missing"),
            state.firmware_present,
            _("Repair & Reinstall") if not state.firmware_present else None,
            repair_audio if not state.firmware_present else None,
        )
        self._add_state_row(
            runtime,
            _("UCM configuration files"),
            _("Available") if state.ucm_profiles_present else _("Missing"),
            state.ucm_profiles_present,
            _("Repair & Reinstall") if not state.ucm_profiles_present else None,
            repair_audio if not state.ucm_profiles_present else None,
        )
        self._add_state_row(
            runtime,
            _("SOF kernel modules"),
            ", ".join(state.sof_modules) if state.sof_modules else _("Not currently loaded"),
            True if state.sof_modules else None,
        )
        self._add_state_row(
            runtime,
            _("Active audio drivers"),
            ", ".join(state.active_drivers) if state.active_drivers else _("Not detected"),
            True if state.active_drivers else None,
        )

        return page

    def _printing_page(self, state: PrintingState) -> Gtk.Widget:
        page, content = self._page_shell(
            _("Printing Support"),
            _("Inspect the local print service, configured queues, and the packages that provide modern and legacy printer support."),
            "printer.svg",
        )
        availability = Adw.PreferencesGroup()
        enable_printing = Adw.SwitchRow(
            title=_("Enable Printing Support"),
            subtitle=_("Allow local, network, and USB printing services to run."),
        )
        enable_printing.set_active(state.startup_enabled)
        enable_printing.connect(
            "notify::active", self._printing_switch_changed
        )
        availability.add(enable_printing)
        content.append(availability)

        if state.service_running:
            printer_actions = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=10,
                halign=Gtk.Align.END,
            )
            manage_printers = Gtk.Button(label=_("Manage Printers in System Settings"))
            manage_printers.add_css_class("suggested-action")
            if manage_printers.get_child() and isinstance(manage_printers.get_child(), Gtk.Label):
                manage_printers.get_child().set_wrap(True)
            manage_printers.connect(
                "clicked",
                lambda _button: subprocess.Popen(
                    ["gnome-control-center", "printers"]
                ),
            )
            printer_actions.append(manage_printers)
            content.append(printer_actions)

        overview = Adw.PreferencesGroup(title=_("System status"))
        content.append(overview)
        self._add_state_row(
            overview,
            _("CUPS service"),
            _("Running") if state.service_running else _("Stopped"),
            state.service_running if state.startup_enabled else None,
            _("Enable Printing Support")
            if state.startup_enabled and not state.service_running else None,
            (
                lambda button: self._run_action(
                    button, ["set-printing-enabled", "true"]
                )
            ) if state.startup_enabled and not state.service_running else None,
        )
        self._add_state_row(
            overview,
            _("Start at boot"),
            _("Enabled") if state.startup_enabled else _("Disabled"),
            True if state.startup_enabled else None,
        )
        printer_count = len(state.printers)
        printer_summary = gettext.ngettext(
            "%d configured printer",
            "%d configured printers",
            printer_count,
        ) % printer_count
        self._add_state_row(
            overview,
            _("Configured printers"),
            printer_summary,
            True if printer_count else None,
        )
        self._add_state_row(
            overview,
            _("Default printer"),
            state.default_printer or _("Not set"),
            True if state.default_printer else None,
        )
        if not state.printers:
            queue_summary = _("No configured queues")
            queue_good = None
        elif state.disabled_printers:
            paused = len(state.disabled_printers)
            queue_summary = gettext.ngettext(
                "%d queue paused", "%d queues paused", paused
            ) % paused
            queue_good = False
        else:
            queue_summary = _("All queues enabled")
            queue_good = True
        self._add_state_row(
            overview,
            _("Print queues"),
            queue_summary,
            queue_good,
            _("Apply Changes") if queue_good is False else None,
            (
                lambda button: self._run_action(
                    button,
                    ["resume-print-queues"],
                    success_message=_("Print queues resumed."),
                )
            ) if queue_good is False else None,
        )

        content.append(
            self._printing_package_group(
                _("Core printing"),
                _("Required for the local print service and command-line clients."),
                state.core_packages,
                required=True,
            )
        )
        content.append(
            self._printing_package_group(
                _("Driverless printing"),
                _("Modern IPP drivers, document filters, and capability tools."),
                state.driverless_packages,
                required=True,
            )
        )
        content.append(
            self._printing_package_group(
                _("Network discovery"),
                _("Automatic discovery of printers advertised on the local network."),
                state.discovery_packages,
                required=False,
            )
        )
        content.append(
            self._printing_package_group(
                _("Optional compatibility"),
                _("USB IPP, administrative authorization, legacy drivers, and network scanning."),
                state.optional_packages,
                required=False,
            )
        )
        return page

    def _recovery_page(
        self,
        state: RecoveryState,
        secure_boot: SecureBootState | None = None,
    ) -> Gtk.ScrolledWindow:
        page, content = self._page_shell(
            _("Recovery Environment"),
            _("Package status uses the local APT cache. Software sources are not refreshed."),
        )
        group = Adw.PreferencesGroup()
        content.append(group)
        bootloader, bootloader_reason = bootloader_status(state, secure_boot)
        if bootloader is True:
            bootloader_detail = _("Ready")
        elif bootloader is None:
            bootloader_detail = _("Unknown")
        elif bootloader_reason == "bootloader-unsupported":
            bootloader_detail = _("Not available")
        elif secure_boot is not None and secure_boot.grub is not None and secure_boot.grub.installed:
            bootloader_detail = _("Action required")
        else:
            bootloader_detail = _("Not installed")

        partition_detail = _("Unknown")
        if state.partition is True:
            partition_detail = _("Present") + " · " + state.devices[0] + " · ext4"
        elif state.partition is False:
            partition_detail = (_("Multiple recovery partitions found") if state.devices
                                else _("Recovery partition not found"))

        package_detail = _("Not installed")
        if state.package.installed:
            if state.up_to_date is True:
                package_detail = _("Up to date")
            elif state.up_to_date is False:
                package_detail = _("Update available")
            else:
                package_detail = _("Unknown")
            package_detail += " · " + (state.package.version or _("Unknown"))
            if state.up_to_date is False and state.candidate:
                package_detail += " → " + state.candidate

        for title, subtitle, good in (
            (_("AnduinOS Bootloader"), bootloader_detail, bootloader),
            (_("Recovery partition"), partition_detail, state.partition),
            (_("Recovery package"), package_detail, state.up_to_date),
            (_("GRUB menu entry"),
             _("Present") if state.grub_entry is True else (
                 _("Recovery menu entry not found") if state.grub_entry is False
                 else _("Unable to read the GRUB menu")), state.grub_entry),
        ):
            row = Adw.ActionRow(title=title, subtitle=subtitle)
            row.set_use_markup(False)
            icon_name = "object-select-symbolic" if good is True else (
                "dialog-warning-symbolic" if good is False else "dialog-information-symbolic")
            icon = Gtk.Image.new_from_icon_name(icon_name)
            icon.set_pixel_size(16)
            icon.add_css_class("success" if good is True else "warning" if good is False else "dim-label")
            indicator = Gtk.Button(child=icon, valign=Gtk.Align.CENTER,
                                   can_target=False, focusable=False,
                                   accessible_role=Gtk.AccessibleRole.IMG)
            indicator.add_css_class("flat")
            indicator.add_css_class("circular")
            row.add_suffix(indicator)
            group.add(row)
        self._append_recovery_repair(content, state, secure_boot)
        return page

    def _append_recovery_repair(
        self,
        content: Gtk.Box,
        state: RecoveryState,
        secure_boot: SecureBootState | None = None,
    ) -> None:
        action, reason = repair_step(state, secure_boot)
        if reason == "healthy":
            return
        bootloader, _bootloader_reason = bootloader_status(state, secure_boot)
        bootloader_label = _("Switch to AnduinOS Bootloader in Secure Boot")
        prepare_label = (
            _("Prepare a recovery partition manually")
            if state.preparation.get("reason") == "encrypted-root"
            else _("Shrink swap partition and create recovery partition")
        )
        install_label = _("Install or update recovery package")
        boot_label = _("Repair recovery boot menu")
        repair = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        heading = Gtk.Label(label=_("Next step:"), xalign=0)
        heading.add_css_class("heading")
        repair.append(heading)
        steps = []
        for number, complete, label in (
            (1, bootloader, bootloader_label),
            (2, state.partition, prepare_label),
            (3, state.up_to_date, install_label),
            (4, state.grub_entry, boot_label),
        ):
            if complete is not True:
                steps.append(f"{number}. {label}")
        repair.append(Gtk.Label(label="\n".join(steps), xalign=0, wrap=True))
        descriptions = {
            "bootloader-required": _("Switch to AnduinOS Bootloader in Secure Boot and finish any pending certificate enrollment or deployment first, then scan again."),
            "bootloader-unsupported": _("Unable to continue: Recovery Environment requires AnduinOS Bootloader, which cannot be switched online in the current boot mode."),
            "bootloader-unknown": _("Unable to verify Secure Boot and bootloader status. Scan again and allow the read-only inspection."),
            "no-swap": _("Unable to continue: no ordinary swap partition was found on the system disk."),
            "small-swap": _("Unable to continue: the swap partition is smaller than 512 MiB."),
            "existing-volume": _("Check the configured or duplicate recovery volumes with an administrator, then scan again."),
            "bound-volume": _("Check the configured or duplicate recovery volumes with an administrator, then scan again."),
            "interrupted": _("A previous preparation was interrupted. Ask an administrator to inspect the saved partition table and swap header before retrying."),
            "memory": _("Close memory-heavy applications and scan again. There is not enough available RAM to disable this swap safely."),
            "inspection-failed": _("Scan again and allow the read-only inspection. If checks still fail, repair the Driver Center installation and its disk utilities."),
            "missing-tools": _("Scan again and allow the read-only inspection. If checks still fail, repair the Driver Center installation and its disk utilities."),
            "package-unknown": _("No package candidate could be verified from the local APT cache. Refresh sources in your software updater, then scan again."),
            "menu-unknown": _("Scan again and allow the read-only inspection. If checks still fail, repair the Driver Center installation and its disk utilities."),
            "encrypted-root": _("Automatic recovery partition creation is not supported on an encrypted system disk. Use a recovery partition created during installation or prepare a 256 MiB AOS_RECOVERY ext4 partition manually, then scan again."),
            "unsupported-root": _("Recovery repair requires an installed AnduinOS Btrfs @root system. Start the installed system and scan again."),
        }
        if reason in {"unsupported-layout", "multiple-swaps", "swap-priority"}:
            description = _("Automatic preparation is unavailable for this disk or swap configuration. Ask an administrator to prepare a 256 MiB AOS_RECOVERY ext4 partition, then scan again.")
        else:
            description = descriptions.get(reason, "")
        if description:
            detail = Gtk.Label(label=description, xalign=0, wrap=True)
            detail.add_css_class("warning" if action is None else "dim-label")
            repair.append(detail)
        if reason == "interrupted":
            repair.append(Gtk.Label(label=state.preparation.get("backup", ""), xalign=0, wrap=True,
                                    selectable=True))
        labels = {
            "secure-boot": _("Open Secure Boot"),
            "prepare": prepare_label,
            "install": install_label,
            "boot": boot_label,
            "scan": _("Scan again"),
        }
        disabled_prepare = state.partition is False and reason in {
            "no-swap", "small-swap", "multiple-swaps", "memory", "swap-priority", "unsupported-layout",
        }
        if action or disabled_prepare:
            button = Gtk.Button(label=labels.get(action, prepare_label), halign=Gtk.Align.START)
            button.get_child().set_wrap(True)
            button.get_child().set_max_width_chars(46)
            button.set_sensitive(action is not None)
            if action:
                button.add_css_class("suggested-action")
                if action == "scan":
                    button.connect("clicked", lambda _button: self.refresh())
                elif action == "secure-boot":
                    button.connect("clicked", lambda _button: self._select_page("secure-boot"))
                else:
                    button.connect("clicked", lambda clicked: self._confirm_recovery_repair(clicked, action, state))
            repair.append(button)
        content.append(repair)

    def _confirm_recovery_repair(self, button, action: str, state: RecoveryState) -> None:
        import json
        from .computer import capacity
        arguments = {"prepare": "recovery-prepare", "install": "recovery-install", "boot": "recovery-boot"}
        if action not in arguments or getattr(self, "_operation_running", False):
            return
        request = None
        if action == "prepare":
            request = state.preparation["plan"]
            body = (
                _("System disk") + ": " + request["disk"] + "\n"
                + "swap: " + request["swap"] + " · " + capacity(request["swap_bytes"], True)
                + " → " + capacity(request["remaining_bytes"], True) + "\n"
                + _("Recovery partition") + ": " + request["new_device"] + " · 256 MiB · ext4\n\n"
                + _("Swap will be temporarily disabled. Back up your data and keep the computer powered on until this operation finishes.")
            )
        elif action == "install":
            body = _("Install or update only the recovery package using the current software lists?")
        else:
            body = _("Deploy the installed recovery image and regenerate the GRUB menu?")
        dialog = Adw.MessageDialog(transient_for=self, heading=button.get_label(), body=body)
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("apply", _("Apply"))
        dialog.set_close_response("cancel")
        dialog.set_default_response("cancel")
        dialog.set_response_appearance("apply", Adw.ResponseAppearance.DESTRUCTIVE
                                       if action == "prepare" else Adw.ResponseAppearance.SUGGESTED)
        dialog.connect("response", lambda _dialog, response: self._run_action(
            button, [arguments[action]], stdin=json.dumps(request) if request is not None else None,
            success_message=_("Recovery repair completed."),
        ) if response == "apply" else None)
        dialog.present()

    def _printing_package_group(
        self,
        title: str,
        description: str,
        packages: tuple[PackageState, ...],
        required: bool,
    ) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=title, description=description)
        for package in packages:
            self._add_state_row(
                group,
                package.name,
                package.version if package.installed else _("Not installed"),
                package.installed if required else (
                    True if package.installed else None
                ),
                _("Install Missing Packages")
                if required and not package.installed else None,
                (
                    lambda button: self._run_action(
                        button, ["install-printing-support"]
                    )
                ) if required and not package.installed else None,
            )
        return group

    def _printing_switch_changed(
        self, row: Adw.SwitchRow, _parameter
    ) -> None:
        row.set_sensitive(False)
        enabled = row.get_active()

        def worker() -> None:
            try:
                result = subprocess.run(
                    [
                        "pkexec",
                        HELPER,
                        "set-printing-enabled",
                        "true" if enabled else "false",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=1800,
                    check=False,
                )
                message = (
                    result.stdout.strip().splitlines()[-1]
                    if result.stdout.strip()
                    else result.stderr.strip()
                )
                GLib.idle_add(
                    self._printing_switch_done,
                    enabled,
                    result.returncode,
                    message,
                )
            except Exception as error:
                GLib.idle_add(
                    self._printing_switch_done, enabled, 1, str(error)
                )

        threading.Thread(target=worker, daemon=True).start()

    def _printing_switch_done(
        self, enabled: bool, code: int, message: str
    ) -> bool:
        if code == 0:
            self._toast(
                _("Printing support enabled.")
                if enabled
                else _("Printing support disabled.")
            )
        else:
            self._toast(
                _("Printing operation failed: ")
                + (message or _("unknown error"))
            )
        # Re-scan even after failure so the switch always reflects systemd,
        # rather than the optimistic state selected before authentication.
        self.refresh()
        return GLib.SOURCE_REMOVE

    def _secure_boot_page(self, state: SecureBootState, dkms: DkmsState) -> Gtk.Widget:
        initial_state_applied = False

        def secure_boot_state_changed() -> None:
            nonlocal initial_state_applied
            if not initial_state_applied:
                initial_state_applied = True
                return
            GLib.idle_add(self.refresh)

        def icon_factory(name: str) -> Gtk.Image:
            image = Gtk.Image()
            path = _resource_path(name)
            if path.is_file():
                image.set_from_file(str(path))
            else:
                image.set_from_icon_name(name)
            return image

        secure_boot_page = create_secure_boot_page(
            translate=_,
            icon_factory=icon_factory,
            state_changed=secure_boot_state_changed,
            initial_state=(state, dkms),
        )
        secure_boot_page.set_valign(Gtk.Align.START)
        secure_boot_page.set_vexpand(False)
        scroll = _scrolled_window()
        clamp = Adw.Clamp(maximum_size=900, tightening_threshold=680)
        clamp.set_child(secure_boot_page)
        scroll.set_child(clamp)
        return scroll

    def _add_state_row(
        self,
        group: Adw.PreferencesGroup,
        title: str,
        subtitle: str,
        good: bool | None,
        action_label: str | None = None,
        action: Callable[[Gtk.Button], None] | None = None,
    ) -> None:
        if good is False and (not action_label or action is None):
            raise ValueError(f"Warning row has no recovery action: {title}")
        row = Adw.ActionRow(title=title, subtitle=subtitle)
        if good is None:
            row.add_suffix(_status_icon("dialog-information-symbolic", "dim-label"))
        else:
            row.add_suffix(_status_icon("object-select-symbolic" if good else "dialog-warning-symbolic", "success" if good else "warning"))
        if action_label and action:
            button = Gtk.Button(label=action_label, valign=Gtk.Align.CENTER)
            button.add_css_class("suggested-action")
            button.connect("clicked", lambda clicked: action(clicked))
            row.add_suffix(button)
        group.add(row)

    def _warning_banner(
        self,
        title: str,
        action_label: str,
        action: Callable[[], None],
    ) -> Adw.Banner:
        if not action_label:
            raise ValueError(f"Warning banner has no recovery action: {title}")
        banner = Adw.Banner(title=title)
        banner.set_button_label(action_label)
        banner.connect("button-clicked", lambda _banner: action())
        banner.set_revealed(True)
        return banner

    def _run_action(
        self,
        button: Gtk.Button,
        arguments: list[str],
        stdin: str | None = None,
        success_message: str | None = None,
        success_output_marker: str | None = None,
        on_confirmation: Callable[[str], None] | None = None,
    ) -> None:
        self._run_update_action(button, arguments, stdin, success_message, success_output_marker, on_confirmation)

    def _run_update_action(
        self,
        button: Gtk.Button,
        arguments: list[str],
        stdin: str | None = None,
        success_message: str | None = None,
        success_output_marker: str | None = None,
        on_confirmation: Callable[[str], None] | None = None,
    ) -> None:
        if not arguments: return
        if getattr(self, '_operation_running', False):
            return
        from .operation_ui import OperationWindow
        self._operation_running = True
        parent_guard = self.connect('close-request', lambda *_: self._operation_running)
        operation = OperationWindow(self)
        operation.present()
        application = self.get_application()
        application.hold()
        button.set_sensitive(False)
        original = button.get_label() or _("Apply")
        button.set_label(_("Working…"))
        helper_path = RECOVERY_HELPER if arguments[0] in RECOVERY_ACTIONS else HELPER
        app_obj = application
        bypass_payment = (
            getattr(self, "_bypass_payment", False) is True
            or (app_obj is not None and getattr(app_obj, "_bypass_payment", False) is True)
        )
        helper_arguments = (
            ["--bypass-payment", *arguments]
            if arguments[0] in RECOVERY_ACTIONS and bypass_payment
            else list(arguments)
        )
        def worker() -> None:
            output = ''
            try:
                with subprocess.Popen(
                    ["pkexec", helper_path, *helper_arguments], stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, errors='replace', bufsize=1,
                ) as process:
                    # Drain output while supplying the request: neither pipe may
                    # block the other, including during authentication failures.
                    def send_input():
                        try:
                            if stdin:
                                process.stdin.write(stdin)
                            process.stdin.close()
                        except (BrokenPipeError, OSError):
                            pass
                    sender = threading.Thread(target=send_input, daemon=True)
                    sender.start()
                    for line in process.stdout:
                        output = (output + line)[-200000:]
                        GLib.idle_add(operation.append, line)
                    sender.join()
                    code = process.wait()
                result = subprocess.CompletedProcess([], code, output, '')
                if result.returncode:
                    # Keep both streams: APT errors usually go to stderr, but
                    # dependency and maintainer-script details can be on stdout.
                    message = "\n\n".join(
                        output.strip() for output in (result.stderr, result.stdout)
                        if output.strip()
                    )
                else:
                    message = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else result.stderr.strip()
                resolved_success_message = success_message
                confirmation = None
                if result.returncode == 0 and success_output_marker:
                    summary = _command_output_summary(result.stdout, success_output_marker)
                    if on_confirmation is not None:
                        confirmation = summary
                    else:
                        resolved_success_message = summary or success_message
                GLib.idle_add(
                    finish,
                    button,
                    original,
                    result.returncode,
                    message,
                    resolved_success_message,
                    confirmation,
                )
            except Exception as error:
                GLib.idle_add(operation.append, '\n' + str(error))
                GLib.idle_add(
                    finish,
                    button,
                    original,
                    1,
                    str(error),
                    success_message,
                )
        def finish(button, original, code, message, resolved_success, confirmation=None):
            self._operation_running = False
            self.disconnect(parent_guard)
            button.set_label(original)
            button.set_sensitive(True)
            if on_confirmation is not None and confirmation is not None:
                operation.finish(0, "")
                operation.close()
                try:
                    on_confirmation(confirmation)
                finally:
                    application.release()
                return GLib.SOURCE_REMOVE
            operation.finish(code, (resolved_success or _("Driver changes completed. Restart may be required."))
                             if code == 0 else _("Driver operation failed: ") + message[-2000:])
            try:
                self.refresh()
            finally:
                application.release()
            return GLib.SOURCE_REMOVE
        threading.Thread(target=worker, daemon=True).start()

    def _action_done(
        self,
        button: Gtk.Button,
        original: str,
        code: int,
        message: str,
        success_message: str | None = None,
    ) -> bool:
        button.set_label(original); button.set_sensitive(True)
        if code == 0:
            self._toast(success_message or _("Driver changes completed. Restart may be required."))
            self.refresh()
        else:
            self._action_error(message or _("unknown error"))
        return GLib.SOURCE_REMOVE

    def _action_error(self, message: str) -> None:
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading=_("Driver operation failed: ").rstrip(":： "),
        )
        details = Gtk.TextView(
            editable=False,
            cursor_visible=False,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
        )
        details.get_buffer().set_text(message)
        scroll = _scrolled_window(
            min_content_height=180,
            max_content_height=360,
            propagate_natural_height=True,
        )
        scroll.set_child(details)
        dialog.set_extra_child(scroll)
        scroll.set_size_request(620, -1)
        dialog.add_response("ok", _("OK"))
        dialog.present()

    def _toast(self, message: str) -> None:
        # A transient alert works on every supported libadwaita, including Noble.
        dialog = Adw.MessageDialog(transient_for=self, heading=message)
        dialog.add_response("ok", _("OK")); dialog.present()


class DriverCenterApplication(Adw.Application):
    def __init__(self, bypass_payment: bool = False):
        super().__init__(
            application_id=f"{APP_ID}.ProTest" if bypass_payment else APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )

        self._bypass_payment = bypass_payment
        if bypass_payment:
            self.license_state = SystemLicenseState.PRO_ACTIVATED
            self.has_pro_entitlement = True
        else:
            status = read_system_license()
            self.license_state = status.state
            self.has_pro_entitlement = status.licensed

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        about_action = Gio.SimpleAction.new("about", None)
        about_action.connect("activate", self._show_about)
        self.add_action(about_action)
        open_firmware_action = Gio.SimpleAction.new("open-firmware", None)
        open_firmware_action.connect("activate", self._open_firmware)
        self.add_action(open_firmware_action)

    def _open_firmware(self, _action: Gio.SimpleAction, _parameter) -> None:
        """Handle GNOME persistent `org.gtk.Notifications` click (`app.open-firmware`)."""
        window = self.get_active_window()
        if window is None:
            window = DriverCenterWindow(
                self,
                initial_page="firmware",
                has_pro_entitlement=self.has_pro_entitlement,
                license_state=getattr(self, "license_state", None),
            )
        else:
            window._selected_page_name = "firmware"
            window._select_page("firmware")
        window.present()

    def _show_about(self, _action: Gio.SimpleAction, _parameter) -> None:
        from . import __version__

        dialog = Adw.AboutDialog()
        dialog.set_application_name(_("AnduinOS Driver Center"))
        dialog.set_application_icon(APP_ID)
        dialog.set_developer_name(_("AnduinOS Team"))
        dialog.set_version(__version__)
        dialog.set_comments(
            _("Install, inspect, and repair hardware drivers on AnduinOS.")
        )
        dialog.set_website("https://www.anduinos.com")
        dialog.set_issue_url(
            "https://github.com/AiursoftWeb/AnduinOS-Packages/issues"
        )
        dialog.set_license_type(Gtk.License.GPL_3_0)
        dialog.set_copyright("© 2026 AnduinOS Team")
        dialog.present(self.get_active_window())

    def do_activate(self) -> None:
        window = self.get_active_window() or DriverCenterWindow(
            self,
            has_pro_entitlement=self.has_pro_entitlement,
            license_state=self.license_state,
        )
        window.present()

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        arguments = [str(argument) for argument in command_line.get_arguments()]
        requested_page = "home"
        index = 1
        while index < len(arguments):
            argument = arguments[index]
            if argument == "--bypass-payment":
                index += 1
                continue
            if argument == "--page" and index + 1 < len(arguments):
                requested_page = arguments[index + 1]
                index += 2
                continue
            if argument.startswith("--page="):
                requested_page = argument.partition("=")[2]
                index += 1
                continue
            command_line.printerr("Unknown option: %s\n" % argument)
            return 2
        if requested_page not in {"home", "firmware", "secure-boot", "encryption", "recovery", "computer", "intel-graphics", "xbox"}:
            command_line.printerr("Unknown Driver Center page: %s\n" % requested_page)
            return 2

        if requested_page in {"encryption", "recovery"} and not self.has_pro_entitlement:
            requested_page = "home"
        window = self.get_active_window()
        if window is None:
            window = DriverCenterWindow(
                self,
                initial_page=requested_page,
                has_pro_entitlement=self.has_pro_entitlement,
                license_state=getattr(self, "license_state", None),
            )
        else:
            window._selected_page_name = requested_page
            window._select_page(requested_page)
        window.present()
        return 0


def _bypass_payment_notice() -> str:
    return _(
        "Friend, using this option lets you skip payment and use AnduinOS's "
        "paid features directly, and doing so is completely legal. AnduinOS "
        "itself respects the GPL license. If you are going through hard times "
        "or urgently need these features, you are welcome to do this. "
        "However, it leaves our team without return for our development work. "
        "So if things go better for you in the future, please come back and "
        "purchase a Pro license (https://www.anduinos.com/pro). We truly "
        "thank you for choosing our system."
    )


def _emit_bypass_payment_notice(stream=None) -> None:
    target = sys.stderr if stream is None else stream
    notice = _bypass_payment_notice()
    use_color = (
        hasattr(target, "isatty")
        and target.isatty()
        and os.environ.get("NO_COLOR") is None
        and os.environ.get("TERM") != "dumb"
    )
    if use_color:
        target.write(f"\033[1;31m{notice}\033[0m\n")
    else:
        target.write(f"{notice}\n")
    target.flush()


def main() -> int:
    bypass_payment = "--bypass-payment" in sys.argv
    if bypass_payment:
        _emit_bypass_payment_notice()
    Adw.init()
    return DriverCenterApplication(bypass_payment=bypass_payment).run(sys.argv)
