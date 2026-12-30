"""GTK4 + Libadwaita Glass Card v1.3 (`focus` tier) frontend for `anduinos-apt-apps-manager`."""

from __future__ import annotations

from collections.abc import Callable
import pathlib
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from . import APP_ID
from .catalog import (
    format_bytes,
    format_maintainer_name,
    format_protection_reason,
    inspect_system_app,
    scan_system_apps,
    simulate_removal,
)
from .i18n import _, ngettext
from .models import PackageChange, RemovalImpact, SystemAppEntry
from .privileged import is_btrfs_snapshots_active
from .runner import AptRemovalRunner, RemovalEvent, RemovalResult, is_helper_available
from .theme import GLASS_FOCUS_CSS

_CSS_INSTALLED = False


def _ensure_css_loaded() -> None:
    global _CSS_INSTALLED
    if _CSS_INSTALLED:
        return
    display = Gdk.Display.get_default()
    if display is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_string(GLASS_FOCUS_CSS)
    Gtk.StyleContext.add_provider_for_display(
        display,
        provider,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )
    _CSS_INSTALLED = True


def _ltr(text: str) -> str:
    """Wrap version/size/package identifiers in Unicode LRI/PDI to prevent RTL BiDi flips."""
    return f"\u2066{text}\u2069"


def _pill(label: str, variant: str) -> Gtk.Label:
    lbl = Gtk.Label(label=label, valign=Gtk.Align.CENTER)
    lbl.add_css_class("apt-pill")
    lbl.add_css_class(f"apt-pill-{variant}")
    return lbl


def _make_app_icon(icon_name: str, pixel_size: int) -> Gtk.Image:
    """Build a crisp app icon from an absolute file path or icon theme with safe fallback."""
    raw = (icon_name or "").strip()
    if raw:
        p = pathlib.Path(raw)
        if p.is_absolute() and p.is_file():
            img = Gtk.Image.new_from_file(str(p))
            img.set_pixel_size(pixel_size)
            return img
        display = Gdk.Display.get_default()
        if display is not None:
            theme = Gtk.IconTheme.get_for_display(display)
            if theme.has_icon(raw):
                img = Gtk.Image.new_from_icon_name(raw)
                img.set_pixel_size(pixel_size)
                return img
    img = Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
    img.set_pixel_size(pixel_size)
    return img


def _make_info_row(title: str, value: str, *, pill_variant: str | None = None, ltr_value: bool = False) -> Adw.ActionRow:
    row = Adw.ActionRow(use_markup=False)
    row.set_title(title)
    row.set_activatable(False)
    if pill_variant is not None:
        row.add_suffix(_pill(value, pill_variant))
    else:
        shown = _ltr(value) if ltr_value else value
        lbl = Gtk.Label(
            label=shown,
            xalign=1.0,
            valign=Gtk.Align.CENTER,
            ellipsize=Pango.EllipsizeMode.END,
            max_width_chars=32,
        )
        lbl.add_css_class("dim-label")
        lbl.set_tooltip_text(value)
        row.add_suffix(lbl)
    return row


class AptAppsManagerWindow(Adw.ApplicationWindow):
    """Focused Glass Card manager for browsing and safely removing installed APT desktop apps."""

    def __init__(
        self,
        app: Adw.Application,
        *,
        scan_fn: Callable[[], list[SystemAppEntry]] | None = None,
        inspect_fn: Callable[[str | None, str | None], SystemAppEntry | None] | None = None,
        simulate_fn: Callable[[str], RemovalImpact] | None = None,
        runner: AptRemovalRunner | None = None,
        color_scheme: str | None = None,
    ) -> None:
        super().__init__(
            application=app,
            title=_("System Apps"),
            default_width=640,
            default_height=700,
        )
        _ensure_css_loaded()
        self.add_css_class("apt-apps-manager")
        self.set_size_request(460, 500)

        self._scan_fn = scan_fn or scan_system_apps
        self._inspect_fn = inspect_fn or (lambda did, pkg: inspect_system_app(desktop_id=did, package_name=pkg))
        self._simulate_fn = simulate_fn or simulate_removal
        self._runner = runner
        self._color_override = color_scheme

        self._destroyed = False
        self._load_seq = 0
        self._detail_seq = 0
        self._tx_active = False
        self._tx_cancellable = True
        self._tx_cancelling = False
        self._pulse_source_id = 0
        self._active_runner: AptRemovalRunner | None = None
        self._active_toast: Adw.Toast | None = None
        self._opened_in_focus_mode = False
        self._filter_mode = "all"  # "all", "removable", "protected"

        self.apps: list[SystemAppEntry] = []
        self.current_app: SystemAppEntry | None = None
        self.last_result: RemovalResult | None = None
        self.uninstall_btn: Gtk.Button | None = None
        self.open_app_btn: Gtk.Button | None = None
        self._cancel_btn: Gtk.Button | None = None

        self._style_manager = Adw.StyleManager.get_default()
        if color_scheme == "dark":
            self._style_manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        elif color_scheme == "light":
            self._style_manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        self._style_handler_id = self._style_manager.connect("notify::dark", self._sync_theme_class)
        self._sync_theme_class()

        self.connect("close-request", self._on_close_request)
        self.connect("destroy", self._on_destroy)

        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        toolbar = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar)

        header = Adw.HeaderBar()
        self._header_title = Gtk.Label(label=_("System Apps"))
        self._header_title.add_css_class("apt-header-title")
        header.set_title_widget(self._header_title)

        self.back_btn = Gtk.Button(tooltip_text=_("Back to System Apps"))
        self.back_btn.set_child(
            Adw.ButtonContent(
                icon_name="go-previous-symbolic",
                label=_("System Apps"),
            )
        )
        self.back_btn.add_css_class("flat")
        self.back_btn.set_visible(False)
        self.back_btn.connect("clicked", lambda _b: self._navigate_back_to_browse())
        header.pack_start(self.back_btn)
        toolbar.add_top_bar(header)

        self.scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        toolbar.set_content(self.scroller)

        self.clamp = Adw.Clamp(maximum_size=560, tightening_threshold=480)
        self.clamp.set_margin_start(22)
        self.clamp.set_margin_end(22)
        self.clamp.set_margin_top(6)
        self.clamp.set_margin_bottom(18)
        self.scroller.set_child(self.clamp)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=160)
        self.clamp.set_child(self.stack)

        self.loading_page = self._build_loading_page()
        self.browse_page = self._build_browse_page()
        self.detail_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.not_found_page = self._build_not_found_page()
        self.progress_page = self._build_progress_page()
        self.result_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)

        self.stack.add_named(self.loading_page, "loading")
        self.stack.add_named(self.browse_page, "browse")
        self.stack.add_named(self.detail_container, "detail")
        self.stack.add_named(self.not_found_page, "not_found")
        self.stack.add_named(self.progress_page, "progress")
        self.stack.add_named(self.result_container, "result")
        self.stack.set_visible_child_name("loading")

        # Pinned bottom dock (shown on detail / progress / result)
        self._bottom_dock = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._bottom_dock.set_margin_top(12)
        self._bottom_dock.set_margin_bottom(14)
        self._bottom_dock.set_margin_start(20)
        self._bottom_dock.set_margin_end(20)

        self._action_bar = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=12,
            halign=Gtk.Align.CENTER,
        )
        self._action_bar.set_visible(False)
        self._bottom_dock.append(self._action_bar)

        self._footer_note = Gtk.Label(
            label=_("A system snapshot is saved automatically before uninstalling."),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        self._footer_note.add_css_class("caption")
        self._footer_note.add_css_class("dim-label")
        self._footer_note.add_css_class("apt-footer-note")
        self._footer_note.set_visible(False)
        self._bottom_dock.append(self._footer_note)
        self._bottom_dock.set_visible(False)

        self._dock_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._dock_wrap.append(self._bottom_dock)
        toolbar.add_bottom_bar(self._dock_wrap)

        key_ctrl = Gtk.EventControllerKey.new()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

    def _stop_pulse(self) -> None:
        if self._pulse_source_id:
            GLib.source_remove(self._pulse_source_id)
            self._pulse_source_id = 0

    def _start_pulse(self) -> None:
        if self._pulse_source_id:
            return

        def _tick() -> bool:
            if self._destroyed or not self._tx_active:
                self._pulse_source_id = 0
                return False
            self._progress_bar.pulse()
            return True

        self._pulse_source_id = GLib.timeout_add(90, _tick)

    def _on_close_request(self, *_args: object) -> bool:
        if self._tx_active and not self._tx_cancellable:
            self.show_toast(_("Please wait until the removal finishes."), timeout=3)
            return True
        if self._tx_active and self._active_runner is not None:
            self._active_runner.cancel()
        self._on_destroy()
        return False

    def _on_destroy(self, *_args: object) -> None:
        self._destroyed = True
        app = self.get_application()
        if app is not None and getattr(app, "window", None) is self:
            app.window = None
        self._stop_pulse()
        if self._style_handler_id:
            self._style_manager.disconnect(self._style_handler_id)
            self._style_handler_id = 0

    def _sync_theme_class(self, *_args: object) -> None:
        is_dark = self._style_manager.get_dark()
        if self._color_override == "dark":
            is_dark = True
        elif self._color_override == "light":
            is_dark = False
        if is_dark:
            self.remove_css_class("apt-light")
            self.add_css_class("apt-dark")
        else:
            self.remove_css_class("apt-dark")
            self.add_css_class("apt-light")

    def _on_key_pressed(
        self,
        _ctrl: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        if keyval == Gdk.KEY_f and (state & Gdk.ModifierType.CONTROL_MASK):
            if self.stack.get_visible_child_name() == "browse":
                self.search_entry.grab_focus()
                return True
        if keyval == Gdk.KEY_Left and (state & Gdk.ModifierType.ALT_MASK):
            if self.stack.get_visible_child_name() == "detail":
                self._navigate_back_to_browse()
                return True
        if keyval == Gdk.KEY_Escape:
            if self._tx_active and not self._tx_cancellable:
                self.show_toast(_("Please wait until the removal finishes."), timeout=3)
                return True
            if self.stack.get_visible_child_name() == "detail" and not self._opened_in_focus_mode:
                self.show_browse()
                return True
            self.close()
            return True
        return False

    def show_toast(self, message: str, *, timeout: int = 4) -> None:
        if self._active_toast is not None:
            self._active_toast.dismiss()
        toast = Adw.Toast.new(message)
        toast.set_timeout(timeout)
        self._active_toast = toast
        self.toast_overlay.add_toast(toast)

    def _hide_dock(self) -> None:
        self._action_bar.set_visible(False)
        self._footer_note.set_visible(False)
        self._bottom_dock.set_visible(False)
        self._dock_wrap.remove_css_class("apt-bottom-dock")

    def _clear_box(self, box: Gtk.Box) -> None:
        child = box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            box.remove(child)
            child = nxt

    def _build_loading_page(self) -> Gtk.Widget:
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )
        box.set_margin_top(110)
        box.set_margin_bottom(48)

        spinner = Gtk.Spinner(spinning=True)
        spinner.set_size_request(36, 36)
        box.append(spinner)

        self._loading_title = Gtk.Label(
            label=_("Loading system apps…"),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        self._loading_title.add_css_class("title-2")
        box.append(self._loading_title)
        return box

    def _build_browse_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

        self.search_entry = Gtk.SearchEntry(placeholder_text=_("Search system apps…"))
        self.search_entry.add_css_class("apt-search-entry")
        self.search_entry.connect("search-changed", lambda _e: self._render_browse_list())
        box.append(self.search_entry)

        filter_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        filter_row.set_halign(Gtk.Align.START)

        self._btn_filter_all = Gtk.ToggleButton(label=_("All"))
        self._btn_filter_all.add_css_class("apt-filter-pill")
        self._btn_filter_all.set_active(True)
        self._btn_filter_all.connect("toggled", lambda b: self._on_filter_toggled("all", b))

        self._btn_filter_rem = Gtk.ToggleButton(label=_("Removable"))
        self._btn_filter_rem.add_css_class("apt-filter-pill")
        self._btn_filter_rem.set_group(self._btn_filter_all)
        self._btn_filter_rem.connect("toggled", lambda b: self._on_filter_toggled("removable", b))

        self._btn_filter_prot = Gtk.ToggleButton(label=_("Protected"))
        self._btn_filter_prot.add_css_class("apt-filter-pill")
        self._btn_filter_prot.set_group(self._btn_filter_all)
        self._btn_filter_prot.connect("toggled", lambda b: self._on_filter_toggled("protected", b))

        filter_row.append(self._btn_filter_all)
        filter_row.append(self._btn_filter_rem)
        filter_row.append(self._btn_filter_prot)
        box.append(filter_row)

        self._browse_list_host = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(self._browse_list_host)
        return box

    def _build_not_found_page(self) -> Gtk.Widget:
        status = Adw.StatusPage(
            icon_name="system-search-symbolic",
            title=_("Application Not Found"),
            description=_("This system application is not installed or is not managed by APT."),
        )
        btn = Gtk.Button(label=_("All System Apps"))
        btn.add_css_class("pill")
        btn.add_css_class("suggested-action")
        btn.add_css_class("apt-primary-btn")
        btn.set_halign(Gtk.Align.CENTER)
        btn.connect("clicked", lambda _b: self.load_browse_async())
        status.set_child(btn)
        return status

    def _build_progress_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(36)

        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        hero.set_halign(Gtk.Align.CENTER)

        self._progress_icon_box = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self._progress_icon_box.add_css_class("apt-hero-icon-box")
        self._progress_icon = Gtk.Image.new_from_icon_name("package-x-generic-symbolic")
        self._progress_icon.set_pixel_size(40)
        self._progress_icon_box.append(self._progress_icon)
        hero.append(self._progress_icon_box)

        self._progress_title = Gtk.Label(label="", wrap=True, justify=Gtk.Justification.CENTER)
        self._progress_title.add_css_class("apt-hero-title")
        hero.append(self._progress_title)

        self._progress_status = Gtk.Label(label="", wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=48)
        self._progress_status.add_css_class("apt-hero-summary")
        hero.append(self._progress_status)

        self._progress_sub = Gtk.Label(label="", wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=48)
        self._progress_sub.add_css_class("apt-spec-line")
        self._progress_sub.set_visible(False)
        hero.append(self._progress_sub)
        box.append(hero)

        bar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        bar_box.set_margin_top(8)

        self._progress_bar = Gtk.ProgressBar(hexpand=True)
        self._progress_bar.add_css_class("apt-progress-bar")
        bar_box.append(self._progress_bar)

        self._progress_pct = Gtk.Label(label="", justify=Gtk.Justification.CENTER)
        self._progress_pct.add_css_class("caption")
        self._progress_pct.add_css_class("dim-label")
        bar_box.append(self._progress_pct)
        box.append(bar_box)

        log_group = Adw.PreferencesGroup()
        self._progress_log_expander = Adw.ExpanderRow(use_markup=False)
        self._progress_log_expander.set_title(_("Details"))

        log_well = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        log_well.add_css_class("apt-tech-well")
        log_well.set_margin_top(8)
        log_well.set_margin_bottom(10)
        log_well.set_margin_start(12)
        log_well.set_margin_end(12)

        log_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        log_scroll.set_min_content_height(150)
        log_scroll.set_max_content_height(190)
        log_scroll.set_propagate_natural_height(True)

        self._progress_log_buf = Gtk.TextBuffer()
        self._progress_log_view = Gtk.TextView(
            buffer=self._progress_log_buf,
            editable=False,
            cursor_visible=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
        )
        self._progress_log_view.add_css_class("apt-log-view")
        log_scroll.set_child(self._progress_log_view)
        log_well.append(log_scroll)

        log_row = Gtk.ListBoxRow(activatable=False, selectable=False)
        log_row.set_child(log_well)
        self._progress_log_expander.add_row(log_row)
        log_group.add(self._progress_log_expander)
        box.append(log_group)
        return box

    def _on_filter_toggled(self, mode: str, button: Gtk.ToggleButton) -> None:
        if not button.get_active():
            return
        self._filter_mode = mode
        self._render_browse_list()

    def _navigate_back_to_browse(self) -> None:
        """Return to the System Apps list (instant if already loaded, async scan if opened in focus mode)."""
        if self.apps:
            self.show_browse()
        else:
            self.load_browse_async()

    def load_browse_async(self) -> None:
        """Scan installed APT desktop apps off the main thread and show the browse list."""
        self._opened_in_focus_mode = False
        self._load_seq += 1
        seq = self._load_seq
        self._loading_title.set_text(_("Loading system apps…"))
        self._header_title.set_visible(True)
        self.back_btn.set_visible(False)
        self._hide_dock()
        self.stack.set_visible_child_name("loading")

        def _worker() -> None:
            try:
                apps = self._scan_fn()
            except Exception:
                apps = []
            GLib.idle_add(self._on_browse_loaded, seq, apps)

        threading.Thread(target=_worker, daemon=True, name="apt-apps-scan").start()

    def _on_browse_loaded(self, seq: int, apps: list[SystemAppEntry]) -> bool:
        if self._destroyed or seq != self._load_seq:
            return False
        self.load_apps(apps)
        return False

    def load_apps(self, apps: list[SystemAppEntry]) -> None:
        """Populate the browse list synchronously (also callable directly in headless GUI tests)."""
        self.apps = list(apps)
        self._opened_in_focus_mode = False
        rem_count = sum(1 for a in self.apps if not a.is_protected)
        prot_count = len(self.apps) - rem_count
        self._btn_filter_all.set_label(_("All (%d)") % len(self.apps))
        self._btn_filter_rem.set_label(_("Removable (%d)") % rem_count)
        self._btn_filter_prot.set_label(_("Protected (%d)") % prot_count)
        self.show_browse()

    def show_browse(self) -> None:
        """Switch to the browse list page cleanly."""
        self._opened_in_focus_mode = False
        self._header_title.set_visible(True)
        self.back_btn.set_visible(False)
        self._hide_dock()
        self._render_browse_list()
        self.stack.set_visible_child_name("browse")
        self.scroller.get_vadjustment().set_value(0.0)

    def _render_browse_list(self) -> None:
        self._clear_box(self._browse_list_host)
        query = self.search_entry.get_text().strip().lower()

        filtered: list[SystemAppEntry] = []
        for entry in self.apps:
            if self._filter_mode == "removable" and entry.is_protected:
                continue
            if self._filter_mode == "protected" and not entry.is_protected:
                continue
            if query:
                hay = f"{entry.name} {entry.summary} {entry.package_name} {entry.desktop_id}".lower()
                if query not in hay:
                    continue
            filtered.append(entry)

        if not filtered:
            empty = Adw.StatusPage(
                icon_name="edit-find-symbolic",
                title=_("No Matching Apps"),
                description=_("Try a different search term or filter."),
            )
            self._browse_list_host.append(empty)
            return

        group = Adw.PreferencesGroup()
        for entry in filtered:
            row = Adw.ActionRow(use_markup=False)
            row.add_css_class("apt-app-row")
            row.set_title(entry.name)
            sub = entry.summary or (
                f"{_ltr(entry.version)} · {_ltr(format_bytes(entry.installed_size_bytes))}"
                if entry.version and entry.installed_size_bytes > 0
                else (_ltr(entry.version) if entry.version else entry.package_name)
            )
            row.set_subtitle(sub)
            row.set_activatable(True)

            icon = _make_app_icon(entry.icon_name, 34)
            icon.set_valign(Gtk.Align.CENTER)
            row.add_prefix(icon)

            if entry.is_protected:
                row.add_suffix(_pill(_("Protected"), "muted"))
            elif entry.installed_size_bytes > 0:
                sz = Gtk.Label(label=_ltr(format_bytes(entry.installed_size_bytes)), valign=Gtk.Align.CENTER)
                sz.add_css_class("caption")
                sz.add_css_class("dim-label")
                row.add_suffix(sz)

            chev = Gtk.Image.new_from_icon_name("go-next-symbolic")
            chev.add_css_class("apt-row-chevron")
            chev.set_valign(Gtk.Align.CENTER)
            row.add_suffix(chev)

            target_entry = entry
            row.connect("activated", lambda _r, e=target_entry: self.open_app_detail_async(e))
            group.add(row)

        self._browse_list_host.append(group)

    def inspect_target_async(
        self,
        *,
        desktop_id: str | None = None,
        package_name: str | None = None,
    ) -> None:
        """Open directly into Focused Detail Mode for `--desktop-id` or `--package`."""
        self._opened_in_focus_mode = True
        self._detail_seq += 1
        seq = self._detail_seq
        self._loading_title.set_text(_("Inspecting application…"))
        self._header_title.set_visible(False)
        self.back_btn.set_visible(True)
        self._hide_dock()
        self.stack.set_visible_child_name("loading")

        def _worker() -> None:
            try:
                entry = self._inspect_fn(desktop_id, package_name)
            except Exception:
                entry = None
            GLib.idle_add(self._on_target_ready, seq, entry)

        threading.Thread(target=_worker, daemon=True, name="apt-app-inspect").start()

    def _on_target_ready(self, seq: int, entry: SystemAppEntry | None) -> bool:
        if self._destroyed or seq != self._detail_seq:
            return False
        if entry is None:
            self._header_title.set_visible(True)
            self.back_btn.set_visible(False)
            self._hide_dock()
            self.stack.set_visible_child_name("not_found")
            return False
        self.load_app_detail(entry, focus_mode=True)
        return False

    def open_app_detail_async(self, entry: SystemAppEntry) -> None:
        """Open an app from the browse list and run exact APT removal simulation in the background."""
        self._detail_seq += 1
        seq = self._detail_seq
        self.load_app_detail(entry, focus_mode=False)
        if entry.impact_verified:
            return

        def _worker() -> None:
            try:
                impact = self._simulate_fn(entry.package_name)
            except Exception:
                return
            GLib.idle_add(self._on_impact_ready, seq, entry, impact)

        threading.Thread(target=_worker, daemon=True, name="apt-sim-removal").start()

    def _on_impact_ready(self, seq: int, entry: SystemAppEntry, impact: RemovalImpact) -> bool:
        if self._destroyed or seq != self._detail_seq or self._tx_active:
            return False
        enriched = entry.with_impact(impact)
        # Update cached browse entry as well so list badges stay 100% consistent
        for idx, existing in enumerate(self.apps):
            if existing.package_name == enriched.package_name:
                self.apps[idx] = enriched
                break
        if self.stack.get_visible_child_name() == "detail":
            self.load_app_detail(enriched, focus_mode=self._opened_in_focus_mode)
        return False

    def _build_spec_line(self, app: SystemAppEntry) -> str:
        parts: list[str] = []
        if app.version:
            parts.append(_ltr(app.version))
        size = app.freed_bytes or app.installed_size_bytes
        if size > 0:
            parts.append(_ltr(format_bytes(size).replace(" ", "\u00a0")))
        return " · ".join(parts)

    def _build_also_removes_row(self, ch: PackageChange) -> Adw.ActionRow:
        row = Adw.ActionRow(use_markup=False)
        row.set_title(ch.name)
        if ch.current_version:
            row.set_subtitle(_ltr(ch.current_version))
        row.set_activatable(False)
        row.add_suffix(_pill(_("Remove"), "err"))
        return row

    def load_app_detail(self, app: SystemAppEntry, *, focus_mode: bool = False) -> None:
        """Render the streamlined GNOME-minimalist Focused App Detail view."""
        self.current_app = app
        self._opened_in_focus_mode = focus_mode
        self._clear_box(self.detail_container)
        self._header_title.set_visible(False)
        self.back_btn.set_visible(True)

        # 1. Centered Hero spotlighting the application
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        hero.set_halign(Gtk.Align.FILL)
        hero.set_margin_top(6)

        icon_box = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        icon_box.add_css_class("apt-hero-icon-box")
        if app.is_protected:
            icon_box.add_css_class("is-muted")
        icon_box.append(_make_app_icon(app.icon_name, 48))
        hero.append(icon_box)

        title_lbl = Gtk.Label(label=app.name, wrap=True, justify=Gtk.Justification.CENTER)
        title_lbl.add_css_class("apt-hero-title")
        hero.append(title_lbl)

        if app.summary:
            sum_lbl = Gtk.Label(
                label=app.summary,
                wrap=True,
                justify=Gtk.Justification.CENTER,
                max_width_chars=48,
            )
            sum_lbl.add_css_class("apt-hero-summary")
            hero.append(sum_lbl)

        spec = self._build_spec_line(app)
        if spec:
            spec_lbl = Gtk.Label(
                label=spec,
                wrap=True,
                justify=Gtk.Justification.CENTER,
                max_width_chars=56,
            )
            spec_lbl.add_css_class("apt-spec-line")
            hero.append(spec_lbl)

        if app.is_protected:
            prot_pill = _pill(_("Protected System Component"), "muted")
            prot_pill.set_halign(Gtk.Align.CENTER)
            prot_pill.set_margin_top(2)
            hero.append(prot_pill)
        self.detail_container.append(hero)

        # 2. Calm protection explanation banner (omit redundant banner when Also Removes is auto-expanded)
        if app.is_protected:
            banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            banner.add_css_class("apt-banner-info")
            b_icon = Gtk.Image.new_from_icon_name("security-high-symbolic")
            b_icon.set_valign(Gtk.Align.START)
            b_icon.set_margin_top(2)
            banner.append(b_icon)
            reason = format_protection_reason(app.protected_by)
            b_lbl = Gtk.Label(label=reason, wrap=True, xalign=0.0, hexpand=True)
            banner.append(b_lbl)
            self.detail_container.append(banner)

        # 3. Single Unified Glass Card (Package + Maintainer + optional Also Removes + collapsed Details)
        card = Adw.PreferencesGroup()
        card.add(_make_info_row(_("Package"), app.package_name, ltr_value=True))

        clean_maint = format_maintainer_name(app.maintainer)
        if clean_maint:
            card.add(_make_info_row(_("Maintainer"), clean_maint))

        if not app.is_protected and app.also_removes:
            exp_rem = Adw.ExpanderRow(use_markup=False)
            exp_rem.set_title(_("Also Removes"))
            rem_count = len(app.also_removes)
            exp_rem.add_suffix(
                _pill(ngettext("%d package", "%d packages", rem_count) % rem_count, "warn")
            )
            for ch in app.also_removes:
                exp_rem.add_row(self._build_also_removes_row(ch))
            exp_rem.set_expanded(True)
            card.add(exp_rem)

        exp_details = Adw.ExpanderRow(use_markup=False)
        exp_details.set_title(_("Details"))
        exp_details.set_subtitle(app.desktop_id or app.package_name)

        tech_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tech_box.set_margin_top(10)
        tech_box.set_margin_bottom(12)
        tech_box.set_margin_start(14)
        tech_box.set_margin_end(14)

        if app.description:
            desc_lbl = Gtk.Label(label=app.description, wrap=True, xalign=0.0)
            desc_lbl.set_selectable(True)
            tech_box.append(desc_lbl)

        meta_bits: list[str] = []
        if app.section:
            meta_bits.append(f"{_('Section')}: {_ltr(app.section)}")
        if app.architecture:
            meta_bits.append(f"{_('Architecture')}: {_ltr(app.architecture)}")
        if app.installed_size_bytes > 0:
            meta_bits.append(f"{_('Installed size')}: {_ltr(format_bytes(app.installed_size_bytes))}")
        if app.maintainer and app.maintainer != clean_maint:
            meta_bits.append(f"{_('Maintainer')}: {app.maintainer}")
        if meta_bits:
            meta_lbl = Gtk.Label(label="\n".join(meta_bits), wrap=True, xalign=0.0)
            meta_lbl.add_css_class("caption")
            meta_lbl.add_css_class("dim-label")
            meta_lbl.set_selectable(True)
            tech_box.append(meta_lbl)

        if app.homepage and app.homepage.startswith(("https://", "http://")):
            hp_btn = Gtk.LinkButton(uri=app.homepage, label=app.homepage)
            hp_btn.set_halign(Gtk.Align.START)
            hp_child = hp_btn.get_child()
            if isinstance(hp_child, Gtk.Label):
                hp_child.set_ellipsize(Pango.EllipsizeMode.END)
                hp_child.set_max_width_chars(44)
            tech_box.append(hp_btn)

        tech_row = Gtk.ListBoxRow(activatable=False, selectable=False)
        tech_row.set_child(tech_box)
        exp_details.add_row(tech_row)
        card.add(exp_details)
        self.detail_container.append(card)

        # 4. Pinned Bottom Dock: Open + Uninstall (softly disabled with tooltip when protected)
        self._clear_box(self._action_bar)
        self.open_app_btn = None
        self.uninstall_btn = None

        if app.launchable and app.desktop_id:
            open_btn = Gtk.Button(label=_("Open"))
            open_btn.add_css_class("pill")
            open_btn.add_css_class("apt-secondary-btn")
            did = app.desktop_id
            open_btn.connect("clicked", lambda _b, d=did: self._launch_desktop_app(d))
            self.open_app_btn = open_btn
            self._action_bar.append(open_btn)

        uninst_btn = Gtk.Button(label=_("Uninstall"))
        uninst_btn.add_css_class("pill")
        if app.can_remove:
            uninst_btn.add_css_class("destructive-action")
            uninst_btn.add_css_class("apt-primary-btn")
            uninst_btn.connect("clicked", lambda _b: self._confirm_uninstall())
        else:
            uninst_btn.add_css_class("apt-secondary-btn")
            uninst_btn.set_sensitive(False)
            uninst_btn.set_tooltip_text(
                app.protection_reason or _("Built-in core system component. Protected to keep your desktop working safely.")
            )
        self.uninstall_btn = uninst_btn
        self._action_bar.append(uninst_btn)

        self._footer_note.set_visible(app.can_remove and is_btrfs_snapshots_active())
        self._bottom_dock.set_visible(True)
        self._action_bar.set_visible(True)
        self._dock_wrap.add_css_class("apt-bottom-dock")
        self.stack.set_visible_child_name("detail")
        self.scroller.get_vadjustment().set_value(0.0)

    def _launch_desktop_app(self, desktop_id: str) -> None:
        try:
            app_info = Gio.DesktopAppInfo.new(desktop_id)
            if app_info is not None:
                app_info.launch([], None)
                return
        except GLib.Error:
            pass
        self.show_toast(_("Could not launch application."), timeout=4)

    def _confirm_uninstall(self) -> None:
        app = self.current_app
        if app is None or not app.can_remove:
            return
        snapshots_active = is_btrfs_snapshots_active()
        if app.also_removes:
            if snapshots_active:
                body = _(
                    "Uninstalling %(app)s will also remove %(count)d dependent package(s). "
                    "A system snapshot will be saved automatically beforehand."
                ) % {"app": app.name, "count": len(app.also_removes)}
            else:
                body = _(
                    "Uninstalling %(app)s will also remove %(count)d dependent package(s)."
                ) % {"app": app.name, "count": len(app.also_removes)}
        else:
            if snapshots_active:
                body = _(
                    "%s will be removed from this computer. A system snapshot will be saved automatically beforehand."
                ) % app.name
            else:
                body = _("%s will be removed from this computer.") % app.name

        dialog = Adw.AlertDialog(
            heading=_("Uninstall %s?") % app.name,
            body=body,
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Uninstall"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_uninstall_response)
        dialog.present(self)

    def _on_uninstall_response(self, _dialog: Adw.AlertDialog, response: str) -> None:
        if response != "remove" or self.current_app is None or not self.current_app.can_remove:
            return
        if self._runner is None and not is_helper_available():
            self.show_toast(_("Privileged removal helper is not installed yet."), timeout=4)
            return
        self.start_removal(self.current_app)

    def show_progress(
        self,
        app_name: str,
        status_text: str,
        *,
        icon_name: str = "",
        sub_text: str = "",
        fraction: float | None = None,
        cancellable: bool = True,
        log_lines: tuple[str, ...] = (),
    ) -> None:
        """Render the live removal progress screen (also callable directly in headless GUI tests)."""
        self._header_title.set_visible(False)
        self.back_btn.set_visible(False)
        self._tx_cancellable = cancellable

        if icon_name:
            self._clear_box(self._progress_icon_box)
            self._progress_icon_box.append(_make_app_icon(icon_name, 42))

        self._progress_title.set_text(app_name)
        self._progress_status.set_text(status_text)
        if sub_text:
            self._progress_sub.set_text(sub_text)
            self._progress_sub.set_visible(True)
        else:
            self._progress_sub.set_visible(False)

        if fraction is None:
            self._progress_pct.set_visible(False)
            self._progress_bar.set_pulse_step(0.14)
            if self._tx_active:
                self._start_pulse()
            else:
                self._progress_bar.set_fraction(0.18)
        else:
            self._stop_pulse()
            clamped = max(0.0, min(1.0, fraction))
            self._progress_bar.set_fraction(clamped)
            self._progress_pct.set_text(f"{int(round(clamped * 100))}%")
            self._progress_pct.set_visible(True)

        if log_lines:
            self._progress_log_buf.set_text("\n".join(log_lines))
        elif not self._tx_active:
            self._progress_log_buf.set_text("")

        self._clear_box(self._action_bar)
        self._cancel_btn = None
        if cancellable:
            cancel_btn = Gtk.Button(label=_("Cancel"))
            cancel_btn.add_css_class("pill")
            cancel_btn.add_css_class("apt-secondary-btn")
            cancel_btn.connect("clicked", lambda _b: self._handle_cancel_clicked())
            self._cancel_btn = cancel_btn
            self._action_bar.append(cancel_btn)
            self._bottom_dock.set_visible(True)
            self._action_bar.set_visible(True)
            self._footer_note.set_visible(False)
            self._dock_wrap.add_css_class("apt-bottom-dock")
        else:
            self._hide_dock()

        self.stack.set_visible_child_name("progress")

    def _append_progress_log(self, line: str) -> None:
        end_iter = self._progress_log_buf.get_end_iter()
        prefix = "\n" if self._progress_log_buf.get_char_count() > 0 else ""
        self._progress_log_buf.insert(end_iter, prefix + line)
        mark = self._progress_log_buf.get_insert()
        self._progress_log_buf.place_cursor(self._progress_log_buf.get_end_iter())
        self._progress_log_view.scroll_to_mark(mark, 0.0, False, 0.0, 1.0)

    def _handle_cancel_clicked(self) -> None:
        if self._active_runner is not None and self._active_runner.cancel():
            self._tx_cancelling = True
            if self._cancel_btn is not None:
                self._cancel_btn.set_sensitive(False)
            self._progress_status.set_text(_("Cancelling…"))

    def start_removal(self, app: SystemAppEntry) -> None:
        """Start a privileged APT removal transaction asynchronously."""
        if self._tx_active or not app.can_remove:
            return
        self._tx_active = True
        self._tx_cancellable = True
        self._tx_cancelling = False
        self._progress_log_buf.set_text("")
        self._progress_log_expander.set_expanded(False)
        runner = self._runner or AptRemovalRunner()
        self._active_runner = runner

        self.show_progress(
            app.name,
            _("Waiting for authentication…"),
            icon_name=app.icon_name,
            fraction=None,
            cancellable=True,
        )

        def _on_event(ev: RemovalEvent) -> None:
            GLib.idle_add(self._apply_removal_event, app, ev)

        def _worker() -> None:
            try:
                result = runner.execute(app.package_name, app_name=app.name, on_event=_on_event)
            except Exception as exc:
                result = RemovalResult(
                    ok=False,
                    package_name=app.package_name,
                    app_name=app.name,
                    returncode=1,
                    error_message=str(exc),
                )
            GLib.idle_add(self._on_removal_done, result)

        threading.Thread(target=_worker, daemon=True, name="apt-remove-tx").start()

    def _apply_removal_event(self, app: SystemAppEntry, ev: RemovalEvent) -> bool:
        if self._destroyed or not self._tx_active:
            return False
        if ev.kind == "log":
            if ev.detail:
                self._append_progress_log(ev.detail)
            return False
        if self._tx_cancelling:
            return False

        pkg = ev.package or app.package_name
        if ev.kind == "lock_wait":
            sub = f"{ev.holder} · {ev.elapsed}s" if ev.holder else f"{ev.elapsed}s"
            self.show_progress(
                app.name,
                _("Waiting for another package operation…"),
                sub_text=sub if ev.elapsed > 0 or ev.holder else "",
                fraction=None,
                cancellable=True,
            )
            return False

        if ev.kind == "snapshot":
            self.show_progress(
                app.name,
                _("Saving system snapshot…"),
                fraction=max(0.05, min(0.98, ev.percent / 100.0)),
                cancellable=False,
            )
            return False

        if ev.phase == "verifying":
            status_text = _("Checking system dependencies…")
            frac: float | None = None
        elif ev.phase == "configuring":
            status_text = _("Finishing up…")
            frac = ev.percent / 100.0
        else:
            status_text = _("Removing %s…") % pkg
            frac = ev.percent / 100.0

        self.show_progress(
            app.name,
            status_text,
            fraction=frac,
            cancellable=ev.cancellable,
        )
        return False

    def _on_removal_done(self, result: RemovalResult) -> bool:
        self._tx_active = False
        self._active_runner = None
        self._stop_pulse()
        if self._destroyed:
            return False
        self.last_result = result
        if result.cancelled:
            if self.current_app is not None:
                self.load_app_detail(self.current_app, focus_mode=self._opened_in_focus_mode)
            else:
                self.show_browse()
            return False
        if result.ok:
            # Drop removed package from cached browse list immediately
            self.apps = [a for a in self.apps if a.package_name != result.package_name]
        self.show_result(result)
        return False

    def show_result(self, result: RemovalResult) -> None:
        """Render the GNOME-minimalist removal completion or failure screen."""
        self.last_result = result
        self._clear_box(self.result_container)
        self._header_title.set_visible(False)
        self.back_btn.set_visible(False)

        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hero.set_halign(Gtk.Align.CENTER)
        hero.set_margin_top(36 if result.ok else 18)

        icon_box = Gtk.Box(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        icon_box.add_css_class("apt-hero-icon-box")
        icon_box.add_css_class("is-ok" if result.ok else "is-err")
        emblem = Gtk.Image.new_from_icon_name("object-select-symbolic" if result.ok else "dialog-error-symbolic")
        emblem.set_pixel_size(40)
        icon_box.append(emblem)
        hero.append(icon_box)

        title_lbl = Gtk.Label(
            label=result.app_name or result.package_name or _("System Apps"),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        title_lbl.add_css_class("apt-hero-title")
        hero.append(title_lbl)

        pills_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER)
        pills_row.set_margin_top(2)
        if result.ok:
            pills_row.append(_pill(_("Uninstalled"), "ok"))
            if result.snapshot_id:
                snap_pill = _pill(_("System snapshot saved"), "muted")
                snap_pill.set_tooltip_text(result.snapshot_id)
                pills_row.append(snap_pill)
        else:
            pills_row.append(_pill(_("Removal Failed"), "err"))
        hero.append(pills_row)
        self.result_container.append(hero)

        if not result.ok:
            err_msg = result.error_message
            if not err_msg:
                err_msg = (
                    _("Administrator authentication failed.")
                    if result.auth_failed
                    else _("The application could not be uninstalled.")
                )
            banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            banner.add_css_class("apt-banner-err")
            b_icon = Gtk.Image.new_from_icon_name("dialog-error-symbolic")
            b_icon.set_valign(Gtk.Align.START)
            b_icon.set_margin_top(2)
            banner.append(b_icon)
            b_lbl = Gtk.Label(label=err_msg, wrap=True, xalign=0.0, hexpand=True)
            banner.append(b_lbl)
            self.result_container.append(banner)

        if result.log_lines:
            card_group = Adw.PreferencesGroup()
            exp_log = Adw.ExpanderRow(use_markup=False)
            exp_log.set_title(_("Details"))
            exp_log.set_expanded(not result.ok)

            log_well = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            log_well.add_css_class("apt-tech-well")
            log_well.set_margin_top(8)
            log_well.set_margin_bottom(10)
            log_well.set_margin_start(12)
            log_well.set_margin_end(12)

            log_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
            log_scroll.set_min_content_height(130)
            log_scroll.set_max_content_height(200)
            log_scroll.set_propagate_natural_height(True)

            buf = Gtk.TextBuffer()
            buf.set_text("\n".join(result.log_lines))
            view = Gtk.TextView(
                buffer=buf,
                editable=False,
                cursor_visible=False,
                monospace=True,
                wrap_mode=Gtk.WrapMode.WORD_CHAR,
            )
            view.add_css_class("apt-log-view")
            log_scroll.set_child(view)
            log_well.append(log_scroll)

            log_row = Gtk.ListBoxRow(activatable=False, selectable=False)
            log_row.set_child(log_well)
            exp_log.add_row(log_row)
            card_group.add(exp_log)
            self.result_container.append(card_group)

        self._clear_box(self._action_bar)
        self.open_app_btn = None
        self.uninstall_btn = None
        if result.ok:
            done_btn = Gtk.Button(label=_("Done"))
            done_btn.add_css_class("pill")
            done_btn.add_css_class("apt-primary-btn")
            done_btn.add_css_class("suggested-action")
            done_btn.connect("clicked", lambda _b: self.close())
            self._action_bar.append(done_btn)

            all_btn = Gtk.Button(label=_("All System Apps"))
            all_btn.add_css_class("pill")
            all_btn.add_css_class("apt-secondary-btn")
            all_btn.connect("clicked", lambda _b: self.load_browse_async())
            self._action_bar.append(all_btn)
        else:
            retry_btn = Gtk.Button(label=_("Try Again"))
            retry_btn.add_css_class("pill")
            retry_btn.add_css_class("apt-primary-btn")
            retry_btn.add_css_class("suggested-action")
            retry_btn.connect("clicked", lambda _b: self._retry_current())
            self._action_bar.append(retry_btn)

            close_btn = Gtk.Button(label=_("Close"))
            close_btn.add_css_class("pill")
            close_btn.add_css_class("apt-secondary-btn")
            close_btn.connect("clicked", lambda _b: self.close())
            self._action_bar.append(close_btn)

        self._bottom_dock.set_visible(True)
        self._action_bar.set_visible(True)
        self._footer_note.set_visible(False)
        self._dock_wrap.add_css_class("apt-bottom-dock")
        self.stack.set_visible_child_name("result")
        self.scroller.get_vadjustment().set_value(0.0)

    def _retry_current(self) -> None:
        if self.current_app is not None:
            self.inspect_target_async(
                desktop_id=self.current_app.desktop_id or None,
                package_name=self.current_app.package_name or None,
            )
        else:
            self.load_browse_async()


class AptAppsManagerApplication(Adw.Application):
    """Single-instance GTK4/Libadwaita application for AnduinOS System Apps Manager."""

    def __init__(
        self,
        *,
        initial_desktop_id: str | None = None,
        initial_package: str | None = None,
        color_scheme: str | None = None,
        scan_fn: Callable[[], list[SystemAppEntry]] | None = None,
        inspect_fn: Callable[[str | None, str | None], SystemAppEntry | None] | None = None,
        simulate_fn: Callable[[str], RemovalImpact] | None = None,
        runner: AptRemovalRunner | None = None,
    ) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._initial_desktop_id = initial_desktop_id
        self._initial_package = initial_package
        self._color_scheme = color_scheme
        self._scan_fn = scan_fn
        self._inspect_fn = inspect_fn
        self._simulate_fn = simulate_fn
        self._runner = runner
        self.window: AptAppsManagerWindow | None = None

    def _has_live_window(self) -> bool:
        return (
            self.window is not None
            and not self.window._destroyed
            and self.window.get_application() is not None
        )

    def _ensure_window(self) -> AptAppsManagerWindow:
        if not self._has_live_window():
            self.window = AptAppsManagerWindow(
                self,
                scan_fn=self._scan_fn,
                inspect_fn=self._inspect_fn,
                simulate_fn=self._simulate_fn,
                runner=self._runner,
                color_scheme=self._color_scheme,
            )
        assert self.window is not None
        return self.window

    def do_activate(self) -> None:
        win = self._ensure_window()
        if win._tx_active:
            win.show_toast(_("Please wait until the removal finishes."), timeout=3)
            win.present()
            return
        if self._initial_desktop_id or self._initial_package:
            did, pkg = self._initial_desktop_id, self._initial_package
            self._initial_desktop_id = None
            self._initial_package = None
            win.inspect_target_async(desktop_id=did, package_name=pkg)
        elif not win.apps and win.current_app is None:
            win.load_browse_async()
        win.present()

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        argv = list(command_line.get_arguments())[1:]
        desktop_id: str | None = None
        package_name: str | None = None
        i = 0
        while i < len(argv):
            tok = argv[i]
            if tok == "--desktop-id" and i + 1 < len(argv):
                desktop_id = argv[i + 1]
                i += 2
                continue
            if tok.startswith("--desktop-id="):
                desktop_id = tok.split("=", 1)[1]
                i += 1
                continue
            if tok == "--package" and i + 1 < len(argv):
                package_name = argv[i + 1]
                i += 2
                continue
            if tok.startswith("--package="):
                package_name = tok.split("=", 1)[1]
                i += 1
                continue
            if tok == "--color-scheme" and i + 1 < len(argv):
                i += 2
                continue
            i += 1

        win = self._ensure_window()
        if win._tx_active:
            win.show_toast(_("Please wait until the removal finishes."), timeout=3)
            win.present()
            return 0
        if desktop_id or package_name:
            win.inspect_target_async(desktop_id=desktop_id, package_name=package_name)
        elif self._initial_desktop_id or self._initial_package:
            did, pkg = self._initial_desktop_id, self._initial_package
            self._initial_desktop_id = None
            self._initial_package = None
            win.inspect_target_async(desktop_id=did, package_name=pkg)
        else:
            win.load_browse_async()
        win.present()
        return 0


def run_gui(
    *,
    initial_desktop_id: str | None = None,
    initial_package: str | None = None,
    color_scheme: str | None = None,
    raw_argv: list[str] | None = None,
) -> int:
    app = AptAppsManagerApplication(
        initial_desktop_id=initial_desktop_id,
        initial_package=initial_package,
        color_scheme=color_scheme,
    )
    return int(app.run(["anduinos-apt-apps-manager", *(raw_argv or [])]))
