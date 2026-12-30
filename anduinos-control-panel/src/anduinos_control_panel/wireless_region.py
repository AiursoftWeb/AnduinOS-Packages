"""Wi-Fi regulatory domain inspection, override parsing, and Control Panel UI."""

from __future__ import annotations

from dataclasses import dataclass
import gettext
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading


LOCALE_DIR = "/usr/share/locale"
TEXT_DOMAIN = "anduinos-control-panel"
gettext.bindtextdomain(TEXT_DOMAIN, LOCALE_DIR)


def _(message: str) -> str:
    return gettext.dgettext(TEXT_DOMAIN, message)


NETWORK_TWEAKS_PACKAGE = "anduinos-network-tweaks"
OVERRIDE_PATH = Path("/etc/iw-regdomain")
LOCALTIME_PATH = Path("/etc/localtime")
ZONEINFO_DIR = Path("/usr/share/zoneinfo")
ISO3166_TAB = ZONEINFO_DIR / "iso3166.tab"
IEEE80211_DIR = Path("/sys/class/ieee80211")
IW_SET_REGDOMAIN_SCRIPT = Path("/usr/lib/iw-set-regdomain")
WIRELESS_REGION_HELPER = "/usr/libexec/anduinos-control-panel/wireless-region-helper"

_COUNTRY_RE = re.compile(r"^(?:00|[A-Z]{2})$")
_SELF_MANAGED_PHY_RE = re.compile(r"^(phy#\d+)\s+\(self-managed\)$")
_NON_GEOGRAPHIC_ZONES = frozenset({
    "UTC", "UCT", "Universal", "Zulu", "GMT", "GMT+0", "GMT-0", "GMT0",
    "Greenwich", "Factory", "CET", "CST6CDT", "EET", "EST", "EST5EDT",
    "HST", "MET", "MST", "MST7MDT", "PST8PDT", "WET",
})


def validate_country_code(code: str) -> str:
    """Validate and normalize an ISO 3166-1 alpha-2 country code or '00'."""

    normalized = code.strip().upper()
    if not _COUNTRY_RE.fullmatch(normalized):
        raise ValueError(f"Invalid wireless regulatory country code: {code!r}")
    return normalized


def read_override_country(path: Path = OVERRIDE_PATH) -> str | None:
    """Parse COUNTRY=<CODE> from /etc/iw-regdomain without shell evaluation."""

    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return None

    found: str | None = None
    for raw_line in content.splitlines():
        line = raw_line.rstrip("\r").split("#", 1)[0].strip()
        if not line or not line.startswith("COUNTRY="):
            continue
        value = line[len("COUNTRY="):].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1].strip()
        found = value

    if not found:
        return None
    try:
        return validate_country_code(found)
    except ValueError:
        return None


def _extract_zone_name(target: str, zoneinfo_dir: Path = ZONEINFO_DIR) -> str:
    if not target:
        return ""
    prefix = str(zoneinfo_dir).rstrip("/") + "/"
    zone = ""
    if target.startswith(prefix):
        zone = target[len(prefix):]
    elif "/zoneinfo/" in target:
        zone = target.split("/zoneinfo/", 1)[1]
    elif target.startswith("zoneinfo/"):
        zone = target[len("zoneinfo/"):]
    for subprefix in ("posix/", "right/"):
        if zone.startswith(subprefix):
            zone = zone[len(subprefix):]
    return zone


def _lookup_zone_tab(zone: str, zone_tab: Path) -> str | None:
    if not zone or not zone_tab.is_file():
        return None
    try:
        lines = zone_tab.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 3 and parts[2].strip() == zone:
            try:
                return validate_country_code(parts[0])
            except ValueError:
                return None
    return None


def detect_timezone_country(
    localtime: Path = LOCALTIME_PATH,
    zoneinfo_dir: Path = ZONEINFO_DIR,
) -> tuple[str | None, str | None]:
    """Resolve (timezone_name, country_code) using direct symlink first, then canonical."""

    if not localtime.exists():
        return None, None
    zone_tab = zoneinfo_dir / "zone.tab"

    direct_zone = ""
    if localtime.is_symlink():
        try:
            direct_zone = _extract_zone_name(os.readlink(localtime), zoneinfo_dir)
        except OSError:
            direct_zone = ""

    try:
        canon_zone = _extract_zone_name(str(localtime.resolve()), zoneinfo_dir)
    except OSError:
        canon_zone = ""

    if direct_zone:
        cc = _lookup_zone_tab(direct_zone, zone_tab)
        if cc:
            return direct_zone, cc

    if canon_zone and canon_zone != direct_zone:
        cc = _lookup_zone_tab(canon_zone, zone_tab)
        if cc:
            return canon_zone, cc

    zone = direct_zone or canon_zone or None
    if zone and (zone in _NON_GEOGRAPHIC_ZONES or zone.startswith("Etc/")):
        return zone, None
    return zone, None


def parse_iw_reg_get(output: str) -> str | None:
    """Extract the global country code from `iw reg get` output."""

    in_global = False
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if line == "global":
            in_global = True
            continue
        if line.startswith("phy#"):
            in_global = False
            continue
        if in_global and line.startswith("country "):
            token = line.split()[1].rstrip(":")
            try:
                return validate_country_code(token)
            except ValueError:
                return None
    return None


def parse_self_managed_phys(output: str) -> tuple[tuple[str, str | None], ...]:
    """Extract ``(phy_name, country_code)`` pairs for firmware self-managed PHYs."""

    results: list[tuple[str, str | None]] = []
    current_phy: str | None = None
    current_country: str | None = None

    def flush() -> None:
        nonlocal current_phy, current_country
        if current_phy is not None:
            results.append((current_phy, current_country))
            current_phy = None
            current_country = None

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _SELF_MANAGED_PHY_RE.match(line)
        if match:
            flush()
            current_phy = match.group(1)
            continue
        if line == "global" or line.startswith("phy#"):
            flush()
            continue
        if current_phy is not None and current_country is None and line.startswith("country "):
            token = line.split()[1].rstrip(":")
            try:
                current_country = validate_country_code(token)
            except ValueError:
                current_country = None

    flush()
    return tuple(results)


def resolve_iw_binary() -> str | None:
    """Locate the `iw` executable on standard sbin/bin paths."""

    for candidate in ("/usr/sbin/iw", "/usr/bin/iw", "/sbin/iw", "/bin/iw"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return shutil.which("iw")


def has_wifi_hardware(ieee80211_dir: Path = IEEE80211_DIR) -> bool:
    """Return whether at least one kernel ieee80211 PHY is present."""

    try:
        return ieee80211_dir.is_dir() and any(ieee80211_dir.iterdir())
    except OSError:
        return False


def load_country_catalog(iso3166_tab: Path = ISO3166_TAB) -> list[tuple[str, str]]:
    """Return [(code, display_name)] starting with '00' followed by ISO 3166-1 countries."""

    entries: list[tuple[str, str]] = [("00", _("World (Default)"))]
    seen = {"00"}
    if iso3166_tab.is_file():
        try:
            for line in iso3166_tab.read_text(encoding="utf-8").splitlines():
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t", 1)
                if len(parts) != 2:
                    continue
                code = parts[0].strip().upper()
                if code in seen or not _COUNTRY_RE.fullmatch(code):
                    continue
                english_name = parts[1].strip()
                localized_name = gettext.dgettext("iso_3166-1", english_name)
                entries.append((code, localized_name))
                seen.add(code)
        except OSError:
            pass
    if len(entries) == 1:
        for code, name in (
            ("AU", "Australia"),
            ("CA", "Canada"),
            ("CN", "China"),
            ("DE", "Germany"),
            ("FR", "France"),
            ("GB", "United Kingdom"),
            ("HK", "Hong Kong"),
            ("JP", "Japan"),
            ("KR", "Korea (South)"),
            ("SG", "Singapore"),
            ("TW", "Taiwan"),
            ("US", "United States"),
        ):
            entries.append((code, gettext.dgettext("iso_3166-1", name)))
    return entries


def format_country(code: str | None, catalog_map: dict[str, str]) -> str:
    if not code:
        return _("Unknown")
    name = catalog_map.get(code)
    return f"{code} — {name}" if name else code


@dataclass(frozen=True)
class WirelessRegionState:
    package_installed: bool
    has_wifi_hardware: bool
    iw_available: bool
    live_country: str | None
    override_country: str | None
    timezone_name: str | None
    timezone_country: str | None
    path_unit_active: bool
    self_managed_phys: tuple[tuple[str, str | None], ...] = ()

    @property
    def automatic(self) -> bool:
        return self.override_country is None


def inspect_wireless_region(
    *,
    package_installed_fn=None,
    override_path: Path = OVERRIDE_PATH,
    localtime_path: Path = LOCALTIME_PATH,
    zoneinfo_dir: Path = ZONEINFO_DIR,
    ieee80211_dir: Path = IEEE80211_DIR,
) -> WirelessRegionState:
    """Gather current wireless regulatory domain state without requiring root."""

    if package_installed_fn is None:
        from .model import package_installed as package_installed_fn

    installed = bool(package_installed_fn(NETWORK_TWEAKS_PACKAGE))
    wifi_present = has_wifi_hardware(ieee80211_dir)
    iw_bin = resolve_iw_binary()
    live_country: str | None = None
    self_managed_phys: tuple[tuple[str, str | None], ...] = ()
    if wifi_present and iw_bin:
        try:
            proc = subprocess.run(
                [iw_bin, "reg", "get"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if proc.returncode == 0:
                live_country = parse_iw_reg_get(proc.stdout)
                self_managed_phys = parse_self_managed_phys(proc.stdout)
        except (OSError, subprocess.SubprocessError):
            live_country = None
            self_managed_phys = ()

    override_country = read_override_country(override_path)
    tz_name, tz_country = detect_timezone_country(localtime_path, zoneinfo_dir)

    path_active = False
    if installed and shutil.which("systemctl"):
        try:
            proc = subprocess.run(
                ["systemctl", "is-active", "--quiet", "iw-set-regdomain.path"],
                capture_output=True,
                timeout=5,
                check=False,
            )
            path_active = proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            path_active = False

    return WirelessRegionState(
        package_installed=installed,
        has_wifi_hardware=wifi_present,
        iw_available=bool(iw_bin),
        live_country=live_country,
        override_country=override_country,
        timezone_name=tz_name,
        timezone_country=tz_country,
        path_unit_active=path_active,
        self_managed_phys=self_managed_phys,
    )


def create_wireless_region_window(owner):
    """Build and return the Glass Card WirelessRegionWindow (lazy GTK import)."""

    from gi.repository import Adw, GLib, Gtk
    from .glass import apply_glass_window

    class WirelessRegionWindow(Adw.Window):
        def __init__(self, parent):
            super().__init__(
                transient_for=parent,
                modal=True,
                title=_("Wireless Region"),
                default_width=620,
                default_height=720,
            )
            self.owner = parent
            self.busy = False
            self._updating = False
            self.catalog = load_country_catalog()
            self.catalog_map = dict(self.catalog)
            self.country_codes = [code for code, _name in self.catalog]
            self.country_labels = [
                f"{code} — {name}" for code, name in self.catalog
            ]
            self.state: WirelessRegionState | None = None

            apply_glass_window(self)
            toolbar = Adw.ToolbarView()
            toolbar.add_top_bar(Adw.HeaderBar())
            self.set_content(toolbar)

            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            toolbar.set_content(outer)

            scroll = Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                vexpand=True,
            )
            scroll.set_overlay_scrolling(False)
            outer.append(scroll)

            body = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=18,
                margin_top=20,
                margin_bottom=18,
                margin_start=24,
                margin_end=24,
            )
            scroll.set_child(body)

            self.install_group = Adw.PreferencesGroup()
            self.install_row = Adw.ActionRow(
                title=_("Not installed"),
                subtitle=_(
                    "Install anduinos-network-tweaks to automatically set your "
                    "Wi-Fi regulatory domain at boot and when changing time zones."
                ),
            )
            self.install_button = Gtk.Button(
                label=_("Install"), valign=Gtk.Align.CENTER
            )
            self.install_button.add_css_class("suggested-action")
            self.install_button.connect("clicked", self._install_package)
            self.install_row.add_suffix(self.install_button)
            self.install_group.add(self.install_row)
            body.append(self.install_group)

            status_group = Adw.PreferencesGroup(title=_("Current status"))

            def make_info_row(
                title: str, *, emphasize: bool = False
            ) -> tuple[Adw.ActionRow, Gtk.Label]:
                row = Adw.ActionRow(title=title, activatable=False)
                row.set_focusable(False)
                value = Gtk.Label(valign=Gtk.Align.CENTER, xalign=1)
                value.add_css_class("heading" if emphasize else "dim-label")
                row.add_suffix(value)
                status_group.add(row)
                return row, value

            self.active_row, self.active_value = make_info_row(
                _("Active Wi-Fi region"), emphasize=True
            )
            self.mode_row, self.mode_value = make_info_row(
                _("Configuration mode")
            )
            self.timezone_row, self.timezone_value = make_info_row(
                _("System time zone")
            )
            self.service_row, self.service_value = make_info_row(
                _("Automatic service")
            )
            body.append(status_group)

            config_group = Adw.PreferencesGroup(
                title=_("Wireless region"),
                description=_(
                    "Choose whether Wi-Fi channels and transmit power follow "
                    "your system time zone or use a fixed country code."
                ),
            )
            self.auto_switch = Adw.SwitchRow(
                title=_("Set automatically from time zone"),
                subtitle=_(
                    "Maps your system time zone to unlock compliant 5 GHz and "
                    "6 GHz Wi-Fi channels."
                ),
            )
            self.auto_switch.connect("notify::active", self._on_controls_changed)
            config_group.add(self.auto_switch)

            self.country_row = Adw.ComboRow(
                title=_("Country or region"),
                subtitle=_(
                    "Overrides the time zone mapping via /etc/iw-regdomain."
                ),
                enable_search=True,
                expression=Gtk.PropertyExpression.new(
                    Gtk.StringObject, None, "string"
                ),
                search_match_mode=Gtk.StringFilterMatchMode.SUBSTRING,
            )
            self.country_row.set_model(Gtk.StringList.new(self.country_labels))
            self.country_row.connect(
                "notify::selected", self._on_controls_changed
            )
            config_group.add(self.country_row)
            body.append(config_group)

            self.hardware_notice_group = Adw.PreferencesGroup()
            self.hardware_notice_row = Adw.ActionRow(
                title=_("Firmware-managed Wi-Fi adapter"),
                activatable=False,
            )
            self.hardware_notice_row.set_focusable(False)
            self.hardware_notice_row.set_subtitle_lines(4)
            self.hardware_notice_row.add_prefix(
                Gtk.Image.new_from_icon_name("dialog-information-symbolic")
            )
            self.hardware_notice_group.add(self.hardware_notice_row)
            self.hardware_notice_group.set_visible(False)
            body.append(self.hardware_notice_group)

            hint = Gtk.Label(
                label=_(
                    "System regulatory changes apply immediately without restarting, "
                    "though firmware-managed Wi-Fi adapters may continue using their "
                    "hardware-detected region. Remove anduinos-network-tweaks via APT "
                    "if you prefer to manage regulatory settings manually."
                ),
                wrap=True,
                xalign=0,
            )
            hint.add_css_class("dim-label")
            body.append(hint)

            self.status_label = Gtk.Label(wrap=True, xalign=0)
            self.status_label.set_visible(False)
            body.append(self.status_label)

            self.output_expander = Gtk.Expander(label=_("Advanced Output"))
            self.output = Gtk.TextView(
                editable=False,
                cursor_visible=False,
                monospace=True,
                wrap_mode=Gtk.WrapMode.WORD_CHAR,
            )
            output_scroll = Gtk.ScrolledWindow(
                min_content_height=140,
                hscrollbar_policy=Gtk.PolicyType.NEVER,
            )
            output_scroll.set_child(self.output)
            self.output_expander.set_child(output_scroll)
            self.output_expander.set_visible(False)
            body.append(self.output_expander)

            action_bar = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=10,
                margin_top=12,
                margin_bottom=16,
                margin_start=24,
                margin_end=24,
            )
            self.refresh_button = Gtk.Button(label=_("Refresh"))
            self.refresh_button.connect("clicked", lambda _btn: self.refresh())
            action_bar.append(self.refresh_button)

            spacer = Gtk.Box(hexpand=True)
            action_bar.append(spacer)

            self.close_button = Gtk.Button(label=_("Close"))
            self.close_button.connect("clicked", lambda _btn: self.close())
            action_bar.append(self.close_button)

            self.apply_button = Gtk.Button(label=_("Apply"))
            self.apply_button.add_css_class("suggested-action")
            self.apply_button.connect("clicked", self._apply)
            action_bar.append(self.apply_button)
            outer.append(action_bar)

            self.refresh()

        def _selected_country(self) -> str:
            idx = self.country_row.get_selected()
            if 0 <= idx < len(self.country_codes):
                return self.country_codes[idx]
            return "00"

        def _set_selected_country(self, code: str | None) -> None:
            target = code if code in self.country_codes else "00"
            self.country_row.set_selected(self.country_codes.index(target))

        def _set_status(self, message: str, *, error: bool = False) -> None:
            self.status_label.remove_css_class("error")
            self.status_label.remove_css_class("dim-label")
            self.status_label.add_css_class("error" if error else "dim-label")
            self.status_label.set_text(message)
            self.status_label.set_visible(bool(message))

        def _sync_sensitivity(self) -> None:
            automatic = self.auto_switch.get_active()
            self.auto_switch.set_sensitive(not self.busy)
            self.country_row.set_sensitive((not self.busy) and (not automatic))
            self.refresh_button.set_sensitive(not self.busy)
            self.install_button.set_sensitive(not self.busy)

            changed = False
            if self.state is not None:
                if automatic:
                    changed = self.state.override_country is not None
                else:
                    changed = self._selected_country() != self.state.override_country
            self.apply_button.set_sensitive((not self.busy) and changed)

        def _on_controls_changed(self, *_args) -> None:
            if self._updating:
                return
            self._sync_sensitivity()

        def refresh(self) -> None:
            self.state = inspect_wireless_region()
            self._updating = True
            try:
                self.install_group.set_visible(not self.state.package_installed)

                if not self.state.has_wifi_hardware:
                    self.active_value.set_text(_("No Wi-Fi adapter detected"))
                elif not self.state.iw_available:
                    self.active_value.set_text(_("iw tool not installed"))
                else:
                    self.active_value.set_text(
                        format_country(self.state.live_country, self.catalog_map)
                    )

                if self.state.override_country:
                    self.mode_value.set_text(_("Manual override"))
                else:
                    self.mode_value.set_text(_("Automatic (from time zone)"))

                if self.state.timezone_name and self.state.timezone_country:
                    self.timezone_value.set_text(
                        f"{self.state.timezone_name} ({self.state.timezone_country})"
                    )
                elif self.state.timezone_name:
                    self.timezone_value.set_text(
                        f"{self.state.timezone_name} ({_('no country')})"
                    )
                else:
                    self.timezone_value.set_text(_("Unknown"))

                if not self.state.package_installed:
                    self.service_value.set_text(_("Not installed"))
                elif self.state.path_unit_active:
                    self.service_value.set_text(_("Active"))
                else:
                    self.service_value.set_text(_("Inactive"))

                if self.state.self_managed_phys:
                    phy_summary = ", ".join(
                        f"{phy}: {cc}" if cc else phy
                        for phy, cc in self.state.self_managed_phys
                    )
                    self.hardware_notice_row.set_subtitle(
                        _(
                            "Your wireless adapter (%s) manages its own "
                            "regulatory domain in firmware (for example, "
                            "Intel LAR). Changes here update the system "
                            "global domain, but the adapter may continue "
                            "enforcing its hardware-detected region."
                        )
                        % phy_summary
                    )
                    self.hardware_notice_group.set_visible(True)
                else:
                    self.hardware_notice_group.set_visible(False)

                self.auto_switch.set_active(self.state.automatic)
                preferred = (
                    self.state.override_country
                    or self.state.timezone_country
                    or self.state.live_country
                    or "00"
                )
                self._set_selected_country(preferred)
            finally:
                self._updating = False
            self._sync_sensitivity()

        def _apply(self, _button) -> None:
            if self.busy:
                return
            requested_auto = self.auto_switch.get_active()
            if requested_auto:
                command = ["pkexec", WIRELESS_REGION_HELPER, "auto"]
            else:
                code = validate_country_code(self._selected_country())
                command = ["pkexec", WIRELESS_REGION_HELPER, "set", code]

            self.busy = True
            self._set_status(_("Applying wireless region…"))
            self._sync_sensitivity()

            def worker() -> None:
                try:
                    proc = subprocess.run(
                        command,
                        capture_output=True,
                        text=True,
                        timeout=60,
                        check=False,
                    )
                    error_text = ""
                    if proc.returncode in (126, 127):
                        error_text = _("Authentication was cancelled.")
                    elif proc.returncode != 0:
                        detail = (proc.stderr or proc.stdout).strip()
                        error_text = detail or _("Could not update wireless region.")
                except (OSError, subprocess.SubprocessError) as error:
                    error_text = str(error)
                GLib.idle_add(self._apply_finished, error_text, requested_auto)

            threading.Thread(target=worker, daemon=True).start()

        def _apply_finished(self, error_text: str, requested_auto: bool = False) -> bool:
            self.busy = False
            self.refresh()
            if error_text:
                self._set_status(error_text, error=True)
            elif requested_auto and not self.state.package_installed:
                self._set_status(
                    _(
                        "Manual override cleared. Install anduinos-network-tweaks "
                        "to apply the time zone region automatically."
                    )
                )
            elif requested_auto and not self.state.timezone_country:
                self._set_status(
                    _(
                        "Manual override cleared. Your current time zone has no "
                        "country mapping, so the wireless region was not changed automatically."
                    )
                )
            else:
                self._set_status(_("Wireless region updated."))
            return False

        def _install_package(self, _button) -> None:
            if self.busy:
                return
            self.busy = True
            self.output_expander.set_visible(True)
            self.output_expander.set_expanded(True)
            buf = self.output.get_buffer()
            buf.set_text("")
            self._set_status(_("Installing anduinos-network-tweaks…"))
            self._sync_sensitivity()

            def completed() -> None:
                self.busy = False
                self.refresh()
                self.owner._rebuild_categories()
                self._set_status(_("anduinos-network-tweaks installed."))

            def failed(reason: str) -> None:
                self.busy = False
                self._sync_sensitivity()
                self._set_status(reason, error=True)

            self.owner._run_streaming_package_change(
                NETWORK_TWEAKS_PACKAGE, buf, self.output, completed, failed
            )

    return WirelessRegionWindow(owner)
