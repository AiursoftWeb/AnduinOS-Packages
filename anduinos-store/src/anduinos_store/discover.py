"""8-Screen Multi-Scale Discover Editorial Feed & Curated Collections for App Center."""

from __future__ import annotations

from collections.abc import Callable
import datetime
import os
import pathlib
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from .engine import StoreEngine
from .i18n import N_, _
from .models import (
    CURATED_COLLECTIONS,
    CURATED_GLOBAL_ESSENTIALS,
    CURATED_HERO_IDS,
    CURATED_REGIONAL_ZH,
    AppEntry,
    LiveDiscoverFeeds,
    format_count,
)
from .widgets import (
    CATEGORIES,
    attach_card_activation,
    ellipsize_label,
    make_app_card,
    make_app_icon,
    make_async_media_frame,
    make_cinema_poster_card,
    make_leaderboard_row,
    make_sparkline_widget,
    make_status_or_action_widget,
    make_verified_medal,
)

_CHINA_MIRROR_MARKERS: tuple[str, ...] = (
    "ustc.edu.cn",
    "sjtu.edu.cn",
    "tuna.tsinghua.edu.cn",
    "bfsu.edu.cn",
    "iscas.ac.cn",
)

_EXTRA_SPOTLIGHT_PRESETS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (
        N_("Developer Power Tools"),
        "develop",
        N_("DEVELOPER PICKS"),
        (
            "com.visualstudio.code",
            "io.podman_desktop.PodmanDesktop",
            "io.dbeaver.DBeaverCommunity",
            "org.godotengine.Godot",
            "org.gnome.Builder",
        ),
    ),
    (
        N_("Play & Games Highlights"),
        "play",
        N_("GAMING"),
        (
            "com.heroicgameslauncher.hgl",
            "org.prismlauncher.PrismLauncher",
            "net.lutris.Lutris",
            "org.libretro.RetroArch",
            "org.DolphinEmu.dolphin-emu",
            "net.supertuxkart.SuperTuxKart",
            "com.play0ad.zeroad",
        ),
    ),
)


def is_china_region(engine: StoreEngine) -> bool:
    """Detect whether to show China regional favorites (zh locale, China Flathub mirror, or Asia/Shanghai TZ)."""
    if engine.want_zh:
        return True
    for remote in engine.remotes:
        url = (remote.url or "").lower()
        if any(marker in url for marker in _CHINA_MIRROR_MARKERS):
            return True
    tz = (os.environ.get("TZ") or "").lower()
    if "shanghai" in tz or "chongqing" in tz or "beijing" in tz:
        return True
    try:
        tz_file = pathlib.Path("/etc/timezone")
        if tz_file.is_file():
            tz_txt = tz_file.read_text(encoding="utf-8", errors="ignore").strip().lower()
            if tz_txt in ("asia/shanghai", "asia/chongqing", "asia/urumqi", "asia/harbin"):
                return True
    except OSError:
        pass
    return False


class DiscoverFeedBuilder:
    """Builds the v0.4 8-screen multi-scale Discover feed and Curated Collection subpages."""

    def __init__(
        self,
        engine: StoreEngine,
        *,
        on_open_app: Callable[[AppEntry], None],
        on_quick_action: Callable[[AppEntry], None],
        on_select_nav: Callable[[str], None],
        on_scroll_to_widget: Callable[[Gtk.Widget], None],
        get_active_progress: Callable[[str], int | None] | None = None,
        get_task_status: Callable[[str], str | None] | None = None,
    ) -> None:
        self.engine = engine
        self.on_open_app = on_open_app
        self.on_quick_action = on_quick_action
        self.on_select_nav = on_select_nav
        self.on_scroll_to_widget = on_scroll_to_widget
        self._get_progress = get_active_progress or (lambda _aid: None)
        self._get_status = get_task_status or (lambda _aid: None)

        self.hero_index: int = 0
        self.extra_spotlights_loaded: int = 0
        self.section_anchors: dict[str, Gtk.Widget] = {}
        self.rendered_sections: list[str] = []
        self._hero_box: Gtk.Box | None = None
        self._extra_spotlights_box: Gtk.Box | None = None
        self.load_more_btn: Gtk.Button | None = None

    def populate_discover(self, container: Gtk.Box) -> None:
        """Render the complete 8-screen multi-scale Discover experience into `container`."""
        feeds = self.engine.feeds
        self.section_anchors.clear()
        self.rendered_sections.clear()
        self.extra_spotlights_loaded = 0

        # 1. [XL] Daily Cinema Hero (App of the Day + Apps of the Week Carousel)
        heroes, is_aotd_first = self._select_heroes(feeds)
        if heroes:
            self._hero_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            self._populate_hero(heroes, is_aotd_first=is_aotd_first)
            container.append(self._hero_box)
            self.rendered_sections.append("hero")

        # 1b. [CHIPS] Quick-Jump Pill Ribbon
        ribbon = self._build_quick_jump_ribbon()
        container.append(ribbon)
        self.rendered_sections.append("quick_chips")

        # 2. [L] Apps of the Week (3-Col 16:9 Live Screenshot Showcase)
        visual_picks = self._select_weekly_picks(feeds, hero_first_id=heroes[0].app_id if heroes else "")
        if visual_picks:
            container.append(
                self.build_visual_spotlight_row(
                    _("Apps of the Week"),
                    visual_picks,
                    badge_text=_("WEEKLY PICKS"),
                    badge_css="badge-verified-pill",
                    see_all_cat="create",
                    see_all_label=_("Create & Media →"),
                )
            )
            self.rendered_sections.append("apps_of_week")

        # 3. [S] Popular in Your Region (Calm 3×2 Breathing Contrast Beat)
        regional_ids = CURATED_REGIONAL_ZH if is_china_region(self.engine) else CURATED_GLOBAL_ESSENTIALS
        regional = self.engine.get_by_ids(regional_ids)[:6]
        if not regional:
            regional = list(self.engine.apps.values())[:6]
        if regional:
            container.append(
                self.build_3col_section(
                    _("Popular in Your Region"),
                    regional,
                    see_all_cat="chat",
                )
            )
            self.rendered_sections.append("regional")

        # 4. [XL + S] Trending Now — Dual 50/50 Giant Rising Cinema Posters + #3–#6 Strip
        trending_all = (
            self.engine.get_by_ids(feeds.trending_ids)
            if feeds.trending_ids
            else self.engine.get_by_ids(CURATED_GLOBAL_ESSENTIALS[6:14])
        )
        if not trending_all:
            trending_all = list(self.engine.apps.values())[:6]
        if trending_all:
            tr_sec = self._build_trending_dual_posters(trending_all)
            self.section_anchors["trending"] = tr_sec
            container.append(tr_sec)
            self.rendered_sections.append("trending")

        # 5. [XL BENTO 60/40] Editor's Spotlight (60% Giant Poster + 40% 3-App Rail)
        bento_sec = self._build_bento_spotlight()
        if bento_sec is not None:
            container.append(bento_sec)
            self.rendered_sections.append("bento_spotlight")

        # 6. [L STORY CARDS] Curated Editorial Collections (auto-skips empty collections on ARM64/mirrors)
        col_sec = self._build_collections_row()
        if col_sec is not None:
            self.section_anchors["collections"] = col_sec
            container.append(col_sec)
            self.rendered_sections.append("collections")

        # 7. [L + S ASYMMETRIC SPLIT] Community Favorites w/ Live 60-Day Sparkline
        favorites = (
            self.engine.get_by_ids(feeds.favorites_ids)
            if feeds.favorites_ids
            else self.engine.get_by_ids(CURATED_GLOBAL_ESSENTIALS[:6])
        )
        if not favorites:
            favorites = list(self.engine.apps.values())[:5]
        if favorites:
            fav_sec = self._build_favorites_sparkline_split(favorites, feeds)
            self.section_anchors["favorites"] = fav_sec
            container.append(fav_sec)
            self.rendered_sections.append("favorites")

        # 8. [M WRAPPED TINTED SHELF] New on Flathub (Emerald Glass Container; auto-hides offline!)
        new_candidates = self.engine.get_by_ids(feeds.recently_added_ids) if feeds.recently_added_ids else []
        new_picks = [a for a in new_candidates if a.thumb_url][:3]
        if len(new_picks) < 3:
            for cand in new_candidates:
                if cand not in new_picks:
                    new_picks.append(cand)
                if len(new_picks) >= 3:
                    break
        if new_picks:
            new_sec = self._build_wrapped_new_shelf(new_picks)
            self.section_anchors["fresh"] = new_sec
            container.append(new_sec)
            self.rendered_sections.append("new_on_flathub")

        # 9. [S CHANGELOG STREAM] Fresh Releases & Major Updates (auto-hides offline!)
        updated_apps = self.engine.get_by_ids(feeds.recently_updated_ids) if feeds.recently_updated_ids else []
        if updated_apps:
            fr_sec = self._build_fresh_releases_stream(updated_apps[:6])
            if "fresh" not in self.section_anchors:
                self.section_anchors["fresh"] = fr_sec
            container.append(fr_sec)
            self.rendered_sections.append("fresh_releases")

        # 10. [S LEADERBOARD] Top Charts #1–#9 (3-Column Ranked Leaderboard)
        popular = (
            self.engine.get_by_ids(feeds.popular_ids)
            if feeds.popular_ids
            else self.engine.get_by_ids(CURATED_GLOBAL_ESSENTIALS)
        )
        # Firefox ships natively via APT on AnduinOS; omit duplicate Flatpak from Top Charts
        popular_filtered = [a for a in popular if a.app_id != "org.mozilla.firefox"]
        if not popular_filtered:
            popular_filtered = list(self.engine.apps.values())[:9]
        if popular_filtered:
            tc_sec = self._build_top_charts_leaderboard(popular_filtered[:9])
            self.section_anchors["charts"] = tc_sec
            container.append(tc_sec)
            self.rendered_sections.append("top_charts")

        # 11. [M PORTALS] 6 Glowing Category Glass Portals + Lazy Load More Spotlights
        container.append(self._build_category_portals())
        self.rendered_sections.append("category_portals")

        self._extra_spotlights_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        container.append(self._extra_spotlights_box)

        has_extra = any(bool(self.engine.get_by_ids(ids)) for _t, _c, _b, ids in _EXTRA_SPOTLIGHT_PRESETS)
        self.load_more_btn = Gtk.Button(label=_("Keep Exploring · Load More Visual Spotlights ↓"))
        self.load_more_btn.add_css_class("quick-chip")
        self.load_more_btn.set_halign(Gtk.Align.CENTER)
        self.load_more_btn.set_visible(has_extra)
        self.load_more_btn.connect("clicked", lambda _b: self.load_next_spotlight())
        container.append(self.load_more_btn)

    def populate_collection_page(self, container: Gtk.Box, col: dict[str, Any]) -> None:
        """Render an interactive Curated Collection subpage with back navigation and themed hero."""
        top_row = Gtk.Box(spacing=10)
        back_btn = Gtk.Button(label=_("← Back to Discover"))
        back_btn.add_css_class("quick-chip")
        back_btn.connect("clicked", lambda _b: self.on_select_nav("discover"))
        top_row.append(back_btn)
        container.append(top_row)

        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        hero.add_css_class(col["css"])
        hi = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hi.set_margin_top(22)
        hi.set_margin_bottom(22)
        hi.set_margin_start(24)
        hi.set_margin_end(24)
        hi.append(ellipsize_label(_(col["eyebrow"]), css=["collection-eyebrow"]))
        hi.append(ellipsize_label(_(col["title"]), css=["store-hero-title"]))
        hi.append(ellipsize_label(_(col["subtitle"]), lines=2, css=["store-muted"]))
        hero.append(hi)
        container.append(hero)

        apps = self.engine.get_by_ids(col["apps"])
        if apps:
            container.append(
                self.build_3col_section(
                    _("%d Handpicked Apps") % len(apps),
                    apps,
                    show_monthly=True,
                )
            )
        else:
            container.append(
                Adw.StatusPage(
                    icon_name="view-grid-symbolic",
                    title=_("No apps available for this architecture"),
                    description=_("Apps in this curated collection are not currently published for your platform or mirror."),
                )
            )

    def load_next_spotlight(self) -> bool:
        """Lazily append the next visual spotlight row; returns True if one was appended."""
        if self._extra_spotlights_box is None:
            return False
        while self.extra_spotlights_loaded < len(_EXTRA_SPOTLIGHT_PRESETS):
            title, cat_key, badge, ids = _EXTRA_SPOTLIGHT_PRESETS[self.extra_spotlights_loaded]
            self.extra_spotlights_loaded += 1
            picks = self.engine.get_by_ids(ids)[:3]
            if picks:
                self._extra_spotlights_box.append(
                    self.build_visual_spotlight_row(
                        _(title),
                        picks,
                        badge_text=_(badge),
                        badge_css="badge-verified-pill",
                        see_all_cat=cat_key,
                    )
                )
                if self.load_more_btn is not None and self.extra_spotlights_loaded >= len(_EXTRA_SPOTLIGHT_PRESETS):
                    self.load_more_btn.set_visible(False)
                return True
        if self.load_more_btn is not None:
            self.load_more_btn.set_visible(False)
        return False

    def scroll_to_anchor(self, key: str) -> bool:
        widget = self.section_anchors.get(key)
        if widget is None:
            return False
        self.on_scroll_to_widget(widget)
        return True

    def _select_heroes(self, feeds: LiveDiscoverFeeds) -> tuple[list[AppEntry], bool]:
        hero_ids: list[str] = []
        is_aotd_first = False
        if feeds.app_of_day_id and feeds.app_of_day_id in self.engine.apps:
            hero_ids.append(feeds.app_of_day_id)
            is_aotd_first = True
        for aid in feeds.apps_of_week_ids:
            if aid in self.engine.apps and aid not in hero_ids:
                hero_ids.append(aid)
        for aid in CURATED_HERO_IDS:
            if aid in self.engine.apps and aid not in hero_ids:
                hero_ids.append(aid)
        heroes = self.engine.get_by_ids(hero_ids[:5])
        if not heroes:
            heroes = list(self.engine.apps.values())[:3]
        return heroes, is_aotd_first

    def _select_weekly_picks(self, feeds: LiveDiscoverFeeds, *, hero_first_id: str) -> list[AppEntry]:
        pool: list[str] = []
        fallback_ids = (
            "com.obsproject.Studio",
            "org.kde.krita",
            "org.kde.kdenlive",
            "org.blender.Blender",
        )
        for aid in list(feeds.apps_of_week_ids) + list(fallback_ids):
            if aid in self.engine.apps and aid not in pool and aid != hero_first_id:
                pool.append(aid)
        picks = self.engine.get_by_ids(pool[:3])
        if not picks:
            picks = [a for a in self.engine.apps.values() if a.app_id != hero_first_id][:3]
        return picks

    def _populate_hero(self, heroes: list[AppEntry], *, is_aotd_first: bool) -> None:
        if self._hero_box is None or not heroes:
            return
        while child := self._hero_box.get_first_child():
            self._hero_box.remove(child)

        idx_cur = self.hero_index % len(heroes)
        app = heroes[idx_cur]

        card = Gtk.Box(spacing=22)
        card.add_css_class("hero-glass-aotd" if (idx_cur == 0 and is_aotd_first) else "hero-glass-card")
        card.set_size_request(-1, 258)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        left.set_margin_top(22)
        left.set_margin_bottom(22)
        left.set_margin_start(26)
        left.set_hexpand(True)
        left.set_valign(Gtk.Align.CENTER)

        top_row = Gtk.Box(spacing=14)
        top_row.append(make_app_icon(app, 68))
        meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        meta.set_valign(Gtk.Align.CENTER)

        pill_row = Gtk.Box(spacing=6)
        if idx_cur == 0 and is_aotd_first:
            today_str = datetime.date.today().strftime("%b %d").upper()
            ep = Gtk.Label(label=f"★ {_('APP OF THE DAY')} · {today_str}")
            ep.add_css_class("badge-aotd-pill")
        else:
            ep = Gtk.Label(label=_("APP OF THE WEEK"))
            ep.add_css_class("badge-verified-pill")
        pill_row.append(ep)
        if app.verified:
            vp_box = Gtk.Box(spacing=4)
            pub = app.verified_by or app.developer or _("Official Publisher")
            vp_box.append(make_verified_medal(15, _("Verified by %s") % pub))
            vl = Gtk.Label(label=_("Verified"))
            vl.add_css_class("badge-verified")
            vp_box.append(vl)
            pill_row.append(vp_box)
        meta.append(pill_row)
        meta.append(ellipsize_label(app.name, css=["store-hero-title"]))
        top_row.append(meta)
        left.append(top_row)

        left.append(ellipsize_label(app.summary or _("Discover on Flathub"), lines=2, css=["store-muted"]))

        btn_row = Gtk.Box(spacing=10)
        btn_row.set_margin_top(4)
        btn_row.append(
            make_status_or_action_widget(
                app,
                on_action=self.on_quick_action,
                primary=True,
                active_progress=self._get_progress(app.app_id),
                task_status=self._get_status(app.app_id),
                installed_as_open=True,
            )
        )

        info_btn = Gtk.Button(label=_("Details"))
        info_btn.add_css_class("btn-get-soft")
        info_btn.connect("clicked", lambda _b, a=app: self.on_open_app(a))
        btn_row.append(info_btn)

        if app.monthly_installs > 0:
            mi = Gtk.Label(label=_("%s/mo") % format_count(app.monthly_installs))
            mi.add_css_class("badge-tag-pill")
            mi.set_valign(Gtk.Align.CENTER)
            btn_row.append(mi)

        left.append(btn_row)
        card.append(left)

        shot_wrap = Gtk.Box()
        shot_wrap.set_margin_top(16)
        shot_wrap.set_margin_bottom(16)
        shot_wrap.set_margin_end(20)
        shot_wrap.set_hexpand(True)
        shot_wrap.set_valign(Gtk.Align.CENTER)
        media = make_async_media_frame(self.engine, app, app.thumb_url, 424, 222, min_width=220)
        attach_card_activation(media, lambda a=app: self.on_open_app(a))
        shot_wrap.append(media)
        card.append(shot_wrap)
        self._hero_box.append(card)

        if len(heroes) > 1:
            dots = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
            for idx, h_app in enumerate(heroes):
                db = Gtk.Button(label="●" if idx == idx_cur else "○")
                db.add_css_class("flat")
                db.add_css_class("hero-dot-btn")
                db.set_tooltip_text(h_app.name)
                db.connect("clicked", lambda _b, i=idx, hs=heroes, af=is_aotd_first: self._switch_hero(i, hs, af))
                dots.append(db)
            self._hero_box.append(dots)

    def _switch_hero(self, idx: int, heroes: list[AppEntry], is_aotd_first: bool) -> None:
        self.hero_index = idx
        self._populate_hero(heroes, is_aotd_first=is_aotd_first)

    def _build_quick_jump_ribbon(self) -> Gtk.Widget:
        row = Gtk.Box(spacing=8)
        chips: list[tuple[str, str, Callable[[], object]]] = [
            ("starred-symbolic", _("Trending"), lambda: self.scroll_to_anchor("trending")),
            ("view-grid-symbolic", _("Collections"), lambda: self.scroll_to_anchor("collections")),
            ("emote-love-symbolic", _("Favorites"), lambda: self.scroll_to_anchor("favorites")),
            ("software-update-available-symbolic", _("Fresh Arrivals"), lambda: self.scroll_to_anchor("fresh")),
            ("view-list-symbolic", _("Top Charts"), lambda: self.on_select_nav("charts")),
            ("input-gaming-symbolic", _("Play & Games →"), lambda: self.on_select_nav("cat:play")),
            ("applications-engineering-symbolic", _("Develop →"), lambda: self.on_select_nav("cat:develop")),
        ]
        for icon_name, label, cb in chips:
            b = Gtk.Button()
            b.add_css_class("quick-chip")
            inner = Gtk.Box(spacing=6)
            ic = Gtk.Image.new_from_icon_name(icon_name)
            ic.set_pixel_size(14)
            inner.append(ic)
            inner.append(Gtk.Label(label=label))
            b.set_child(inner)
            b.connect("clicked", lambda _b, fn=cb: fn())
            row.append(b)
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        sc.set_child(row)
        return sc

    def build_visual_spotlight_row(
        self,
        title: str,
        apps: list[AppEntry],
        *,
        badge_text: str = "",
        badge_css: str = "badge-verified-pill",
        see_all_cat: str | None = None,
        see_all_label: str | None = None,
    ) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(title, css=["store-section-title"]))
        if badge_text:
            bl = Gtk.Label(label=badge_text)
            bl.add_css_class(badge_css)
            bl.set_valign(Gtk.Align.CENTER)
            hdr.append(bl)
        hdr.append(Gtk.Box(hexpand=True))
        if see_all_cat:
            sa = Gtk.Button(label=see_all_label or _("See All →"))
            sa.add_css_class("flat")
            sa.connect("clicked", lambda _b, c=see_all_cat: self.on_select_nav(f"cat:{c}"))
            hdr.append(sa)
        sec.append(hdr)

        grid = Gtk.Grid(column_homogeneous=True, column_spacing=14)
        for idx, app in enumerate(apps[:3]):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            card.add_css_class("glass-card-interactive")
            card.set_hexpand(True)

            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            inner.set_margin_top(11)
            inner.set_margin_bottom(12)
            inner.set_margin_start(11)
            inner.set_margin_end(11)

            media = make_async_media_frame(self.engine, app, app.thumb_url, 260, 150)
            attach_card_activation(media, lambda a=app: self.on_open_app(a))
            inner.append(media)

            meta = Gtk.Box(spacing=10)
            info_click = Gtk.Box(spacing=10)
            info_click.set_hexpand(True)
            attach_card_activation(info_click, lambda a=app: self.on_open_app(a))
            info_click.append(make_app_icon(app, 38))

            tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            tc.set_hexpand(True)
            tc.set_valign(Gtk.Align.CENTER)
            nr = Gtk.Box(spacing=5)
            nr.append(ellipsize_label(app.name, css=["store-card-title"]))
            if app.verified:
                pub = app.verified_by or app.developer or _("Official Publisher")
                nr.append(make_verified_medal(14, _("Verified by %s") % pub))
            tc.append(nr)
            tc.append(ellipsize_label(app.summary or app.app_id, lines=1, css=["store-card-summary"]))
            info_click.append(tc)
            meta.append(info_click)

            meta.append(
                make_status_or_action_widget(
                    app,
                    on_action=self.on_quick_action,
                    primary=False,
                    active_progress=self._get_progress(app.app_id),
                    task_status=self._get_status(app.app_id),
                )
            )
            inner.append(meta)
            card.append(inner)
            grid.attach(card, idx, 0, 1, 1)

        sec.append(grid)
        return sec

    def build_3col_section(
        self,
        title: str,
        apps: list[AppEntry],
        *,
        see_all_cat: str | None = None,
        pill_badge: tuple[str, str] | None = None,
        show_monthly: bool = False,
    ) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(title, css=["store-section-title"]))
        if pill_badge:
            pb = Gtk.Label(label=pill_badge[0])
            pb.add_css_class(pill_badge[1])
            pb.set_valign(Gtk.Align.CENTER)
            hdr.append(pb)
        hdr.append(Gtk.Box(hexpand=True))
        if see_all_cat:
            sa = Gtk.Button(label=_("See All →"))
            sa.add_css_class("flat")
            sa.connect("clicked", lambda _b, c=see_all_cat: self.on_select_nav(f"cat:{c}"))
            hdr.append(sa)
        sec.append(hdr)

        grid = Gtk.Grid(column_homogeneous=True, column_spacing=14, row_spacing=14)
        for idx, app in enumerate(apps):
            card = make_app_card(
                app,
                on_open=self.on_open_app,
                on_action=self.on_quick_action,
                show_monthly=show_monthly,
                active_progress=self._get_progress(app.app_id),
                task_status=self._get_status(app.app_id),
            )
            grid.attach(card, idx % 3, idx // 3, 1, 1)
        sec.append(grid)
        return sec

    def _build_trending_dual_posters(self, trending: list[AppEntry]) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(_("Trending Now"), css=["store-section-title"]))
        pb = Gtk.Label(label=_("RISING"))
        pb.add_css_class("badge-trend-pill")
        pb.set_valign(Gtk.Align.CENTER)
        hdr.append(pb)
        hdr.append(Gtk.Box(hexpand=True))
        hdr.append(ellipsize_label(_("Fastest-growing on Flathub this week"), css=["store-subtle"]))
        sec.append(hdr)

        with_shots = [a for a in trending if a.thumb_url]
        top2 = with_shots[:2] if len(with_shots) >= 2 else trending[:2]
        top2_ids = {a.app_id for a in top2}
        rest = [a for a in trending if a.app_id not in top2_ids][:4]

        poster_grid = Gtk.Grid(column_homogeneous=True, column_spacing=16)
        for idx, app in enumerate(top2):
            m_str = f" · {_('%s/mo') % format_count(app.monthly_installs)}" if app.monthly_installs >= 100 else ""
            poster = make_cinema_poster_card(
                self.engine,
                app,
                shot_w=420,
                shot_h=208,
                floating_badge=f"▲ #{idx + 1} {_('RISING')}{m_str}",
                floating_css="poster-badge-flame",
                on_open=self.on_open_app,
                on_action=self.on_quick_action,
                active_progress=self._get_progress(app.app_id),
                task_status=self._get_status(app.app_id),
            )
            poster_grid.attach(poster, idx, 0, 1, 1)
        sec.append(poster_grid)

        if rest:
            strip = Gtk.Grid(column_homogeneous=True, column_spacing=12, row_spacing=12)
            for idx, app in enumerate(rest):
                card = make_app_card(
                    app,
                    on_open=self.on_open_app,
                    on_action=self.on_quick_action,
                    show_monthly=True,
                    rank_num=idx + 3,
                    active_progress=self._get_progress(app.app_id),
                    task_status=self._get_status(app.app_id),
                )
                strip.attach(card, idx % 2, idx // 2, 1, 1)
            sec.append(strip)
        return sec

    def _build_bento_spotlight(self) -> Gtk.Widget | None:
        hero_pick = None
        for aid in ("com.obsproject.Studio", "org.blender.Blender", "com.bambulab.BambuStudio", "org.kde.krita"):
            cand = self.engine.apps.get(aid)
            if cand is not None:
                hero_pick = cand
                break
        if hero_pick is None:
            return None
        rail_ids = [
            aid
            for aid in ("org.kde.krita", "org.kde.kdenlive", "org.inkscape.Inkscape", "org.gimp.GIMP")
            if aid != hero_pick.app_id and aid in self.engine.apps
        ][:3]
        rail_apps = self.engine.get_by_ids(rail_ids)

        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(_("Editor's Spotlight · Create & Stream"), css=["store-section-title"]))
        b = Gtk.Label(label=_("PRO PICKS"))
        b.add_css_class("badge-verified-pill")
        b.set_valign(Gtk.Align.CENTER)
        hdr.append(b)
        hdr.append(Gtk.Box(hexpand=True))
        sa = Gtk.Button(label=_("Create & Media →"))
        sa.add_css_class("flat")
        sa.connect("clicked", lambda _b: self.on_select_nav("cat:create"))
        hdr.append(sa)
        sec.append(hdr)

        row = Gtk.Box(spacing=16)
        sub_ov = (
            f"{_('%s/mo') % format_count(hero_pick.monthly_installs)} · {hero_pick.summary}"
            if hero_pick.monthly_installs >= 100
            else hero_pick.summary
        )
        left_poster = make_cinema_poster_card(
            self.engine,
            hero_pick,
            shot_w=480,
            shot_h=246,
            floating_badge=f"★ {_('EDITOR SPOTLIGHT · OPEN SOURCE PRO')}",
            floating_css="poster-badge-violet",
            subtitle_override=sub_ov,
            on_open=self.on_open_app,
            on_action=self.on_quick_action,
            active_progress=self._get_progress(hero_pick.app_id),
            task_status=self._get_status(hero_pick.app_id),
        )
        left_poster.set_hexpand(True)
        row.append(left_poster)

        if rail_apps:
            right_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            right_col.set_size_request(260, -1)
            for app in rail_apps:
                c = make_app_card(
                    app,
                    on_open=self.on_open_app,
                    on_action=self.on_quick_action,
                    show_monthly=True,
                    active_progress=self._get_progress(app.app_id),
                    task_status=self._get_status(app.app_id),
                )
                c.set_vexpand(True)
                right_col.append(c)
            row.append(right_col)

        sec.append(row)
        return sec

    def _build_collections_row(self) -> Gtk.Widget | None:
        populated: list[tuple[dict[str, Any], list[AppEntry]]] = []
        for col in CURATED_COLLECTIONS:
            col_apps = self.engine.get_by_ids(col["apps"])
            if col_apps:
                populated.append((col, col_apps))
        if not populated:
            return None

        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(_("Curated Collections"), css=["store-section-title"]))
        pb = Gtk.Label(label=_("STORIES"))
        pb.add_css_class("badge-verified-pill")
        pb.set_valign(Gtk.Align.CENTER)
        hdr.append(pb)
        hdr.append(Gtk.Box(hexpand=True))
        hdr.append(ellipsize_label(_("Handpicked starter kits for AnduinOS"), css=["store-subtle"]))
        sec.append(hdr)

        grid = Gtk.Grid(column_homogeneous=True, column_spacing=14)
        for idx, (col, col_apps) in enumerate(populated):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            card.add_css_class(col["css"])
            card.set_hexpand(True)
            attach_card_activation(card, lambda cid=col["id"]: self.on_select_nav(f"col:{cid}"))

            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            inner.set_margin_top(18)
            inner.set_margin_bottom(16)
            inner.set_margin_start(15)
            inner.set_margin_end(15)

            inner.append(ellipsize_label(_(col["eyebrow"]), css=["collection-eyebrow"]))
            inner.append(ellipsize_label(_(col["title"]), lines=2, css=["collection-title"]))
            inner.append(ellipsize_label(_(col["subtitle"]), lines=2, css=["store-card-summary"]))

            dock = Gtk.Box(spacing=6, halign=Gtk.Align.START)
            dock.add_css_class("collection-icon-dock")
            dock.set_margin_top(4)
            for ca in col_apps[:5]:
                dock.append(make_app_icon(ca, 28))
            inner.append(dock)

            foot = Gtk.Box(spacing=6)
            foot.set_margin_top(4)
            foot.append(ellipsize_label(_("%d curated apps") % len(col_apps), css=["store-subtle"]))
            foot.append(Gtk.Box(hexpand=True))
            foot.append(ellipsize_label(_("Explore →"), css=["badge-verified"]))
            inner.append(foot)

            card.append(inner)
            grid.attach(card, idx, 0, 1, 1)
        sec.append(grid)
        return sec

    def _build_favorites_sparkline_split(
        self,
        favorites: list[AppEntry],
        feeds: LiveDiscoverFeeds,
    ) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(_("Community Favorites"), css=["store-section-title"]))
        pb = Gtk.Label(label=_("MOST LOVED"))
        pb.add_css_class("badge-fav-pill")
        pb.set_valign(Gtk.Align.CENTER)
        hdr.append(pb)
        hdr.append(Gtk.Box(hexpand=True))
        hdr.append(ellipsize_label(_("Highest hearted gems on Flathub"), css=["store-subtle"]))
        sec.append(hdr)

        lead = self.engine.apps.get(feeds.featured_fav_id) if feeds.featured_fav_id else None
        if lead is None:
            lead = next((a for a in favorites if a.thumb_url), favorites[0])
        rest = [a for a in favorites if a.app_id != lead.app_id][:4]

        split = Gtk.Box(spacing=16)

        # Left 44%: Tall Rose-Tinted Spotlight Card w/ Live 60-Day Sparkline
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        left.add_css_class("fav-spotlight-card")
        left.set_size_request(280, -1)
        li = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        li.set_margin_top(16)
        li.set_margin_bottom(16)
        li.set_margin_start(16)
        li.set_margin_end(16)

        lh = Gtk.Box(spacing=8)
        lbadge = Gtk.Label(label=f"♥ {_('#1 COMMUNITY FAVORITE')}")
        lbadge.add_css_class("badge-fav-pill")
        lh.append(lbadge)
        lh.append(Gtk.Box(hexpand=True))
        if lead.monthly_installs >= 100:
            lm = Gtk.Label(label=_("%s/mo") % format_count(lead.monthly_installs))
            lm.add_css_class("badge-tag-pill")
            lh.append(lm)
        li.append(lh)

        media = make_async_media_frame(self.engine, lead, lead.thumb_url, 348, 166)
        attach_card_activation(media, lambda a=lead: self.on_open_app(a))
        li.append(media)

        app_row = Gtk.Box(spacing=12)
        attach_card_activation(app_row, lambda a=lead: self.on_open_app(a))
        app_row.append(make_app_icon(lead, 48))
        at = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        at.set_hexpand(True)
        at.set_valign(Gtk.Align.CENTER)
        anr = Gtk.Box(spacing=5)
        anr.append(ellipsize_label(lead.name, css=["store-card-title"]))
        if lead.verified:
            pub = lead.verified_by or lead.developer or _("Official Publisher")
            anr.append(make_verified_medal(15, _("Verified by %s") % pub))
        at.append(anr)
        at.append(ellipsize_label(lead.summary or lead.app_id, lines=2, css=["store-card-summary"]))
        app_row.append(at)
        li.append(app_row)

        if len(feeds.featured_fav_series) >= 5:
            sp_hdr = Gtk.Box()
            sp_hdr.append(ellipsize_label(_("60-Day Install Pulse"), css=["store-subtle"]))
            sp_hdr.append(Gtk.Box(hexpand=True))
            avg = Gtk.Label(label=f"~{format_count(feeds.featured_fav_avg_daily)} / {_('day')}")
            avg.add_css_class("badge-verified-pill")
            sp_hdr.append(avg)
            li.append(sp_hdr)
            li.append(make_sparkline_widget(feeds.featured_fav_series, 46))

        btn_row = Gtk.Box(spacing=8)
        btn_row.set_margin_top(2)
        act = Gtk.Button(label=_("Open") if lead.installed else _("Install"))
        act.add_css_class("btn-primary-pill")
        act.set_hexpand(True)
        act.connect("clicked", lambda _b, a=lead: self.on_quick_action(a))
        btn_row.append(act)
        det = Gtk.Button(label=_("Details"))
        det.add_css_class("btn-get-soft")
        det.connect("clicked", lambda _b, a=lead: self.on_open_app(a))
        btn_row.append(det)
        li.append(btn_row)

        left.append(li)
        split.append(left)

        # Right 56%: 4 Stacked Ranked Favorite Rows
        if rest:
            right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            right.set_hexpand(True)
            for idx, app in enumerate(rest):
                c = make_app_card(
                    app,
                    on_open=self.on_open_app,
                    on_action=self.on_quick_action,
                    show_monthly=True,
                    rank_num=idx + 2,
                    active_progress=self._get_progress(app.app_id),
                    task_status=self._get_status(app.app_id),
                )
                c.set_vexpand(True)
                right.append(c)
            split.append(right)

        sec.append(split)
        return sec

    def _build_wrapped_new_shelf(self, apps: list[AppEntry]) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.add_css_class("shelf-container-emerald")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        inner.set_margin_top(18)
        inner.set_margin_bottom(18)
        inner.set_margin_start(18)
        inner.set_margin_end(18)

        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(_("New on Flathub"), css=["store-section-title"]))
        pb = Gtk.Label(label=_("NEW ARRIVALS"))
        pb.add_css_class("badge-new-pill")
        pb.set_valign(Gtk.Align.CENTER)
        hdr.append(pb)
        hdr.append(Gtk.Box(hexpand=True))
        hdr.append(ellipsize_label(_("Brand-new apps vetted this week"), css=["store-subtle"]))
        inner.append(hdr)

        grid = Gtk.Grid(column_homogeneous=True, column_spacing=14)
        for idx, app in enumerate(apps[:3]):
            card = make_cinema_poster_card(
                self.engine,
                app,
                shot_w=260,
                shot_h=156,
                floating_badge=f"★ {_('NEW')}",
                floating_css="poster-badge-floating",
                on_open=self.on_open_app,
                on_action=self.on_quick_action,
                active_progress=self._get_progress(app.app_id),
                task_status=self._get_status(app.app_id),
            )
            grid.attach(card, idx, 0, 1, 1)
        inner.append(grid)
        box.append(inner)
        return box

    def _build_fresh_releases_stream(self, apps: list[AppEntry]) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(_("Fresh Releases & Major Updates"), css=["store-section-title"]))
        pb = Gtk.Label(label=_("JUST UPDATED"))
        pb.add_css_class("badge-standard")
        pb.set_valign(Gtk.Align.CENTER)
        hdr.append(pb)
        sec.append(hdr)

        grid = Gtk.Grid(column_homogeneous=True, column_spacing=14, row_spacing=12)
        for idx, app in enumerate(apps[:6]):
            outer = Gtk.Box(spacing=10)
            outer.add_css_class("glass-card-interactive")
            outer.set_hexpand(True)

            info_click = Gtk.Box(spacing=12)
            info_click.set_margin_top(12)
            info_click.set_margin_bottom(12)
            info_click.set_margin_start(14)
            info_click.set_hexpand(True)
            attach_card_activation(info_click, lambda a=app: self.on_open_app(a))
            info_click.append(make_app_icon(app, 46))

            tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            tc.set_hexpand(True)
            tc.set_valign(Gtk.Align.CENTER)

            nr = Gtk.Box(spacing=6)
            nr.append(ellipsize_label(app.name, css=["store-card-title"]))
            if app.verified:
                pub = app.verified_by or app.developer or _("Official Publisher")
                nr.append(make_verified_medal(14, _("Verified by %s") % pub))
            clean_ver = app.version.lstrip("vV") if app.version else ""
            ver_txt = f"⟳ v{clean_ver[:12]}" if clean_ver else f"⟳ {_('Updated')}"
            vp = Gtk.Label(label=ver_txt)
            vp.add_css_class("badge-new-pill")
            nr.append(vp)
            tc.append(nr)

            tc.append(ellipsize_label(app.summary or app.app_id, lines=2, css=["store-card-summary"]))
            info_click.append(tc)
            outer.append(info_click)

            act_wrap = Gtk.Box()
            act_wrap.set_margin_end(14)
            act_wrap.set_valign(Gtk.Align.CENTER)
            act_wrap.append(
                make_status_or_action_widget(
                    app,
                    on_action=self.on_quick_action,
                    primary=False,
                    active_progress=self._get_progress(app.app_id),
                    task_status=self._get_status(app.app_id),
                )
            )
            outer.append(act_wrap)
            grid.attach(outer, idx % 2, idx // 2, 1, 1)
        sec.append(grid)
        return sec

    def _build_top_charts_leaderboard(self, apps: list[AppEntry]) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(_("Top Charts · Most Popular Worldwide"), css=["store-section-title"]))
        pb = Gtk.Label(label=_("TOP 9"))
        pb.add_css_class("badge-aotd-pill")
        pb.set_valign(Gtk.Align.CENTER)
        hdr.append(pb)
        hdr.append(Gtk.Box(hexpand=True))
        sa = Gtk.Button(label=_("Full Charts →"))
        sa.add_css_class("flat")
        sa.connect("clicked", lambda _b: self.on_select_nav("charts"))
        hdr.append(sa)
        sec.append(hdr)

        cols_grid = Gtk.Grid(column_homogeneous=True, column_spacing=14)
        for col_idx in range(3):
            chunk = apps[col_idx * 3 : (col_idx + 1) * 3]
            if not chunk:
                continue
            col_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            col_card.add_css_class("glass-card")
            ci = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            ci.set_margin_top(8)
            ci.set_margin_bottom(8)
            ci.set_margin_start(8)
            ci.set_margin_end(8)

            for row_i, app in enumerate(chunk):
                rank = col_idx * 3 + row_i + 1
                ci.append(
                    make_leaderboard_row(
                        app,
                        rank,
                        on_open=self.on_open_app,
                        on_action=self.on_quick_action,
                        active_progress=self._get_progress(app.app_id),
                        task_status=self._get_status(app.app_id),
                    )
                )
            col_card.append(ci)
            cols_grid.attach(col_card, col_idx, 0, 1, 1)
        sec.append(cols_grid)
        return sec

    def _build_category_portals(self) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(_("Explore by Category"), css=["store-section-title"]))
        hdr.append(Gtk.Box(hexpand=True))
        hdr.append(ellipsize_label(_("Ranked by live Flathub popularity"), css=["store-subtle"]))
        sec.append(hdr)

        grid = Gtk.Grid(column_homogeneous=True, column_spacing=12, row_spacing=12)
        for idx, (key, label, icon, subtitle) in enumerate(CATEGORIES):
            tile = Gtk.Box()
            tile.add_css_class(f"cat-portal-{key}")
            tile.set_hexpand(True)
            attach_card_activation(tile, lambda k=key: self.on_select_nav(f"cat:{k}"))

            row = Gtk.Box(spacing=12)
            row.set_margin_top(14)
            row.set_margin_bottom(14)
            row.set_margin_start(16)
            row.set_margin_end(16)
            row.set_hexpand(True)

            ic = Gtk.Image.new_from_icon_name(icon)
            ic.set_pixel_size(24)
            row.append(ic)

            tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            tc.set_hexpand(True)
            tc.append(ellipsize_label(_(label), css=["store-card-title"]))
            tc.append(ellipsize_label(_(subtitle), css=["store-card-summary"]))
            row.append(tc)

            row.append(ellipsize_label("→", css=["store-muted"]))
            tile.append(row)
            grid.attach(tile, idx % 3, idx // 3, 1, 1)
        sec.append(grid)
        return sec
