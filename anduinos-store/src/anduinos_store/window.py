"""AnduinOS App Center main GTK4/Libadwaita window and application lifecycle."""

from __future__ import annotations

import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from . import APP_ID, APP_NAME
from .discover import DiscoverFeedBuilder
from .engine import StoreEngine
from .i18n import _
from .models import CURATED_COLLECTIONS, AppEntry, ExerunnerMatch, LiveDiscoverFeeds, format_count
from .theme import apply_store_theme, set_window_category_tint
from .widgets import (
    CATEGORIES,
    ellipsize_label,
    make_app_icon,
    make_brand_emblem,
    make_verified_medal,
)


class StoreWindow(Adw.ApplicationWindow):
    """Main Glass Card v1.3 Airy window for AnduinOS App Center."""

    def __init__(
        self,
        app: Adw.Application,
        *,
        engine: StoreEngine | None = None,
        auto_load: bool = True,
        initial_page: str = "discover",
    ) -> None:
        super().__init__(
            application=app,
            title=_(APP_NAME),
            default_width=1320,
            default_height=860,
        )
        self.set_size_request(780, 560)

        self.engine = engine or StoreEngine()
        self._owns_engine = engine is None
        self.companions = self.engine.probe_companions()

        self._sync_theme = apply_store_theme(self)

        self.current_nav: str = initial_page
        self.selected_app: AppEntry | None = None
        self.active_tint: str | None = None
        self._nav_rows: dict[str, Gtk.ListBoxRow] = {}
        self._syncing_nav_selection: bool = False
        self._search_timer: int = 0
        self._destroyed: bool = False

        self.discover_builder = DiscoverFeedBuilder(
            self.engine,
            on_open_app=self.open_app_detail,
            on_quick_action=self._on_quick_action,
            on_select_nav=self.select_nav,
            on_scroll_to_widget=self._scroll_to_widget,
        )

        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        # Outer 248px Frosted Airy Sidebar Split
        self.left_split = Adw.OverlaySplitView(
            min_sidebar_width=242,
            max_sidebar_width=264,
            sidebar_width_fraction=0.19,
        )
        self.toast_overlay.set_child(self.left_split)
        self.left_split.set_sidebar(self._build_sidebar())

        # Inner 590px Right-Side Glass Detail Drawer Split (Step 06 extends body cleanly)
        self.drawer_split = Adw.OverlaySplitView()
        self.drawer_split.set_sidebar_position(Gtk.PackType.END)
        self.drawer_split.set_collapsed(True)
        self.drawer_split.set_show_sidebar(False)
        self.drawer_split.set_min_sidebar_width(540)
        self.drawer_split.set_max_sidebar_width(600)
        self.drawer_split.set_content(self._build_main_area())

        self.drawer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.drawer_box.add_css_class("drawer-glass-pane")
        self.drawer_split.set_sidebar(self.drawer_box)
        self.left_split.set_content(self.drawer_split)

        # Responsive narrow-window breakpoint collapses sidebar and exposes toggle button
        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 840sp"))
        bp.add_setter(self.left_split, "collapsed", True)
        bp.add_setter(self._sidebar_toggle, "visible", True)
        bp.add_setter(self._header_bar, "show-start-title-buttons", True)
        self.add_breakpoint(bp)

        key_ctrl = Gtk.EventControllerKey.new()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

        self.connect("destroy", self._on_destroy)

        if auto_load:
            self._load_catalog_async()
        else:
            self.refresh_from_loaded_catalog(fetch_live=False)

    def _on_destroy(self, *_args: object) -> None:
        self._destroyed = True
        if self._search_timer:
            GLib.source_remove(self._search_timer)
            self._search_timer = 0
        if self._owns_engine:
            self.engine.close()

    def _on_key_pressed(
        self,
        _ctrl: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        state: Gdk.ModifierType,
    ) -> bool:
        if keyval == Gdk.KEY_Escape:
            if self.drawer_split.get_show_sidebar():
                self.close_app_detail()
                return True
            if self.search_entry.get_text():
                self.search_entry.set_text("")
                return True
        elif (state & Gdk.ModifierType.CONTROL_MASK) and keyval == Gdk.KEY_f:
            self.search_entry.grab_focus()
            return True
        return False

    # ── Sidebar Construction ────────────────────────────────────────────────
    def _build_sidebar(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.add_css_class("store-sidebar")
        outer.set_margin_top(6)
        outer.set_margin_bottom(14)
        outer.set_margin_start(12)
        outer.set_margin_end(12)

        # Start-side window controls (invisible when controls are right-aligned; seamless on left-aligned)
        self._start_controls = Gtk.WindowControls(side=Gtk.PackType.START)
        self._start_controls.add_css_class("store-sidebar-controls")
        self._start_controls.set_halign(Gtk.Align.START)
        outer.append(self._start_controls)

        brand = Gtk.Box(spacing=10)
        brand.set_margin_top(6)
        brand.set_margin_bottom(14)
        brand.set_margin_start(6)
        brand.append(make_brand_emblem(32))
        tb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        tb.set_valign(Gtk.Align.CENTER)
        tb.append(ellipsize_label(_(APP_NAME), css=["store-brand-title"]))
        tb.append(ellipsize_label(_("Flathub · AnduinOS"), css=["store-subtle"]))
        brand.append(tb)
        outer.append(brand)

        self.nav_list = Gtk.ListBox()
        self.nav_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.nav_list.add_css_class("navigation-sidebar")
        self.nav_list.add_css_class("store-nav-list")
        self.nav_list.connect("row-selected", self._on_nav_row_selected)

        self._add_nav_row("discover", _("Discover"), "starred-symbolic")

        self.installed_badge = Gtk.Label(label="0")
        self.installed_badge.add_css_class("badge-tag-pill")
        self._add_nav_row("installed", _("Installed"), "folder-download-symbolic", badge=self.installed_badge)

        # Runtime-probed optional companion tabs (hidden completely when companions are not installed)
        if self.companions.system_updater:
            self._add_nav_row("updates", _("Updates"), "software-update-available-symbolic")
        if self.companions.apt_apps_manager:
            self._add_nav_row("system_apps", _("System Apps"), "applications-system-symbolic")

        # Categories header (non-selectable separator row inside navigation list)
        sep_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        div = Gtk.Box()
        div.add_css_class("store-sidebar-divider")
        sep_box.append(div)
        cat_hdr = ellipsize_label(_("CATEGORIES"), css=["store-nav-cat-hdr"])
        cat_hdr.set_margin_start(8)
        cat_hdr.set_margin_bottom(2)
        sep_box.append(cat_hdr)
        hdr_row = Gtk.ListBoxRow()
        hdr_row.set_selectable(False)
        hdr_row.set_activatable(False)
        hdr_row.set_child(sep_box)
        self.nav_list.append(hdr_row)

        for key, label, icon, _subtitle in CATEGORIES:
            self._add_nav_row(f"cat:{key}", _(label), icon)

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_child(self.nav_list)
        outer.append(scroller)

        # Progress pill container (populated by Step 07 async install/update queue)
        self.task_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.task_box.add_css_class("glass-card")
        self.task_box.set_margin_top(10)
        self.task_box.set_visible(False)
        ti = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        ti.set_margin_top(9)
        ti.set_margin_bottom(9)
        ti.set_margin_start(11)
        ti.set_margin_end(11)
        self.task_label = ellipsize_label(_("Working..."), css=["store-card-title"])
        self.task_bar = Gtk.ProgressBar()
        ti.append(self.task_label)
        ti.append(self.task_bar)
        self.task_box.append(ti)
        outer.append(self.task_box)

        self.footer_lbl = ellipsize_label(_("Flathub · --system · 0 daemon"), css=["store-subtle"])
        self.footer_lbl.set_margin_top(10)
        self.footer_lbl.set_margin_start(6)
        outer.append(self.footer_lbl)

        self._sync_sidebar_selection(self.current_nav)
        return outer

    def _add_nav_row(
        self,
        key: str,
        label: str,
        icon_name: str,
        *,
        badge: Gtk.Widget | None = None,
    ) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row._nav_key = key  # type: ignore[attr-defined]
        box = Gtk.Box(spacing=10)
        ic = Gtk.Image.new_from_icon_name(icon_name)
        ic.set_pixel_size(16)
        box.append(ic)
        lbl = ellipsize_label(label, css=["store-nav-label"])
        lbl.set_hexpand(True)
        box.append(lbl)
        if badge is not None:
            box.append(badge)
        row.set_child(box)
        self.nav_list.append(row)
        self._nav_rows[key] = row
        return row

    def _sync_sidebar_selection(self, key: str) -> None:
        self._syncing_nav_selection = True
        try:
            row = self._nav_rows.get(key)
            if row is not None:
                if self.nav_list.get_selected_row() is not row:
                    self.nav_list.select_row(row)
            elif not key.startswith("col:"):
                self.nav_list.unselect_all()
        finally:
            self._syncing_nav_selection = False

    def _clear_sidebar_selection(self) -> None:
        self._syncing_nav_selection = True
        try:
            self.nav_list.unselect_all()
        finally:
            self._syncing_nav_selection = False

    def _on_nav_row_selected(self, _listbox: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if self._syncing_nav_selection or row is None:
            return
        key = getattr(row, "_nav_key", None)
        if key:
            self.select_nav(key)

    # ── Main Area & HeaderBar ───────────────────────────────────────────────
    def _build_main_area(self) -> Gtk.Widget:
        tb = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        hb.set_show_start_title_buttons(False)
        hb.set_show_end_title_buttons(True)
        self._header_bar = hb

        self._sidebar_toggle = Gtk.ToggleButton(icon_name="sidebar-show-symbolic")
        self._sidebar_toggle.set_tooltip_text(_("Toggle Sidebar"))
        self._sidebar_toggle.set_visible(False)
        self.left_split.bind_property(
            "show-sidebar",
            self._sidebar_toggle,
            "active",
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE,
        )
        hb.pack_start(self._sidebar_toggle)

        self.page_title_lbl = ellipsize_label(_("Discover"), css=["store-header-title"])
        self.page_title_lbl.set_margin_start(6)
        hb.pack_start(self.page_title_lbl)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.add_css_class("spotlight-search")
        placeholder = (
            _("Search Flathub apps or Windows software...")
            if self.companions.exe_runner
            else _("Search Flathub apps...")
        )
        self.search_entry.set_placeholder_text(placeholder)
        self.search_entry.connect("search-changed", self._on_search_changed)
        hb.set_title_widget(self.search_entry)

        tb.add_top_bar(hb)

        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_vexpand(True)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        clamp = Adw.Clamp()
        clamp.set_maximum_size(1100)
        clamp.set_tightening_threshold(760)
        clamp.set_margin_top(12)
        clamp.set_margin_bottom(36)
        clamp.set_margin_start(24)
        clamp.set_margin_end(24)

        self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=26)
        self.content_box.append(Gtk.Spinner(spinning=True, margin_top=90))
        clamp.set_child(self.content_box)
        self.scroll.set_child(clamp)
        tb.set_content(self.scroll)
        return tb

    # ── Async Catalog & Live Feeds ──────────────────────────────────────────
    def _load_catalog_async(self) -> None:
        def _worker() -> None:
            count = self.engine.ensure_catalog()
            GLib.idle_add(self._on_catalog_ready, count)

        threading.Thread(target=_worker, daemon=True, name="store-catalog-load").start()

    def _on_catalog_ready(self, _count: int) -> bool:
        if self._destroyed:
            return False
        self.refresh_from_loaded_catalog(fetch_live=True)
        return False

    def refresh_from_loaded_catalog(self, *, fetch_live: bool = True) -> None:
        """Render immediately from local catalog and optionally refresh live Flathub API v2 feeds."""
        count = len(self.engine.apps)
        self.installed_badge.set_text(str(len(self.engine.installed_map)))
        if self.engine.feeds.total_downloads > 0:
            self.footer_lbl.set_text(
                _("%s downloads · %s verified")
                % (format_count(self.engine.feeds.total_downloads), f"{self.engine.feeds.verified_apps:,}")
            )
        else:
            self.footer_lbl.set_text(_("Flathub · %s apps · 0 daemon") % f"{count:,}")
        self._render_current()
        if fetch_live:
            self.engine.fetch_live_discover_async(
                lambda feeds: GLib.idle_add(self._on_live_feeds_ready, feeds)
            )

    def _on_live_feeds_ready(self, feeds: LiveDiscoverFeeds) -> bool:
        if self._destroyed:
            return False
        if feeds.total_downloads > 0:
            self.footer_lbl.set_text(
                _("%s downloads · %s verified")
                % (format_count(feeds.total_downloads), f"{feeds.verified_apps:,}")
            )
        if self.current_nav == "discover" and not self.search_entry.get_text().strip():
            vpos = self.scroll.get_vadjustment().get_value()
            self._render_current()
            GLib.idle_add(self._restore_scroll_pos, vpos)
        return False

    def _restore_scroll_pos(self, vpos: float) -> bool:
        if not self._destroyed:
            self.scroll.get_vadjustment().set_value(vpos)
        return False

    # ── Navigation & Dynamic Category Tinting ───────────────────────────────
    def select_nav(self, key: str) -> None:
        self.current_nav = key
        if not key.startswith("col:"):
            self._sync_sidebar_selection(key)
        if self.search_entry.get_text():
            self.search_entry.set_text("")

        cat_key = key.split(":", 1)[1] if key.startswith("cat:") else None
        if key.startswith("col:"):
            cid = key.split(":", 1)[1]
            col = next((c for c in CURATED_COLLECTIONS if c["id"] == cid), None)
            self.active_tint = set_window_category_tint(self, col["tint"] if col else None)
        else:
            self.active_tint = set_window_category_tint(self, cat_key)

        self._render_current()
        self.scroll.get_vadjustment().set_value(0)

        if cat_key and cat_key not in self.engine.category_live_order:
            self.engine.fetch_category_live_async(
                cat_key,
                lambda ck, _apps: GLib.idle_add(self._on_category_live_ready, ck),
            )

    def _on_category_live_ready(self, cat_key: str) -> bool:
        if self._destroyed:
            return False
        if self.current_nav == f"cat:{cat_key}" and not self.search_entry.get_text().strip():
            self._render_current()
        return False

    def set_dark_mode(self, dark: bool) -> None:
        """Force dark or light color scheme (used by CLI flag and GUI tests)."""
        sm = Adw.StyleManager.get_default()
        sm.set_color_scheme(Adw.ColorScheme.FORCE_DARK if dark else Adw.ColorScheme.FORCE_LIGHT)
        self._sync_theme()

    def _scroll_to_widget(self, widget: Gtk.Widget) -> None:
        ok, rect = widget.compute_bounds(self.content_box)
        if ok:
            self.scroll.get_vadjustment().set_value(max(0.0, rect.origin.y - 8.0))

    # ── Spotlight Search (Local FTS5 + Optional EXE Runner Banner) ──────────
    def _on_search_changed(self, _entry: Gtk.SearchEntry) -> None:
        if self._search_timer:
            GLib.source_remove(self._search_timer)
        self._search_timer = GLib.timeout_add(110, self._run_search_callback)

    def _run_search_callback(self) -> bool:
        self._search_timer = 0
        self.run_search_now()
        return False

    def run_search_now(self) -> None:
        q = self.search_entry.get_text().strip()
        if not q:
            self._sync_sidebar_selection(self.current_nav)
            self._apply_tint_for_current_nav()
            self._render_current()
            return
        self.page_title_lbl.set_text(_("Search"))
        self._clear_sidebar_selection()
        self.active_tint = set_window_category_tint(self, None)
        exe_matches, apps = self.engine.search_apps(
            q,
            limit=48,
            include_windows_alternatives=self.companions.exe_runner,
        )
        self._clear_content()
        if self.companions.exe_runner and exe_matches:
            self.content_box.append(self._build_exe_banner(q, exe_matches))
        if not apps and not (self.companions.exe_runner and exe_matches):
            self.content_box.append(
                Adw.StatusPage(
                    icon_name="edit-find-symbolic",
                    title=_("No matching Flathub apps"),
                    description=_(
                        "Try another name or search a Windows app like Photoshop, Notepad++, CPU-Z, IDM, or 7-Zip."
                    ),
                )
            )
        elif apps:
            heading = (
                _('1 result for "%(query)s"') % {"query": q}
                if len(apps) == 1
                else _('%(count)d results for "%(query)s"') % {"count": len(apps), "query": q}
            )
            self.content_box.append(
                self.discover_builder.build_3col_section(heading, apps)
            )

    def _apply_tint_for_current_nav(self) -> None:
        if self.current_nav.startswith("cat:"):
            self.active_tint = set_window_category_tint(self, self.current_nav.split(":", 1)[1])
        elif self.current_nav.startswith("col:"):
            cid = self.current_nav.split(":", 1)[1]
            col = next((c for c in CURATED_COLLECTIONS if c["id"] == cid), None)
            self.active_tint = set_window_category_tint(self, col["tint"] if col else None)
        else:
            self.active_tint = set_window_category_tint(self, None)

    def _build_exe_banner(self, query: str, matches: list[ExerunnerMatch]) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("exe-banner-card")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        inner.set_margin_top(14)
        inner.set_margin_bottom(14)
        inner.set_margin_start(16)
        inner.set_margin_end(16)

        hdr = Gtk.Box(spacing=8)
        hdr.append(Gtk.Image.new_from_icon_name("dialog-information-symbolic"))
        hdr.append(
            ellipsize_label(
                _('Looking for a Windows app matching "%s"?') % query,
                css=["store-card-title"],
            )
        )
        inner.append(hdr)

        for m in matches:
            row = Gtk.Box(spacing=10)
            app = self.engine.apps.get(m.app_id)
            app_label = app.name if app is not None else m.app_name
            desc = _("%(target)s → Native Linux app on Flathub: %(app)s") % {
                "target": m.target,
                "app": app_label,
            }
            lbl = ellipsize_label(desc, css=["store-muted"])
            lbl.set_hexpand(True)
            row.append(lbl)
            if app is not None:
                b = Gtk.Button(label=_("Inspect"))
                b.add_css_class("btn-get-soft")
                b.connect("clicked", lambda _b, a=app: self.open_app_detail(a))
                row.append(b)
            inner.append(row)

        card.append(inner)
        return card

    # ── Page Rendering ──────────────────────────────────────────────────────
    def _clear_content(self) -> None:
        while c := self.content_box.get_first_child():
            self.content_box.remove(c)

    def _render_current(self) -> None:
        self._clear_content()
        if self.current_nav == "discover":
            self.page_title_lbl.set_text(_("Discover"))
            self.discover_builder.populate_discover(self.content_box)
        elif self.current_nav == "installed":
            self.page_title_lbl.set_text(_("Installed"))
            self._render_installed()
        elif self.current_nav.startswith("col:"):
            cid = self.current_nav.split(":", 1)[1]
            col = next((c for c in CURATED_COLLECTIONS if c["id"] == cid), None)
            if col is not None:
                self.page_title_lbl.set_text(_(col["title"]))
                self.discover_builder.populate_collection_page(self.content_box, col)
            else:
                self.select_nav("discover")
        elif self.current_nav.startswith("cat:"):
            ck = self.current_nav.split(":", 1)[1]
            label_map = {k: _(lbl) for k, lbl, _ic, _sub in CATEGORIES}
            label = label_map.get(ck, ck.title())
            self.page_title_lbl.set_text(label)
            apps = self.engine.get_category_apps(ck, limit=36)
            live_tag = (
                _("Ranked by Flathub Popularity")
                if ck in self.engine.category_live_order
                else _("Top Picks")
            )
            self.content_box.append(
                self.discover_builder.build_3col_section(
                    f"{label} · {live_tag}",
                    apps,
                    show_monthly=True,
                )
            )
        else:
            # Optional companion pages (Step 13 System Apps / Step 16 Updates)
            self.page_title_lbl.set_text(_(self.current_nav.replace("_", " ").title()))
            self.content_box.append(
                Adw.StatusPage(
                    icon_name="applications-system-symbolic",
                    title=self.page_title_lbl.get_text(),
                    description=_("Companion integration connects here once the companion service is active."),
                )
            )

    def _render_installed(self) -> None:
        apps = self.engine.get_installed_apps()
        self.installed_badge.set_text(str(len(apps)))

        if not self.companions.system_updater:
            upd_card = Gtk.Box()
            upd_card.add_css_class("glass-card")
            ui = Gtk.Box(spacing=14)
            ui.set_margin_top(14)
            ui.set_margin_bottom(14)
            ui.set_margin_start(18)
            ui.set_margin_end(18)
            ui.set_hexpand(True)
            ic = Gtk.Image.new_from_icon_name("software-update-available-symbolic")
            ic.set_pixel_size(24)
            ui.append(ic)
            tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            tc.set_hexpand(True)
            tc.append(ellipsize_label(_("Flatpak App Updates"), css=["store-card-title"]))
            tc.append(
                ellipsize_label(
                    _("On-demand check & update for your installed Flathub apps · 0 background daemon"),
                    css=["store-card-summary"],
                )
            )
            ui.append(tc)
            ub = Gtk.Button(label=_("Update All Flatpaks"))
            ub.add_css_class("btn-primary-pill")
            ub.set_valign(Gtk.Align.CENTER)
            ub.connect(
                "clicked",
                lambda _b: self.toast_overlay.add_toast(
                    Adw.Toast.new(_("Flatpak transaction queue lands in the next milestone"))
                ),
            )
            ui.append(ub)
            upd_card.append(ui)
            self.content_box.append(upd_card)

        if not apps:
            self.content_box.append(
                Adw.StatusPage(
                    icon_name="folder-download-symbolic",
                    title=_("No Flatpak apps installed yet"),
                    description=_("Browse Discover to explore verified apps on Flathub."),
                )
            )
        else:
            self.content_box.append(
                self.discover_builder.build_3col_section(
                    _("Installed Flatpak Apps (%d)") % len(apps),
                    apps,
                )
            )

    # ── Lightweight Step 05 Detail Drawer Hook (Step 06 upgrades this pane) ──
    def open_app_detail(self, app: AppEntry) -> None:
        """Open the right-side 590px glass detail drawer for `app`."""
        self.selected_app = app
        while c := self.drawer_box.get_first_child():
            self.drawer_box.remove(c)

        hdr = Gtk.Box(spacing=8)
        hdr.set_margin_top(12)
        hdr.set_margin_bottom(8)
        hdr.set_margin_start(18)
        hdr.set_margin_end(12)
        hdr.append(ellipsize_label(_("App Details"), css=["store-subtle"]))
        hdr.append(Gtk.Box(hexpand=True))
        close_btn = Gtk.Button(icon_name="window-close-symbolic")
        close_btn.add_css_class("flat")
        close_btn.set_tooltip_text(_("Close (Esc)"))
        close_btn.connect("clicked", lambda _b: self.close_app_detail())
        hdr.append(close_btn)
        self.drawer_box.append(hdr)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        body.set_margin_top(4)
        body.set_margin_bottom(24)
        body.set_margin_start(18)
        body.set_margin_end(18)

        top_card = Gtk.Box()
        top_card.add_css_class("glass-card")
        t_in = Gtk.Box(spacing=14)
        t_in.set_margin_top(16)
        t_in.set_margin_bottom(16)
        t_in.set_margin_start(16)
        t_in.set_margin_end(16)
        t_in.set_hexpand(True)
        t_in.append(make_app_icon(app, 68))

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        info.set_hexpand(True)
        info.set_valign(Gtk.Align.CENTER)
        info.append(ellipsize_label(app.name, css=["store-hero-title"]))

        pub_row = Gtk.Box(spacing=6)
        if app.verified:
            pub = app.verified_by or app.developer or _("Official Publisher")
            pub_row.append(make_verified_medal(16, _("Verified by %s") % pub))
            pub_row.append(ellipsize_label(_("Verified by %s") % pub, css=["badge-verified"]))
        else:
            cp = Gtk.Label(label=_("Community packaged on Flathub"))
            cp.add_css_class("badge-tag-pill")
            pub_row.append(cp)
        info.append(pub_row)
        info.append(ellipsize_label(app.summary or app.app_id, lines=2, css=["store-card-summary"]))
        t_in.append(info)
        top_card.append(t_in)
        body.append(top_card)

        if app.description:
            desc_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            desc_card.add_css_class("glass-card")
            di = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            di.set_margin_top(14)
            di.set_margin_bottom(14)
            di.set_margin_start(16)
            di.set_margin_end(16)
            di.append(ellipsize_label(_("About"), css=["store-section-title"]))
            dl = Gtk.Label(label=app.description, xalign=0, wrap=True, selectable=True)
            dl.add_css_class("store-muted")
            di.append(dl)
            if app.homepage:
                hl = Gtk.LinkButton.new_with_label(app.homepage, _("Visit Project Website →"))
                hl.set_halign(Gtk.Align.START)
                di.append(hl)
            desc_card.append(di)
            body.append(desc_card)

        scroll.set_child(body)
        self.drawer_box.append(scroll)
        self.drawer_split.set_show_sidebar(True)

    def close_app_detail(self) -> None:
        self.drawer_split.set_show_sidebar(False)

    def _on_quick_action(self, app: AppEntry) -> None:
        # Step 07 wires real `flatpak install --system` / `flatpak run`; Step 05 opens detail preview cleanly.
        self.open_app_detail(app)


class StoreApplication(Adw.Application):
    """GTK4/Libadwaita application entry point for AnduinOS App Center."""

    def __init__(
        self,
        *,
        color_scheme: str | None = None,
        initial_page: str = "discover",
        engine: StoreEngine | None = None,
    ) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.FLAGS_NONE,
        )
        self._color_scheme = color_scheme
        self._initial_page = initial_page
        self._engine = engine
        self.window: StoreWindow | None = None

    def do_activate(self) -> None:
        if self._color_scheme == "dark":
            Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        elif self._color_scheme == "light":
            Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)

        if self.window is None:
            self.window = StoreWindow(
                self,
                engine=self._engine,
                initial_page=self._initial_page,
            )
        self.window.present()


def run_gui(
    *,
    color_scheme: str | None = None,
    initial_page: str = "discover",
) -> int:
    """Launch the graphical AnduinOS App Center application."""
    Adw.init()
    app = StoreApplication(color_scheme=color_scheme, initial_page=initial_page)
    return int(app.run([]))
