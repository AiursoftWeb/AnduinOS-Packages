"""System Apps (APT) companion page for AnduinOS App Center (zero APT imports)."""

from __future__ import annotations

from collections.abc import Callable
import pathlib

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gtk

from .i18n import _
from .models import SystemAppItem, format_bytes
from .widgets import _load_cached_icon_texture, attach_card_activation, ellipsize_label


def _make_system_app_icon(icon_name: str, size: int = 42) -> Gtk.Widget:
    """Resolve an APT desktop app icon from disk or active GTK icon theme."""
    name = (icon_name or "").strip()
    if name:
        path = pathlib.Path(name)
        if path.is_absolute() and path.is_file():
            tex = _load_cached_icon_texture(str(path))
            if tex is not None:
                img = Gtk.Image.new_from_paintable(tex)
                img.set_pixel_size(size)
                img.set_halign(Gtk.Align.CENTER)
                img.set_valign(Gtk.Align.CENTER)
                return img
        display = Gdk.Display.get_default()
        if display is not None:
            theme = Gtk.IconTheme.get_for_display(display)
            if theme.has_icon(name):
                img = Gtk.Image.new_from_icon_name(name)
                img.set_pixel_size(size)
                img.set_halign(Gtk.Align.CENTER)
                img.set_valign(Gtk.Align.CENTER)
                return img
    fallback = Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
    fallback.set_pixel_size(size)
    fallback.set_halign(Gtk.Align.CENTER)
    fallback.set_valign(Gtk.Align.CENTER)
    return fallback


def _make_manager_emblem(size: int = 34) -> Gtk.Widget:
    """Load the System Apps Manager icon when installed, with symbolic fallback."""
    display = Gdk.Display.get_default()
    if display is not None:
        theme = Gtk.IconTheme.get_for_display(display)
        if theme.has_icon("com.anduinos.AptAppsManager"):
            img = Gtk.Image.new_from_icon_name("com.anduinos.AptAppsManager")
            img.set_pixel_size(size)
            img.set_valign(Gtk.Align.CENTER)
            return img
    svg = pathlib.Path("/usr/share/icons/hicolor/scalable/apps/com.anduinos.AptAppsManager.svg")
    if svg.is_file():
        tex = _load_cached_icon_texture(str(svg))
        if tex is not None:
            img = Gtk.Image.new_from_paintable(tex)
            img.set_pixel_size(size)
            img.set_valign(Gtk.Align.CENTER)
            return img
    img = Gtk.Image.new_from_icon_name("applications-system-symbolic")
    img.set_pixel_size(size)
    img.set_valign(Gtk.Align.CENTER)
    return img


def filter_system_apps(
    apps: list[SystemAppItem],
    *,
    mode: str = "all",
    query: str = "",
) -> list[SystemAppItem]:
    """Filter installed APT desktop apps by protection status and free-text query."""
    q = (query or "").strip().casefold()
    out: list[SystemAppItem] = []
    for item in apps:
        if mode == "removable" and item.is_protected:
            continue
        if mode == "protected" and not item.is_protected:
            continue
        if q:
            haystack = " ".join((item.name, item.summary, item.package_name, item.desktop_id)).casefold()
            if q not in haystack:
                continue
        out.append(item)
    return out


class SystemAppsPageBuilder:
    """Renders the companion System Apps tab consuming `anduinos-apt-apps-manager --list-json`."""

    def __init__(
        self,
        *,
        on_open_manager: Callable[[], None],
        on_inspect_app: Callable[[SystemAppItem], None],
        on_refresh: Callable[[], None],
        get_apps: Callable[[], list[SystemAppItem] | None],
        is_loading: Callable[[], bool],
        has_error: Callable[[], bool],
    ) -> None:
        self.on_open_manager = on_open_manager
        self.on_inspect_app = on_inspect_app
        self.on_refresh = on_refresh
        self._get_apps = get_apps
        self._is_loading = is_loading
        self._has_error = has_error

        self.filter_mode: str = "all"
        self.filter_query: str = ""
        self._grid_host: Gtk.Box | None = None
        self._filter_buttons: dict[str, Gtk.Button] = {}
        self.filter_entry: Gtk.SearchEntry | None = None
        self._header_spinner: Gtk.Spinner | None = None
        self._refresh_btn: Gtk.Button | None = None

    def set_loading_indicator(self, loading: bool) -> None:
        """Toggle header refresh spinner/button in place without disturbing filter focus."""
        if self._header_spinner is not None:
            self._header_spinner.set_visible(loading)
            self._header_spinner.set_spinning(loading)
        if self._refresh_btn is not None:
            self._refresh_btn.set_sensitive(not loading)

    def populate(self, container: Gtk.Box) -> int:
        """Populate `container` with the System Apps glass header, filter bar, and app grid."""
        apps = self._get_apps()
        loading = self._is_loading()
        has_error = self._has_error()

        container.append(self._build_header_card(apps, loading=loading))

        self._filter_buttons.clear()
        self.filter_entry = None
        self._grid_host = None

        if loading and apps is None:
            loading_box = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=12,
                halign=Gtk.Align.CENTER,
                valign=Gtk.Align.CENTER,
            )
            loading_box.set_margin_top(64)
            loading_box.set_margin_bottom(64)
            sp = Gtk.Spinner(spinning=True)
            sp.set_size_request(28, 28)
            loading_box.append(sp)
            loading_box.append(ellipsize_label(_("Scanning installed system apps..."), css=["store-muted"]))
            container.append(loading_box)
            return 0

        if has_error and not apps:
            status = Adw.StatusPage(
                icon_name="dialog-warning-symbolic",
                title=_("Could not load system apps"),
                description=_("Try refreshing or open System Apps directly to view installed APT applications."),
            )
            btn_box = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER)
            retry_btn = Gtk.Button(label=_("Retry"))
            retry_btn.add_css_class("btn-get-soft")
            retry_btn.connect("clicked", lambda _b: self.on_refresh())
            btn_box.append(retry_btn)

            open_btn = Gtk.Button(label=_("Open System Apps"))
            open_btn.add_css_class("btn-primary-pill")
            open_btn.connect("clicked", lambda _b: self.on_open_manager())
            btn_box.append(open_btn)
            status.set_child(btn_box)
            container.append(status)
            return 0

        app_list = apps or []
        if not app_list:
            container.append(
                Adw.StatusPage(
                    icon_name="applications-system-symbolic",
                    title=_("No system desktop apps found"),
                    description=_("Installed APT desktop applications will appear here."),
                )
            )
            return 0

        container.append(self._build_filter_bar(app_list))

        grid_host = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self._grid_host = grid_host
        container.append(grid_host)
        self._rebuild_grid(app_list)
        return len(app_list)

    def _build_header_card(self, apps: list[SystemAppItem] | None, *, loading: bool) -> Gtk.Widget:
        card = Gtk.Box()
        card.add_css_class("glass-card")
        row = Gtk.Box(spacing=14)
        row.set_margin_top(14)
        row.set_margin_bottom(14)
        row.set_margin_start(16)
        row.set_margin_end(16)
        row.set_hexpand(True)

        row.append(_make_manager_emblem(34))

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)

        title_row = Gtk.Box(spacing=8)
        title_row.append(ellipsize_label(_("System Apps"), css=["store-card-title"]))
        if apps is not None:
            cnt = Gtk.Label(label=_("%d apps") % len(apps))
            cnt.add_css_class("store-subtle")
            cnt.set_valign(Gtk.Align.CENTER)
            title_row.append(cnt)
        tc.append(title_row)

        tc.append(
            ellipsize_label(
                _("Desktop apps managed by APT. Click any app to inspect or uninstall it."),
                lines=2,
                css=["store-card-summary"],
            )
        )
        row.append(tc)

        btn_box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        sp = Gtk.Spinner(spinning=bool(loading and apps is not None))
        sp.set_size_request(16, 16)
        sp.set_visible(bool(loading and apps is not None))
        self._header_spinner = sp
        btn_box.append(sp)

        refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic")
        refresh_btn.add_css_class("btn-get-soft")
        refresh_btn.set_tooltip_text(_("Refresh system apps"))
        refresh_btn.set_sensitive(not loading)
        refresh_btn.connect("clicked", lambda _b: self.on_refresh())
        self._refresh_btn = refresh_btn
        btn_box.append(refresh_btn)

        open_btn = Gtk.Button(label=_("Open System Apps"))
        open_btn.add_css_class("btn-primary-pill")
        open_btn.connect("clicked", lambda _b: self.on_open_manager())
        btn_box.append(open_btn)

        row.append(btn_box)
        card.append(row)
        return card

    def _build_filter_bar(self, apps: list[SystemAppItem]) -> Gtk.Widget:
        bar = Gtk.Box(spacing=10)
        bar.add_css_class("seg-bar")
        bar.set_hexpand(True)

        total = len(apps)
        protected_count = sum(1 for a in apps if a.is_protected)
        removable_count = total - protected_count

        pills_box = Gtk.Box(spacing=3, valign=Gtk.Align.CENTER, halign=Gtk.Align.START)
        pills_box.add_css_class("seg-track")
        for key, label in (
            ("all", _("All (%d)") % total),
            ("removable", _("Removable (%d)") % removable_count),
            ("protected", _("Protected (%d)") % protected_count),
        ):
            btn = Gtk.Button(label=label)
            btn.add_css_class("seg-tab")
            if key == self.filter_mode:
                btn.add_css_class("seg-tab-active")
            btn.connect("clicked", lambda _b, m=key: self._set_filter_mode(m))
            self._filter_buttons[key] = btn
            pills_box.append(btn)
        bar.append(pills_box)
        bar.append(Gtk.Box(hexpand=True))

        entry = Gtk.SearchEntry()
        entry.set_placeholder_text(_("Filter system apps..."))
        entry.set_width_chars(14)
        entry.set_max_width_chars(20)
        entry.set_valign(Gtk.Align.CENTER)
        if self.filter_query:
            entry.set_text(self.filter_query)
        entry.connect("changed", self._on_filter_query_changed)
        self.filter_entry = entry
        bar.append(entry)
        return bar

    def _set_filter_mode(self, mode: str) -> None:
        if mode == self.filter_mode:
            return
        self.filter_mode = mode
        for key, btn in self._filter_buttons.items():
            if key == mode:
                btn.add_css_class("seg-tab-active")
            else:
                btn.remove_css_class("seg-tab-active")
        apps = self._get_apps() or []
        self._rebuild_grid(apps)

    def _on_filter_query_changed(self, entry: Gtk.SearchEntry) -> None:
        self.filter_query = entry.get_text()
        apps = self._get_apps() or []
        self._rebuild_grid(apps)

    def _rebuild_grid(self, apps: list[SystemAppItem]) -> None:
        host = self._grid_host
        if host is None:
            return
        while child := host.get_first_child():
            host.remove(child)

        filtered = filter_system_apps(apps, mode=self.filter_mode, query=self.filter_query)
        if not filtered:
            host.append(
                Adw.StatusPage(
                    icon_name="edit-find-symbolic",
                    title=_("No matching system apps"),
                    description=_("Try a different filter or search keyword."),
                )
            )
            return

        grid = Gtk.Grid(column_homogeneous=True, column_spacing=14, row_spacing=14)
        for idx, item in enumerate(filtered):
            grid.attach(self._build_app_card(item), idx % 3, idx // 3, 1, 1)
        host.append(grid)

    def _build_app_card(self, item: SystemAppItem) -> Gtk.Widget:
        card = Gtk.Box(spacing=10)
        card.add_css_class("glass-card-interactive")
        card.set_hexpand(True)
        attach_card_activation(card, lambda a=item: self.on_inspect_app(a))

        inner = Gtk.Box(spacing=10)
        inner.set_margin_top(12)
        inner.set_margin_bottom(12)
        inner.set_margin_start(14)
        inner.set_margin_end(12)
        inner.set_hexpand(True)

        inner.append(_make_system_app_icon(item.icon_name, 42))

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)

        title_row = Gtk.Box(spacing=6)
        name_lbl = ellipsize_label(item.name, css=["store-card-title"])
        name_lbl.set_hexpand(False)
        title_row.append(name_lbl)
        if item.is_protected:
            shield = Gtk.Image.new_from_icon_name("security-high-symbolic")
            shield.set_pixel_size(13)
            shield.set_valign(Gtk.Align.CENTER)
            shield.add_css_class("store-subtle")
            shield.set_tooltip_text(item.protection_reason or _("Protected system component"))
            title_row.append(shield)
        tc.append(title_row)

        summary_text = item.summary or item.package_name
        tc.append(ellipsize_label(summary_text, css=["store-card-summary"], max_chars=22))

        meta_parts: list[str] = []
        if item.is_protected:
            meta_parts.append(_("Protected"))
        elif item.installed_size_bytes > 0:
            meta_parts.append(format_bytes(item.installed_size_bytes))
        elif item.package_name:
            meta_parts.append(item.package_name)
        if meta_parts:
            tc.append(ellipsize_label(" · ".join(meta_parts), css=["store-subtle"], max_chars=22))
        inner.append(tc)

        arrow = Gtk.Image.new_from_icon_name("go-next-symbolic")
        arrow.set_pixel_size(14)
        arrow.set_valign(Gtk.Align.CENTER)
        arrow.add_css_class("store-subtle")
        inner.append(arrow)

        card.append(inner)
        return card
