"""Glass Card Download Queue dialog: live speed, ETA, reordering (prioritize), and history."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from .engine import StoreEngine
from .i18n import _
from .models import AppEntry
from .transactions import FlatpakTask, FlatpakTransactionQueue
from .widgets import ellipsize_label, make_app_icon


class DownloadQueueDialog(Adw.Dialog):
    """Interactive Transfer Queue modal opened from the bottom-left progress pill."""

    def __init__(
        self,
        engine: StoreEngine,
        tx_queue: FlatpakTransactionQueue,
        *,
        on_launch_app: Callable[[AppEntry], None],
        on_open_app: Callable[[AppEntry], None],
        on_cancel_task: Callable[[FlatpakTask], None],
        on_closed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(
            title=_("Download Queue"),
            content_width=520,
            content_height=540,
        )
        self.engine = engine
        self.tx_queue = tx_queue
        self._on_launch_app = on_launch_app
        self._on_open_app = on_open_app
        self._on_cancel_task = on_cancel_task
        self._on_closed_cb = on_closed

        self._active_task_id: int | None = None
        self._active_bar: Gtk.ProgressBar | None = None
        self._active_meta_lbl: Gtk.Label | None = None
        self._active_step_lbl: Gtk.Label | None = None
        self._active_xfer_lbl: Gtk.Label | None = None

        tb = Adw.ToolbarView()
        hb = Adw.HeaderBar()
        self._clear_hist_btn = Gtk.Button(label=_("Clear Completed"))
        self._clear_hist_btn.add_css_class("flat")
        self._clear_hist_btn.set_visible(False)
        self._clear_hist_btn.connect("clicked", lambda _b: self.tx_queue.clear_history())
        hb.pack_start(self._clear_hist_btn)
        tb.add_top_bar(hb)

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        self._body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self._body.set_margin_top(14)
        self._body.set_margin_bottom(22)
        self._body.set_margin_start(18)
        self._body.set_margin_end(18)
        scroller.set_child(self._body)
        tb.set_content(scroller)
        self.set_child(tb)

        self.connect("closed", self._handle_closed)
        self.rebuild()

    def _handle_closed(self, *_args: object) -> None:
        self._active_task_id = None
        self._active_bar = None
        self._active_meta_lbl = None
        self._active_step_lbl = None
        self._active_xfer_lbl = None
        if self._on_closed_cb is not None:
            self._on_closed_cb()

    def _app_icon_for_task(self, task: FlatpakTask, size: int = 38) -> Gtk.Widget:
        app = self.engine.apps.get(task.app_id) if task.app_id else None
        if app is not None:
            return make_app_icon(app, size)
        ic = Gtk.Image.new_from_icon_name(
            "software-update-available-symbolic"
            if task.kind == "update_all"
            else "application-x-executable-symbolic"
        )
        ic.set_pixel_size(size)
        ic.set_valign(Gtk.Align.CENTER)
        return ic

    def update_active_progress(self, task: FlatpakTask) -> None:
        """Zero-rebuild in-place update for live progress, speed, ETA, and step counter."""
        if task.task_id != self._active_task_id:
            self.rebuild()
            return
        if self._active_bar is not None:
            self._active_bar.set_fraction(max(0.0, min(1.0, task.progress / 100.0)))
        if self._active_meta_lbl is not None:
            self._active_meta_lbl.set_text(task.format_live_metrics())
        if self._active_step_lbl is not None:
            if task.step_total > 1 and task.step_current > 0:
                self._active_step_lbl.set_text(
                    _("Step %(cur)d/%(tot)d") % {"cur": task.step_current, "tot": task.step_total}
                )
                self._active_step_lbl.set_visible(True)
            else:
                self._active_step_lbl.set_visible(False)
        if self._active_xfer_lbl is not None:
            if task.transferred_text:
                self._active_xfer_lbl.set_text(task.transferred_text)
                self._active_xfer_lbl.set_visible(True)
            else:
                self._active_xfer_lbl.set_visible(False)

    def rebuild(self) -> None:
        """Rebuild all sections cleanly from the latest thread-safe queue snapshot."""
        while child := self._body.get_first_child():
            self._body.remove(child)

        self._active_task_id = None
        self._active_bar = None
        self._active_meta_lbl = None
        self._active_step_lbl = None
        self._active_xfer_lbl = None

        active, queued, history = self.tx_queue.snapshot()
        self._clear_hist_btn.set_visible(bool(history))

        if active is None and not queued and not history:
            self._body.append(
                Adw.StatusPage(
                    icon_name="object-select-symbolic",
                    title=_("No active downloads"),
                    description=_("Apps you install or update will appear here with live speed and queue controls."),
                )
            )
            return

        if active is not None:
            self._body.append(self._build_active_section(active))

        if queued:
            self._body.append(self._build_queued_section(queued))

        if history:
            self._body.append(self._build_history_section(history))

    def _build_active_section(self, task: FlatpakTask) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(_("In Progress"), css=["drawer-section-title"]))
        step_lbl = Gtk.Label()
        step_lbl.add_css_class("badge-tag-pill")
        step_lbl.set_valign(Gtk.Align.CENTER)
        if task.step_total > 1 and task.step_current > 0:
            step_lbl.set_text(_("Step %(cur)d/%(tot)d") % {"cur": task.step_current, "tot": task.step_total})
            step_lbl.set_visible(True)
        else:
            step_lbl.set_visible(False)
        self._active_step_lbl = step_lbl
        hdr.append(step_lbl)
        sec.append(hdr)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("glass-card")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        inner.set_margin_top(14)
        inner.set_margin_bottom(14)
        inner.set_margin_start(14)
        inner.set_margin_end(14)

        top = Gtk.Box(spacing=12)
        top.append(self._app_icon_for_task(task, 42))

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)
        tc.append(ellipsize_label(task.describe_action(), css=["store-card-title"]))

        meta_lbl = ellipsize_label(task.format_live_metrics(), css=["store-card-summary"])
        self._active_meta_lbl = meta_lbl
        tc.append(meta_lbl)

        xfer_lbl = ellipsize_label(task.transferred_text, css=["store-subtle"])
        xfer_lbl.set_visible(bool(task.transferred_text))
        self._active_xfer_lbl = xfer_lbl
        tc.append(xfer_lbl)
        top.append(tc)

        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.add_css_class("btn-danger-pill")
        cancel_btn.set_valign(Gtk.Align.CENTER)
        cancel_btn.connect("clicked", lambda _b, t=task: self._on_cancel_task(t))
        top.append(cancel_btn)
        inner.append(top)

        bar = Gtk.ProgressBar()
        bar.set_fraction(max(0.0, min(1.0, task.progress / 100.0)))
        self._active_bar = bar
        self._active_task_id = task.task_id
        inner.append(bar)

        card.append(inner)
        sec.append(card)
        return sec

    def _build_queued_section(self, queued: list[FlatpakTask]) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(_("Up Next (%d)") % len(queued), css=["drawer-section-title"]))
        hdr.append(Gtk.Box(hexpand=True))
        if len(queued) >= 2:
            clr_btn = Gtk.Button(label=_("Clear Queue"))
            clr_btn.add_css_class("flat")
            clr_btn.connect("clicked", lambda _b: self.tx_queue.clear_queued())
            hdr.append(clr_btn)
        sec.append(hdr)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        card.add_css_class("glass-card")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        inner.set_margin_top(8)
        inner.set_margin_bottom(8)
        inner.set_margin_start(10)
        inner.set_margin_end(10)

        total = len(queued)
        for idx, task in enumerate(queued):
            row = Gtk.Box(spacing=10)
            row.add_css_class("leaderboard-row")
            row.set_hexpand(True)

            pos_lbl = Gtk.Label(label=f"#{idx + 1}")
            pos_lbl.add_css_class("store-subtle")
            pos_lbl.set_width_chars(3)
            pos_lbl.set_valign(Gtk.Align.CENTER)
            row.append(pos_lbl)

            row.append(self._app_icon_for_task(task, 34))

            tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            tc.set_hexpand(True)
            tc.set_valign(Gtk.Align.CENTER)
            tc.append(ellipsize_label(task.app_name, css=["store-card-title"]))
            tc.append(ellipsize_label(task.describe_action(), css=["store-subtle"]))
            row.append(tc)

            controls = Gtk.Box(spacing=2, valign=Gtk.Align.CENTER)

            top_btn = Gtk.Button(icon_name="go-top-symbolic")
            top_btn.add_css_class("flat")
            top_btn.set_tooltip_text(_("Prioritize (install next)"))
            top_btn.set_sensitive(idx > 0)
            top_btn.connect("clicked", lambda _b, k=task.key: self.tx_queue.move_to_front(k))
            controls.append(top_btn)

            up_btn = Gtk.Button(icon_name="go-up-symbolic")
            up_btn.add_css_class("flat")
            up_btn.set_tooltip_text(_("Move up"))
            up_btn.set_sensitive(idx > 0)
            up_btn.connect("clicked", lambda _b, k=task.key: self.tx_queue.move_task(k, -1))
            controls.append(up_btn)

            down_btn = Gtk.Button(icon_name="go-down-symbolic")
            down_btn.add_css_class("flat")
            down_btn.set_tooltip_text(_("Move down"))
            down_btn.set_sensitive(idx < total - 1)
            down_btn.connect("clicked", lambda _b, k=task.key: self.tx_queue.move_task(k, 1))
            controls.append(down_btn)

            rm_btn = Gtk.Button(icon_name="process-stop-symbolic")
            rm_btn.add_css_class("flat")
            rm_btn.set_tooltip_text(_("Remove from queue"))
            rm_btn.connect("clicked", lambda _b, t=task: self._on_cancel_task(t))
            controls.append(rm_btn)

            row.append(controls)
            inner.append(row)

        card.append(inner)
        sec.append(card)
        return sec

    def _build_history_section(self, history: list[FlatpakTask]) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        sec.append(ellipsize_label(_("Recent Activity (%d)") % len(history), css=["drawer-section-title"]))

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        card.add_css_class("glass-card")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        inner.set_margin_top(8)
        inner.set_margin_bottom(8)
        inner.set_margin_start(10)
        inner.set_margin_end(10)

        for task in history[:10]:
            row = Gtk.Box(spacing=10)
            row.add_css_class("leaderboard-row")
            row.set_hexpand(True)

            row.append(self._app_icon_for_task(task, 32))

            tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            tc.set_hexpand(True)
            tc.set_valign(Gtk.Align.CENTER)
            tc.append(ellipsize_label(task.app_name, css=["store-card-title"]))

            if task.status == "succeeded":
                if task.kind == "uninstall":
                    sub = _("Uninstalled")
                elif task.kind in ("update", "update_all"):
                    sub = _("Updated")
                else:
                    sub = _("Installed")
            elif task.status == "cancelled":
                sub = _("Cancelled")
            else:
                sub = task.error or _("Operation failed")
            tc.append(ellipsize_label(sub, css=["store-subtle"]))
            row.append(tc)

            app = self.engine.apps.get(task.app_id) if task.app_id else None
            if task.status == "succeeded" and app is not None and app.installed:
                open_btn = Gtk.Button(label=_("Open"))
                open_btn.add_css_class("btn-get-soft")
                open_btn.set_valign(Gtk.Align.CENTER)
                open_btn.connect("clicked", lambda _b, a=app: self._on_launch_app(a))
                row.append(open_btn)
            else:
                badge = Gtk.Label(
                    label=(
                        _("Done")
                        if task.status == "succeeded"
                        else (_("Cancelled") if task.status == "cancelled" else _("Failed"))
                    )
                )
                badge.add_css_class(
                    "badge-installed-pill"
                    if task.status == "succeeded"
                    else ("badge-broad" if task.status == "failed" else "badge-tag-pill")
                )
                badge.set_valign(Gtk.Align.CENTER)
                row.append(badge)

            inner.append(row)

        card.append(inner)
        sec.append(card)
        return sec
