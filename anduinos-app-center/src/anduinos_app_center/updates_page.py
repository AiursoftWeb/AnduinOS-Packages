"""Unified Updates page (APT System Updates + Flatpak App Updates) for AnduinOS App Center.

Zero APT imports inside App Center: all system update state, privileged upgrades,
automatic security update toggles, and reboot triggers are delegated cleanly to
`anduinos-system-updater`.
"""

from __future__ import annotations

from collections.abc import Callable
import datetime

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, GLib, Gtk, Pango

from .engine import StoreEngine
from .i18n import _
from .models import AppEntry, SystemUpdatePackage, SystemUpdateSnapshot, SystemUpgradeProgress, format_bytes
from .widgets import attach_card_activation, ellipsize_label, make_app_icon, make_verified_medal

DEFAULT_VISIBLE_PACKAGES = 10


def _ltr(text: str) -> str:
    """Wrap version strings and package identifiers in Unicode LRI/PDI for RTL locales."""
    return f"\u2066{text}\u2069"


def format_last_checked(ts: int) -> str:
    """Format a Unix timestamp into a crisp local date/time string."""
    if ts <= 0:
        return ""
    try:
        dt = datetime.datetime.fromtimestamp(ts)
        return dt.strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


class UpdatesPageBuilder:
    """Renders the unified Updates tab: top Check button, Reboot banner, APT System Updates, Flatpak App Updates."""

    def __init__(
        self,
        engine: StoreEngine,
        *,
        on_check_all: Callable[[], None],
        on_upgrade_system: Callable[[], None],
        on_cancel_system_upgrade: Callable[[], None],
        on_toggle_unattended: Callable[[bool], None],
        on_request_reboot: Callable[[], None],
        on_open_app: Callable[[AppEntry], None],
        on_update_app: Callable[[AppEntry], None],
        on_update_all_flatpaks: Callable[[], None],
        get_system_status: Callable[[], SystemUpdateSnapshot | None],
        is_system_loading: Callable[[], bool],
        has_system_error: Callable[[], bool],
        get_system_progress: Callable[[], SystemUpgradeProgress],
        is_toggling_unattended: Callable[[], bool],
        get_active_flatpak_progress: Callable[[str], int | None],
        get_flatpak_task_status: Callable[[str], str | None],
        is_flatpak_update_all_active: Callable[[], bool],
        is_checking_flatpaks: Callable[[], bool],
        has_checked_flatpaks: Callable[[], bool],
        has_flatpak_error: Callable[[], bool] = lambda: False,
    ) -> None:
        self.engine = engine
        self.on_check_all = on_check_all
        self.on_upgrade_system = on_upgrade_system
        self.on_cancel_system_upgrade = on_cancel_system_upgrade
        self.on_toggle_unattended = on_toggle_unattended
        self.on_request_reboot = on_request_reboot
        self.on_open_app = on_open_app
        self.on_update_app = on_update_app
        self.on_update_all_flatpaks = on_update_all_flatpaks

        self._get_sys_status = get_system_status
        self._is_sys_loading = is_system_loading
        self._has_sys_error = has_system_error
        self._get_sys_progress = get_system_progress
        self._is_toggling_unattended = is_toggling_unattended

        self._get_fp_progress = get_active_flatpak_progress
        self._get_fp_status = get_flatpak_task_status
        self._is_fp_updating_all = is_flatpak_update_all_active
        self._is_checking_fp = is_checking_flatpaks
        self._has_checked_fp = has_checked_flatpaks
        self._has_fp_error = has_flatpak_error

        self._expanded_packages: bool = False
        self._log_expanded: bool = False
        self._last_container: Gtk.Box | None = None
        self._unattended_switch: Gtk.Switch | None = None
        self._syncing_switch: bool = False
        self._top_bar_subtitle: Gtk.Label | None = None
        self._sys_card_subtitle: Gtk.Label | None = None
        self._sys_progress_bar: Gtk.ProgressBar | None = None
        self._sys_progress_label: Gtk.Label | None = None
        self._sys_progress_pct: Gtk.Label | None = None
        self._sys_cancel_btn: Gtk.Button | None = None
        self._sys_log_buf: Gtk.TextBuffer | None = None
        self._sys_snapshot_pill: Gtk.Box | None = None
        self._pulse_timer: int = 0

    def stop_timers(self) -> None:
        """Cancel any active indeterminate progress bar pulse timer."""
        if self._pulse_timer:
            GLib.source_remove(self._pulse_timer)
            self._pulse_timer = 0

    def _ensure_pulse_timer(self) -> None:
        if self._pulse_timer:
            return
        self._pulse_timer = GLib.timeout_add(140, self._on_pulse_tick)

    def _on_pulse_tick(self) -> bool:
        bar = self._sys_progress_bar
        prog = self._get_sys_progress()
        if (
            bar is None
            or bar.get_root() is None
            or not prog.active
            or prog.phase not in ("authenticating", "lock_wait")
        ):
            self._pulse_timer = 0
            return False
        bar.pulse()
        return True

    def populate(self, container: Gtk.Box) -> int:
        """Render the complete unified Updates page and return combined pending update count."""
        self.stop_timers()
        self._last_container = container
        self._unattended_switch = None
        self._top_bar_subtitle = None
        self._sys_card_subtitle = None
        self._sys_progress_bar = None
        self._sys_progress_label = None
        self._sys_progress_pct = None
        self._sys_cancel_btn = None
        self._sys_log_buf = None
        self._sys_snapshot_pill = None

        sys_status = self._get_sys_status()
        sys_loading = self._is_sys_loading()
        sys_error = self._has_sys_error()
        sys_prog = self._get_sys_progress()

        installed_apps = self.engine.get_installed_apps()
        updatable_apps = [a for a in installed_apps if a.update_available]

        sys_count = sys_status.update_count if sys_status is not None else 0
        fp_count = len(updatable_apps)

        # GNOME HIG visual calm: at most ONE solid primary accent button on the entire Updates page.
        # Priority: 1) Update System (APT) -> 2) Update Apps (Flatpak) -> 3) Restart Now (when updates done).
        sys_actionable = (
            sys_status is not None
            and sys_count > 0
            and not sys_prog.active
            and not sys_status.apt_busy
        )
        fp_actionable = fp_count > 0 and not self._is_fp_updating_all()
        if sys_actionable:
            primary_cta = "system"
        elif fp_actionable:
            primary_cta = "apps"
        elif sys_status is not None and sys_status.reboot_required and sys_count == 0 and fp_count == 0:
            primary_cta = "reboot"
        else:
            primary_cta = ""

        # 1. Top Unified Summary Bar (ONLY one clear Check for Updates button)
        container.append(
            self._build_top_bar(
                sys_status=sys_status,
                sys_count=sys_count,
                fp_count=fp_count,
                checking=sys_loading or self._is_checking_fp(),
                upgrading_sys=sys_prog.active,
                sys_phase=sys_prog.phase,
            )
        )

        # 2. Prominent Restart Required Banner (shown whenever /var/run/reboot-required exists)
        if sys_status is not None and sys_status.reboot_required:
            container.append(self._build_reboot_banner(sys_status, is_primary=(primary_cta == "reboot")))

        # 3. Section A: System Updates (APT) — dedicated Update System button + Btrfs + Auto Security toggle
        container.append(
            self._build_system_updates_card(
                sys_status=sys_status,
                loading=sys_loading,
                has_error=sys_error,
                progress=sys_prog,
                is_primary=(primary_cta == "system"),
            )
        )

        # 4. Section B: App Updates (Flatpak) — dedicated Update Apps button + updatable app grid
        container.append(
            self._build_flatpak_updates_card(
                installed_count=len(installed_apps),
                updatable_apps=updatable_apps,
                is_primary=(primary_cta == "apps"),
            )
        )

        return sys_count + fp_count

    def update_system_progress_in_place(self, progress: SystemUpgradeProgress) -> bool:
        """Update the live APT progress bar, phase copy, card header, snapshot shield, and log without rebuilding."""
        if self._sys_progress_bar is None or self._sys_progress_label is None:
            return False
        phase_txt = self._phase_status_text(progress)
        self._sys_progress_label.set_text(phase_txt)
        if self._sys_card_subtitle is not None:
            self._sys_card_subtitle.set_text(phase_txt)
        if self._top_bar_subtitle is not None:
            self._top_bar_subtitle.set_text(
                _("Waiting for administrator authentication...")
                if progress.phase == "authenticating"
                else _("Installing system updates...")
            )
        indeterminate = progress.phase in ("authenticating", "lock_wait")
        if indeterminate:
            self._sys_progress_bar.pulse()
            if self._sys_progress_pct is not None:
                self._sys_progress_pct.set_visible(False)
            self._ensure_pulse_timer()
        else:
            self.stop_timers()
            frac = max(0.0, min(1.0, progress.percent / 100.0))
            self._sys_progress_bar.set_fraction(frac)
            if self._sys_progress_pct is not None:
                self._sys_progress_pct.set_text(f"{int(round(frac * 100))}%")
                self._sys_progress_pct.set_visible(True)
        if self._sys_cancel_btn is not None:
            show_cancel = progress.cancellable and progress.phase != "authenticating"
            self._sys_cancel_btn.set_visible(show_cancel)
            self._sys_cancel_btn.set_sensitive(show_cancel)
        if self._sys_snapshot_pill is not None and progress.snapshot_id:
            self._sys_snapshot_pill.set_visible(True)
            self._sys_snapshot_pill.set_tooltip_text(progress.snapshot_id)
        if self._sys_log_buf is not None:
            self._sys_log_buf.set_text("\n".join(progress.log_lines[-200:]))
        return True

    def sync_unattended_switch(self, enabled: bool, *, sensitive: bool = True) -> None:
        """Synchronize the Automatic Security Updates switch state without triggering signal recursion."""
        sw = self._unattended_switch
        if sw is None:
            return
        self._syncing_switch = True
        try:
            sw.set_active(enabled)
            sw.set_sensitive(sensitive)
        finally:
            self._syncing_switch = False

    def _build_top_bar(
        self,
        *,
        sys_status: SystemUpdateSnapshot | None,
        sys_count: int,
        fp_count: int,
        checking: bool,
        upgrading_sys: bool,
        sys_phase: str = "",
    ) -> Gtk.Widget:
        card = Gtk.Box()
        card.add_css_class("glass-card")
        row = Gtk.Box(spacing=14)
        row.set_margin_top(14)
        row.set_margin_bottom(14)
        row.set_margin_start(16)
        row.set_margin_end(16)
        row.set_hexpand(True)

        ic = Gtk.Image.new_from_icon_name("software-update-available-symbolic")
        ic.set_pixel_size(28)
        ic.set_valign(Gtk.Align.CENTER)
        row.append(ic)

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)

        total = sys_count + fp_count
        title_row = Gtk.Box(spacing=8)
        title_row.append(ellipsize_label(_("Updates"), css=["store-card-title"]))
        if total > 0:
            badge_txt = _("1 update") if total == 1 else _("%d updates") % total
            pill = Gtk.Label(label=badge_txt)
            pill.add_css_class("badge-new-pill")
            pill.set_valign(Gtk.Align.CENTER)
            title_row.append(pill)
        tc.append(title_row)

        if upgrading_sys:
            sub = (
                _("Waiting for administrator authentication...")
                if sys_phase == "authenticating"
                else _("Installing system updates...")
            )
        elif checking:
            sub = _("Checking for system and app updates...")
        elif total > 0:
            if sys_count > 0 and fp_count > 0:
                sub = _("%(sys)d system and %(apps)d app updates are ready to install.") % {
                    "sys": sys_count,
                    "apps": fp_count,
                }
            elif sys_count > 0:
                sub = (
                    _("1 system update is ready to install.")
                    if sys_count == 1
                    else _("%d system updates are ready to install.") % sys_count
                )
            else:
                sub = (
                    _("1 app update is ready to install.")
                    if fp_count == 1
                    else _("%d app updates are ready to install.") % fp_count
                )
        elif sys_status is not None:
            if self._has_fp_error():
                sub = _("Could not check for Flatpak updates.")
            elif self._has_checked_fp():
                sub = _("Your system and apps are up to date.")
                checked_str = format_last_checked(sys_status.last_refresh_timestamp)
                if checked_str:
                    sub = _("%(msg)s · Last checked %(time)s") % {"msg": sub, "time": _ltr(checked_str)}
            else:
                sub = _("System is up to date. Check for Flatpak app updates.")
                checked_str = format_last_checked(sys_status.last_refresh_timestamp)
                if checked_str:
                    sub = _("%(msg)s · Last checked %(time)s") % {"msg": sub, "time": _ltr(checked_str)}
        else:
            sub = _("Keep your AnduinOS system and Flatpak apps safe and up to date.")

        top_sub_lbl = ellipsize_label(sub, lines=2, css=["store-card-summary"])
        self._top_bar_subtitle = top_sub_lbl
        tc.append(top_sub_lbl)
        row.append(tc)

        btn_box = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        if checking:
            sp = Gtk.Spinner(spinning=True)
            sp.set_size_request(16, 16)
            btn_box.append(sp)

        chk_btn = Gtk.Button(label=_("Check for Updates"))
        chk_btn.add_css_class("btn-get-soft")
        chk_btn.set_sensitive(not checking and not upgrading_sys)
        chk_btn.connect("clicked", lambda _b: self.on_check_all())
        btn_box.append(chk_btn)

        row.append(btn_box)
        card.append(row)
        return card

    def _build_reboot_banner(self, status: SystemUpdateSnapshot, *, is_primary: bool = False) -> Gtk.Widget:
        card = Gtk.Box()
        card.add_css_class("updates-reboot-banner")
        row = Gtk.Box(spacing=14)
        row.set_margin_top(14)
        row.set_margin_bottom(14)
        row.set_margin_start(16)
        row.set_margin_end(16)
        row.set_hexpand(True)

        ic = Gtk.Image.new_from_icon_name("system-reboot-symbolic")
        ic.set_pixel_size(24)
        ic.set_valign(Gtk.Align.CENTER)
        row.append(ic)

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)
        tc.append(ellipsize_label(_("Restart Required to Complete Updates"), css=["store-card-title"]))
        if status.reboot_packages:
            shown = ", ".join(status.reboot_packages[:3])
            if len(status.reboot_packages) > 3:
                shown = f"{shown} (+{len(status.reboot_packages) - 3})"
            desc = _("Core system components were updated (%s). Restart your computer to apply them.") % _ltr(shown)
        else:
            desc = _("System updates were installed. Restart your computer to apply them.")
        tc.append(ellipsize_label(desc, lines=2, css=["store-card-summary"]))
        row.append(tc)

        rb_btn = Gtk.Button(label=_("Restart Now"))
        rb_btn.add_css_class("btn-primary-pill" if is_primary else "updates-reboot-btn")
        rb_btn.set_valign(Gtk.Align.CENTER)
        rb_btn.connect("clicked", lambda _b: self.on_request_reboot())
        row.append(rb_btn)

        card.append(row)
        return card

    def _build_system_updates_card(
        self,
        *,
        sys_status: SystemUpdateSnapshot | None,
        loading: bool,
        has_error: bool,
        progress: SystemUpgradeProgress,
        is_primary: bool = True,
    ) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("glass-card")

        # Card Header Row
        hdr = Gtk.Box(spacing=12)
        hdr.set_margin_top(16)
        hdr.set_margin_bottom(14)
        hdr.set_margin_start(16)
        hdr.set_margin_end(16)
        hdr.set_hexpand(True)

        ic = Gtk.Image.new_from_icon_name("computer-symbolic")
        ic.set_pixel_size(24)
        ic.set_valign(Gtk.Align.CENTER)
        hdr.append(ic)

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)

        title_row = Gtk.Box(spacing=8)
        title_row.append(ellipsize_label(_("System Updates"), css=["store-section-title"]))
        if sys_status is not None and sys_status.update_count > 0:
            cnt_lbl = Gtk.Label(
                label=_("1 package") if sys_status.update_count == 1 else _("%d packages") % sys_status.update_count
            )
            cnt_lbl.add_css_class("badge-tag-pill")
            cnt_lbl.set_valign(Gtk.Align.CENTER)
            title_row.append(cnt_lbl)
            if sys_status.security_count > 0:
                sec_lbl = Gtk.Label(
                    label=_("%d security") % sys_status.security_count
                )
                sec_lbl.add_css_class("updates-security-pill")
                sec_lbl.set_valign(Gtk.Align.CENTER)
                title_row.append(sec_lbl)
        tc.append(title_row)

        if progress.active:
            sub_txt = self._phase_status_text(progress)
        elif loading and sys_status is None:
            sub_txt = _("Checking installed APT packages...")
        elif has_error and sys_status is None:
            sub_txt = _("Could not query system update status.")
        elif sys_status is not None and sys_status.update_count > 0:
            dl_str = format_bytes(sys_status.total_download_bytes)
            sub_txt = _("Download size: %s · Administrator password required") % _ltr(dl_str)
        else:
            sub_txt = _("Operating system packages and security patches (APT)")
        sys_sub_lbl = ellipsize_label(sub_txt, lines=2, css=["store-card-summary"])
        self._sys_card_subtitle = sys_sub_lbl
        tc.append(sys_sub_lbl)
        hdr.append(tc)

        # Dedicated "Update System" Action Button
        if progress.active:
            act_btn = Gtk.Button(label=_("Updating..."))
            act_btn.add_css_class("btn-get-soft")
            act_btn.set_sensitive(False)
        elif sys_status is not None and sys_status.apt_busy:
            act_btn = Gtk.Button(label=_("APT Busy"))
            act_btn.add_css_class("btn-get-soft")
            act_btn.set_sensitive(False)
            act_btn.set_tooltip_text(_("Another package operation is currently in progress."))
        elif sys_status is not None and sys_status.update_count > 0:
            act_btn = Gtk.Button(label=_("Update System"))
            act_btn.add_css_class("btn-primary-pill" if is_primary else "btn-get-soft")
            act_btn.set_sensitive(not loading)
            act_btn.connect("clicked", lambda _b: self.on_upgrade_system())
        else:
            act_btn = Gtk.Button(label=_("Up to Date"))
            act_btn.add_css_class("btn-get-soft")
            act_btn.set_sensitive(False)
        act_btn.set_valign(Gtk.Align.CENTER)
        hdr.append(act_btn)
        card.append(hdr)

        # Card Body: Active Progress OR Package List OR Calm Up-to-Date Row
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_margin_start(16)
        body.set_margin_end(16)
        body.set_margin_bottom(14)

        if progress.active:
            body.append(self._build_system_progress_block(progress))
        elif loading and sys_status is None:
            sp_row = Gtk.Box(spacing=10)
            sp_row.set_margin_top(6)
            sp_row.set_margin_bottom(6)
            sp = Gtk.Spinner(spinning=True)
            sp.set_size_request(18, 18)
            sp_row.append(sp)
            sp_row.append(ellipsize_label(_("Reading system package status..."), css=["store-muted"]))
            body.append(sp_row)
        elif has_error and sys_status is None:
            err_row = Gtk.Box(spacing=10)
            err_row.append(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
            lbl = ellipsize_label(_("Unable to read system updates. Click Check for Updates to retry."), lines=2, css=["store-muted"])
            lbl.set_hexpand(True)
            err_row.append(lbl)
            body.append(err_row)
        elif sys_status is not None and sys_status.update_count > 0:
            if sys_status.on_metered_network or sys_status.low_battery:
                notes: list[str] = []
                if sys_status.on_metered_network:
                    notes.append(_("Metered network detected"))
                if sys_status.low_battery:
                    notes.append(_("Low battery — consider plugging in power before upgrading"))
                warn_row = Gtk.Box(spacing=8)
                warn_ic = Gtk.Image.new_from_icon_name("dialog-information-symbolic")
                warn_ic.set_pixel_size(14)
                warn_row.append(warn_ic)
                warn_row.append(ellipsize_label(" · ".join(notes), lines=2, css=["store-subtle"]))
                body.append(warn_row)

            pkg_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            limit = len(sys_status.upgradable) if self._expanded_packages else DEFAULT_VISIBLE_PACKAGES
            for pkg in sys_status.upgradable[:limit]:
                pkg_list.append(self._build_package_row(pkg))
            body.append(pkg_list)

            if len(sys_status.upgradable) > DEFAULT_VISIBLE_PACKAGES:
                toggle_lbl = (
                    _("Show fewer packages")
                    if self._expanded_packages
                    else _("Show all %d packages") % len(sys_status.upgradable)
                )
                more_btn = Gtk.Button(label=toggle_lbl)
                more_btn.add_css_class("flat")
                more_btn.set_halign(Gtk.Align.START)
                more_btn.connect("clicked", lambda _b: self._toggle_expand_packages())
                body.append(more_btn)

            if sys_status.kept_back:
                kept_txt = (
                    _("1 package held back to preserve installed software.")
                    if len(sys_status.kept_back) == 1
                    else _("%d packages held back to preserve installed software.") % len(sys_status.kept_back)
                )
                body.append(ellipsize_label(kept_txt, lines=2, css=["store-subtle"]))
        elif sys_status is not None:
            ok_row = Gtk.Box(spacing=8)
            ok_ic = Gtk.Image.new_from_icon_name("object-select-symbolic")
            ok_ic.set_pixel_size(16)
            ok_ic.add_css_class("updates-btrfs-icon")
            ok_row.append(ok_ic)
            ok_row.append(ellipsize_label(_("System packages are up to date."), css=["store-muted"]))
            body.append(ok_row)

        card.append(body)

        # Bottom Protection & Automation Strip (Btrfs Snapshot Status + Auto Security Updates Toggle)
        if sys_status is not None:
            card.append(self._build_protection_strip(sys_status, busy=progress.active))

        return card

    def _toggle_expand_packages(self) -> None:
        self._expanded_packages = not self._expanded_packages
        container = self._last_container
        if container is None:
            return
        while child := container.get_first_child():
            container.remove(child)
        self.populate(container)

    def _build_package_row(self, pkg: SystemUpdatePackage) -> Gtk.Widget:
        row = Gtk.Box(spacing=10)
        row.add_css_class("updates-pkg-row")

        inner = Gtk.Box(spacing=10)
        inner.set_margin_top(8)
        inner.set_margin_bottom(8)
        inner.set_margin_start(12)
        inner.set_margin_end(12)
        inner.set_hexpand(True)

        ic_name = "security-high-symbolic" if pkg.is_security else "package-x-generic-symbolic"
        ic = Gtk.Image.new_from_icon_name(ic_name)
        ic.set_pixel_size(18)
        ic.set_valign(Gtk.Align.CENTER)
        inner.append(ic)

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)

        top = Gtk.Box(spacing=6)
        top.append(ellipsize_label(_ltr(pkg.name), css=["store-card-title"], max_chars=42))
        if pkg.is_security:
            sec = Gtk.Label(label=_("Security"))
            sec.add_css_class("updates-security-pill")
            sec.set_valign(Gtk.Align.CENTER)
            top.append(sec)
        tc.append(top)

        if pkg.summary:
            tc.append(ellipsize_label(pkg.summary, css=["store-card-summary"], max_chars=64))
        inner.append(tc)

        meta = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, halign=Gtk.Align.END, valign=Gtk.Align.CENTER)
        ver_text = (
            f"{_ltr(pkg.current_version)} → {_ltr(pkg.candidate_version)}"
            if pkg.current_version and pkg.candidate_version
            else _ltr(pkg.candidate_version or pkg.current_version)
        )
        ver_lbl = ellipsize_label(ver_text, css=["store-subtle"], max_chars=44)
        ver_lbl.set_xalign(1.0)
        meta.append(ver_lbl)
        if pkg.download_bytes > 0:
            sz_lbl = ellipsize_label(_ltr(format_bytes(pkg.download_bytes)), css=["store-subtle"], max_chars=14)
            sz_lbl.set_xalign(1.0)
            meta.append(sz_lbl)
        inner.append(meta)

        row.append(inner)
        return row

    def _phase_status_text(self, progress: SystemUpgradeProgress) -> str:
        if progress.phase == "authenticating":
            return _("Waiting for administrator authentication...")
        if progress.phase == "lock_wait":
            if progress.holder:
                return _("Waiting for %(holder)s (%(sec)ds)...") % {
                    "holder": progress.holder,
                    "sec": progress.elapsed,
                }
            return _("Waiting for another package operation...")
        if progress.phase == "refreshing":
            return _("Refreshing package lists...")
        if progress.phase == "downloading":
            return _("Downloading system updates...")
        if progress.phase == "snapshot":
            return _("Saving automatic Btrfs system snapshot...")
        if progress.phase == "configuring":
            if progress.package:
                return _("Configuring %s...") % _ltr(progress.package)
            return _("Finishing system configuration...")
        if progress.package:
            return _("Updating %s...") % _ltr(progress.package)
        return _("Installing system updates...")

    def _build_system_progress_block(self, progress: SystemUpgradeProgress) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.add_css_class("updates-pkg-row")

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        inner.set_margin_top(12)
        inner.set_margin_bottom(12)
        inner.set_margin_start(14)
        inner.set_margin_end(14)

        top = Gtk.Box(spacing=10)
        status_lbl = ellipsize_label(self._phase_status_text(progress), css=["store-card-title"])
        status_lbl.set_hexpand(True)
        status_lbl.set_valign(Gtk.Align.CENTER)
        self._sys_progress_label = status_lbl
        top.append(status_lbl)

        indeterminate = progress.phase in ("authenticating", "lock_wait")
        pct_lbl = Gtk.Label(label=f"{int(round(max(0.0, min(100.0, progress.percent))))}%")
        pct_lbl.add_css_class("store-subtle")
        pct_lbl.set_valign(Gtk.Align.CENTER)
        pct_lbl.set_visible(not indeterminate)
        self._sys_progress_pct = pct_lbl
        top.append(pct_lbl)

        show_cancel = progress.cancellable and progress.phase != "authenticating"
        cancel_btn = Gtk.Button(label=_("Cancel"))
        cancel_btn.add_css_class("btn-get-soft")
        cancel_btn.set_visible(show_cancel)
        cancel_btn.set_sensitive(show_cancel)
        cancel_btn.connect("clicked", lambda _b: self.on_cancel_system_upgrade())
        self._sys_cancel_btn = cancel_btn
        top.append(cancel_btn)
        inner.append(top)

        bar = Gtk.ProgressBar(hexpand=True)
        bar.set_pulse_step(0.18)
        if indeterminate:
            bar.pulse()
        else:
            bar.set_fraction(max(0.0, min(1.0, progress.percent / 100.0)))
        self._sys_progress_bar = bar
        if indeterminate:
            self._ensure_pulse_timer()
        inner.append(bar)

        snap_pill = Gtk.Box(spacing=6, halign=Gtk.Align.START)
        snap_pill.add_css_class("updates-btrfs-pill")
        s_ic = Gtk.Image.new_from_icon_name("security-high-symbolic")
        s_ic.set_pixel_size(14)
        snap_pill.append(s_ic)
        snap_pill.append(Gtk.Label(label=_("System snapshot saved")))
        snap_pill.set_visible(bool(progress.snapshot_id))
        if progress.snapshot_id:
            snap_pill.set_tooltip_text(progress.snapshot_id)
        self._sys_snapshot_pill = snap_pill
        inner.append(snap_pill)

        exp = Gtk.Expander(label=_("Show Details"))
        exp.set_expanded(self._log_expanded)
        exp.connect("notify::expanded", lambda e, _p: setattr(self, "_log_expanded", e.get_expanded()))

        log_well = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        log_well.add_css_class("updates-log-well")
        log_well.set_margin_top(6)

        log_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        log_scroll.set_min_content_height(110)
        log_scroll.set_max_content_height(170)
        log_scroll.set_propagate_natural_height(True)

        buf = Gtk.TextBuffer()
        buf.set_text("\n".join(progress.log_lines[-200:]))
        self._sys_log_buf = buf
        view = Gtk.TextView(
            buffer=buf,
            editable=False,
            cursor_visible=False,
            monospace=True,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
        )
        view.add_css_class("updates-log-view")
        log_scroll.set_child(view)
        log_well.append(log_scroll)
        exp.set_child(log_well)
        inner.append(exp)

        box.append(inner)
        return box

    def _build_protection_strip(self, status: SystemUpdateSnapshot, *, busy: bool) -> Gtk.Widget:
        wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        div = Gtk.Box()
        div.add_css_class("updates-divider")
        wrap.append(div)

        strip = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        strip.set_margin_top(12)
        strip.set_margin_bottom(14)
        strip.set_margin_start(16)
        strip.set_margin_end(16)

        if status.btrfs_snapshots_active:
            btrfs_row = Gtk.Box(spacing=10)
            b_ic = Gtk.Image.new_from_icon_name("security-high-symbolic")
            b_ic.set_pixel_size(18)
            b_ic.set_valign(Gtk.Align.CENTER)
            b_ic.add_css_class("updates-btrfs-icon")
            btrfs_row.append(b_ic)

            btc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            btc.set_hexpand(True)
            btc.append(ellipsize_label(_("Automatic Btrfs Snapshots Active"), css=["store-card-title"]))
            btc.append(
                ellipsize_label(
                    _("A system snapshot is saved automatically before every system upgrade."),
                    lines=2,
                    css=["store-subtle"],
                )
            )
            btrfs_row.append(btc)
            strip.append(btrfs_row)

        auto_row = Gtk.Box(spacing=12)
        a_ic = Gtk.Image.new_from_icon_name("emblem-system-symbolic")
        a_ic.set_pixel_size(18)
        a_ic.set_valign(Gtk.Align.CENTER)
        a_ic.add_css_class("store-subtle")
        auto_row.append(a_ic)

        atc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        atc.set_hexpand(True)
        atc.append(ellipsize_label(_("Automatic Security Updates"), css=["store-card-title"]))
        atc.append(
            ellipsize_label(
                _("Install important security patches automatically in the background."),
                lines=2,
                css=["store-subtle"],
            )
        )
        auto_row.append(atc)

        sw = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._syncing_switch = True
        sw.set_active(status.unattended_enabled)
        self._syncing_switch = False
        sw.set_sensitive(not busy and not self._is_toggling_unattended())
        sw.connect("state-set", self._on_unattended_state_set)
        self._unattended_switch = sw
        auto_row.append(sw)
        strip.append(auto_row)

        wrap.append(strip)
        return wrap

    def _on_unattended_state_set(self, _sw: Gtk.Switch, state: bool) -> bool:
        if self._syncing_switch:
            return False
        self.on_toggle_unattended(bool(state))
        return True

    def _build_flatpak_updates_card(
        self,
        *,
        installed_count: int,
        updatable_apps: list[AppEntry],
        is_primary: bool = False,
    ) -> Gtk.Widget:
        checking = self._is_checking_fp()
        updating_all = self._is_fp_updating_all()
        checked = self._has_checked_fp()
        update_count = len(updatable_apps)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("glass-card")

        hdr = Gtk.Box(spacing=12)
        hdr.set_margin_top(16)
        hdr.set_margin_bottom(14)
        hdr.set_margin_start(16)
        hdr.set_margin_end(16)
        hdr.set_hexpand(True)

        ic = Gtk.Image.new_from_icon_name("folder-download-symbolic")
        ic.set_pixel_size(24)
        ic.set_valign(Gtk.Align.CENTER)
        hdr.append(ic)

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)

        title_row = Gtk.Box(spacing=8)
        title_row.append(ellipsize_label(_("App Updates"), css=["store-section-title"]))
        if update_count > 0:
            badge_txt = _("1 update") if update_count == 1 else _("%d updates") % update_count
            pill = Gtk.Label(label=badge_txt)
            pill.add_css_class("badge-new-pill")
            pill.set_valign(Gtk.Align.CENTER)
            title_row.append(pill)
        tc.append(title_row)

        if updating_all:
            sub = _("Updating installed Flatpak apps...")
        elif checking:
            sub = _("Checking Flathub for available Flatpak updates...")
        elif update_count > 0:
            sub = (
                _("1 installed Flatpak app has a newer version available.")
                if update_count == 1
                else _("%d installed Flatpak apps have newer versions available.") % update_count
            )
        elif installed_count == 0:
            sub = _("No Flatpak apps installed yet.")
        elif self._has_fp_error():
            sub = _("Could not check for Flatpak updates.")
        elif checked:
            sub = _("All installed Flatpak apps are up to date.")
        else:
            sub = _("Flatpak applications installed from Flathub.")
        tc.append(ellipsize_label(sub, lines=2, css=["store-card-summary"]))
        hdr.append(tc)

        up_to_date = (installed_count == 0) or (checked and update_count == 0 and not checking and not updating_all)
        if updating_all:
            btn_lbl = _("Updating...")
        elif up_to_date:
            btn_lbl = _("Up to Date")
        elif update_count > 0:
            btn_lbl = _("Update Apps (%d)") % update_count
        else:
            btn_lbl = _("Update Apps")
        upd_btn = Gtk.Button(label=btn_lbl)
        upd_btn.add_css_class("btn-primary-pill" if (is_primary and update_count > 0 and not updating_all) else "btn-get-soft")
        upd_btn.set_sensitive(not checking and not updating_all and not up_to_date)
        upd_btn.set_valign(Gtk.Align.CENTER)
        upd_btn.connect("clicked", lambda _b: self.on_update_all_flatpaks())
        hdr.append(upd_btn)
        card.append(hdr)

        if updatable_apps:
            grid = Gtk.Grid(column_homogeneous=True, column_spacing=12, row_spacing=12)
            grid.set_margin_start(16)
            grid.set_margin_end(16)
            grid.set_margin_bottom(16)
            for idx, app in enumerate(updatable_apps):
                grid.attach(self._build_flatpak_update_row(app, updating_all=updating_all), idx % 2, idx // 2, 1, 1)
            card.append(grid)
        elif checked and installed_count > 0 and not checking:
            ok_row = Gtk.Box(spacing=8)
            ok_row.set_margin_start(16)
            ok_row.set_margin_end(16)
            ok_row.set_margin_bottom(14)
            ok_ic = Gtk.Image.new_from_icon_name("object-select-symbolic")
            ok_ic.set_pixel_size(16)
            ok_ic.add_css_class("updates-btrfs-icon")
            ok_row.append(ok_ic)
            ok_row.append(ellipsize_label(_("All installed Flatpak apps are up to date."), css=["store-muted"]))
            card.append(ok_row)

        return card

    def _build_flatpak_update_row(self, app: AppEntry, *, updating_all: bool) -> Gtk.Widget:
        row = Gtk.Box(spacing=10)
        row.add_css_class("updates-pkg-row")
        row.set_hexpand(True)

        info = Gtk.Box(spacing=10)
        info.set_margin_top(10)
        info.set_margin_bottom(10)
        info.set_margin_start(12)
        info.set_hexpand(True)
        attach_card_activation(info, lambda a=app: self.on_open_app(a))
        info.append(make_app_icon(app, 38))

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)
        nr = Gtk.Box(spacing=5)
        nr.append(ellipsize_label(app.name, css=["store-card-title"]))
        if app.verified:
            pub = app.verified_by or app.developer or _("Official Publisher")
            nr.append(make_verified_medal(14, _("Verified by %s") % pub))
        tc.append(nr)
        ver_sub = app.installed_version or app.version or _("Update ready")
        tc.append(ellipsize_label(ver_sub, css=["store-subtle"]))
        info.append(tc)
        row.append(info)

        act_wrap = Gtk.Box(valign=Gtk.Align.CENTER)
        act_wrap.set_margin_end(12)
        prog = self._get_fp_progress(app.app_id)
        status = self._get_fp_status(app.app_id)
        if prog is not None:
            pill = Gtk.Label(label=_("Queued") if status == "queued" else f"{prog}%")
            pill.set_name(f"tx-prog:{app.app_id}")
            pill.add_css_class("badge-standard")
            act_wrap.append(pill)
        else:
            ub = Gtk.Button(label=_("Update"))
            ub.add_css_class("btn-get-soft")
            ub.set_sensitive(not updating_all)
            ub.connect("clicked", lambda _b, a=app: self.on_update_app(a))
            act_wrap.append(ub)
        row.append(act_wrap)
        return row
