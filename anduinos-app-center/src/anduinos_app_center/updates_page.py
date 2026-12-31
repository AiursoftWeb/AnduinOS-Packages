"""Unified Updates page (Updates v3 baseline: APT System Updates + Flatpak App Updates).

Follows the Chairman-approved Updates v3 specification:
1. Strictly 3 body font tiers: 15px/650 top status sentence, 13.5px/500 row titles,
   12.5px/400 subtitles and 12.5px/600 secondary group headings.
2. Only ONE status icon on the entire page (top-left 28px circular icon); zero decorative
   icons on Automatic settings or System package rows; only 32px app icons on App rows.
3. Empty update collections hide their entire group; zero disabled "Up to Date" buttons.
4. Fixed top-to-bottom order: Top status card -> Automatic settings group -> (conditional)
   Reboot banner -> (conditional) System packages · N -> (conditional) Apps · N.
5. Inline red "· Security" marker on package subtitles; zero pill stacks or nested cards.
6. Native boxed-list rows (>=56px height, 1px hairline dividers, aligned left text edge).
7. Zero APT imports inside App Center: delegates all APT work to `anduinos-system-updater`.
"""

from __future__ import annotations

from collections.abc import Callable
import datetime

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GLib", "2.0")
from gi.repository import Adw, GLib, Gtk

from .engine import StoreEngine
from .i18n import _
from .models import (
    AppEntry,
    SystemUpdatePackage,
    SystemUpdateSnapshot,
    SystemUpgradeProgress,
    format_bytes,
)
from .widgets import attach_card_activation, ellipsize_label, make_app_icon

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
        now = datetime.datetime.now()
        if dt.date() == now.date():
            return _("today at %s") % _ltr(dt.strftime("%H:%M"))
        return _ltr(dt.strftime("%Y-%m-%d %H:%M"))
    except (OSError, OverflowError, ValueError):
        return ""


class UpdatesPageBuilder:
    """Renders the Updates v3 page: Status card, Automatic group, Reboot banner, System packages, Apps."""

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
        self._sys_snapshot_lbl: Gtk.Label | None = None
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
        """Render the Updates v3 layout and return combined pending update count."""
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
        self._sys_snapshot_lbl = None

        sys_status = self._get_sys_status()
        sys_loading = self._is_sys_loading()
        sys_error = self._has_sys_error()
        sys_prog = self._get_sys_progress()

        installed_apps = self.engine.get_installed_apps()
        updatable_apps = [a for a in installed_apps if a.update_available]

        sys_count = sys_status.update_count if sys_status is not None else 0
        fp_count = len(updatable_apps)

        # At most ONE solid primary CTA button on the entire Updates page:
        # 1) Update System -> 2) Update All (when system has 0 updates) -> 3) Restart Now.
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

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        root.set_hexpand(True)

        # 1. Fixed Top Status Card (ONLY status icon on the page + Check for Updates)
        root.append(
            self._build_status_card(
                sys_status=sys_status,
                sys_count=sys_count,
                fp_count=fp_count,
                checking=sys_loading or self._is_checking_fp(),
                upgrading_sys=sys_prog.active,
                sys_phase=sys_prog.phase,
            )
        )

        # 2. Fixed Automatic Settings Group (ALWAYS anchored directly below Top Status Card)
        if sys_status is not None:
            root.append(self._build_automatic_group(sys_status, busy=sys_prog.active))

        # 3. Conditional Reboot Banner (ONLY when /var/run/reboot-required exists)
        if sys_status is not None and sys_status.reboot_required:
            root.append(self._build_reboot_banner(sys_status, is_primary=(primary_cta == "reboot")))

        # 4. Conditional System packages · N (HIDDEN when 0 updates and idle)
        show_system_group = (
            sys_count > 0
            or sys_prog.active
            or (sys_loading and sys_status is None)
            or (sys_error and sys_status is None)
        )
        if show_system_group:
            root.append(
                self._build_system_packages_group(
                    sys_status=sys_status,
                    loading=sys_loading,
                    has_error=sys_error,
                    progress=sys_prog,
                    is_primary=(primary_cta == "system"),
                )
            )

        # 5. Conditional Apps · N (HIDDEN when 0 app updates and not updating)
        if fp_count > 0 or self._is_fp_updating_all():
            root.append(
                self._build_apps_group(
                    updatable_apps=updatable_apps,
                    is_primary=(primary_cta == "apps"),
                )
            )

        container.append(root)
        return sys_count + fp_count

    def update_system_progress_in_place(self, progress: SystemUpgradeProgress) -> bool:
        """Update the live APT progress bar, phase copy, snapshot indicator, and log without rebuilding."""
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
        if self._sys_snapshot_lbl is not None and progress.snapshot_id:
            self._sys_snapshot_lbl.set_visible(True)
            self._sys_snapshot_lbl.set_tooltip_text(progress.snapshot_id)
        if self._sys_log_buf is not None:
            self._sys_log_buf.set_text("\n".join(progress.log_lines[-200:]))
        return True

    def sync_unattended_switch(self, enabled: bool, *, sensitive: bool = True) -> None:
        """Synchronize the Security updates switch state without triggering signal recursion."""
        sw = self._unattended_switch
        if sw is None:
            return
        self._syncing_switch = True
        try:
            sw.set_active(enabled)
            sw.set_sensitive(sensitive)
        finally:
            self._syncing_switch = False

    # ── 1. Top Status Card ──────────────────────────────────────────────────
    def _build_status_card(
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
        row.set_margin_top(16)
        row.set_margin_bottom(16)
        row.set_margin_start(18)
        row.set_margin_end(18)
        row.set_hexpand(True)

        total = sys_count + fp_count
        is_pending = total > 0 or upgrading_sys or checking

        # Sole status icon on the entire page (28x28 circular badge)
        icon_plate = Adw.Bin()
        icon_plate.set_size_request(28, 28)
        icon_plate.set_hexpand(False)
        icon_plate.set_vexpand(False)
        icon_plate.set_halign(Gtk.Align.CENTER)
        icon_plate.set_valign(Gtk.Align.CENTER)
        icon_plate.add_css_class("updates-status-pending" if is_pending else "updates-status-ok")
        ic = Gtk.Image.new_from_icon_name(
            "go-down-symbolic" if is_pending else "object-select-symbolic"
        )
        ic.set_pixel_size(14)
        ic.set_halign(Gtk.Align.CENTER)
        ic.set_valign(Gtk.Align.CENTER)
        icon_plate.set_child(ic)
        row.append(icon_plate)

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)

        if upgrading_sys:
            title_txt = _("Installing system updates...")
        elif checking:
            title_txt = _("Checking for updates...")
        elif total > 0:
            title_txt = _("1 update available") if total == 1 else _("%d updates available") % total
        else:
            title_txt = _("Everything is up to date")
        tc.append(ellipsize_label(title_txt, css=["updates-status-title"]))

        checked_str = format_last_checked(sys_status.last_refresh_timestamp) if sys_status else ""
        if upgrading_sys:
            sub = (
                _("Waiting for administrator authentication...")
                if sys_phase == "authenticating"
                else _("Installing system updates...")
            )
        elif checking:
            sub = _("Checking for system and app updates...")
        elif total > 0:
            parts: list[str] = []
            if sys_count > 0 and fp_count > 0:
                parts.append(
                    _("%(sys)d system packages and %(apps)d apps") % {"sys": sys_count, "apps": fp_count}
                )
            elif sys_count > 0:
                parts.append(
                    _("1 system package") if sys_count == 1 else _("%d system packages") % sys_count
                )
            else:
                parts.append(_("1 app") if fp_count == 1 else _("%d apps") % fp_count)
            if sys_status is not None and sys_status.total_download_bytes > 0:
                parts.append(_ltr(format_bytes(sys_status.total_download_bytes)))
            if checked_str:
                parts.append(_("Last checked %s") % checked_str)
            sub = " · ".join(parts)
        elif sys_status is not None:
            if self._has_fp_error():
                sub = _("Could not check for Flatpak updates.")
            elif self._has_checked_fp():
                sub = _("Last checked %s") % checked_str if checked_str else _("Your system and apps are up to date.")
            else:
                sub = _("System is up to date. Check for Flatpak app updates.")
                if checked_str:
                    sub = _("%(msg)s · Last checked %(time)s") % {"msg": sub, "time": checked_str}
        else:
            sub = _("Keep your AnduinOS system and Flatpak apps safe and up to date.")

        top_sub_lbl = ellipsize_label(sub, lines=2, css=["updates-row-sub"])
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

    # ── 2. Fixed Automatic Settings Group ───────────────────────────────────
    def _build_automatic_group(self, status: SystemUpdateSnapshot, *, busy: bool) -> Gtk.Widget:
        group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        group.append(ellipsize_label(_("Automatic"), css=["updates-group-title"]))

        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.add_css_class("updates-boxed-list")

        # Row 1: Security updates toggle (ZERO icon)
        sw = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._syncing_switch = True
        sw.set_active(status.unattended_enabled)
        self._syncing_switch = False
        sw.set_sensitive(not busy and not self._is_toggling_unattended())
        sw.connect("state-set", self._on_unattended_state_set)
        self._unattended_switch = sw
        listbox.append(
            self._make_boxed_row(
                title=_("Security updates"),
                subtitle=_("Install important patches in the background"),
                suffix=sw,
            )
        )

        # Row 2: Snapshot before upgrading (read-only plain text "On", ZERO icon)
        if status.btrfs_snapshots_active:
            on_lbl = Gtk.Label(label=_("On"))
            on_lbl.add_css_class("updates-row-sub")
            on_lbl.set_valign(Gtk.Align.CENTER)
            listbox.append(
                self._make_boxed_row(
                    title=_("Snapshot before upgrading"),
                    subtitle=_("A Btrfs restore point is saved before each system upgrade"),
                    suffix=on_lbl,
                )
            )

        group.append(listbox)
        return group

    def _on_unattended_state_set(self, _sw: Gtk.Switch, state: bool) -> bool:
        if self._syncing_switch:
            return False
        self.on_toggle_unattended(bool(state))
        return True

    # ── 3. Conditional Reboot Banner ────────────────────────────────────────
    def _build_reboot_banner(self, status: SystemUpdateSnapshot, *, is_primary: bool = False) -> Gtk.Widget:
        card = Gtk.Box()
        card.add_css_class("updates-reboot-banner")
        row = Gtk.Box(spacing=14)
        row.set_margin_top(14)
        row.set_margin_bottom(14)
        row.set_margin_start(18)
        row.set_margin_end(18)
        row.set_hexpand(True)

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)
        tc.append(ellipsize_label(_("Restart Required to Complete Updates"), css=["updates-row-title"]))
        if status.reboot_packages:
            shown = ", ".join(status.reboot_packages[:3])
            if len(status.reboot_packages) > 3:
                shown = f"{shown} (+{len(status.reboot_packages) - 3})"
            desc = _("Core system components were updated (%s). Restart your computer to apply them.") % _ltr(shown)
        else:
            desc = _("System updates were installed. Restart your computer to apply them.")
        tc.append(ellipsize_label(desc, lines=2, css=["updates-row-sub"]))
        row.append(tc)

        rb_btn = Gtk.Button(label=_("Restart Now"))
        rb_btn.add_css_class("btn-primary-pill" if is_primary else "updates-reboot-btn")
        rb_btn.set_valign(Gtk.Align.CENTER)
        rb_btn.connect("clicked", lambda _b: self.on_request_reboot())
        row.append(rb_btn)

        card.append(row)
        return card

    # ── 4. Conditional System packages · N Group ────────────────────────────
    def _build_system_packages_group(
        self,
        *,
        sys_status: SystemUpdateSnapshot | None,
        loading: bool,
        has_error: bool,
        progress: SystemUpgradeProgress,
        is_primary: bool = True,
    ) -> Gtk.Widget:
        group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        hdr = Gtk.Box(spacing=10)
        hdr.set_hexpand(True)
        if sys_status is not None and sys_status.update_count > 0:
            hdr_title = _("System packages · %d") % sys_status.update_count
        else:
            hdr_title = _("System packages")
        title_lbl = ellipsize_label(hdr_title, css=["updates-group-title"])
        title_lbl.set_hexpand(True)
        title_lbl.set_valign(Gtk.Align.CENTER)
        hdr.append(title_lbl)

        if progress.active:
            act_btn = Gtk.Button(label=_("Updating..."))
            act_btn.add_css_class("btn-get-soft")
            act_btn.set_sensitive(False)
            act_btn.set_valign(Gtk.Align.CENTER)
            hdr.append(act_btn)
        elif sys_status is not None and sys_status.apt_busy:
            act_btn = Gtk.Button(label=_("APT Busy"))
            act_btn.add_css_class("btn-get-soft")
            act_btn.set_sensitive(False)
            act_btn.set_tooltip_text(_("Another package operation is currently in progress."))
            act_btn.set_valign(Gtk.Align.CENTER)
            hdr.append(act_btn)
        elif sys_status is not None and sys_status.update_count > 0:
            act_btn = Gtk.Button(label=_("Update System"))
            act_btn.add_css_class("btn-primary-pill" if is_primary else "btn-get-soft")
            act_btn.set_sensitive(not loading)
            act_btn.set_valign(Gtk.Align.CENTER)
            act_btn.connect("clicked", lambda _b: self.on_upgrade_system())
            hdr.append(act_btn)

        group.append(hdr)

        if progress.active:
            group.append(self._build_system_progress_block(progress))
            return group

        if loading and sys_status is None:
            listbox = Gtk.ListBox()
            listbox.set_selection_mode(Gtk.SelectionMode.NONE)
            listbox.add_css_class("updates-boxed-list")
            sp = Gtk.Spinner(spinning=True)
            sp.set_size_request(16, 16)
            listbox.append(
                self._make_boxed_row(
                    title=_("Checking installed APT packages..."),
                    subtitle=_("Reading system package status..."),
                    suffix=sp,
                )
            )
            group.append(listbox)
            return group

        if has_error and sys_status is None:
            listbox = Gtk.ListBox()
            listbox.set_selection_mode(Gtk.SelectionMode.NONE)
            listbox.add_css_class("updates-boxed-list")
            listbox.append(
                self._make_boxed_row(
                    title=_("Could not query system update status."),
                    subtitle=_("Unable to read system updates. Click Check for Updates to retry."),
                )
            )
            group.append(listbox)
            return group

        assert sys_status is not None
        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.add_css_class("updates-boxed-list")
        limit = len(sys_status.upgradable) if self._expanded_packages else DEFAULT_VISIBLE_PACKAGES
        for pkg in sys_status.upgradable[:limit]:
            listbox.append(self._build_package_row(pkg))
        group.append(listbox)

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
            group.append(more_btn)

        if sys_status.on_metered_network or sys_status.low_battery:
            notes: list[str] = []
            if sys_status.on_metered_network:
                notes.append(_("Metered network detected"))
            if sys_status.low_battery:
                notes.append(_("Low battery — consider plugging in power before upgrading"))
            group.append(ellipsize_label(" · ".join(notes), lines=2, css=["updates-row-sub"]))

        if sys_status.kept_back:
            kept_txt = (
                _("1 package held back to preserve installed software.")
                if len(sys_status.kept_back) == 1
                else _("%d packages held back to preserve installed software.") % len(sys_status.kept_back)
            )
            group.append(ellipsize_label(kept_txt, lines=2, css=["updates-row-sub"]))

        return group

    def _toggle_expand_packages(self) -> None:
        self._expanded_packages = not self._expanded_packages
        container = self._last_container
        if container is None:
            return
        while child := container.get_first_child():
            container.remove(child)
        self.populate(container)

    def _build_package_row(self, pkg: SystemUpdatePackage) -> Gtk.ListBoxRow:
        """Single boxed-list system package row: ZERO icon, inline red '· Security', plain size."""
        ver_text = (
            f"{_ltr(pkg.current_version)} → {_ltr(pkg.candidate_version)}"
            if pkg.current_version and pkg.candidate_version
            else _ltr(pkg.candidate_version or pkg.current_version)
        )
        sub_box = Gtk.Box(spacing=0)
        sub_box.append(ellipsize_label(ver_text, css=["updates-row-sub"], max_chars=48))
        if pkg.is_security:
            sec_lbl = Gtk.Label(label=f" · {_('Security')}")
            sec_lbl.add_css_class("updates-sec-inline")
            sec_lbl.set_valign(Gtk.Align.CENTER)
            sub_box.append(sec_lbl)

        size_widget: Gtk.Widget | None = None
        if pkg.download_bytes > 0:
            sz_lbl = Gtk.Label(label=_ltr(format_bytes(pkg.download_bytes)))
            sz_lbl.add_css_class("updates-row-sub")
            sz_lbl.set_valign(Gtk.Align.CENTER)
            size_widget = sz_lbl

        return self._make_boxed_row(
            title=_ltr(pkg.name),
            subtitle_widget=sub_box,
            suffix=size_widget,
            tooltip=pkg.summary or "",
        )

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
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        card.add_css_class("glass-card")

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        inner.set_margin_top(14)
        inner.set_margin_bottom(14)
        inner.set_margin_start(18)
        inner.set_margin_end(18)

        top = Gtk.Box(spacing=10)
        phase_text = self._phase_status_text(progress)
        status_lbl = ellipsize_label(phase_text, css=["updates-row-title"])
        status_lbl.set_hexpand(True)
        status_lbl.set_valign(Gtk.Align.CENTER)
        self._sys_progress_label = status_lbl
        self._sys_card_subtitle = status_lbl
        top.append(status_lbl)

        indeterminate = progress.phase in ("authenticating", "lock_wait")
        pct_lbl = Gtk.Label(label=f"{int(round(max(0.0, min(100.0, progress.percent))))}%")
        pct_lbl.add_css_class("updates-row-sub")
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

        snap_lbl = ellipsize_label(_("System snapshot saved"), css=["updates-row-sub"])
        snap_lbl.set_visible(bool(progress.snapshot_id))
        if progress.snapshot_id:
            snap_lbl.set_tooltip_text(progress.snapshot_id)
        self._sys_snapshot_lbl = snap_lbl
        inner.append(snap_lbl)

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

        card.append(inner)
        return card

    # ── 5. Conditional Apps · N Group ───────────────────────────────────────
    def _build_apps_group(
        self,
        *,
        updatable_apps: list[AppEntry],
        is_primary: bool = False,
    ) -> Gtk.Widget:
        updating_all = self._is_fp_updating_all()
        checking = self._is_checking_fp()
        update_count = len(updatable_apps)

        group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        hdr = Gtk.Box(spacing=10)
        hdr.set_hexpand(True)
        hdr_title = _("Apps · %d") % update_count if update_count > 0 else _("Apps")
        title_lbl = ellipsize_label(hdr_title, css=["updates-group-title"])
        title_lbl.set_hexpand(True)
        title_lbl.set_valign(Gtk.Align.CENTER)
        hdr.append(title_lbl)

        upd_btn = Gtk.Button(label=_("Updating...") if updating_all else _("Update All"))
        upd_btn.add_css_class(
            "btn-primary-pill" if (is_primary and update_count > 0 and not updating_all) else "btn-get-soft"
        )
        upd_btn.set_sensitive(not checking and not updating_all and update_count > 0)
        upd_btn.set_valign(Gtk.Align.CENTER)
        upd_btn.connect("clicked", lambda _b: self.on_update_all_flatpaks())
        hdr.append(upd_btn)
        group.append(hdr)

        if updatable_apps:
            listbox = Gtk.ListBox()
            listbox.set_selection_mode(Gtk.SelectionMode.NONE)
            listbox.add_css_class("updates-boxed-list")
            for app in updatable_apps:
                listbox.append(self._build_flatpak_update_row(app, updating_all=updating_all))
            group.append(listbox)

        return group

    def _build_flatpak_update_row(self, app: AppEntry, *, updating_all: bool) -> Gtk.ListBoxRow:
        """Single boxed-list Flatpak app row with 32px app icon and right-aligned Update button."""
        if app.installed_version and app.version and app.installed_version != app.version:
            ver_sub = f"{_ltr(app.installed_version)} → {_ltr(app.version)}"
        else:
            ver_sub = _ltr(app.installed_version or app.version) if (app.installed_version or app.version) else _("Update ready")

        prog = self._get_fp_progress(app.app_id)
        status = self._get_fp_status(app.app_id)
        if prog is not None:
            suffix: Gtk.Widget = Gtk.Label(label=_("Queued") if status == "queued" else f"{prog}%")
            suffix.set_name(f"tx-prog:{app.app_id}")
            suffix.add_css_class("badge-standard")
            suffix.set_valign(Gtk.Align.CENTER)
        else:
            ub = Gtk.Button(label=_("Update"))
            ub.add_css_class("btn-get-soft")
            ub.set_sensitive(not updating_all)
            ub.set_valign(Gtk.Align.CENTER)
            ub.connect("clicked", lambda _b, a=app: self.on_update_app(a))
            suffix = ub

        return self._make_boxed_row(
            title=app.name,
            subtitle=ver_sub,
            prefix=make_app_icon(app, 32),
            suffix=suffix,
            on_activate_info=lambda a=app: self.on_open_app(a),
        )

    # ── Unified Boxed-List Row Helper (>=56px height, aligned 18px inset) ───
    @staticmethod
    def _make_boxed_row(
        *,
        title: str,
        subtitle: str = "",
        subtitle_widget: Gtk.Widget | None = None,
        prefix: Gtk.Widget | None = None,
        suffix: Gtk.Widget | None = None,
        tooltip: str = "",
        on_activate_info: Callable[[], None] | None = None,
    ) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.set_activatable(False)
        row.set_selectable(False)
        if tooltip:
            row.set_tooltip_text(tooltip)

        outer = Gtk.Box(spacing=12)
        outer.set_margin_top(10)
        outer.set_margin_bottom(10)
        outer.set_margin_start(18)
        outer.set_margin_end(18)
        outer.set_hexpand(True)

        info = Gtk.Box(spacing=12)
        info.set_hexpand(True)
        info.set_valign(Gtk.Align.CENTER)
        if on_activate_info is not None:
            attach_card_activation(info, on_activate_info)

        if prefix is not None:
            prefix.set_valign(Gtk.Align.CENTER)
            info.append(prefix)

        tc = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tc.set_hexpand(True)
        tc.set_valign(Gtk.Align.CENTER)
        tc.append(ellipsize_label(title, css=["updates-row-title"], max_chars=52))
        if subtitle_widget is not None:
            tc.append(subtitle_widget)
        elif subtitle:
            tc.append(ellipsize_label(subtitle, lines=2, css=["updates-row-sub"]))
        info.append(tc)
        outer.append(info)

        if suffix is not None:
            suffix.set_valign(Gtk.Align.CENTER)
            outer.append(suffix)

        row.set_child(outer)
        return row
