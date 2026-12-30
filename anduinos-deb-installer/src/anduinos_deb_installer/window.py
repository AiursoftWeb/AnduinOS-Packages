"""GTK4 + Libadwaita Glass Card v1.3 (`focus` tier) frontend for `anduinos-deb-installer`."""

from __future__ import annotations

from collections.abc import Callable
import pathlib
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from . import APP_ID
from .i18n import _
from .inspector import format_bytes, format_maintainer_name, inspect_deb, simulate_remove_dependents
from .models import DebReport, PackageChange
from .runner import DebTransactionRunner, TransactionEvent, TransactionResult, is_helper_available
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


def _pill(label: str, variant: str) -> Gtk.Label:
    lbl = Gtk.Label(label=label, valign=Gtk.Align.CENTER)
    lbl.add_css_class("deb-pill")
    lbl.add_css_class(f"deb-pill-{variant}")
    return lbl


def _make_info_row(title: str, value: str, *, pill_variant: str | None = None) -> Adw.ActionRow:
    row = Adw.ActionRow(use_markup=False)
    row.set_title(title)
    row.set_activatable(False)
    if pill_variant is not None:
        row.add_suffix(_pill(value, pill_variant))
    else:
        lbl = Gtk.Label(
            label=value,
            xalign=1.0,
            valign=Gtk.Align.CENTER,
            ellipsize=Pango.EllipsizeMode.END,
            max_width_chars=32,
        )
        lbl.add_css_class("dim-label")
        lbl.set_tooltip_text(value)
        row.add_suffix(lbl)
    return row


class DebInstallerWindow(Adw.ApplicationWindow):
    """Focused, GNOME-minimalist Glass Card installer for local `.deb` packages."""

    def __init__(
        self,
        app: Adw.Application,
        *,
        inspect_fn: Callable[[str], DebReport] | None = None,
        on_install: Callable[[DebReport], None] | None = None,
        runner: DebTransactionRunner | None = None,
        color_scheme: str | None = None,
    ) -> None:
        super().__init__(
            application=app,
            title=_("Package Installer"),
            default_width=600,
            default_height=680,
        )
        _ensure_css_loaded()
        self.add_css_class("deb-installer")
        self.set_size_request(440, 480)

        self._inspect_fn = inspect_fn or inspect_deb
        self._on_install = on_install
        self._runner = runner
        self._color_override = color_scheme
        self._destroyed = False
        self._inspect_seq = 0
        self._tx_active = False
        self._tx_cancellable = True
        self._tx_cancelling = False
        self._pulse_source_id = 0
        self._active_runner: DebTransactionRunner | None = None
        self.current_report: DebReport | None = None
        self.last_result: TransactionResult | None = None
        self._active_toast: Adw.Toast | None = None
        self.primary_btn: Gtk.Button | None = None
        self.uninstall_btn: Gtk.Button | None = None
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
        self._header_title = Gtk.Label(label=_("Package Installer"))
        self._header_title.add_css_class("deb-header-title")
        header.set_title_widget(self._header_title)

        self.open_btn = Gtk.Button(
            icon_name="document-open-symbolic",
            tooltip_text=_("Open another .deb package"),
        )
        self.open_btn.set_visible(False)
        self.open_btn.connect("clicked", lambda _b: self.prompt_open_file())
        header.pack_start(self.open_btn)
        toolbar.add_top_bar(header)

        self.scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        toolbar.set_content(self.scroller)

        self.clamp = Adw.Clamp(maximum_size=500, tightening_threshold=460)
        self.clamp.set_margin_start(24)
        self.clamp.set_margin_end(24)
        self.clamp.set_margin_top(4)
        self.clamp.set_margin_bottom(18)
        self.scroller.set_child(self.clamp)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=160)
        self.clamp.set_child(self.stack)

        self.picker_page = self._build_picker_page()
        self.loading_page = self._build_loading_page()
        self.review_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.progress_page = self._build_progress_page()
        self.result_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)

        self.stack.add_named(self.picker_page, "picker")
        self.stack.add_named(self.loading_page, "loading")
        self.stack.add_named(self.review_container, "review")
        self.stack.add_named(self.progress_page, "progress")
        self.stack.add_named(self.result_container, "result")
        self.stack.set_visible_child_name("picker")

        # Pinned bottom dock: keeps the primary CTA always visible without scrolling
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
            label=_("Only install packages from trusted sources."),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        self._footer_note.add_css_class("caption")
        self._footer_note.add_css_class("dim-label")
        self._footer_note.add_css_class("deb-footer-note")
        self._footer_note.set_visible(False)
        self._bottom_dock.append(self._footer_note)
        self._bottom_dock.set_visible(False)

        self._dock_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._dock_wrap.append(self._bottom_dock)
        toolbar.add_bottom_bar(self._dock_wrap)

        # Drag-and-drop .deb support onto the window
        drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop.connect("enter", self._on_drag_enter)
        drop.connect("leave", self._on_drag_leave)
        drop.connect("drop", self._on_drop_file)
        self.add_controller(drop)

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
            self.show_toast(_("Please wait until the package operation finishes."), timeout=3)
            return True
        if self._tx_active and self._active_runner is not None:
            self._active_runner.cancel()
        self._on_destroy()
        return False

    def _on_destroy(self, *_args: object) -> None:
        self._destroyed = True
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
            self.remove_css_class("deb-light")
            self.add_css_class("deb-dark")
        else:
            self.remove_css_class("deb-dark")
            self.add_css_class("deb-light")

    def _on_drag_enter(self, *_args: object) -> Gdk.DragAction:
        if self._tx_active:
            return Gdk.DragAction.NONE
        self.add_css_class("deb-drag-over")
        return Gdk.DragAction.COPY

    def _on_drag_leave(self, *_args: object) -> None:
        self.remove_css_class("deb-drag-over")

    def _on_drop_file(self, _target: Gtk.DropTarget, value: object, _x: float, _y: float) -> bool:
        self.remove_css_class("deb-drag-over")
        if self._tx_active:
            self.show_toast(_("Please wait until the package operation finishes."), timeout=3)
            return False
        if isinstance(value, Gio.File):
            path = value.get_path()
            if path:
                self.inspect_file_async(path)
                return True
        return False

    def _on_key_pressed(
        self,
        _ctrl: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        if keyval == Gdk.KEY_o and (state & Gdk.ModifierType.CONTROL_MASK):
            if not self._tx_active:
                self.prompt_open_file()
            return True
        if keyval == Gdk.KEY_Escape:
            if self._tx_active and not self._tx_cancellable:
                self.show_toast(_("Please wait until the package operation finishes."), timeout=3)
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

    def _build_picker_page(self) -> Gtk.Widget:
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=14,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )
        box.set_margin_top(68)
        box.set_margin_bottom(48)

        icon = Gtk.Image.new_from_icon_name("package-x-generic-symbolic")
        icon.set_pixel_size(48)
        icon.add_css_class("deb-hero-icon")
        icon.set_halign(Gtk.Align.CENTER)
        box.append(icon)

        title = Gtk.Label(
            label=_("Install a Package"),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        title.add_css_class("deb-hero-title")
        box.append(title)

        sub = Gtk.Label(
            label=_("Drop a .deb file here or choose one to inspect."),
            wrap=True,
            justify=Gtk.Justification.CENTER,
            max_width_chars=44,
        )
        sub.add_css_class("deb-hero-summary")
        box.append(sub)

        btn = Gtk.Button(label=_("Open .deb File"))
        btn.add_css_class("suggested-action")
        btn.add_css_class("pill")
        btn.add_css_class("deb-primary-btn")
        btn.set_halign(Gtk.Align.CENTER)
        btn.set_margin_top(10)
        btn.connect("clicked", lambda _b: self.prompt_open_file())
        box.append(btn)
        return box

    def _build_loading_page(self) -> Gtk.Widget:
        box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )
        box.set_margin_top(96)
        box.set_margin_bottom(48)

        spinner = Gtk.Spinner(spinning=True)
        spinner.set_size_request(36, 36)
        box.append(spinner)

        self._loading_title = Gtk.Label(
            label=_("Inspecting package…"),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        self._loading_title.add_css_class("title-2")
        box.append(self._loading_title)
        return box

    def _build_progress_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(36)

        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        hero.set_halign(Gtk.Align.CENTER)

        self._progress_icon = Gtk.Image.new_from_icon_name("package-x-generic-symbolic")
        self._progress_icon.set_pixel_size(40)
        self._progress_icon.add_css_class("deb-hero-icon")
        self._progress_icon.set_halign(Gtk.Align.CENTER)
        hero.append(self._progress_icon)

        self._progress_pkg = Gtk.Label(label="", wrap=True, justify=Gtk.Justification.CENTER)
        self._progress_pkg.add_css_class("deb-hero-title")
        hero.append(self._progress_pkg)

        self._progress_status = Gtk.Label(label="", wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=48)
        self._progress_status.add_css_class("deb-hero-summary")
        hero.append(self._progress_status)

        self._progress_sub = Gtk.Label(label="", wrap=True, justify=Gtk.Justification.CENTER, max_width_chars=48)
        self._progress_sub.add_css_class("deb-spec-line")
        self._progress_sub.set_visible(False)
        hero.append(self._progress_sub)
        box.append(hero)

        bar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        bar_box.set_margin_top(8)

        self._progress_bar = Gtk.ProgressBar(hexpand=True)
        self._progress_bar.add_css_class("deb-progress-bar")
        bar_box.append(self._progress_bar)

        self._progress_pct = Gtk.Label(label="", justify=Gtk.Justification.CENTER)
        self._progress_pct.add_css_class("caption")
        self._progress_pct.add_css_class("dim-label")
        bar_box.append(self._progress_pct)
        box.append(bar_box)

        # Single collapsed Glass Card holding live monospace APT output
        log_group = Adw.PreferencesGroup()
        self._progress_log_expander = Adw.ExpanderRow(use_markup=False)
        self._progress_log_expander.set_title(_("Details"))

        log_well = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        log_well.add_css_class("deb-tech-well")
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
        self._progress_log_view.add_css_class("deb-log-view")
        log_scroll.set_child(self._progress_log_view)
        log_well.append(log_scroll)

        log_row = Gtk.ListBoxRow(activatable=False, selectable=False)
        log_row.set_child(log_well)
        self._progress_log_expander.add_row(log_row)
        log_group.add(self._progress_log_expander)
        box.append(log_group)
        return box

    def prompt_open_file(self) -> None:
        dialog = Gtk.FileDialog(title=_("Open .deb File"))
        flt = Gtk.FileFilter()
        flt.set_name(_("Debian Packages (*.deb)"))
        flt.add_pattern("*.deb")
        flt.add_mime_type("application/vnd.debian.binary-package")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(flt)
        dialog.set_filters(filters)
        dialog.set_default_filter(flt)
        dialog.open(self, None, self._on_file_dialog_done)

    def _on_file_dialog_done(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return
        if gfile is not None:
            path = gfile.get_path()
            if path:
                self.inspect_file_async(path)

    def inspect_file_async(self, raw_path: str) -> None:
        """Inspect a `.deb` file off the main thread and transition smoothly to review."""
        self._inspect_seq += 1
        seq = self._inspect_seq
        fname = pathlib.Path(raw_path).name or raw_path
        self._loading_title.set_text(_("Inspecting %s…") % fname)
        self._header_title.set_visible(False)
        self.open_btn.set_visible(True)
        self._action_bar.set_visible(False)
        self._footer_note.set_visible(False)
        self._bottom_dock.set_visible(False)
        self._dock_wrap.remove_css_class("deb-bottom-dock")
        self.stack.set_visible_child_name("loading")

        def _worker() -> None:
            try:
                report = self._inspect_fn(raw_path)
            except Exception as exc:
                report = DebReport(
                    file_path=str(raw_path),
                    file_name=fname,
                    file_size_bytes=0,
                    status="invalid",
                    error_message=_("Could not read package file: %s") % str(exc),
                )
            GLib.idle_add(self._on_inspect_ready, seq, report)

        threading.Thread(target=_worker, daemon=True, name="deb-inspect").start()

    def _on_inspect_ready(self, seq: int, report: DebReport) -> bool:
        if self._destroyed or seq != self._inspect_seq:
            return False
        self.load_report(report)
        return False

    def _clear_review(self) -> None:
        child = self.review_container.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.review_container.remove(child)
            child = nxt

    def _status_presentation(self, report: DebReport) -> tuple[str, str, str, str, str]:
        """Return `(icon_name, icon_class, pill_text, pill_variant, action_label)`.

        `pill_text` is empty on a clean new install so the UI stays quiet and focused.
        """
        if report.status == "install":
            return (
                "package-x-generic-symbolic",
                "is-warn" if report.to_remove else "",
                _("Removes Packages") if report.to_remove else "",
                "warn" if report.to_remove else "ok",
                _("Install"),
            )
        if report.status == "upgrade":
            return (
                "package-x-generic-symbolic",
                "is-warn" if report.to_remove else "",
                _("Upgrade"),
                "warn" if report.to_remove else "info",
                _("Upgrade"),
            )
        if report.status == "reinstall":
            return (
                "object-select-symbolic",
                "is-ok",
                _("Already Installed"),
                "muted",
                _("Reinstall"),
            )
        if report.status == "downgrade":
            return (
                "dialog-warning-symbolic",
                "is-warn",
                _("Downgrade"),
                "warn",
                _("Downgrade"),
            )
        if report.status == "incompatible_arch":
            return (
                "dialog-error-symbolic",
                "is-err",
                _("Incompatible Architecture"),
                "err",
                "",
            )
        if report.status == "broken_deps":
            return (
                "dialog-error-symbolic",
                "is-err",
                _("Missing Dependencies"),
                "err",
                "",
            )
        return (
            "dialog-error-symbolic",
            "is-err",
            _("Invalid Package"),
            "err",
            "",
        )

    def _build_version_comparison(self, report: DebReport) -> Gtk.Widget:
        """Compact side-by-side comparison shown ONLY when a version is already installed."""
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.set_valign(Gtk.Align.CENTER)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        left.add_css_class("deb-version-card")
        left.set_hexpand(True)

        l_top = Gtk.Label(label=_("Installed"), justify=Gtk.Justification.CENTER)
        l_top.add_css_class("caption")
        l_top.add_css_class("dim-label")
        left.append(l_top)

        l_ver = Gtk.Label(
            label=f"\u2066{report.installed_version}\u2069",
            ellipsize=Pango.EllipsizeMode.END,
            max_width_chars=20,
            justify=Gtk.Justification.CENTER,
        )
        l_ver.add_css_class("deb-version-num")
        l_ver.set_tooltip_text(report.installed_version)
        left.append(l_ver)

        arrow = Gtk.Image.new_from_icon_name("go-next-symbolic")
        arrow.set_pixel_size(18)
        arrow.add_css_class("deb-version-arrow")
        if report.status in ("incompatible_arch", "broken_deps", "invalid"):
            arrow.add_css_class("is-err")
        elif report.status == "downgrade" or report.to_remove:
            arrow.add_css_class("is-warn")
        arrow.set_valign(Gtk.Align.CENTER)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        right.add_css_class("deb-version-card")
        if report.status in ("incompatible_arch", "broken_deps", "invalid"):
            right.add_css_class("is-err")
        elif report.status == "downgrade" or report.to_remove:
            right.add_css_class("is-warn")
        else:
            right.add_css_class("is-target")
        right.set_hexpand(True)

        if report.status == "upgrade":
            r_label = _("New")
        elif report.status == "downgrade":
            r_label = _("Older")
        else:
            r_label = _("Package")

        r_top = Gtk.Label(label=r_label, justify=Gtk.Justification.CENTER)
        r_top.add_css_class("caption")
        r_top.add_css_class("dim-label")
        right.append(r_top)

        r_ver = Gtk.Label(
            label=f"\u2066{report.version}\u2069" if report.version else "—",
            ellipsize=Pango.EllipsizeMode.END,
            max_width_chars=20,
            justify=Gtk.Justification.CENTER,
        )
        r_ver.add_css_class("deb-version-num")
        r_ver.set_tooltip_text(report.version or "")
        right.append(r_ver)

        sg = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        sg.add_widget(left)
        sg.add_widget(right)
        row.append(left)
        row.append(arrow)
        row.append(right)
        left.set_size_request(145, -1)
        right.set_size_request(145, -1)
        return row

    def _dependency_badge(self, report: DebReport) -> tuple[str, str]:
        """Return compact `(badge_text, pill_variant)` for the Dependencies row."""
        if report.status == "broken_deps":
            if report.missing_deps:
                return (_("%d missing") % len(report.missing_deps), "err")
            return (_("Unsatisfied"), "err")

        parts: list[str] = []
        if report.to_install:
            parts.append(_("+%d install") % len(report.to_install))
        if report.to_upgrade:
            parts.append(_("%d upgrade") % len(report.to_upgrade))
        if report.to_remove:
            parts.append(_("%d remove") % len(report.to_remove))
        if not parts:
            return (_("Satisfied"), "ok")
        summary = " · ".join(parts)
        if report.download_size_bytes > 0:
            summary = f"{summary} · {format_bytes(report.download_size_bytes)}"
        return (summary, "warn" if report.to_remove else "info")

    def _build_change_row(self, change: PackageChange) -> Adw.ActionRow:
        if change.action == "install":
            sub = change.target_version
            if change.size_bytes > 0:
                sub = f"{sub} · {format_bytes(change.size_bytes)}" if sub else format_bytes(change.size_bytes)
            pill = _pill(_("Install"), "info")
        elif change.action == "upgrade":
            sub = f"{change.current_version} → {change.target_version}" if change.current_version else change.target_version
            pill = _pill(_("Upgrade"), "info")
        else:
            sub = change.current_version
            pill = _pill(_("Remove"), "err")
        row = Adw.ActionRow(use_markup=False)
        row.set_title(change.name)
        if sub:
            row.set_subtitle(sub)
        row.set_activatable(False)
        row.add_suffix(pill)
        return row

    def _build_spec_line(self, report: DebReport) -> str:
        def _ltr(text: str) -> str:
            return f"\u2066{text}\u2069"

        parts: list[str] = []
        if report.version and not report.installed_version:
            parts.append(_ltr(report.version))
        if report.architecture:
            parts.append(_("All architectures") if report.architecture == "all" else _ltr(report.architecture))
        size = report.installed_size_bytes or report.file_size_bytes
        if size > 0:
            parts.append(_ltr(format_bytes(size)))
        return " · ".join(parts)

    def load_report(self, report: DebReport) -> None:
        """Render a completed `DebReport` in the streamlined GNOME-minimalist layout."""
        self.current_report = report
        self._clear_review()
        self._header_title.set_visible(False)
        self.open_btn.set_visible(True)

        icon_name, icon_cls, pill_text, pill_variant, action_label = self._status_presentation(report)

        # 1. Centered Hero spotlighting the package itself
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        hero.set_halign(Gtk.Align.CENTER)
        hero.set_margin_top(4)

        emblem = Gtk.Image.new_from_icon_name(icon_name)
        emblem.set_pixel_size(40)
        emblem.add_css_class("deb-hero-icon")
        if icon_cls:
            emblem.add_css_class(icon_cls)
        emblem.set_halign(Gtk.Align.CENTER)
        hero.append(emblem)

        title_text = report.package_name or report.file_name
        title_lbl = Gtk.Label(
            label=title_text,
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        title_lbl.add_css_class("deb-hero-title")
        hero.append(title_lbl)

        if report.summary:
            sum_lbl = Gtk.Label(
                label=report.summary,
                wrap=True,
                justify=Gtk.Justification.CENTER,
                max_width_chars=48,
            )
            sum_lbl.add_css_class("deb-hero-summary")
            hero.append(sum_lbl)

        spec_text = self._build_spec_line(report)
        if spec_text:
            spec_lbl = Gtk.Label(
                label=spec_text,
                ellipsize=Pango.EllipsizeMode.END,
                justify=Gtk.Justification.CENTER,
                max_width_chars=48,
            )
            spec_lbl.add_css_class("deb-spec-line")
            hero.append(spec_lbl)

        if pill_text:
            status_pill = _pill(pill_text, pill_variant)
            status_pill.set_halign(Gtk.Align.CENTER)
            status_pill.set_margin_top(2)
            hero.append(status_pill)
        self.review_container.append(hero)

        # 2. Version comparison card ONLY when an existing version is installed on this PC
        if report.package_name and report.installed_version:
            self.review_container.append(self._build_version_comparison(report))

        # 3. Error or warning glass banner (omit duplicate banner when missing deps are auto-expanded below)
        show_err_banner = bool(report.error_message) and not (
            report.status == "broken_deps" and bool(report.missing_deps)
        )
        if show_err_banner:
            banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            banner.add_css_class("deb-banner-err")
            b_icon = Gtk.Image.new_from_icon_name("dialog-error-symbolic")
            b_icon.set_valign(Gtk.Align.START)
            b_icon.set_margin_top(2)
            banner.append(b_icon)
            b_lbl = Gtk.Label(label=report.error_message, wrap=True, xalign=0.0, hexpand=True)
            banner.append(b_lbl)
            self.review_container.append(banner)
        elif report.warning_message:
            banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            banner.add_css_class("deb-banner-warn")
            b_icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
            b_icon.set_valign(Gtk.Align.START)
            b_icon.set_margin_top(2)
            banner.append(b_icon)
            b_lbl = Gtk.Label(label=report.warning_message, wrap=True, xalign=0.0, hexpand=True)
            banner.append(b_lbl)
            self.review_container.append(banner)

        # 4. Single Unified Glass Card (Maintainer + inline-expandable Dependencies + collapsed Details)
        if report.package_name:
            card_group = Adw.PreferencesGroup()

            clean_maint = format_maintainer_name(report.maintainer)
            if clean_maint:
                card_group.add(_make_info_row(_("Maintainer"), clean_maint))

            if report.status not in ("incompatible_arch", "invalid"):
                dep_text, dep_variant = self._dependency_badge(report)
                if report.total_extra_changes > 0 or report.missing_deps:
                    exp_deps = Adw.ExpanderRow(use_markup=False)
                    exp_deps.set_title(_("Dependencies"))
                    exp_deps.add_suffix(_pill(dep_text, dep_variant))
                    for ch in report.to_remove:
                        exp_deps.add_row(self._build_change_row(ch))
                    for ch in report.to_install:
                        exp_deps.add_row(self._build_change_row(ch))
                    for ch in report.to_upgrade:
                        exp_deps.add_row(self._build_change_row(ch))
                    for dep_str in report.missing_deps:
                        m_row = Adw.ActionRow(use_markup=False)
                        m_row.set_title(dep_str)
                        m_row.set_activatable(False)
                        m_row.add_suffix(_pill(_("Missing"), "err"))
                        exp_deps.add_row(m_row)
                    if report.to_remove or report.missing_deps:
                        exp_deps.set_expanded(True)
                    card_group.add(exp_deps)
                else:
                    card_group.add(_make_info_row(_("Dependencies"), dep_text, pill_variant=dep_variant))

            # Collapsed Details expander absorbs description, filename, section, full maintainer, homepage, SHA-256
            exp_tech = Adw.ExpanderRow(use_markup=False)
            exp_tech.set_title(_("Details"))
            exp_tech.set_subtitle(report.file_name)
            tech_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            tech_box.set_margin_top(10)
            tech_box.set_margin_bottom(12)
            tech_box.set_margin_start(14)
            tech_box.set_margin_end(14)

            if report.description:
                desc_lbl = Gtk.Label(label=report.description, wrap=True, xalign=0.0)
                desc_lbl.set_selectable(True)
                tech_box.append(desc_lbl)

            meta_bits: list[str] = []
            if report.section:
                meta_bits.append(f"{_('Section')}: {report.section}")
            if report.file_size_bytes > 0:
                meta_bits.append(f"{_('File size')}: {format_bytes(report.file_size_bytes)}")
            if report.maintainer and report.maintainer != clean_maint:
                meta_bits.append(f"{_('Maintainer')}: {report.maintainer}")
            if meta_bits:
                meta_lbl = Gtk.Label(label="\n".join(meta_bits), wrap=True, xalign=0.0)
                meta_lbl.add_css_class("caption")
                meta_lbl.add_css_class("dim-label")
                meta_lbl.set_selectable(True)
                tech_box.append(meta_lbl)

            if report.homepage and report.homepage.startswith(("https://", "http://")):
                hp_btn = Gtk.LinkButton(uri=report.homepage, label=report.homepage)
                hp_btn.set_halign(Gtk.Align.START)
                hp_child = hp_btn.get_child()
                if isinstance(hp_child, Gtk.Label):
                    hp_child.set_ellipsize(Pango.EllipsizeMode.END)
                    hp_child.set_max_width_chars(44)
                tech_box.append(hp_btn)

            if report.sha256:
                well = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                well.add_css_class("deb-tech-well")
                sha_hdr = Gtk.Label(label=_("SHA-256"), xalign=0.0)
                sha_hdr.add_css_class("caption")
                sha_hdr.add_css_class("dim-label")
                sha_val = Gtk.Label(label=report.sha256, xalign=0.0, wrap=True, wrap_mode=Pango.WrapMode.CHAR)
                sha_val.add_css_class("monospace")
                sha_val.add_css_class("caption")
                sha_val.set_selectable(True)
                well.append(sha_hdr)
                well.append(sha_val)
                tech_box.append(well)

            tech_row = Gtk.ListBoxRow(activatable=False, selectable=False)
            tech_row.set_child(tech_box)
            exp_tech.add_row(tech_row)
            card_group.add(exp_tech)

            self.review_container.append(card_group)

        # 5. Pinned Bottom Dock: crisp verb when installable; single "Open Another File" when blocked
        self._clear_action_bar()
        self.uninstall_btn = None

        if report.can_install:
            btn = Gtk.Button(label=action_label)
            btn.add_css_class("pill")
            btn.add_css_class("deb-primary-btn")
            if report.status == "downgrade" or report.to_remove:
                btn.add_css_class("destructive-action")
            else:
                btn.add_css_class("suggested-action")
            btn.connect("clicked", lambda _b: self._handle_primary_clicked())
            self.primary_btn = btn
            self._action_bar.append(btn)

            if report.status == "reinstall" and report.can_remove_installed and not report.is_protected:
                uninst = Gtk.Button(label=_("Uninstall"))
                uninst.add_css_class("pill")
                uninst.add_css_class("deb-secondary-btn")
                uninst.connect("clicked", lambda _b: self._confirm_uninstall())
                self.uninstall_btn = uninst
                self._action_bar.append(uninst)

            self._footer_note.set_visible(True)
        else:
            self.primary_btn = None
            choose_btn = Gtk.Button(label=_("Open Another File"))
            choose_btn.add_css_class("pill")
            choose_btn.add_css_class("deb-secondary-btn")
            choose_btn.connect("clicked", lambda _b: self.prompt_open_file())
            self._action_bar.append(choose_btn)
            self._footer_note.set_visible(False)

        self._bottom_dock.set_visible(True)
        self._action_bar.set_visible(True)
        self._dock_wrap.add_css_class("deb-bottom-dock")
        self.stack.set_visible_child_name("review")
        self.scroller.get_vadjustment().set_value(0.0)

    def _clear_action_bar(self) -> None:
        child = self._action_bar.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._action_bar.remove(child)
            child = nxt

    def _clear_result(self) -> None:
        child = self.result_container.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.result_container.remove(child)
            child = nxt

    def _handle_primary_clicked(self) -> None:
        if self.current_report is None or not self.current_report.can_install:
            return
        if self._on_install is not None:
            self._on_install(self.current_report)
            return
        if self._runner is None and not is_helper_available():
            self.show_toast(_("Privileged installation helper is not installed yet."), timeout=4)
            return
        self.start_transaction(self.current_report.status, self.current_report)

    def _confirm_uninstall(self) -> None:
        report = self.current_report
        if report is None or not report.package_name or report.is_protected:
            return
        extra_removed = simulate_remove_dependents(report.package_name)
        if extra_removed:
            preview = ", ".join(extra_removed[:5]) + ("…" if len(extra_removed) > 5 else "")
            body = _("Uninstalling %s will also remove %d other package(s): %s") % (
                report.package_name,
                len(extra_removed),
                preview,
            )
        else:
            body = _("This package will be removed from this computer.")
        dialog = Adw.AlertDialog(
            heading=_("Uninstall %s?") % report.package_name,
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
        if response != "remove" or self.current_report is None:
            return
        if self._runner is None and not is_helper_available():
            self.show_toast(_("Privileged installation helper is not installed yet."), timeout=4)
            return
        self.start_transaction("remove", self.current_report)

    def show_progress(
        self,
        package_name: str,
        status_text: str,
        *,
        sub_text: str = "",
        fraction: float | None = None,
        cancellable: bool = True,
        log_lines: tuple[str, ...] = (),
    ) -> None:
        """Render the live progress page (also callable directly for deterministic UI previews)."""
        self._header_title.set_visible(False)
        self.open_btn.set_visible(False)
        self._tx_cancellable = cancellable
        self._progress_pkg.set_text(package_name)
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

        self._clear_action_bar()
        self._cancel_btn = None
        if cancellable:
            cancel_btn = Gtk.Button(label=_("Cancel"))
            cancel_btn.add_css_class("pill")
            cancel_btn.add_css_class("deb-secondary-btn")
            cancel_btn.connect("clicked", lambda _b: self._handle_cancel_clicked())
            self._cancel_btn = cancel_btn
            self._action_bar.append(cancel_btn)
            self._bottom_dock.set_visible(True)
            self._action_bar.set_visible(True)
            self._footer_note.set_visible(False)
            self._dock_wrap.add_css_class("deb-bottom-dock")
        else:
            self._bottom_dock.set_visible(False)
            self._action_bar.set_visible(False)
            self._footer_note.set_visible(False)
            self._dock_wrap.remove_css_class("deb-bottom-dock")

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

    def start_transaction(self, action: str, report: DebReport) -> None:
        """Start a privileged install/upgrade/reinstall/downgrade/remove transaction asynchronously."""
        if self._tx_active:
            return
        self._tx_active = True
        self._tx_cancellable = True
        self._tx_cancelling = False
        self._progress_log_buf.set_text("")
        self._progress_log_expander.set_expanded(False)
        runner = self._runner or DebTransactionRunner()
        self._active_runner = runner

        self.show_progress(
            report.package_name or report.file_name,
            _("Waiting for authentication…"),
            fraction=None,
            cancellable=True,
        )

        def _on_event(ev: TransactionEvent) -> None:
            GLib.idle_add(self._apply_transaction_event, action, report, ev)

        def _worker() -> None:
            try:
                result = runner.execute(action, report, on_event=_on_event)
            except Exception as exc:
                result = TransactionResult(
                    ok=False,
                    action=action,
                    package_name=report.package_name or report.file_name,
                    returncode=1,
                    error_message=str(exc),
                )
            GLib.idle_add(self._on_transaction_done, result)

        threading.Thread(target=_worker, daemon=True, name="deb-tx").start()

    def _apply_transaction_event(self, action: str, report: DebReport, ev: TransactionEvent) -> bool:
        if self._destroyed or not self._tx_active:
            return False
        if ev.kind == "log":
            if ev.detail:
                self._append_progress_log(ev.detail)
            return False
        if self._tx_cancelling:
            return False

        pkg = ev.package or report.package_name or report.file_name
        if ev.kind == "lock_wait":
            sub = f"{ev.holder} · {ev.elapsed}s" if ev.holder else f"{ev.elapsed}s"
            self.show_progress(
                report.package_name or report.file_name,
                _("Waiting for another package operation…"),
                sub_text=sub if ev.elapsed > 0 or ev.holder else "",
                fraction=None,
                cancellable=True,
            )
            return False

        if ev.kind == "snapshot":
            self.show_progress(
                report.package_name or report.file_name,
                _("Saving system snapshot…"),
                fraction=max(0.05, min(0.98, ev.percent / 100.0)),
                cancellable=False,
            )
            return False

        if ev.phase == "verifying":
            status_text = _("Preparing package…")
            frac: float | None = None
        elif ev.phase == "downloading":
            status_text = _("Downloading dependencies…")
            frac = ev.percent / 100.0
        elif ev.phase == "configuring":
            status_text = _("Configuring %s…") % pkg
            frac = ev.percent / 100.0
        elif ev.phase == "removing" or action == "remove":
            status_text = _("Removing %s…") % pkg
            frac = ev.percent / 100.0
        else:
            status_text = _("Installing %s…") % pkg
            frac = ev.percent / 100.0

        self.show_progress(
            report.package_name or report.file_name,
            status_text,
            fraction=frac,
            cancellable=ev.cancellable,
        )
        return False

    def _on_transaction_done(self, result: TransactionResult) -> bool:
        self._tx_active = False
        self._active_runner = None
        self._stop_pulse()
        if self._destroyed:
            return False
        self.last_result = result
        if result.cancelled:
            if self.current_report is not None:
                self.load_report(self.current_report)
            else:
                self._header_title.set_visible(True)
                self.open_btn.set_visible(False)
                self.stack.set_visible_child_name("picker")
            return False
        self.show_result(result)
        return False

    def _result_badge(self, result: TransactionResult) -> tuple[str, str, str, str]:
        if result.ok:
            if result.action == "upgrade":
                return ("object-select-symbolic", "is-ok", _("Upgraded"), "ok")
            if result.action == "reinstall":
                return ("object-select-symbolic", "is-ok", _("Reinstalled"), "ok")
            if result.action == "downgrade":
                return ("object-select-symbolic", "is-ok", _("Downgraded"), "ok")
            if result.action == "remove":
                return ("object-select-symbolic", "is-ok", _("Uninstalled"), "ok")
            return ("object-select-symbolic", "is-ok", _("Installed"), "ok")
        if result.action == "remove":
            return ("dialog-error-symbolic", "is-err", _("Removal Failed"), "err")
        return ("dialog-error-symbolic", "is-err", _("Installation Failed"), "err")

    def _launch_installed_app(self, desktop_id: str) -> None:
        try:
            app_info = Gio.DesktopAppInfo.new(desktop_id)
            if app_info is not None:
                app_info.launch([], None)
                self.close()
                return
        except GLib.Error:
            pass
        self.show_toast(_("Could not launch application."), timeout=4)

    def _retry_current(self) -> None:
        rep = self.current_report
        if rep is None:
            self.prompt_open_file()
            return
        if rep.file_path and pathlib.Path(rep.file_path).exists():
            self.inspect_file_async(rep.file_path)
        else:
            self.load_report(rep)

    def show_result(self, result: TransactionResult) -> None:
        """Render the GNOME-minimalist completion or failure screen."""
        self.last_result = result
        self._clear_result()
        self._header_title.set_visible(False)
        self.open_btn.set_visible(True)

        icon_name, icon_cls, pill_text, pill_variant = self._result_badge(result)

        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hero.set_halign(Gtk.Align.CENTER)
        hero.set_margin_top(36 if result.ok else 18)

        emblem = Gtk.Image.new_from_icon_name(icon_name)
        emblem.set_pixel_size(44)
        emblem.add_css_class("deb-hero-icon")
        emblem.add_css_class(icon_cls)
        emblem.set_halign(Gtk.Align.CENTER)
        hero.append(emblem)

        title_lbl = Gtk.Label(
            label=result.package_name or _("Package Installer"),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        title_lbl.add_css_class("deb-hero-title")
        hero.append(title_lbl)

        pills_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, halign=Gtk.Align.CENTER)
        pills_row.set_margin_top(2)
        pills_row.append(_pill(pill_text, pill_variant))
        if result.ok and result.snapshot_id:
            snap_pill = _pill(_("System snapshot saved"), "muted")
            snap_pill.set_tooltip_text(result.snapshot_id)
            pills_row.append(snap_pill)
        hero.append(pills_row)
        self.result_container.append(hero)

        if not result.ok:
            err_msg = result.error_message
            if not err_msg:
                err_msg = (
                    _("Administrator authentication failed.")
                    if result.auth_failed
                    else _("The package operation could not be completed.")
                )
            banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            banner.add_css_class("deb-banner-err")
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
            log_well.add_css_class("deb-tech-well")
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
            view.add_css_class("deb-log-view")
            log_scroll.set_child(view)
            log_well.append(log_scroll)

            log_row = Gtk.ListBoxRow(activatable=False, selectable=False)
            log_row.set_child(log_well)
            exp_log.add_row(log_row)
            card_group.add(exp_log)
            self.result_container.append(card_group)

        self._clear_action_bar()
        self.primary_btn = None
        self.uninstall_btn = None
        if result.ok:
            if result.launch_desktop:
                open_app_btn = Gtk.Button(label=_("Open"))
                open_app_btn.add_css_class("pill")
                open_app_btn.add_css_class("deb-primary-btn")
                open_app_btn.add_css_class("suggested-action")
                desktop_id = result.launch_desktop
                open_app_btn.connect("clicked", lambda _b: self._launch_installed_app(desktop_id))
                self.primary_btn = open_app_btn
                self._action_bar.append(open_app_btn)

                done_btn = Gtk.Button(label=_("Done"))
                done_btn.add_css_class("pill")
                done_btn.add_css_class("deb-secondary-btn")
                done_btn.connect("clicked", lambda _b: self.close())
                self._action_bar.append(done_btn)
            else:
                done_btn = Gtk.Button(label=_("Done"))
                done_btn.add_css_class("pill")
                done_btn.add_css_class("deb-primary-btn")
                done_btn.add_css_class("suggested-action")
                done_btn.connect("clicked", lambda _b: self.close())
                self.primary_btn = done_btn
                self._action_bar.append(done_btn)
        else:
            retry_btn = Gtk.Button(label=_("Try Again"))
            retry_btn.add_css_class("pill")
            retry_btn.add_css_class("deb-primary-btn")
            retry_btn.add_css_class("suggested-action")
            retry_btn.connect("clicked", lambda _b: self._retry_current())
            self.primary_btn = retry_btn
            self._action_bar.append(retry_btn)

            close_btn = Gtk.Button(label=_("Close"))
            close_btn.add_css_class("pill")
            close_btn.add_css_class("deb-secondary-btn")
            close_btn.connect("clicked", lambda _b: self.close())
            self._action_bar.append(close_btn)

        self._bottom_dock.set_visible(True)
        self._action_bar.set_visible(True)
        self._footer_note.set_visible(False)
        self._dock_wrap.add_css_class("deb-bottom-dock")
        self.stack.set_visible_child_name("result")
        self.scroller.get_vadjustment().set_value(0.0)


class DebInstallerApplication(Adw.Application):
    """Single-instance GTK4/Libadwaita application for AnduinOS Package Installer."""

    def __init__(
        self,
        *,
        initial_file: str | None = None,
        color_scheme: str | None = None,
        inspect_fn: Callable[[str], DebReport] | None = None,
        on_install: Callable[[DebReport], None] | None = None,
        runner: DebTransactionRunner | None = None,
    ) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_OPEN | Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._initial_file = initial_file
        self._color_scheme = color_scheme
        self._inspect_fn = inspect_fn
        self._on_install = on_install
        self._runner = runner
        self.window: DebInstallerWindow | None = None

    def _ensure_window(self) -> DebInstallerWindow:
        if self.window is None or self.window._destroyed or self.window.get_application() is None:
            self.window = DebInstallerWindow(
                self,
                inspect_fn=self._inspect_fn,
                on_install=self._on_install,
                runner=self._runner,
                color_scheme=self._color_scheme,
            )
        return self.window

    def do_activate(self) -> None:
        win = self._ensure_window()
        if self._initial_file and not win._tx_active:
            target = self._initial_file
            self._initial_file = None
            win.inspect_file_async(target)
        win.present()

    def do_open(self, files: list[Gio.File], _n_files: int, _hint: str) -> None:
        win = self._ensure_window()
        if win._tx_active:
            win.show_toast(_("Please wait until the package operation finishes."), timeout=3)
            win.present()
            return
        for gfile in files:
            path = gfile.get_path() or gfile.get_uri()
            if path:
                win.inspect_file_async(path)
                break
        win.present()

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        argv = list(command_line.get_arguments())[1:]
        target: str | None = None
        i = 0
        while i < len(argv):
            tok = argv[i]
            if tok == "--":
                if i + 1 < len(argv):
                    target = argv[i + 1]
                break
            if tok == "--color-scheme" and i + 1 < len(argv):
                i += 2
                continue
            if tok.startswith("--color-scheme="):
                i += 1
                continue
            if not tok.startswith("-"):
                target = tok
                break
            i += 1
        if target:
            gfile = command_line.create_file_for_arg(target)
            resolved = gfile.get_path() or gfile.get_uri()
            if resolved:
                target = resolved
        win = self._ensure_window()
        if win._tx_active:
            win.show_toast(_("Please wait until the package operation finishes."), timeout=3)
            win.present()
            return 0
        if target:
            win.inspect_file_async(target)
        elif self._initial_file:
            init_path = self._initial_file
            self._initial_file = None
            win.inspect_file_async(init_path)
        win.present()
        return 0


def run_gui(
    *,
    initial_file: str | None = None,
    color_scheme: str | None = None,
    raw_argv: list[str] | None = None,
) -> int:
    app = DebInstallerApplication(initial_file=initial_file, color_scheme=color_scheme)
    return int(app.run(["anduinos-deb-installer", *(raw_argv or [])]))
