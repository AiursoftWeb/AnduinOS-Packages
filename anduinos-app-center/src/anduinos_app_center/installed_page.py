"""Installed Flatpak applications view & on-demand Flatpak update controls (0 daemon)."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from .engine import StoreEngine
from .i18n import _
from .models import AppEntry
from .widgets import attach_card_activation, ellipsize_label, format_verified_publisher, make_app_card, make_app_icon, make_verified_medal


class InstalledPageBuilder:
    """Renders the Installed Flatpak page with on-demand updates (when system-updater is absent)."""

    def __init__(
        self,
        engine: StoreEngine,
        *,
        on_open_app: Callable[[AppEntry], None],
        on_quick_action: Callable[[AppEntry], None],
        on_update_app: Callable[[AppEntry], None],
        on_check_updates: Callable[[], None],
        on_update_all: Callable[[], None],
        get_active_progress: Callable[[str], int | None],
        get_task_status: Callable[[str], str | None] | None = None,
        is_update_all_active: Callable[[], bool],
        is_checking_updates: Callable[[], bool],
        has_checked_updates: Callable[[], bool],
        show_flatpak_updates_card: bool = True,
        show_system_apps_card: bool = False,
        on_open_system_apps: Callable[[], None] | None = None,
    ) -> None:
        self.engine = engine
        self.on_open_app = on_open_app
        self.on_quick_action = on_quick_action
        self.on_update_app = on_update_app
        self.on_check_updates = on_check_updates
        self.on_update_all = on_update_all
        self._get_progress = get_active_progress
        self._get_status = get_task_status or (lambda _aid: None)
        self._is_update_all_active = is_update_all_active
        self._is_checking = is_checking_updates
        self._has_checked = has_checked_updates
        self.show_flatpak_updates_card = show_flatpak_updates_card
        self.show_system_apps_card = show_system_apps_card
        self.on_open_system_apps = on_open_system_apps

    def populate(self, container: Gtk.Box) -> int:
        """Populate `container` with installed Flatpaks and return total installed count."""
        apps = self.engine.get_installed_apps()
        if not apps:
            container.append(
                Adw.StatusPage(
                    icon_name="folder-download-symbolic",
                    title=_("No Flatpak apps installed yet"),
                    description=_("Browse Discover to explore verified apps on Flathub."),
                )
            )
            if self.show_system_apps_card and self.on_open_system_apps is not None:
                container.append(self._build_system_apps_pointer_card())
            return 0

        updatable = [a for a in apps if a.update_available]

        if self.show_flatpak_updates_card:
            container.append(self._build_updates_header_card(len(updatable)))

            if updatable:
                container.append(self._build_updatable_section(updatable))

        container.append(self._build_installed_grid(apps))
        if self.show_system_apps_card and self.on_open_system_apps is not None:
            container.append(self._build_system_apps_pointer_card())
        return len(apps)

    def _build_system_apps_pointer_card(self) -> Gtk.Widget:
        card = Gtk.Box()
        card.add_css_class("glass-card")
        row = Gtk.Box(spacing=12)
        row.set_margin_top(13)
        row.set_margin_bottom(13)
        row.set_margin_start(16)
        row.set_margin_end(16)
        row.set_hexpand(True)

        ic = Gtk.Image.new_from_icon_name("applications-system-symbolic")
        ic.set_pixel_size(22)
        ic.set_valign(Gtk.Align.CENTER)
        row.append(ic)

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)
        tc.append(ellipsize_label(_("Looking for preinstalled system apps (APT)?"), css=["store-card-title"]))
        tc.append(
            ellipsize_label(
                _("View or safely remove built-in desktop apps like Firefox in System Apps."),
                lines=2,
                css=["store-card-summary"],
            )
        )
        row.append(tc)

        btn = Gtk.Button(label=_("Browse System Apps"))
        btn.add_css_class("btn-get-soft")
        btn.set_valign(Gtk.Align.CENTER)
        btn.connect("clicked", lambda _b: self.on_open_system_apps() if self.on_open_system_apps else None)
        row.append(btn)

        card.append(row)
        return card

    def _build_updates_header_card(self, update_count: int) -> Gtk.Widget:
        checking = self._is_checking()
        updating_all = self._is_update_all_active()
        checked = self._has_checked()

        card = Gtk.Box()
        card.add_css_class("glass-card")
        row = Gtk.Box(spacing=12)
        row.set_margin_top(14)
        row.set_margin_bottom(14)
        row.set_margin_start(16)
        row.set_margin_end(16)
        row.set_hexpand(True)

        ic = Gtk.Image.new_from_icon_name("software-update-available-symbolic")
        ic.set_pixel_size(24)
        ic.set_valign(Gtk.Align.CENTER)
        row.append(ic)

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)

        title_row = Gtk.Box(spacing=8)
        title_row.append(ellipsize_label(_("Flatpak App Updates"), css=["store-card-title"]))
        if update_count > 0:
            badge_txt = (
                _("1 update")
                if update_count == 1
                else _("%d updates") % update_count
            )
            badge = Gtk.Label(label=badge_txt)
            badge.add_css_class("badge-new-pill")
            badge.set_valign(Gtk.Align.CENTER)
            title_row.append(badge)
        tc.append(title_row)

        if updating_all:
            subtitle = _("Updating installed Flatpak apps...")
        elif checking:
            subtitle = _("Checking Flathub for available Flatpak updates...")
        elif update_count > 0:
            subtitle = (
                _("1 installed Flatpak app has a newer version available")
                if update_count == 1
                else _("%d installed Flatpak apps have newer versions available") % update_count
            )
        elif checked:
            subtitle = _("All installed Flatpak apps are up to date")
        else:
            subtitle = _("Check for newer versions of your installed Flathub apps anytime")

        tc.append(ellipsize_label(subtitle, lines=2, css=["store-card-summary"]))
        row.append(tc)

        btn_box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        if checking:
            sp = Gtk.Spinner(spinning=True)
            sp.set_size_request(16, 16)
            btn_box.append(sp)

        chk_btn = Gtk.Button(label=_("Check Updates"))
        chk_btn.add_css_class("btn-get-soft")
        chk_btn.set_sensitive(not checking and not updating_all)
        chk_btn.connect("clicked", lambda _b: self.on_check_updates())
        btn_box.append(chk_btn)

        up_to_date = checked and update_count == 0 and not checking and not updating_all
        if updating_all:
            upd_label = _("Updating...")
        elif up_to_date:
            upd_label = _("Up to Date")
        elif update_count > 0:
            upd_label = _("Update All (%d)") % update_count
        else:
            upd_label = _("Update All Flatpaks")
        upd_btn = Gtk.Button(label=upd_label)
        upd_btn.add_css_class("btn-get-soft" if up_to_date else "btn-primary-pill")
        upd_btn.set_sensitive(not checking and not updating_all and not up_to_date)
        upd_btn.connect("clicked", lambda _b: self.on_update_all())
        btn_box.append(upd_btn)

        row.append(btn_box)
        card.append(row)
        return card

    def _build_updatable_section(self, apps: list[AppEntry]) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(_("Updates Available (%d)") % len(apps), css=["store-section-title"]))
        sec.append(hdr)

        grid = Gtk.Grid(column_homogeneous=True, column_spacing=12, row_spacing=12)
        for idx, app in enumerate(apps):
            card = Gtk.Box(spacing=10)
            card.add_css_class("glass-card-interactive")
            card.set_hexpand(True)

            info = Gtk.Box(spacing=10)
            info.set_margin_top(12)
            info.set_margin_bottom(12)
            info.set_margin_start(14)
            info.set_hexpand(True)
            attach_card_activation(info, lambda a=app: self.on_open_app(a))
            info.append(make_app_icon(app, 42))

            tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            tc.set_hexpand(True)
            tc.set_valign(Gtk.Align.CENTER)
            nr = Gtk.Box(spacing=5)
            nr.append(ellipsize_label(app.name, css=["store-card-title"]))
            if app.verified:
                nr.append(make_verified_medal(14, format_verified_publisher(app)))
            tc.append(nr)
            ver_sub = app.installed_version or app.version or _("Update ready")
            tc.append(ellipsize_label(ver_sub, css=["store-subtle"]))
            info.append(tc)
            card.append(info)

            act_wrap = Gtk.Box(valign=Gtk.Align.CENTER)
            act_wrap.set_margin_end(12)
            prog = self._get_progress(app.app_id)
            status = self._get_status(app.app_id)
            updating_all = self._is_update_all_active()
            if prog is not None:
                pill = Gtk.Label(label=_("Queued") if status == "queued" else f"{prog}%")
                pill.set_name(f"tx-prog:{app.app_id}")
                pill.add_css_class("badge-standard")
                act_wrap.append(pill)
            else:
                ub = Gtk.Button(label=_("Update"))
                ub.add_css_class("btn-primary-pill")
                ub.set_sensitive(not updating_all)
                ub.connect("clicked", lambda _b, a=app: self.on_update_app(a))
                act_wrap.append(ub)
            card.append(act_wrap)
            grid.attach(card, idx % 2, idx // 2, 1, 1)

        sec.append(grid)
        return sec

    def _build_installed_grid(self, apps: list[AppEntry]) -> Gtk.Widget:
        sec = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hdr = Gtk.Box(spacing=8)
        hdr.append(ellipsize_label(_("Installed Flatpak Apps (%d)") % len(apps), css=["store-section-title"]))
        sec.append(hdr)

        # Balanced 2-column grid so long app names display completely without truncation
        grid = Gtk.Grid(column_homogeneous=True, column_spacing=14, row_spacing=12)
        for idx, app in enumerate(apps):
            card = make_app_card(
                app,
                on_open=self.on_open_app,
                on_action=self.on_quick_action,
                icon_size=42,
                show_version=True,
                active_progress=self._get_progress(app.app_id),
                task_status=self._get_status(app.app_id),
                installed_as_open=True,
            )
            grid.attach(card, idx % 2, idx // 2, 1, 1)
        sec.append(grid)
        return sec
