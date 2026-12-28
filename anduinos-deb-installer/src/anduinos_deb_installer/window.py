"""GTK4 + Libadwaita Glass Card v1.3 (`focus` tier) frontend for `anduinos-deb-installer`."""

from __future__ import annotations

from collections.abc import Callable
import pathlib
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from . import APP_ID, APP_NAME
from .i18n import _
from .inspector import format_bytes, inspect_deb
from .models import DebReport, PackageChange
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
    row = Adw.ActionRow(title=title, use_markup=False)
    row.set_activatable(False)
    if pill_variant is not None:
        row.add_suffix(_pill(value, pill_variant))
    else:
        lbl = Gtk.Label(
            label=value,
            xalign=1.0,
            valign=Gtk.Align.CENTER,
            ellipsize=Pango.EllipsizeMode.END,
            max_width_chars=34,
        )
        lbl.add_css_class("dim-label")
        lbl.set_tooltip_text(value)
        row.add_suffix(lbl)
    return row


class DebInstallerWindow(Adw.ApplicationWindow):
    """Focused single-window Glass Card installer for local `.deb` packages."""

    def __init__(
        self,
        app: Adw.Application,
        *,
        inspect_fn: Callable[[str], DebReport] | None = None,
        on_install: Callable[[DebReport], None] | None = None,
        color_scheme: str | None = None,
    ) -> None:
        super().__init__(
            application=app,
            title=_("Package Installer"),
            default_width=640,
            default_height=720,
        )
        _ensure_css_loaded()
        self.add_css_class("deb-installer")
        self.set_size_request(440, 500)

        self._inspect_fn = inspect_fn or inspect_deb
        self._on_install = on_install
        self._color_override = color_scheme
        self._destroyed = False
        self._inspect_seq = 0
        self.current_report: DebReport | None = None
        self._active_toast: Adw.Toast | None = None

        self._style_manager = Adw.StyleManager.get_default()
        if color_scheme == "dark":
            self._style_manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        elif color_scheme == "light":
            self._style_manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        self._style_handler_id = self._style_manager.connect("notify::dark", self._sync_theme_class)
        self._sync_theme_class()

        self.connect("destroy", self._on_destroy)

        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        toolbar = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar)

        header = Adw.HeaderBar()
        title_lbl = Gtk.Label(label=_("Package Installer"))
        title_lbl.add_css_class("deb-header-title")
        header.set_title_widget(title_lbl)

        self.open_btn = Gtk.Button(
            icon_name="document-open-symbolic",
            tooltip_text=_("Open another .deb package"),
        )
        self.open_btn.connect("clicked", lambda _b: self.prompt_open_file())
        header.pack_start(self.open_btn)
        toolbar.add_top_bar(header)

        self.scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        toolbar.set_content(self.scroller)

        self.clamp = Adw.Clamp(maximum_size=540, tightening_threshold=500)
        self.clamp.set_margin_start(22)
        self.clamp.set_margin_end(22)
        self.clamp.set_margin_top(6)
        self.clamp.set_margin_bottom(18)
        self.scroller.set_child(self.clamp)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=160)
        self.clamp.set_child(self.stack)

        self.picker_page = self._build_picker_page()
        self.loading_page = self._build_loading_page()
        self.review_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=13)

        self.stack.add_named(self.picker_page, "picker")
        self.stack.add_named(self.loading_page, "loading")
        self.stack.add_named(self.review_container, "review")
        self.stack.set_visible_child_name("picker")

        # Pinned bottom dock: keeps the primary Install/Upgrade/Downgrade CTA ALWAYS visible!
        self._bottom_dock = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._bottom_dock.set_margin_top(10)
        self._bottom_dock.set_margin_bottom(12)
        self._bottom_dock.set_margin_start(20)
        self._bottom_dock.set_margin_end(20)

        self._action_bar = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=12,
            halign=Gtk.Align.CENTER,
        )
        self._action_bar.set_visible(False)
        self._bottom_dock.append(self._action_bar)

        footer = Gtk.Label(
            label=_("Install local packages only from sources you trust."),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        footer.add_css_class("caption")
        footer.add_css_class("dim-label")
        footer.add_css_class("deb-footer-note")
        self._bottom_dock.append(footer)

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

    def _on_destroy(self, *_args: object) -> None:
        self._destroyed = True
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
        self.add_css_class("deb-drag-over")
        return Gdk.DragAction.COPY

    def _on_drag_leave(self, *_args: object) -> None:
        self.remove_css_class("deb-drag-over")

    def _on_drop_file(self, _target: Gtk.DropTarget, value: object, _x: float, _y: float) -> bool:
        self.remove_css_class("deb-drag-over")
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
            self.prompt_open_file()
            return True
        if keyval == Gdk.KEY_Escape:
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
        box.set_margin_top(64)
        box.set_margin_bottom(48)

        icon = Gtk.Image.new_from_icon_name("package-x-generic-symbolic")
        icon.set_pixel_size(52)
        icon.add_css_class("deb-hero-icon")
        icon.set_halign(Gtk.Align.CENTER)
        box.append(icon)

        title = Gtk.Label(
            label=_("Install a Debian Package"),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        title.add_css_class("deb-hero-title")
        box.append(title)

        sub = Gtk.Label(
            label=_("Drop a .deb package anywhere in this window or choose a file to inspect dependencies before installing."),
            wrap=True,
            justify=Gtk.Justification.CENTER,
            max_width_chars=46,
        )
        sub.add_css_class("deb-hero-summary")
        box.append(sub)

        btn = Gtk.Button(label=_("Choose a .deb Package"))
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
            spacing=14,
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
        )
        box.set_margin_top(96)
        box.set_margin_bottom(48)

        spinner = Gtk.Spinner(spinning=True)
        spinner.set_size_request(40, 40)
        box.append(spinner)

        self._loading_title = Gtk.Label(
            label=_("Inspecting package…"),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        self._loading_title.add_css_class("title-2")
        box.append(self._loading_title)

        self._loading_sub = Gtk.Label(
            label=_("Reading package metadata and checking APT dependencies"),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        self._loading_sub.add_css_class("dim-label")
        box.append(self._loading_sub)
        return box

    def prompt_open_file(self) -> None:
        dialog = Gtk.FileDialog(title=_("Choose a .deb Package"))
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
        self._action_bar.set_visible(False)
        self._dock_wrap.remove_css_class("deb-bottom-dock")
        self.stack.set_visible_child_name("loading")

        def _worker() -> None:
            report = self._inspect_fn(raw_path)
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
        """Return `(icon_name, icon_class, pill_text, pill_variant, action_label)`."""
        if report.status == "install":
            return (
                "package-x-generic-symbolic",
                "is-ok" if not report.to_remove else "is-warn",
                _("Ready to Install"),
                "ok" if not report.to_remove else "warn",
                _("Install Package"),
            )
        if report.status == "upgrade":
            return (
                "package-x-generic-symbolic",
                "is-warn" if report.to_remove else "",
                _("Upgrade Available"),
                "warn" if report.to_remove else "info",
                _("Upgrade Package"),
            )
        if report.status == "reinstall":
            return (
                "object-select-symbolic",
                "is-ok",
                _("Same Version Installed"),
                "muted",
                _("Reinstall Package"),
            )
        if report.status == "downgrade":
            return (
                "dialog-warning-symbolic",
                "is-warn",
                _("Older Version (Downgrade)"),
                "warn",
                _("Downgrade Package"),
            )
        if report.status == "incompatible_arch":
            return (
                "dialog-error-symbolic",
                "is-err",
                _("Incompatible Architecture"),
                "err",
                _("Cannot Install"),
            )
        if report.status == "broken_deps":
            return (
                "dialog-error-symbolic",
                "is-err",
                _("Missing Dependencies"),
                "err",
                _("Cannot Install"),
            )
        return (
            "dialog-error-symbolic",
            "is-err",
            _("Invalid Package"),
            "err",
            _("Cannot Install"),
        )

    def _build_version_comparison(self, report: DebReport) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.set_valign(Gtk.Align.CENTER)

        # Left card: Installed state on this computer
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        left.add_css_class("deb-version-card")
        left.set_hexpand(True)

        l_top = Gtk.Label(label=_("This computer"), justify=Gtk.Justification.CENTER)
        l_top.add_css_class("caption")
        l_top.add_css_class("dim-label")
        left.append(l_top)

        inst_text = report.installed_version or _("Not installed")
        l_ver = Gtk.Label(
            label=inst_text,
            ellipsize=Pango.EllipsizeMode.END,
            max_width_chars=20,
            justify=Gtk.Justification.CENTER,
        )
        l_ver.add_css_class("deb-version-num")
        if not report.installed_version:
            l_ver.add_css_class("dim-label")
        l_ver.set_tooltip_text(inst_text)
        left.append(l_ver)

        l_sub = Gtk.Label(
            label=report.host_architecture or "—",
            ellipsize=Pango.EllipsizeMode.END,
            justify=Gtk.Justification.CENTER,
        )
        l_sub.add_css_class("caption")
        l_sub.add_css_class("dim-label")
        left.append(l_sub)

        arrow = Gtk.Image.new_from_icon_name("go-next-symbolic")
        arrow.set_pixel_size(18)
        arrow.add_css_class("deb-version-arrow")
        if report.status in ("incompatible_arch", "broken_deps", "invalid"):
            arrow.add_css_class("is-err")
        elif report.status == "downgrade" or report.to_remove:
            arrow.add_css_class("is-warn")
        arrow.set_valign(Gtk.Align.CENTER)

        # Right card: Selected .deb package
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        right.add_css_class("deb-version-card")
        if report.status in ("incompatible_arch", "broken_deps", "invalid"):
            right.add_css_class("is-err")
        elif report.status == "downgrade" or report.to_remove:
            right.add_css_class("is-warn")
        else:
            right.add_css_class("is-target")
        right.set_hexpand(True)

        r_top = Gtk.Label(label=_("Selected package"), justify=Gtk.Justification.CENTER)
        r_top.add_css_class("caption")
        r_top.add_css_class("dim-label")
        right.append(r_top)

        pkg_ver_text = report.version or "—"
        r_ver = Gtk.Label(
            label=pkg_ver_text,
            ellipsize=Pango.EllipsizeMode.END,
            max_width_chars=20,
            justify=Gtk.Justification.CENTER,
        )
        r_ver.add_css_class("deb-version-num")
        r_ver.set_tooltip_text(pkg_ver_text)
        right.append(r_ver)

        arch_text = _("All architectures") if report.architecture == "all" else (report.architecture or "—")
        r_sub = Gtk.Label(
            label=arch_text,
            ellipsize=Pango.EllipsizeMode.END,
            justify=Gtk.Justification.CENTER,
        )
        r_sub.add_css_class("caption")
        r_sub.add_css_class("dim-label")
        right.append(r_sub)

        # Keep the arrow unstretched between two equal-width cards via SizeGroup
        sg = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        sg.add_widget(left)
        sg.add_widget(right)
        row.append(left)
        row.append(arrow)
        row.append(right)
        left.set_size_request(150, -1)
        right.set_size_request(150, -1)
        return row

    def _dependency_summary(self, report: DebReport) -> tuple[str, str]:
        """Return `(badge_text, pill_variant)` for the Dependencies summary row."""
        if report.status == "broken_deps":
            if report.missing_deps:
                return (_("%d missing") % len(report.missing_deps), "err")
            return (_("Unsatisfied"), "err")
        if report.status in ("incompatible_arch", "invalid"):
            return (_("Blocked"), "err")

        parts: list[str] = []
        if report.to_install:
            parts.append(_("+%d install") % len(report.to_install))
        if report.to_upgrade:
            parts.append(_("%d upgrade") % len(report.to_upgrade))
        if report.to_remove:
            parts.append(_("%d remove") % len(report.to_remove))
        if not parts:
            return (_("All satisfied"), "ok")
        variant = "warn" if report.to_remove else "info"
        return (" · ".join(parts), variant)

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
        row = Adw.ActionRow(title=change.name, subtitle=sub, use_markup=False)
        row.set_activatable(False)
        row.add_suffix(pill)
        return row

    def load_report(self, report: DebReport) -> None:
        """Render a completed `DebReport` into the Glass Card `focus` review layout."""
        self.current_report = report
        self._clear_review()

        icon_name, icon_cls, pill_text, pill_variant, action_label = self._status_presentation(report)

        # 1. Hero block (emblem + package name + summary + status pill)
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        hero.set_halign(Gtk.Align.CENTER)
        hero.set_margin_top(2)

        emblem = Gtk.Image.new_from_icon_name(icon_name)
        emblem.set_pixel_size(36)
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
                max_width_chars=52,
            )
            sum_lbl.add_css_class("deb-hero-summary")
            hero.append(sum_lbl)

        status_pill = _pill(pill_text, pill_variant)
        status_pill.set_halign(Gtk.Align.CENTER)
        status_pill.set_margin_top(2)
        hero.append(status_pill)
        self.review_container.append(hero)

        # 2. Side-by-side Version Comparison Glass Cards (whenever control metadata parsed)
        if report.package_name:
            self.review_container.append(self._build_version_comparison(report))

        # File subtitle caption (exact filename + archive size)
        file_meta = (
            f"{report.file_name} · {format_bytes(report.file_size_bytes)}"
            if report.file_size_bytes > 0
            else report.file_name
        )
        file_cap = Gtk.Label(
            label=file_meta,
            ellipsize=Pango.EllipsizeMode.MIDDLE,
            justify=Gtk.Justification.CENTER,
            max_width_chars=56,
        )
        file_cap.add_css_class("caption")
        file_cap.add_css_class("dim-label")
        file_cap.set_tooltip_text(report.file_path)
        self.review_container.append(file_cap)

        # 3. Error or Warning Glass Banner (when blocked or caution warranted)
        if report.error_message:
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

        # 4. Metadata & Dependency Summary Glass Card
        if report.package_name:
            info_group = Adw.PreferencesGroup()
            if report.maintainer:
                info_group.add(_make_info_row(_("Maintainer"), report.maintainer))
            if report.installed_size_bytes > 0:
                info_group.add(_make_info_row(_("Installed size"), format_bytes(report.installed_size_bytes)))
            dep_text, dep_variant = self._dependency_summary(report)
            info_group.add(_make_info_row(_("Dependencies"), dep_text, pill_variant=dep_variant))
            if report.download_size_bytes > 0:
                info_group.add(
                    _make_info_row(_("Additional download"), format_bytes(report.download_size_bytes))
                )
            if report.section:
                info_group.add(_make_info_row(_("Section"), report.section))
            self.review_container.append(info_group)

            # 5. Expandable Package Changes & Technical Details Glass Card
            details_group = Adw.PreferencesGroup()
            has_details = False

            if report.total_extra_changes > 0 or report.missing_deps:
                has_details = True
                exp_deps = Adw.ExpanderRow(
                    title=_("Package changes"),
                    subtitle=_("%d additional package change(s)") % report.total_extra_changes
                    if report.total_extra_changes > 0
                    else _("%d unsatisfied dependency(s)") % len(report.missing_deps),
                    use_markup=False,
                )
                for ch in report.to_remove:
                    exp_deps.add_row(self._build_change_row(ch))
                for ch in report.to_install:
                    exp_deps.add_row(self._build_change_row(ch))
                for ch in report.to_upgrade:
                    exp_deps.add_row(self._build_change_row(ch))
                for dep_str in report.missing_deps:
                    m_row = Adw.ActionRow(title=dep_str, use_markup=False)
                    m_row.set_activatable(False)
                    m_row.add_suffix(_pill(_("Missing"), "err"))
                    exp_deps.add_row(m_row)
                if report.to_remove or report.missing_deps:
                    exp_deps.set_expanded(True)
                details_group.add(exp_deps)

            if report.description or report.sha256 or report.homepage:
                has_details = True
                exp_tech = Adw.ExpanderRow(
                    title=_("Description & technical details"),
                    subtitle=report.homepage or report.file_name,
                    use_markup=False,
                )
                tech_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
                tech_box.set_margin_top(10)
                tech_box.set_margin_bottom(12)
                tech_box.set_margin_start(14)
                tech_box.set_margin_end(14)

                if report.description:
                    desc_lbl = Gtk.Label(label=report.description, wrap=True, xalign=0.0)
                    desc_lbl.set_selectable(True)
                    tech_box.append(desc_lbl)

                if report.homepage and report.homepage.startswith(("https://", "http://")):
                    hp_btn = Gtk.LinkButton(uri=report.homepage, label=report.homepage)
                    hp_btn.set_halign(Gtk.Align.START)
                    hp_child = hp_btn.get_child()
                    if isinstance(hp_child, Gtk.Label):
                        hp_child.set_ellipsize(Pango.EllipsizeMode.END)
                        hp_child.set_max_width_chars(46)
                    tech_box.append(hp_btn)

                if report.sha256:
                    well = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                    well.add_css_class("deb-tech-well")
                    sha_hdr = Gtk.Label(label=_("SHA-256 checksum"), xalign=0.0)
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
                details_group.add(exp_tech)

            if has_details:
                self.review_container.append(details_group)

        # 6. Pinned Bottom Action Buttons (always visible without scrolling!)
        child = self._action_bar.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._action_bar.remove(child)
            child = nxt

        self.primary_btn = Gtk.Button(label=action_label)
        self.primary_btn.add_css_class("pill")
        self.primary_btn.add_css_class("deb-primary-btn")
        if report.can_install:
            if report.status == "downgrade" or report.to_remove:
                self.primary_btn.add_css_class("destructive-action")
            else:
                self.primary_btn.add_css_class("suggested-action")
            self.primary_btn.connect("clicked", lambda _b: self._handle_primary_clicked())
        else:
            self.primary_btn.set_sensitive(False)
        self._action_bar.append(self.primary_btn)

        if not report.can_install:
            choose_btn = Gtk.Button(label=_("Choose Another File"))
            choose_btn.add_css_class("pill")
            choose_btn.add_css_class("deb-secondary-btn")
            choose_btn.connect("clicked", lambda _b: self.prompt_open_file())
            self._action_bar.append(choose_btn)

        self._action_bar.set_visible(True)
        self._dock_wrap.add_css_class("deb-bottom-dock")
        self.stack.set_visible_child_name("review")
        self.scroller.get_vadjustment().set_value(0.0)

    def _handle_primary_clicked(self) -> None:
        if self.current_report is None or not self.current_report.can_install:
            return
        if self._on_install is not None:
            self._on_install(self.current_report)
            return
        self.show_toast(_("Privileged installation helper is not installed yet."), timeout=4)


class DebInstallerApplication(Adw.Application):
    """Single-instance GTK4/Libadwaita application for AnduinOS Package Installer."""

    def __init__(
        self,
        *,
        initial_file: str | None = None,
        color_scheme: str | None = None,
        inspect_fn: Callable[[str], DebReport] | None = None,
        on_install: Callable[[DebReport], None] | None = None,
    ) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.HANDLES_OPEN | Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
        )
        self._initial_file = initial_file
        self._color_scheme = color_scheme
        self._inspect_fn = inspect_fn
        self._on_install = on_install
        self.window: DebInstallerWindow | None = None

    def _ensure_window(self) -> DebInstallerWindow:
        if self.window is None:
            self.window = DebInstallerWindow(
                self,
                inspect_fn=self._inspect_fn,
                on_install=self._on_install,
                color_scheme=self._color_scheme,
            )
        return self.window

    def do_activate(self) -> None:
        win = self._ensure_window()
        if self._initial_file:
            target = self._initial_file
            self._initial_file = None
            win.inspect_file_async(target)
        win.present()

    def do_open(self, files: list[Gio.File], _n_files: int, _hint: str) -> None:
        win = self._ensure_window()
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
        win = self._ensure_window()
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
