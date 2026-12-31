"""Full paginated Top Charts page (`popular`, `trending`, `favorites`, `recently-added`, `recently-updated`)."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from .engine import StoreEngine
from .i18n import _
from .models import CHART_TABS, CURATED_GLOBAL_ESSENTIALS, AppEntry, format_count
from .widgets import ellipsize_label, make_app_card, make_showcase_card


class ChartsPageBuilder:
    """Renders the dedicated Top Charts sidebar tab with 5 live Flathub charts & pagination."""

    def __init__(
        self,
        engine: StoreEngine,
        *,
        on_open_app: Callable[[AppEntry], None],
        on_quick_action: Callable[[AppEntry], None],
        on_select_chart: Callable[[str], None],
        on_load_more: Callable[[str], None],
        get_active_progress: Callable[[str], int | None],
        get_task_status: Callable[[str], str | None],
        is_chart_loading: Callable[[str], bool],
        has_chart_error: Callable[[str], bool],
    ) -> None:
        self.engine = engine
        self.on_open_app = on_open_app
        self.on_quick_action = on_quick_action
        self.on_select_chart = on_select_chart
        self.on_load_more = on_load_more
        self._get_progress = get_active_progress
        self._get_status = get_task_status
        self._is_loading = is_chart_loading
        self._has_error = has_chart_error
        self.active_chart: str = "popular"

    def populate(self, container: Gtk.Box, chart_key: str | None = None) -> int:
        """Populate `container` with the chart switcher, ranked leaderboard cards, and Load More button."""
        key = chart_key or self.active_chart
        valid_keys = {k for k, _t, _s, _ep in CHART_TABS}
        if key not in valid_keys:
            key = "popular"
        self.active_chart = key

        chart_meta = next(item for item in CHART_TABS if item[0] == key)
        _ck, raw_title, raw_subtitle, _ep = chart_meta

        apps = self.engine.get_chart_apps(key)
        loaded_pages = self.engine.chart_loaded_pages.get(key, 0)
        total_pages = self.engine.chart_total_pages.get(key, 0)
        loading = self._is_loading(key)
        has_error = self._has_error(key)

        offline_fallback = False
        if not apps and not loading:
            if key == "popular":
                apps = [
                    a
                    for a in self.engine.get_by_ids(CURATED_GLOBAL_ESSENTIALS)
                    if a.app_id != "org.mozilla.firefox"
                ]
                if not apps:
                    apps = list(self.engine.apps.values())[:30]
                offline_fallback = bool(apps)

        # 1. Clean Glass Header + 5-Chart Pill Ribbon
        header_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        header_card.add_css_class("glass-card")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        inner.set_margin_top(16)
        inner.set_margin_bottom(16)
        inner.set_margin_start(18)
        inner.set_margin_end(18)

        title_row = Gtk.Box(spacing=10)
        ic = Gtk.Image.new_from_icon_name("view-list-symbolic")
        ic.set_pixel_size(22)
        ic.set_valign(Gtk.Align.CENTER)
        title_row.append(ic)
        title_row.append(ellipsize_label(_(raw_title), css=["store-section-title"]))

        if apps:
            badge_txt = _("Top %d") % len(apps)
            badge = Gtk.Label(label=badge_txt)
            badge.add_css_class("badge-aotd-pill" if key == "popular" else "badge-tag-pill")
            badge.set_valign(Gtk.Align.CENTER)
            title_row.append(badge)
        if offline_fallback:
            off_pill = Gtk.Label(label=_("Offline Picks"))
            off_pill.add_css_class("badge-tag-pill")
            off_pill.set_valign(Gtk.Align.CENTER)
            title_row.append(off_pill)
        inner.append(title_row)

        inner.append(ellipsize_label(_(raw_subtitle), lines=2, css=["store-card-summary"]))

        # Wrap-friendly 5-chart pill bar (zero overflow even at 780px narrow width!)
        pill_flow = Gtk.FlowBox()
        pill_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        pill_flow.set_row_spacing(6)
        pill_flow.set_column_spacing(8)
        pill_flow.set_max_children_per_line(5)
        pill_flow.set_min_children_per_line(2)
        pill_flow.set_homogeneous(False)
        for ck, label, _sub, _ep_url in CHART_TABS:
            btn = Gtk.Button(label=_(label))
            btn.add_css_class("btn-primary-pill" if ck == key else "btn-get-soft")
            btn.connect("clicked", lambda _b, c=ck: self.on_select_chart(c))
            pill_flow.append(btn)
        inner.append(pill_flow)

        header_card.append(inner)
        container.append(header_card)

        # 2. Loading / Error / Empty states
        if loading and not apps:
            lbox = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=12,
                halign=Gtk.Align.CENTER,
                valign=Gtk.Align.CENTER,
            )
            lbox.set_margin_top(64)
            lbox.set_margin_bottom(64)
            sp = Gtk.Spinner(spinning=True)
            sp.set_size_request(28, 28)
            lbox.append(sp)
            lbox.append(ellipsize_label(_("Loading Flathub rankings..."), css=["store-muted"]))
            container.append(lbox)
            return 0

        if not apps:
            status = Adw.StatusPage(
                icon_name="network-offline-symbolic" if has_error else "view-list-symbolic",
                title=_("Charts unavailable offline") if has_error else _("No ranked apps available"),
                description=_("Connect to the internet to load live Flathub charts, or browse local categories."),
            )
            retry_btn = Gtk.Button(label=_("Retry"))
            retry_btn.add_css_class("btn-get-soft")
            retry_btn.set_halign(Gtk.Align.CENTER)
            retry_btn.connect("clicked", lambda _b, c=key: self.on_select_chart(c))
            status.set_child(retry_btn)
            container.append(status)
            return 0

        # 3. Top 3 Visual AppStream Podium + 2-Column Ranked Glass Card Grid (#4 .. #N)
        show_monthly = key in ("popular", "trending", "favorites")
        podium_count = 3 if len(apps) >= 3 else 0
        if podium_count:
            podium_styles = ("poster-badge-gold", "poster-badge-silver", "poster-badge-bronze")
            podium_grid = Gtk.Grid(column_homogeneous=True, column_spacing=14, row_spacing=14)
            for idx, app in enumerate(apps[:3]):
                sec_badge = ""
                if show_monthly and app.monthly_installs >= 100:
                    sec_badge = _("%s/mo") % format_count(app.monthly_installs)
                elif key == "recently-updated" and app.version:
                    ver = app.version.strip()
                    sec_badge = ver if ver.startswith("v") else f"v{ver}"
                elif key == "recently-added":
                    sec_badge = _("NEW")
                card = make_showcase_card(
                    self.engine,
                    app,
                    shot_w=300,
                    shot_h=162,
                    floating_badge=f"#{idx + 1}",
                    floating_css=podium_styles[idx],
                    secondary_badge=sec_badge,
                    summary_lines=2,
                    show_meta_line=True,
                    primary_action=(idx == 0),
                    on_open=self.on_open_app,
                    on_action=self.on_quick_action,
                    active_progress=self._get_progress(app.app_id),
                    task_status=self._get_status(app.app_id),
                )
                podium_grid.attach(card, idx, 0, 1, 1)
            container.append(podium_grid)

        rest_apps = apps[podium_count:]
        if rest_apps:
            grid = Gtk.Grid(column_homogeneous=True, column_spacing=14, row_spacing=12)
            for idx, app in enumerate(rest_apps):
                card = make_app_card(
                    app,
                    on_open=self.on_open_app,
                    on_action=self.on_quick_action,
                    show_monthly=show_monthly,
                    rank_num=podium_count + idx + 1,
                    active_progress=self._get_progress(app.app_id),
                    task_status=self._get_status(app.app_id),
                )
                grid.attach(card, idx % 2, idx // 2, 1, 1)
            container.append(grid)

        # 4. Pagination Footer ("Showing #1–#50" + "Load More")
        footer = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        footer.set_margin_top(6)
        footer.append(
            ellipsize_label(
                _("Showing #1–#%(count)d") % {"count": len(apps)},
                css=["store-subtle"],
            )
        )
        can_load_more = (loaded_pages > 0 and loaded_pages < total_pages) or (
            loaded_pages == 0 and not offline_fallback and not has_error
        )
        if loading:
            sp = Gtk.Spinner(spinning=True)
            sp.set_size_request(16, 16)
            footer.append(sp)
            footer.append(ellipsize_label(_("Loading more..."), css=["store-muted"]))
        elif can_load_more:
            next_btn = Gtk.Button(label=_("Load More"))
            next_btn.add_css_class("btn-get-soft")
            next_btn.connect("clicked", lambda _b, c=key: self.on_load_more(c))
            footer.append(next_btn)
        container.append(footer)
        return len(apps)
