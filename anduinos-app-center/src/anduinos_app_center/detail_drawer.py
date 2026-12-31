"""590px right-side Glass Card Detail Drawer and interactive screenshot Lightbox."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from .engine import StoreEngine
from .i18n import _
from .models import AppEntry, AppLiveDetail, format_bytes, format_count, format_license
from .widgets import (
    attach_card_activation,
    ellipsize_label,
    format_verified_publisher,
    make_app_icon,
    make_async_media_frame,
    make_sparkline_widget,
    make_verified_medal,
)


@dataclass
class LightboxState:
    """Typed handle to an open screenshot Lightbox dialog and its slide controls."""

    dialog: Adw.Dialog
    step_slide: Callable[[int], None]
    jump_to: Callable[[int], None]
    handle_key: Callable[[Gtk.EventControllerKey | None, int, int, Gdk.ModifierType], bool]
    counter_label: Gtk.Label


class DetailDrawerController:
    """Manages the 590px slide-in glass detail drawer, live Flathub refresh, and Lightbox."""

    def __init__(
        self,
        parent_window: Gtk.Window,
        engine: StoreEngine,
        drawer_split: Adw.OverlaySplitView,
        drawer_box: Gtk.Box,
        *,
        on_action: Callable[[str, AppEntry], None],
        get_active_progress: Callable[[str], int | None] | None = None,
        get_task_status: Callable[[str], str | None] | None = None,
    ) -> None:
        self.parent_window = parent_window
        self.engine = engine
        self.drawer_split = drawer_split
        self.drawer_box = drawer_box
        self.on_action = on_action
        self._get_progress = get_active_progress or (lambda _aid: None)
        self._get_status = get_task_status or (lambda _aid: None)

        self.selected_app: AppEntry | None = None
        self.current_live: AppLiveDetail | None = None
        self.rendered_sections: list[str] = []
        self.history_stack: list[AppEntry] = []
        self.drawer_scroll: Gtk.ScrolledWindow | None = None
        self.lightbox_state: LightboxState | None = None
        self._action_col: Gtk.Box | None = None
        self._action_progress_bar: Gtk.ProgressBar | None = None
        self._action_app_id: str = ""
        self._lightbox_index: int = 0
        self._lightbox_urls: list[str] = []
        self._request_seq: int = 0
        self._destroyed: bool = False

    def mark_destroyed(self) -> None:
        self._destroyed = True
        self.close_lightbox()

    @property
    def active_lightbox(self) -> Adw.Dialog | None:
        return self.lightbox_state.dialog if self.lightbox_state is not None else None

    @property
    def is_open(self) -> bool:
        return bool(self.drawer_split.get_show_sidebar())

    def open_app(
        self,
        app: AppEntry,
        *,
        push_history: bool = False,
        fetch_live: bool = True,
    ) -> None:
        """Open the right-side detail drawer for `app` and asynchronously enrich via Flathub API v2."""
        if push_history and self.selected_app is not None and self.selected_app.app_id != app.app_id:
            self.history_stack.append(self.selected_app)
            if len(self.history_stack) > 12:
                self.history_stack.pop(0)
        elif not push_history:
            self.history_stack.clear()

        self.selected_app = app
        self._request_seq += 1
        seq = self._request_seq

        cached = self.engine.api.get_cached_detail(app.app_id)
        self.current_live = cached
        self._render(app, live=cached, loading=(cached is None and fetch_live))
        self.drawer_split.set_show_sidebar(True)

        if fetch_live and cached is None:
            self.engine.fetch_app_detail_async(
                app,
                lambda detail, aid=app.app_id, rseq=seq: GLib.idle_add(
                    self._on_live_detail_ready, aid, rseq, detail
                ),
            )

    def go_back(self) -> bool:
        """Navigate back to the previously inspected sibling app if history is non-empty."""
        if not self.history_stack:
            return False
        prev = self.history_stack.pop()
        self.selected_app = prev
        self._request_seq += 1
        seq = self._request_seq
        cached = self.engine.api.get_cached_detail(prev.app_id)
        self.current_live = cached
        self._render(prev, live=cached, loading=(cached is None))
        if cached is None:
            self.engine.fetch_app_detail_async(
                prev,
                lambda detail, aid=prev.app_id, rseq=seq: GLib.idle_add(
                    self._on_live_detail_ready, aid, rseq, detail
                ),
            )
        return True

    def refresh_current(self) -> None:
        """Re-render the open drawer in-place (e.g. after install/uninstall completion)."""
        if self.selected_app is None or not self.is_open:
            return
        vpos = self._get_scroll_pos()
        cached = self.engine.api.get_cached_detail(self.selected_app.app_id) or self.current_live
        self._render(self.selected_app, live=cached, loading=False)
        GLib.idle_add(self._restore_scroll_pos, vpos)

    def update_task_progress(self, app_id: str, progress: int) -> bool:
        """Mutate only the open drawer's ProgressBar in-place (zero DOM rebuild on ticks)."""
        if (
            self._destroyed
            or not self.is_open
            or self.selected_app is None
            or self.selected_app.app_id != app_id
            or self._action_progress_bar is None
            or self._action_app_id != app_id
        ):
            return False
        clamped = max(0, min(100, int(progress)))
        self._action_progress_bar.set_fraction(clamped / 100.0)
        self._action_progress_bar.set_text(f"{clamped}%")
        return True

    def refresh_actions_in_place(self, app_id: str) -> bool:
        """Rebuild only the 1-2 action buttons inside the open drawer on task state transitions."""
        if (
            self._destroyed
            or not self.is_open
            or self.selected_app is None
            or self.selected_app.app_id != app_id
            or self._action_col is None
        ):
            return False
        while c := self._action_col.get_first_child():
            self._action_col.remove(c)
        self._populate_actions(self._action_col, self.selected_app)
        return True

    def close(self) -> None:
        self.close_lightbox()
        self.drawer_split.set_show_sidebar(False)

    def close_lightbox(self) -> None:
        if self.lightbox_state is not None:
            dlg = self.lightbox_state.dialog
            self.lightbox_state = None
            try:
                dlg.close()
            except Exception:
                pass

    def _on_live_detail_ready(self, app_id: str, seq: int, detail: AppLiveDetail) -> bool:
        if self._destroyed or seq != self._request_seq:
            return False
        if self.selected_app is None or self.selected_app.app_id != app_id or not self.is_open:
            return False
        self.current_live = detail
        vpos = self._get_scroll_pos()
        self._render(self.selected_app, live=detail, loading=False)
        GLib.idle_add(self._restore_scroll_pos, vpos)
        return False

    def _get_scroll_pos(self) -> float:
        if self.drawer_scroll is None:
            return 0.0
        return float(self.drawer_scroll.get_vadjustment().get_value())

    def _restore_scroll_pos(self, vpos: float) -> bool:
        if not self._destroyed and self.drawer_scroll is not None:
            adj = self.drawer_scroll.get_vadjustment()
            upper = max(0.0, adj.get_upper() - adj.get_page_size())
            adj.set_value(min(max(0.0, vpos), upper))
        return False

    # ── Drawer Body Rendering ───────────────────────────────────────────────
    def _render(
        self,
        app: AppEntry,
        *,
        live: AppLiveDetail | None,
        loading: bool = False,
    ) -> None:
        while child := self.drawer_box.get_first_child():
            self.drawer_box.remove(child)
        self.rendered_sections.clear()

        # Top Drawer Header Bar
        hdr = Gtk.Box(spacing=8)
        hdr.set_margin_top(12)
        hdr.set_margin_bottom(8)
        hdr.set_margin_start(16)
        hdr.set_margin_end(12)

        if self.history_stack:
            prev_app = self.history_stack[-1]
            back_btn = Gtk.Button()
            back_btn.add_css_class("drawer-back-btn")
            bb = Gtk.Box(spacing=5)
            bic = Gtk.Image.new_from_icon_name("go-previous-symbolic")
            bic.set_pixel_size(14)
            bb.append(bic)
            bb.append(ellipsize_label(prev_app.name, max_chars=18))
            back_btn.set_child(bb)
            back_btn.set_tooltip_text(_("Back to %s") % prev_app.name)
            back_btn.connect("clicked", lambda _b: self.go_back())
            hdr.append(back_btn)
        else:
            hdr.append(ellipsize_label(_("App Details"), css=["store-subtle"]))

        if live is not None and (live.installs_total > 0 or live.download_bytes > 0):
            ld = Gtk.Label(label=f"● {_('Live Flathub Stats')}")
            ld.add_css_class("badge-live-dot")
            hdr.append(ld)
        elif loading:
            sp = Gtk.Spinner(spinning=True)
            sp.set_size_request(14, 14)
            hdr.append(sp)

        hdr.append(Gtk.Box(hexpand=True))

        close_btn = Gtk.Button(icon_name="window-close-symbolic")
        close_btn.add_css_class("flat")
        close_btn.set_tooltip_text(_("Close (Esc)"))
        close_btn.connect("clicked", lambda _b: self.close())
        hdr.append(close_btn)
        self.drawer_box.append(hdr)

        # Scrollable Content Body
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.drawer_scroll = scroll

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        body.set_margin_top(4)
        body.set_margin_bottom(28)
        body.set_margin_start(16)
        body.set_margin_end(16)

        # 1. Top Hero Header Card
        body.append(self._build_hero_card(app))
        self.rendered_sections.append("hero_card")

        # 2. 4-Stat Micro-Card Strip (Download Size / Installed Size / Flathub Installs / Version)
        body.append(self._build_stats_grid(app, live))
        self.rendered_sections.append("stats_grid")

        # 3. Live 60-Day Install Trend Sparkline Card (Native Cairo)
        if live is not None and len(live.daily_series) >= 5:
            body.append(self._build_sparkline_card(live))
            self.rendered_sections.append("sparkline")

        # 4. Horizontal Multi-Screenshot Gallery w/ Click-to-Zoom Lightbox (deduplicated)
        raw_gallery = list(app.screenshots) if app.screenshots else ([app.thumb_url] if app.thumb_url else [])
        gallery_urls = list(dict.fromkeys(u.strip() for u in raw_gallery if u and u.strip()))
        if gallery_urls:
            body.append(self._build_gallery_card(app, gallery_urls[:6]))
            self.rendered_sections.append("gallery")

        # 5. Live 'What's New' Release Notes Card
        if live is not None and live.whats_new_text:
            body.append(self._build_whats_new_card(live))
            self.rendered_sections.append("whats_new")

        # 6. Full About Description & Metadata Card
        body.append(self._build_about_card(app))
        self.rendered_sections.append("about")

        # 7. Real Pre-Install 3-Tier Human Permissions & Safety Card
        body.append(self._build_permissions_card(app, live))
        self.rendered_sections.append("permissions")

        # 8. Clickable 'More by <Developer>' Sibling Cards
        if live is not None and live.more_by_dev_ids:
            dev_apps = [a for a in self.engine.get_by_ids(live.more_by_dev_ids) if a.app_id != app.app_id]
            if dev_apps:
                body.append(self._build_more_by_dev_card(app, live, dev_apps[:4]))
                self.rendered_sections.append("more_by_dev")

        scroll.set_child(body)
        self.drawer_box.append(scroll)

    def _build_hero_card(self, app: AppEntry) -> Gtk.Widget:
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
        info.append(ellipsize_label(app.name, lines=2, css=["drawer-app-title"]))

        pub_row = Gtk.Box(spacing=6)
        if app.verified:
            verified_text = format_verified_publisher(app)
            pub_row.append(make_verified_medal(16, _("Verified official publisher")))
            vl = ellipsize_label(verified_text, css=["badge-verified"])
            vl.set_tooltip_text(verified_text)
            pub_row.append(vl)
        else:
            remote_label = "Flathub" if (getattr(app, "remote_name", "") or "flathub").lower() == "flathub" else app.remote_name
            cp_text = _("Community packaged on %s") % remote_label
            cp = ellipsize_label(cp_text, css=["badge-tag-pill"])
            cp.set_tooltip_text(cp_text)
            pub_row.append(cp)
        info.append(pub_row)
        info.append(ellipsize_label(app.summary or app.app_id, lines=2, css=["store-card-summary"]))
        t_in.append(info)

        act_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER)
        self._action_col = act_col
        self._populate_actions(act_col, app)
        t_in.append(act_col)

        top_card.append(t_in)
        return top_card

    def _populate_actions(self, box: Gtk.Box, app: AppEntry) -> None:
        self._action_progress_bar = None
        self._action_app_id = app.app_id
        progress = self._get_progress(app.app_id)
        status = self._get_status(app.app_id)
        if progress is not None:
            bar = Gtk.ProgressBar(fraction=max(0.0, min(1.0, progress / 100.0)))
            bar.set_size_request(112, -1)
            bar.set_show_text(True)
            bar.set_text(_("Queued") if status == "queued" else f"{progress}%")
            self._action_progress_bar = bar
            box.append(bar)
            cb = Gtk.Button(label=_("Cancel"))
            cb.add_css_class("btn-get-soft")
            cb.connect("clicked", lambda _b, a=app: self.on_action("cancel", a))
            box.append(cb)
        elif app.installed:
            if app.update_available:
                upb = Gtk.Button(label=_("Update"))
                upb.add_css_class("btn-primary-pill")
                upb.connect("clicked", lambda _b, a=app: self.on_action("update", a))
                box.append(upb)
            ob = Gtk.Button(label=_("Open"))
            ob.add_css_class("btn-get-soft" if app.update_available else "btn-primary-pill")
            ob.connect("clicked", lambda _b, a=app: self.on_action("open", a))
            box.append(ob)
            ub = Gtk.Button(label=_("Uninstall"))
            ub.add_css_class("btn-danger-pill")
            ub.connect("clicked", lambda _b, a=app: self.on_action("uninstall", a))
            box.append(ub)
        else:
            ib = Gtk.Button(label=_("Install"))
            ib.add_css_class("btn-primary-pill")
            ib.connect("clicked", lambda _b, a=app: self.on_action("install", a))
            box.append(ib)

    def _build_stats_grid(self, app: AppEntry, live: AppLiveDetail | None) -> Gtk.Widget:
        dl_str = format_bytes(live.download_bytes) if (live and live.download_bytes > 0) else "—"
        inst_str = (
            format_bytes(live.installed_bytes)
            if (live and live.installed_bytes > 0)
            else (app.installed_size or "—")
        )
        if live and live.installs_total > 0:
            tot_label = _("FLATHUB INSTALLS")
            tot_str = _("%s total") % format_count(live.installs_total)
        else:
            tot_label = _("LICENSE")
            tot_str = format_license(app.license) or _("Not specified")
        ver_str = (
            (live.whats_new_version if live and live.whats_new_version else "")
            or app.installed_version
            or app.version
            or _("Latest")
        )

        stats = Gtk.Grid(column_homogeneous=True, column_spacing=8, row_spacing=8)
        items = (
            (_("DOWNLOAD SIZE"), dl_str),
            (_("INSTALLED SIZE"), inst_str),
            (tot_label, tot_str),
            (_("VERSION"), ver_str),
        )
        for idx, (label, val) in enumerate(items):
            tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            tile.add_css_class("glass-card")
            ti = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            ti.set_margin_top(9)
            ti.set_margin_bottom(9)
            ti.set_margin_start(11)
            ti.set_margin_end(11)
            ti.append(ellipsize_label(label, css=["drawer-stat-label"]))
            val_lbl = ellipsize_label(val, css=["store-card-title"])
            if len(val) > 14:
                val_lbl.set_tooltip_text(val)
            ti.append(val_lbl)
            tile.append(ti)
            stats.attach(tile, idx % 2, idx // 2, 1, 1)
        return stats

    def _build_sparkline_card(self, live: AppLiveDetail) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("glass-card")
        si = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        si.set_margin_top(12)
        si.set_margin_bottom(10)
        si.set_margin_start(14)
        si.set_margin_end(14)

        sh = Gtk.Box(spacing=8)
        sh.append(ellipsize_label(_("Install Activity · Last 60 Days"), css=["store-card-title"]))
        sh.append(Gtk.Box(hexpand=True))
        avg_lbl = Gtk.Label(label=f"~{format_count(live.avg_daily)} / {_('day')}")
        avg_lbl.add_css_class("badge-verified-pill")
        sh.append(avg_lbl)
        si.append(sh)

        si.append(make_sparkline_widget(live.daily_series, height=62))
        card.append(si)
        return card

    def _build_gallery_card(self, app: AppEntry, urls: list[str]) -> Gtk.Widget:
        gal_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        gal_card.add_css_class("glass-card")

        # When screenshots are blocked/circuit-broken and none are cached locally,
        # display a single clean brand-tinted frosted showcase instead of duplicate icons.
        cached_urls = [u for u in urls if self.engine.api.get_cached_screenshot_path(u) is not None]
        if self.engine.api.screenshot_circuit_open and not cached_urls:
            showcase = make_async_media_frame(
                self.engine,
                app,
                "",
                520,
                190,
                min_width=240,
            )
            showcase.set_margin_top(12)
            showcase.set_margin_bottom(12)
            showcase.set_margin_start(14)
            showcase.set_margin_end(14)
            gal_card.append(showcase)
            return gal_card

        gal_hdr = Gtk.Box(spacing=8)
        gal_hdr.set_margin_top(12)
        gal_hdr.set_margin_start(14)
        gal_hdr.set_margin_end(14)
        gal_hdr.append(ellipsize_label(_("Screenshots (%d)") % len(urls), css=["store-card-title"]))
        gal_hdr.append(Gtk.Box(hexpand=True))
        zoom_row = Gtk.Box(spacing=4)
        zic = Gtk.Image.new_from_icon_name("zoom-in-symbolic")
        zic.set_pixel_size(13)
        zoom_row.append(zic)
        zoom_row.append(ellipsize_label(_("Click to zoom"), css=["store-subtle"]))
        gal_hdr.append(zoom_row)
        gal_card.append(gal_hdr)

        gal_scroll = Gtk.ScrolledWindow()
        gal_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        gal_scroll.set_min_content_height(228)

        gal_row = Gtk.Box(spacing=10)
        gal_row.set_margin_top(4)
        gal_row.set_margin_bottom(12)
        gal_row.set_margin_start(14)
        gal_row.set_margin_end(14)

        for idx, s_url in enumerate(urls):
            frame = make_async_media_frame(
                self.engine,
                app,
                s_url,
                340,
                204,
                min_width=320,
            )
            attach_card_activation(frame, lambda i=idx, a=app, us=urls: self.open_lightbox(a, us, i))
            gal_row.append(frame)

        gal_scroll.set_child(gal_row)
        gal_card.append(gal_scroll)
        return gal_card

    def _build_whats_new_card(self, live: AppLiveDetail) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("glass-card")
        wi = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        wi.set_margin_top(14)
        wi.set_margin_bottom(14)
        wi.set_margin_start(16)
        wi.set_margin_end(16)

        wh = Gtk.Box(spacing=8)
        ver = live.whats_new_version or _("Latest")
        wh.append(ellipsize_label(_("What's New in %s") % ver, css=["drawer-section-title"]))
        wh.append(Gtk.Box(hexpand=True))
        if live.whats_new_date:
            wh.append(ellipsize_label(live.whats_new_date, css=["store-subtle"]))
        wi.append(wh)

        wl = Gtk.Label(label=live.whats_new_text, xalign=0, wrap=True, selectable=True)
        wl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        wl.add_css_class("store-muted")
        wi.append(wl)
        card.append(wi)
        return card

    def _build_about_card(self, app: AppEntry) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("glass-card")
        di = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        di.set_margin_top(14)
        di.set_margin_bottom(14)
        di.set_margin_start(16)
        di.set_margin_end(16)

        di.append(ellipsize_label(_("About"), css=["drawer-section-title"]))
        desc_text = app.description or app.summary or app.app_id
        dl = Gtk.Label(label=desc_text, xalign=0, wrap=True, selectable=True)
        dl.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        dl.add_css_class("store-muted")
        di.append(dl)

        # Compact technical metadata strip (App ID · Remote · License)
        meta_bits = [app.app_id]
        if app.remote_name:
            meta_bits.append(app.remote_name)
        clean_lic = format_license(app.license)
        if clean_lic:
            meta_bits.append(clean_lic)
        meta_text = " · ".join(meta_bits)
        meta_lbl = ellipsize_label(meta_text, css=["store-subtle"])
        meta_lbl.set_tooltip_text(meta_text)
        meta_lbl.set_margin_top(2)
        di.append(meta_lbl)

        homepage = (app.homepage or "").strip()
        if homepage.startswith(("https://", "http://")):
            hl = Gtk.LinkButton.new_with_label(homepage, _("Visit Project Website →"))
            hl.set_halign(Gtk.Align.START)
            di.append(hl)

        card.append(di)
        return card

    def _build_permissions_card(self, app: AppEntry, live: AppLiveDetail | None) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class("glass-card")
        pi = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        pi.set_margin_top(14)
        pi.set_margin_bottom(16)
        pi.set_margin_start(16)
        pi.set_margin_end(16)

        ph = Gtk.Box(spacing=8)
        ph.append(ellipsize_label(_("Permissions & Safety"), css=["drawer-section-title"]))
        ph.append(Gtk.Box(hexpand=True))
        cached_live = self.engine.api.get_cached_detail(app.app_id)
        has_verified_manifest = bool(
            (live is not None and live.real_permissions)
            or (cached_live is not None and cached_live.real_permissions)
        )
        if has_verified_manifest:
            rp = Gtk.Label(label=_("Permissions from Flathub"))
            rp.add_css_class("badge-standard")
            ph.append(rp)
        elif self.engine.has_installed_manifest_permissions(app):
            rp = Gtk.Label(label=_("Installed Manifest"))
            rp.add_css_class("badge-standard")
            ph.append(rp)
        pi.append(ph)

        level_labels = {
            "safe": _("Safe"),
            "standard": _("Standard"),
            "broad": _("Broad"),
        }
        badges = self.engine.get_permission_badges(app, live=live)
        for pb in badges:
            prow = Gtk.Box(spacing=10)
            ic = Gtk.Image.new_from_icon_name(pb.icon_name)
            ic.set_pixel_size(17)
            ic.set_valign(Gtk.Align.CENTER)
            prow.append(ic)

            ptxt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            ptxt.set_hexpand(True)
            ptxt.append(ellipsize_label(pb.title, css=["store-card-title"]))
            ptxt.append(ellipsize_label(pb.detail, lines=2, css=["store-card-summary"]))
            prow.append(ptxt)

            lvl_key = pb.level if pb.level in level_labels else "standard"
            lvl = Gtk.Label(label=level_labels[lvl_key])
            lvl.add_css_class(f"badge-{lvl_key}")
            lvl.set_valign(Gtk.Align.CENTER)
            prow.append(lvl)
            pi.append(prow)

        card.append(pi)
        return card

    def _build_more_by_dev_card(
        self,
        app: AppEntry,
        live: AppLiveDetail,
        dev_apps: list[AppEntry],
    ) -> Gtk.Widget:
        mc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        mc.add_css_class("glass-card")
        mi = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        mi.set_margin_top(14)
        mi.set_margin_bottom(14)
        mi.set_margin_start(16)
        mi.set_margin_end(16)

        dev_label = live.developer_label or app.developer or _("Publisher")
        mi.append(ellipsize_label(_("More by %s") % dev_label, css=["drawer-section-title"]))

        dg = Gtk.Grid(column_homogeneous=True, column_spacing=8, row_spacing=8)
        for idx, sibling in enumerate(dev_apps[:4]):
            tile = Gtk.Box(spacing=8)
            tile.add_css_class("glass-card-interactive")
            tile.set_hexpand(True)
            attach_card_activation(tile, lambda a=sibling: self.open_app(a, push_history=True))

            dr = Gtk.Box(spacing=8)
            dr.set_margin_top(8)
            dr.set_margin_bottom(8)
            dr.set_margin_start(10)
            dr.set_margin_end(10)
            dr.set_hexpand(True)
            dr.append(make_app_icon(sibling, 34))

            dt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            dt.set_hexpand(True)
            dt.set_valign(Gtk.Align.CENTER)
            nr = Gtk.Box(spacing=4)
            nr.append(ellipsize_label(sibling.name, css=["store-card-title"]))
            if sibling.verified:
                nr.append(make_verified_medal(13, _("Verified official publisher")))
            dt.append(nr)
            dt.append(ellipsize_label(sibling.summary or sibling.app_id, lines=1, css=["store-subtle"]))
            dr.append(dt)
            tile.append(dr)
            dg.attach(tile, idx % 2, idx // 2, 1, 1)

        mi.append(dg)
        mc.append(mi)
        return mc

    # ── Interactive Multi-Image Screenshot Lightbox (Adw.Dialog) ────────────
    def open_lightbox(self, app: AppEntry, urls: list[str], index: int = 0) -> Adw.Dialog | None:
        """Open a fullscreen-feel Adw.Dialog screenshot lightbox with Prev/Next navigation."""
        clean_urls = list(dict.fromkeys(u.strip() for u in urls if u and u.strip()))
        if not clean_urls:
            return None

        self.close_lightbox()
        self._lightbox_urls = clean_urls
        self._lightbox_index = max(0, min(index, len(self._lightbox_urls) - 1))

        dlg = Adw.Dialog()
        dlg.set_title(f"{app.name} — {_('Screenshots')}")
        dlg.set_content_width(980)
        dlg.set_content_height(640)
        dlg.add_css_class("store-lightbox-dialog")

        tb = Adw.ToolbarView()
        hb = Adw.HeaderBar()

        prev_btn = Gtk.Button(icon_name="go-previous-symbolic")
        prev_btn.set_tooltip_text(_("Previous Screenshot (Left)"))
        next_btn = Gtk.Button(icon_name="go-next-symbolic")
        next_btn.set_tooltip_text(_("Next Screenshot (Right)"))

        counter_lbl = Gtk.Label()
        counter_lbl.add_css_class("badge-tag-pill")

        title_box = Gtk.Box(spacing=8)
        title_box.append(ellipsize_label(app.name, css=["store-card-title"]))
        title_box.append(counter_lbl)
        hb.set_title_widget(title_box)

        if len(self._lightbox_urls) > 1:
            nav_box = Gtk.Box(spacing=4)
            nav_box.append(prev_btn)
            nav_box.append(next_btn)
            hb.pack_start(nav_box)

        tb.add_top_bar(hb)

        stage = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        stage.set_margin_top(10)
        stage.set_margin_bottom(14)
        stage.set_margin_start(14)
        stage.set_margin_end(14)
        stage.set_hexpand(True)
        stage.set_vexpand(True)
        tb.set_content(stage)
        dlg.set_child(tb)

        def _render_slide() -> None:
            while c := stage.get_first_child():
                stage.remove(c)
            total = len(self._lightbox_urls)
            cur = self._lightbox_index
            counter_lbl.set_text(f"{cur + 1} / {total}")
            prev_btn.set_sensitive(cur > 0)
            next_btn.set_sensitive(cur < total - 1)
            frame = make_async_media_frame(
                self.engine,
                app,
                self._lightbox_urls[cur],
                940,
                550,
                min_width=280,
                min_height=220,
                content_fit=Gtk.ContentFit.CONTAIN,
            )
            frame.set_vexpand(True)
            stage.append(frame)

        def _jump_to(target: int) -> None:
            clamped = max(0, min(target, len(self._lightbox_urls) - 1))
            if clamped != self._lightbox_index:
                self._lightbox_index = clamped
                _render_slide()

        def _step(delta: int) -> None:
            _jump_to(self._lightbox_index + delta)

        prev_btn.connect("clicked", lambda _b: _step(-1))
        next_btn.connect("clicked", lambda _b: _step(1))

        # Use CAPTURE phase directly on the dialog so Left/Right/Home/End always switch
        # slides cleanly regardless of which headerbar button currently holds keyboard focus.
        key_ctrl = Gtk.EventControllerKey.new()
        key_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def _on_key(
            _ctrl: Gtk.EventControllerKey | None,
            keyval: int,
            _code: int,
            _state: Gdk.ModifierType,
        ) -> bool:
            if keyval == Gdk.KEY_Left:
                _step(-1)
                return True
            if keyval == Gdk.KEY_Right:
                _step(1)
                return True
            if keyval == Gdk.KEY_Home:
                _jump_to(0)
                return True
            if keyval == Gdk.KEY_End:
                _jump_to(len(self._lightbox_urls) - 1)
                return True
            return False

        key_ctrl.connect("key-pressed", _on_key)
        dlg.add_controller(key_ctrl)

        def _on_closed(_d: Adw.Dialog) -> None:
            if self.lightbox_state is not None and self.lightbox_state.dialog is dlg:
                self.lightbox_state = None

        dlg.connect("closed", _on_closed)

        _render_slide()
        self.lightbox_state = LightboxState(
            dialog=dlg,
            step_slide=_step,
            jump_to=_jump_to,
            handle_key=_on_key,
            counter_label=counter_lbl,
        )
        dlg.present(self.parent_window)
        return dlg
