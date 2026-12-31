"""Visual-first Showcase View engine for Curated Collections and Category Pages."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from .engine import StoreEngine
from .i18n import _
from .models import AppEntry, format_count, format_license
from .theme import TINT_KEYS
from .widgets import (
    CATEGORIES,
    attach_card_activation,
    ellipsize_label,
    extract_appstream_blurb,
    format_verified_publisher,
    make_app_card,
    make_app_icon,
    make_async_media_frame,
    make_hero_ambient_backdrop,
    make_showcase_card,
    make_status_or_action_widget,
    make_verified_medal,
)


def _select_hero_slides(apps: list[AppEntry], limit: int = 5) -> list[AppEntry]:
    """Pick up to `limit` showcase carousel apps, preferring apps with AppStream screenshots."""
    with_shots = [a for a in apps if a.thumb_url]
    if len(with_shots) >= limit:
        return with_shots[:limit]
    seen = {a.app_id for a in with_shots}
    out = list(with_shots)
    for app in apps:
        if app.app_id not in seen:
            out.append(app)
            seen.add(app.app_id)
        if len(out) >= limit:
            break
    return out


class ShowcasePageBuilder:
    """Renders the Showcase View archetype for Curated Collections and 6 Category pages."""

    def __init__(
        self,
        engine: StoreEngine,
        *,
        on_open_app: Callable[[AppEntry], None],
        on_quick_action: Callable[[AppEntry], None],
        on_select_nav: Callable[[str], None],
        get_active_progress: Callable[[str], int | None],
        get_task_status: Callable[[str], str | None],
        on_slide_changed: Callable[[], None] | None = None,
    ) -> None:
        self.engine = engine
        self.on_open_app = on_open_app
        self.on_quick_action = on_quick_action
        self.on_select_nav = on_select_nav
        self._get_progress = get_active_progress
        self._get_status = get_task_status
        self._on_slide_changed = on_slide_changed
        self._slide_indices: dict[str, int] = {}

    # ── Public Entry Points ────────────────────────────────────────────────
    def populate_collection(self, container: Gtk.Box, col: dict[str, Any]) -> int:
        """Render a Curated Collection in full AppStream Showcase View (zero plain list fallback)."""
        apps = self.engine.get_by_ids(col["apps"])
        installed_count = sum(1 for a in apps if a.installed)

        # 1. Compact Editorial Masthead (no oversized empty hero box)
        masthead = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        top_row = Gtk.Box(spacing=10)
        back_btn = Gtk.Button(label=_("← Back to Discover"))
        back_btn.add_css_class("quick-chip")
        back_btn.connect("clicked", lambda _b: self.on_select_nav("discover"))
        top_row.append(back_btn)
        top_row.append(Gtk.Box(hexpand=True))

        if apps:
            if installed_count > 0:
                count_txt = _("%(total)d Handpicked · %(installed)d Installed") % {
                    "total": len(apps),
                    "installed": installed_count,
                }
            else:
                count_txt = _("%d Handpicked Apps") % len(apps)
            count_pill = Gtk.Label(label=count_txt)
            count_pill.add_css_class("badge-verified-pill" if installed_count > 0 else "badge-tag-pill")
            count_pill.set_valign(Gtk.Align.CENTER)
            top_row.append(count_pill)
        masthead.append(top_row)

        title_block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        title_block.set_margin_top(4)
        title_block.append(ellipsize_label(_(col["eyebrow"]), css=["collection-eyebrow"]))
        title_block.append(ellipsize_label(_(col["title"]), css=["store-hero-title"]))
        title_block.append(ellipsize_label(_(col["subtitle"]), lines=2, css=["store-muted"]))
        masthead.append(title_block)
        container.append(masthead)

        if not apps:
            container.append(
                Adw.StatusPage(
                    icon_name="view-grid-symbolic",
                    title=_("No apps available for this architecture"),
                    description=_(
                        "Apps in this curated collection are not currently published for your platform or mirror."
                    ),
                )
            )
            return 0

        tint_key = col.get("tint") if col.get("tint") in TINT_KEYS else None
        showcase_id = f"col:{col['id']}"

        # 2. XL Interactive Hero Slideshow (anchors #1 hero cleanly with named switcher pills)
        slides = _select_hero_slides(apps, limit=5)
        hero_first_id = slides[0].app_id if slides else ""
        container.append(
            self._build_hero_carousel(
                showcase_id=showcase_id,
                slides=slides,
                tint_key=tint_key,
                badge_label=_("SHOWCASE"),
            )
        )

        # 3. Full AppStream Visual Gallery (excludes hero #1 to eliminate stacked duplicates; zero-orphan rhythm)
        below = [a for a in apps if a.app_id != hero_first_id]
        if not below:
            return len(apps)

        r_count = len(below)
        if r_count <= 4:
            cols = 3 if r_count == 3 else 2
            container.append(
                self._build_visual_grid_section(
                    title=_("Collection Showcase"),
                    badge_text=_("%d Apps") % r_count,
                    badge_css="badge-verified-pill",
                    apps=below,
                    cols=cols,
                    shot_w=300 if cols == 3 else 440,
                    shot_h=168 if cols == 3 else 210,
                    start_rank=2,
                    primary_action=True,
                    accent_badge_css="poster-badge-violet" if tint_key == "create" else "poster-badge-floating",
                )
            )
            return len(apps)

        # Exact zero-orphan split into Flagship section + More in Collection section
        if r_count % 3 == 2:
            flag_count, flag_cols, rest_cols = 2, 2, 3
        elif r_count % 3 == 1:
            flag_count, flag_cols, rest_cols = 4, 2, 3
        elif r_count == 6:
            flag_count, flag_cols, rest_cols = 2, 2, 2
        else:
            flag_count, flag_cols, rest_cols = 3, 3, 3

        flagships = below[:flag_count]
        rest = below[flag_count:]
        container.append(
            self._build_visual_grid_section(
                title=_("Featured Highlights"),
                badge_text=_("EDITOR PICKS"),
                badge_css="badge-verified-pill",
                apps=flagships,
                cols=flag_cols,
                shot_w=300 if flag_cols == 3 else 440,
                shot_h=170 if flag_cols == 3 else 214,
                start_rank=2,
                primary_action=True,
                accent_badge_css="poster-badge-violet" if tint_key == "create" else "poster-badge-floating",
            )
        )

        if rest:
            container.append(
                self._build_visual_grid_section(
                    title=_("More in This Collection"),
                    badge_text=_("%d Apps") % len(rest),
                    badge_css="badge-tag-pill",
                    apps=rest,
                    cols=rest_cols,
                    shot_w=300 if rest_cols == 3 else 440,
                    shot_h=166 if rest_cols == 3 else 196,
                    start_rank=2 + len(flagships),
                    primary_action=False,
                )
            )
        return len(apps)

    def populate_category(
        self,
        container: Gtk.Box,
        cat_key: str,
        apps: list[AppEntry],
        *,
        is_live_ranked: bool,
    ) -> int:
        """Render a Category page: Masthead + XL Hero Slideshow + 8 AppStream Showcase Cards + Directory List."""
        cat_info = next((item for item in CATEGORIES if item[0] == cat_key), None)
        cat_label = _(cat_info[1]) if cat_info else cat_key.title()
        cat_icon = cat_info[2] if cat_info else "view-grid-symbolic"
        cat_sub = _(cat_info[3]) if cat_info else ""
        tint_key = cat_key if cat_key in TINT_KEYS else None

        # 1. Compact Category Masthead (Adw.Bin ensures 22px icon stays dead-center in 44x44 plate)
        masthead = Gtk.Box(spacing=14)
        icon_plate = Adw.Bin(halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
        icon_plate.set_size_request(44, 44)
        icon_plate.set_hexpand(False)
        icon_plate.set_vexpand(False)
        icon_plate.add_css_class(f"cat-portal-{tint_key}" if tint_key else "glass-card")
        icon_plate.add_css_class("showcase-masthead-icon")
        ic = Gtk.Image.new_from_icon_name(cat_icon)
        ic.set_pixel_size(22)
        ic.set_halign(Gtk.Align.CENTER)
        ic.set_valign(Gtk.Align.CENTER)
        icon_plate.set_child(ic)
        masthead.append(icon_plate)

        title_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_col.set_hexpand(True)
        title_col.set_valign(Gtk.Align.CENTER)
        title_col.append(ellipsize_label(cat_label, css=["store-hero-title"]))
        if cat_sub:
            title_col.append(ellipsize_label(cat_sub, css=["store-muted"]))
        masthead.append(title_col)

        rank_pill = Gtk.Label(
            label=_("Ranked by Flathub Popularity") if is_live_ranked else _("Top Picks")
        )
        rank_pill.add_css_class("badge-verified-pill" if is_live_ranked else "badge-tag-pill")
        rank_pill.set_valign(Gtk.Align.CENTER)
        masthead.append(rank_pill)
        container.append(masthead)

        if not apps:
            container.append(
                Adw.StatusPage(
                    icon_name=cat_icon,
                    title=_("No apps in this category"),
                    description=_("No Flathub applications matched this category for your current platform."),
                )
            )
            return 0

        # 2. XL Category Hero Slideshow (anchors #1 hero cleanly)
        slides = _select_hero_slides(apps, limit=5)
        hero_first_id = slides[0].app_id if slides else ""
        container.append(
            self._build_hero_carousel(
                showcase_id=f"cat:{cat_key}",
                slides=slides,
                tint_key=tint_key,
                badge_label=_("CATEGORY SPOTLIGHT"),
            )
        )

        # 3. Visual AppStream Showcase (#2–#3 Flagship 2-col + #4–#9 3-col Visual Gallery; zero duplicate of Hero #1)
        below = [a for a in apps if a.app_id != hero_first_id]
        flagships = below[:2]
        visual_shelf = below[2:8]
        directory_rest = below[8:]

        if flagships:
            container.append(
                self._build_visual_grid_section(
                    title=_("Featured Highlights"),
                    badge_text=_("TOP PICKS"),
                    badge_css="badge-verified-pill",
                    apps=flagships,
                    cols=2,
                    shot_w=440,
                    shot_h=210,
                    start_rank=2,
                    primary_action=True,
                    accent_badge_css="poster-badge-flame" if is_live_ranked else "poster-badge-floating",
                )
            )

        if visual_shelf:
            shelf_cols = 3 if len(visual_shelf) >= 3 else 2
            container.append(
                self._build_visual_grid_section(
                    title=_("Visual Highlights"),
                    badge_text="",
                    badge_css="badge-tag-pill",
                    apps=visual_shelf,
                    cols=shelf_cols,
                    shot_w=300 if shelf_cols == 3 else 440,
                    shot_h=164 if shelf_cols == 3 else 196,
                    start_rank=4,
                    primary_action=False,
                )
            )

        # 4. Directory List for Remaining Apps (#9 .. #N)
        if directory_rest:
            sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            hdr = Gtk.Box(spacing=8)
            hdr.append(
                ellipsize_label(
                    _("More in %s") % cat_label,
                    css=["store-section-title"],
                )
            )
            cnt = Gtk.Label(label=str(len(directory_rest)))
            cnt.add_css_class("badge-tag-pill")
            cnt.set_valign(Gtk.Align.CENTER)
            hdr.append(cnt)
            sec.append(hdr)

            grid = Gtk.Grid(column_homogeneous=True, column_spacing=14, row_spacing=12)
            for idx, app in enumerate(directory_rest):
                card = make_app_card(
                    app,
                    on_open=self.on_open_app,
                    on_action=self.on_quick_action,
                    show_monthly=True,
                    active_progress=self._get_progress(app.app_id),
                    task_status=self._get_status(app.app_id),
                )
                grid.attach(card, idx % 3, idx // 3, 1, 1)
            sec.append(grid)
            container.append(sec)

        return len(apps)

    # ── Interactive Hero Slideshow ─────────────────────────────────────────
    def _build_hero_carousel(
        self,
        *,
        showcase_id: str,
        slides: list[AppEntry],
        tint_key: str | None,
        badge_label: str,
    ) -> Gtk.Widget:
        wrapper = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._populate_hero_carousel(
            wrapper,
            showcase_id=showcase_id,
            slides=slides,
            tint_key=tint_key,
            badge_label=badge_label,
        )
        return wrapper

    def _populate_hero_carousel(
        self,
        wrapper: Gtk.Box,
        *,
        showcase_id: str,
        slides: list[AppEntry],
        tint_key: str | None,
        badge_label: str,
    ) -> None:
        while child := wrapper.get_first_child():
            wrapper.remove(child)
        if not slides:
            return

        idx_cur = self._slide_indices.get(showcase_id, 0) % len(slides)
        self._slide_indices[showcase_id] = idx_cur
        app = slides[idx_cur]

        card = Gtk.Overlay()
        card.set_overflow(Gtk.Overflow.HIDDEN)
        hero_css = f"showcase-hero-{tint_key}" if tint_key in TINT_KEYS else "hero-glass-card"
        card.add_css_class(hero_css)
        card.set_size_request(-1, 264)
        card.set_child(make_hero_ambient_backdrop(app))

        inner = Gtk.Box(spacing=22)

        # Left column: Icon + Pill + Title + AppStream Blurb + Actions
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        left.set_margin_top(20)
        left.set_margin_bottom(20)
        left.set_margin_start(24)
        left.set_hexpand(True)
        left.set_valign(Gtk.Align.CENTER)

        top_row = Gtk.Box(spacing=14)
        top_row.append(make_app_icon(app, 64))
        meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        meta.set_valign(Gtk.Align.CENTER)

        pill_row = Gtk.Box(spacing=6)
        slide_text = (
            f"★ {badge_label} · {idx_cur + 1}/{len(slides)}"
            if len(slides) > 1
            else f"★ {badge_label}"
        )
        ep = Gtk.Label(label=slide_text)
        ep.add_css_class("badge-verified-pill")
        pill_row.append(ep)
        if app.verified:
            vp_box = Gtk.Box(spacing=4)
            vp_box.append(make_verified_medal(15, format_verified_publisher(app)))
            vl = Gtk.Label(label=_("Verified"))
            vl.add_css_class("badge-verified")
            vp_box.append(vl)
            pill_row.append(vp_box)
        meta.append(pill_row)
        meta.append(ellipsize_label(app.name, css=["store-hero-title"]))
        top_row.append(meta)
        left.append(top_row)

        blurb = extract_appstream_blurb(app, prefer_rich=True)
        left.append(ellipsize_label(blurb, lines=3, css=["store-muted"]))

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

        if app.monthly_installs >= 100:
            mi = Gtk.Label(label=_("%s/mo") % format_count(app.monthly_installs))
            mi.add_css_class("badge-tag-pill")
            mi.set_valign(Gtk.Align.CENTER)
            btn_row.append(mi)
        else:
            lic = format_license(app.license)
            if lic and len(lic) <= 20:
                lp = Gtk.Label(label=lic)
                lp.add_css_class("badge-tag-pill")
                lp.set_valign(Gtk.Align.CENTER)
                btn_row.append(lp)

        left.append(btn_row)
        inner.append(left)

        # Right column: Live 16:9 AppStream Screenshot
        shot_wrap = Gtk.Box()
        shot_wrap.set_margin_top(14)
        shot_wrap.set_margin_bottom(14)
        shot_wrap.set_margin_end(18)
        shot_wrap.set_hexpand(True)
        shot_wrap.set_valign(Gtk.Align.CENTER)
        media = make_async_media_frame(
            self.engine,
            app,
            app.thumb_url,
            436,
            228,
            min_width=190,
            frameless=True,
            hero_mode=True,
            fallback_show_icon=False,
        )
        attach_card_activation(media, lambda a=app: self.on_open_app(a))
        shot_wrap.append(media)
        inner.append(shot_wrap)
        card.add_overlay(inner)
        card.set_measure_overlay(inner, True)
        wrapper.append(card)

        # Interactive Slide Controls (Prev + Named App Switcher Chips + Next)
        if len(slides) > 1:
            controls = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
            controls.set_margin_top(2)

            prev_btn = Gtk.Button(icon_name="go-previous-symbolic")
            prev_btn.add_css_class("showcase-nav-btn")
            prev_btn.set_tooltip_text(_("Previous spotlight"))
            prev_btn.set_valign(Gtk.Align.CENTER)
            prev_btn.connect(
                "clicked",
                lambda _b: self._switch_slide(
                    wrapper,
                    showcase_id=showcase_id,
                    slides=slides,
                    new_index=(idx_cur - 1) % len(slides),
                    tint_key=tint_key,
                    badge_label=badge_label,
                ),
            )
            controls.append(prev_btn)

            chip_strip = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
            for idx, s_app in enumerate(slides):
                cb = Gtk.Button()
                cb.add_css_class("showcase-slide-chip-active" if idx == idx_cur else "showcase-slide-chip")
                cb.set_tooltip_text(s_app.name)
                c_inner = Gtk.Box(spacing=6)
                c_inner.append(make_app_icon(s_app, 16))
                lbl = ellipsize_label(s_app.name, max_chars=14)
                lbl.set_width_chars(-1)
                c_inner.append(lbl)
                cb.set_child(c_inner)
                cb.connect(
                    "clicked",
                    lambda _b, i=idx: self._switch_slide(
                        wrapper,
                        showcase_id=showcase_id,
                        slides=slides,
                        new_index=i,
                        tint_key=tint_key,
                        badge_label=badge_label,
                    ),
                )
                chip_strip.append(cb)
            chip_scroll = Gtk.ScrolledWindow()
            chip_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
            chip_scroll.set_propagate_natural_width(True)
            chip_scroll.set_propagate_natural_height(True)
            chip_scroll.set_child(chip_strip)
            controls.append(chip_scroll)

            next_btn = Gtk.Button(icon_name="go-next-symbolic")
            next_btn.add_css_class("showcase-nav-btn")
            next_btn.set_tooltip_text(_("Next spotlight"))
            next_btn.set_valign(Gtk.Align.CENTER)
            next_btn.connect(
                "clicked",
                lambda _b: self._switch_slide(
                    wrapper,
                    showcase_id=showcase_id,
                    slides=slides,
                    new_index=(idx_cur + 1) % len(slides),
                    tint_key=tint_key,
                    badge_label=badge_label,
                ),
            )
            controls.append(next_btn)
            wrapper.append(controls)

    def _switch_slide(
        self,
        wrapper: Gtk.Box,
        *,
        showcase_id: str,
        slides: list[AppEntry],
        new_index: int,
        tint_key: str | None,
        badge_label: str,
    ) -> None:
        self._slide_indices[showcase_id] = new_index % len(slides)
        self._populate_hero_carousel(
            wrapper,
            showcase_id=showcase_id,
            slides=slides,
            tint_key=tint_key,
            badge_label=badge_label,
        )
        if self._on_slide_changed is not None:
            self._on_slide_changed()

    # ── Reusable Visual AppStream Grid Section ─────────────────────────────
    def _build_visual_grid_section(
        self,
        *,
        title: str,
        badge_text: str,
        badge_css: str,
        apps: list[AppEntry],
        cols: int,
        shot_w: int,
        shot_h: int,
        start_rank: int,
        primary_action: bool,
        accent_badge_css: str = "poster-badge-floating",
    ) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(title, css=["store-section-title"]))
        if badge_text:
            bl = Gtk.Label(label=badge_text)
            bl.add_css_class(badge_css)
            bl.set_valign(Gtk.Align.CENTER)
            hdr.append(bl)
        sec.append(hdr)

        grid = Gtk.Grid(column_homogeneous=True, column_spacing=14, row_spacing=14)
        for idx, app in enumerate(apps):
            rank = start_rank + idx
            floating_badge = f"#{rank}"
            sec_badge = (
                _("%s/mo") % format_count(app.monthly_installs)
                if app.monthly_installs >= 100
                else ""
            )
            card = make_showcase_card(
                self.engine,
                app,
                shot_w=shot_w,
                shot_h=shot_h,
                floating_badge=floating_badge,
                floating_css=accent_badge_css if idx < 2 else "poster-badge-floating",
                secondary_badge=sec_badge,
                summary_lines=2,
                show_meta_line=True,
                primary_action=primary_action,
                on_open=self.on_open_app,
                on_action=self.on_quick_action,
                active_progress=self._get_progress(app.app_id),
                task_status=self._get_status(app.app_id),
            )
            grid.attach(card, idx % cols, idx // cols, 1, 1)
        sec.append(grid)
        return sec
