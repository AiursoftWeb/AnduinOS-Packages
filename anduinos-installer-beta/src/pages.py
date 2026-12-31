"""Wizard pages for the AnduinOS GTK4 installer.

Each page is built by a function that returns an Adw.NavigationPage.
Pages communicate through a shared state dict.

Navigation: each page gets a reference to the Adw.NavigationView so it
can push the next page when the user clicks "Next" / "Install".
"""

import threading
import re
import html
import subprocess
from dataclasses import replace

# Allow absolute imports when run directly (not as a package).
import sys, os
_install_dir = os.path.dirname(os.path.abspath(__file__))
if _install_dir not in sys.path:
    sys.path.insert(0, _install_dir)

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Gtk, Gdk, Adw, GLib, Gio, Pango, GObject
from anduinos_secureboot.enrollment import EnrollmentTutorial

from languages import (
    DEFAULT_LANGUAGE,
    LANGUAGES,
    RTL_LANGUAGES,
    default_timezone,
    input_method,
    language_for_locale,
    Language as LangData,
)
from i18n import _, N_
from license_ui import build_activation_widget
from keyboard_layouts import (
    keyboard_layouts,
    translate_xkb_description,
    xkb_choice_id,
)
from keyboard_preview import KeyboardPreviewError
from keyboard_session import (
    KeyboardSessionError,
    apply_keyboard_layout,
    keyboard_layout_is_active,
)
from frontend import (
    DevelopmentExecutorClient,
    ExecutorClient,
    StorageStrategy,
    apply_storage_strategy,
    bind_storage_target,
    clear_guided_storage_selection,
    clear_storage_target,
    clear_plaintext_passwords,
    create_install_plan,
    prepare_encryption_credentials,
    probe_partition_resize,
    probe_esp_replacement,
    probe_storage_inventory,
)
from installer_core.encryption import UnmappablePassphraseError, generate_recovery_key
from installer_core.btrfs import BTRFS_SUBVOLUMES, BtrfsCompression
from installer_core.coexistence import CoexistenceNoticeCode
from installer_core.executor import describe_installation_pipeline
from installer_core.layout import MIB, RECOVERY_SIZE_MIB, build_erase_disk_layout_spec
from installer_core.model import (
    EncryptionMode,
    Firmware,
    Filesystem,
    InstallMode,
    InstallPlan,
    SecureBoot,
    SwapEncryption,
)
from installer_core.manual_layout import (
    HARD_MINIMUM_ROOT_MIB,
    LUKS2_OVERHEAD_MIB,
    ManualPartitionRequest,
    ManualPartitionResizeRequest,
    ManualPartitionRole,
    ManualStorageSelection,
    apply_manual_storage_options,
    manual_available_extents,
    resize_for_partuuid,
)
from installer_core.storage_inventory import StorageInventory
from installer_core.ntfs_resize import NtfsResizeBlockReason
from installer_core.power import PowerProbeResult, probe_power_supply
from installer_core.probe import ProbeError, probe_platform
from installer_core.storage_ui import (
    GuidedStoragePreview,
    GuidedStorageSelection,
    ManualDiskSegmentKind,
    ManualStoragePreview,
    StorageDiskChoice,
    StorageWorkflow,
    build_alongside_windows_selection,
    build_guided_storage_preview,
    build_guided_storage_confirmation,
    build_development_storage_workflow,
    build_manual_disk_map,
    build_manual_storage_preview,
    build_manual_storage_confirmation,
    build_storage_workflow,
    find_reusable_esp,
    select_alongside_windows_shrink_candidate,
)
from installer_core.validation import (
    MINIMUM_DISK_BYTES,
    RECOMMENDED_DISK_BYTES,
)
from installer_core.layout import erase_disk_overhead_mib
from installer_core.swap_policy import (
    calculate_manual_swap_sizing,
    calculate_swap_sizing,
    disk_swap_choices_mib,
    probe_physical_memory_bytes,
    validate_disk_swap_selection,
)
from installer_core.username_policy import (
    is_valid_username,
)
from installer_core.usernames import (
    suggest_username,
)
from installer_core.hostnames import (
    HostnameError,
    detect_device_type,
    generate_random_suffix,
    normalize_hostname,
    suggest_hostname,
)
from installer_core.wifi import (
    WifiCancelled,
    WifiConnectionRequest,
    WifiEapMethod,
    WifiNetwork,
    WifiProfile,
    WifiSecurity,
    connect_wifi,
    disconnect_wifi,
    saved_wifi_profiles,
    scan_wifi_networks,
    set_wifi_radio,
    wifi_radio_enabled,
)
from slideshow import load_slides, slideshow_root
from ui import (
    PartitionBar,
    PartitionSegment,
    card,
    clamp_content,
    classify_partition_kind,
    fixed_icon,
    icon_picture,
    page_hero,
)
from async_work import LatestBackgroundRequest, ProgressPulse


_MANUAL_ROOT_FILESYSTEMS = (
    Filesystem.BTRFS,
    Filesystem.EXT4,
)


_COEXISTENCE_NOTICE_MESSAGES = {
    CoexistenceNoticeCode.UEFI_GPT_REQUIRED: N_(
        "Guided coexistence requires a system booted in UEFI mode and a "
        "GPT target disk. This disk cannot continue in guided mode."
    ),
    CoexistenceNoticeCode.GEOMETRY_UNAVAILABLE: N_(
        "The complete partition map and free-space geometry could not be "
        "read consistently. No space on this disk is authorized for "
        "installation."
    ),
    CoexistenceNoticeCode.IDENTITY_UNAVAILABLE: N_(
        "The GPT disk or one of its partitions has no unique stable "
        "identifier. Guided coexistence cannot safely authorize "
        "preservation or writes on this disk."
    ),
    CoexistenceNoticeCode.MAPPING_UNSUPPORTED: N_(
        "This disk contains an active mapper, array or other nested "
        "block-device topology that guided coexistence does not support."
    ),
    CoexistenceNoticeCode.UNMOUNT_AND_RESCAN: N_(
        "A partition on this disk is mounted. Unmount it and rescan storage "
        "before continuing."
    ),
    CoexistenceNoticeCode.USES_UNALLOCATED_SPACE_ONLY: N_(
        "AnduinOS will use only the selected unallocated space. The "
        "installer will not shrink or move an existing filesystem."
    ),
    CoexistenceNoticeCode.PRESERVES_EXISTING_PARTITIONS: N_(
        "Existing Windows, recovery and data partitions remain outside the "
        "write set and will be preserved."
    ),
    CoexistenceNoticeCode.ESP_REQUIRES_VALIDATION: N_(
        "The existing EFI System Partition is only a candidate. Health and "
        "free-space checks must pass before it can be reused, and it will "
        "never be formatted."
    ),
    CoexistenceNoticeCode.BITLOCKER_NOT_MODIFIED: N_(
        "BitLocker storage will be preserved. The installer will not "
        "unlock, resize, repair or otherwise modify it."
    ),
    CoexistenceNoticeCode.WINDOWS_STATE_NOT_REPAIRED: N_(
        "The installer will not mount, repair or infer the safety of Windows "
        "volumes from hibernation or Fast Startup state. Any required "
        "Windows maintenance must be completed in Windows."
    ),
    CoexistenceNoticeCode.DISPOSABLE_PARTITION_OPTION: N_(
        "Alternatively, you may explicitly select one entire partition to "
        "erase. Everything in that selected partition will be destroyed; it "
        "is never selected automatically."
    ),
    CoexistenceNoticeCode.NO_FORCE_CONTINUE: N_(
        "Installation cannot continue with this selection. There is no "
        "force-continue option around storage safety checks."
    ),
    CoexistenceNoticeCode.RESCAN_AFTER_CHANGES: N_(
        "After changing partitions or unmounting a volume, rescan storage "
        "and select the target again."
    ),
}

_SHRINK_IN_WINDOWS_MESSAGE = N_(
    "No suitable unallocated space was found. To protect your data, create "
    "unallocated space with Windows Disk Management, then boot the installer "
    "again and rescan the disk."
)
_SHRINK_WITH_PARTITION_TOOL_MESSAGE = N_(
    "No suitable unallocated space was found. To protect your data, create "
    "unallocated space with a partitioning tool, then boot the installer "
    "again and rescan the disk."
)

# GPT and partitioning tools deliberately leave tiny alignment gaps around
# real partitions. Keep their exact geometry in the safety snapshot, but do
# not render sub-4-MiB padding as if it were another layout item.
_LAYOUT_FREE_SPACE_MINIMUM_BYTES = 4 * 1024**2


_ESP_HELP_SEPARATE = N_(
    "Create and format a new FAT32 ESP in unallocated space (at least "
    "512 MiB). Existing ESPs stay unchanged."
)
_ESP_HELP_SHARED = N_(
    "Reuse a healthy ESP with enough free space, without formatting it. "
    "Other systems' boot files are preserved. If EFI/AnduinOS already "
    "exists, replacement requires explicit confirmation. To keep both "
    "installations independently bootable, choose another ESP or create a new one."
)
_ESP_HELP_COMMON = N_(
    "Both options install boot files in EFI/AnduinOS and put the new "
    "AnduinOS UEFI boot entry first. Detected supported systems get "
    "entries in the new GRUB menu; their files and menus are not changed."
)


def _esp_help_dialog(parent, lang):
    """Read-only explanation; opening help never changes a storage plan."""
    window = Adw.Window(
        transient_for=parent, modal=True, destroy_with_parent=True,
        title=_("EFI System Partition", lang),
        default_width=800, default_height=440,
    )
    direction = Gtk.TextDirection.RTL if lang in RTL_LANGUAGES else Gtk.TextDirection.LTR
    window.set_direction(direction)
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    outer.append(Adw.HeaderBar())
    body = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL, spacing=18,
        margin_start=24, margin_end=24, margin_top=12, margin_bottom=12,
    )

    def label(text, *, heading=False):
        result = Gtk.Label(
            label=_(text, lang), wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
            xalign=1 if direction == Gtk.TextDirection.RTL else 0,
            selectable=not heading,
        )
        result.set_direction(direction)
        if heading:
            result.add_css_class("heading")
        return result

    # Keep the promised physical left/right comparison even in Arabic.
    columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18, homogeneous=True)
    columns.set_direction(Gtk.TextDirection.LTR)
    for title, text in (
        (N_("Separate ESP"), _ESP_HELP_SEPARATE),
        (N_("Shared ESP"), _ESP_HELP_SHARED),
    ):
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, hexpand=True)
        column.set_direction(direction)
        column.append(label(title, heading=True))
        column.append(label(text))
        columns.append(column)
    body.append(columns)
    body.append(Gtk.Separator())
    body.append(label(_ESP_HELP_COMMON))
    scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
    scroll.set_child(body)
    outer.append(scroll)
    close = Gtk.Button(label=_("OK", lang), halign=Gtk.Align.END,
                       margin_end=24, margin_start=24, margin_top=6, margin_bottom=18)
    close.connect("clicked", lambda _button: window.close())
    outer.append(close)
    window.set_content(outer)
    window.set_focus(close)
    keys = Gtk.EventControllerKey()

    def key_pressed(_controller, keyval, _keycode, _state):
        if keyval == Gdk.KEY_Escape:
            window.close()
            return True
        return False

    keys.connect("key-pressed", key_pressed)
    window.add_controller(keys)
    window.present()
    return window


def _esp_help_button(lang):
    button = Gtk.Button(icon_name="dialog-question-symbolic", valign=Gtk.Align.CENTER)
    button.add_css_class("flat")
    text = _("Compare ESP options", lang)
    button.set_tooltip_text(text)
    button.update_property([Gtk.AccessibleProperty.LABEL], [text])
    button.connect("clicked", lambda widget: _esp_help_dialog(widget.get_root(), lang))
    return button


def _esp_conflict_dialog(nav_view, lang, path, on_replace, on_back):
    dialog = Adw.MessageDialog(
        transient_for=nav_view.get_root(),
        heading=_("Replace existing AnduinOS boot files?", lang),
        body=_(
            "{path} already contains AnduinOS boot files. Continuing will replace "
            "EFI/AnduinOS to start the new installation. Windows and other systems' "
            "boot files will be preserved; this ESP will not be formatted.\n\n"
            "This replacement does not delete the old system partition, but the "
            "old AnduinOS may no longer start through its existing boot entry. "
            "To keep both installations, go back and create a separate ESP "
            "(at least 512 MiB). Old boot files will be backed up before replacement.", lang,
        ).format(path=path),
    )
    dialog.add_response("back", _("Back", lang))
    dialog.add_response("replace", _("Use this ESP and replace", lang))
    dialog.set_response_appearance("replace", Adw.ResponseAppearance.DESTRUCTIVE)
    dialog.set_default_response("back")
    dialog.set_close_response("back")
    dialog.connect("response", lambda _dialog, response:
                   on_replace() if response == "replace" else on_back())
    dialog.present()
    return dialog


def _probe_storage_workflow(*, development_mode=False):
    """Collect the complete storage snapshot without touching GTK state."""

    if development_mode:
        return build_development_storage_workflow(probe_platform())
    return build_storage_workflow(
        probe_storage_inventory(),
        probe_platform(recover=True),
    )


def _probe_install_target(*, development_mode=False):
    """Recheck the same target universe shown by the storage page."""

    if development_mode:
        workflow = _probe_storage_workflow(development_mode=True)
        return workflow.inventory, workflow.platform
    return probe_storage_inventory(), probe_platform(recover=True)


def _coexistence_notice_text(notice, lang, windows_detected):
    if notice.code is CoexistenceNoticeCode.SHRINK_IN_WINDOWS:
        message = (
            _SHRINK_IN_WINDOWS_MESSAGE
            if windows_detected
            else _SHRINK_WITH_PARTITION_TOOL_MESSAGE
        )
    else:
        message = _COEXISTENCE_NOTICE_MESSAGES.get(
            notice.code,
            notice.message,
        )
    return _(message, lang)


# ── thin GObject wrapper for language list items ─────────────────────────
# Gio.ListStore requires GObject.Object items; Language is a plain dataclass.
# We wrap it so the list view can display language names via property binding.

class LanguageItem(GObject.Object):
    """GObject wrapper around a Language dataclass for use in ListStore."""
    __gtype_name__ = "LanguageItem"
    code = GObject.Property(type=str)
    native = GObject.Property(type=str)
    english = GObject.Property(type=str)

    def __init__(self, lang: LangData):
        super().__init__()
        self.code = lang.code
        self.native = lang.native_name
        self.english = lang.english_name
        self._lang = lang  # keep the original for lookups


# ── helpers ──────────────────────────────────────────────────────────────

def _scrolled_window(*, inset=False, **properties):
    """Create a predictable scrollbar that never overlays page content."""

    properties.setdefault("vscrollbar_policy", Gtk.PolicyType.AUTOMATIC)
    scroll = Gtk.ScrolledWindow(**properties)
    scroll.set_overlay_scrolling(False)
    if inset:
        scroll.set_margin_start(48)
        scroll.set_margin_end(48)
    return scroll


def _nav_btn(label_key: str, lang: str, callback, sensitive: bool = True,
             css_classes: list[str] | None = None):
    """Create a labelled navigation button."""
    btn = Gtk.Button(label=_(label_key, lang), sensitive=sensitive)
    if css_classes:
        for c in css_classes:
            btn.add_css_class(c)
    btn.connect("clicked", lambda _b: callback())
    return btn


def _page_title(key: str, lang: str) -> Gtk.Label:
    """Big page title."""
    lbl = Gtk.Label(label=_(key, lang))
    lbl.add_css_class("title-1")
    lbl.set_halign(Gtk.Align.CENTER)
    lbl.set_margin_top(24)
    return lbl


def _page_subtitle(key: str, lang: str) -> Gtk.Label:
    """Smaller subtitle below the title."""
    lbl = Gtk.Label(label=_(key, lang))
    lbl.add_css_class("dim-label")
    lbl.set_halign(Gtk.Align.CENTER)
    lbl.set_margin_bottom(12)
    return lbl


def _nav_box(lang, on_back, on_next, next_label=N_("Next"),
             next_sensitive=True, next_destructive=False, stage=0,
             show_back=True, shared=None, page_tag=""):
    """Clean bottom navigation bar with Back and primary Next actions."""
    box = Gtk.CenterBox()
    box.add_css_class("wizard-navigation")

    back = _nav_btn("Back", lang, on_back)
    back.set_visible(show_back)
    box.set_start_widget(back)

    if shared is not None and page_tag:
        _wizard_progress_controller(shared).refresh()

    css = ["destructive-action"] if next_destructive else ["suggested-action"]
    nxt = _nav_btn(next_label, lang, on_next,
                   sensitive=next_sensitive, css_classes=css)
    box.set_end_widget(nxt)
    box.back_button = back
    box.next_button = nxt
    return box


def _page_header(title, subtitle, icon, lang):
    return page_hero(_(title, lang), _(subtitle, lang), icon)


def _compact_page_header(title, subtitle=None):
    """Create a text-only page header without the tall gradient hero banner."""

    box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=4,
        margin_top=12,
        margin_start=24,
        margin_end=24,
    )
    box.add_css_class("installer-compact-header")
    title_label = Gtk.Label(label=title, wrap=True)
    title_label.add_css_class("title-3")
    box.append(title_label)
    if subtitle:
        subtitle_label = Gtk.Label(label=subtitle, wrap=True)
        subtitle_label.add_css_class("dim-label")
        box.append(subtitle_label)
    return box


def _set_page_content(page, content, *, scroll_body=False):
    """Keep the page header and navigation reachable on short displays."""

    children = []
    child = content.get_first_child()
    while child is not None:
        children.append(child)
        child = child.get_next_sibling()
    header = next((child for child in children
                   if child.has_css_class("installer-page-header")), None)
    if header is None:
        page.set_child(content)
        return

    if scroll_body:
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                       spacing=content.get_spacing())
        for child in children[children.index(header) + 1:-1]:
            content.remove(child)
            body.append(child)
        scroll = _scrolled_window(
            vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER
        )
        scroll.set_child(body)
        content.insert_child_after(scroll, header)

    responsive = Adw.BreakpointBin(width_request=480, height_request=360)
    responsive.set_child(content)
    compact = Adw.Breakpoint.new(
        Adw.BreakpointCondition.parse("max-height: 620px")
    )
    child = content.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.ScrolledWindow):
            compact.add_setter(child, "vscrollbar-policy", Gtk.PolicyType.ALWAYS)
        child = child.get_next_sibling()
    responsive.add_breakpoint(compact)
    page.set_child(responsive)


def internet_connection_ready(monitor=None) -> bool:
    """Return true only for a complete, non-portal Internet connection."""

    try:
        monitor = monitor or Gio.NetworkMonitor.get_default()
        return monitor.get_connectivity() == Gio.NetworkConnectivity.FULL
    except Exception:
        return False


def effective_network_choice(preferred: bool, online: bool) -> bool:
    """Enable a preferred optional download only while fully online."""

    return bool(preferred) and bool(online)


def should_show_network_page(shared, monitor=None) -> bool:
    """Keep the page visible for development or incomplete connectivity."""

    return bool(shared.get("development_mode")) or not internet_connection_ready(
        monitor
    )


_LOW_BATTERY_OVERRIDE_KEY = "_low_battery_risk_overridden"
_POWER_PROBE_RESULT_KEY = "_power_probe_result"
_SECURE_BOOT_PAGE_TITLE = N_("AnduinOS supports Secure Boot")
_SECURE_BOOT_PAGE_SUBTITLE = N_(
    "Get additional protection before installing AnduinOS."
)
_SECURE_BOOT_REBOOT_LABEL = N_("Restart to UEFI Firmware Settings")
_SECURE_BOOT_SKIP_LABEL = N_("Skip")
_SECURE_BOOT_REBOOT_ERROR_TITLE = N_(
    "Could not open UEFI firmware settings"
)
_SECURE_BOOT_FIRMWARE_ERROR = N_(
    "The firmware settings could not be opened on this computer."
)
_SECURE_BOOT_BODY_MESSAGES = (
    N_(
        "Secure Boot is a UEFI security feature that verifies trusted, "
        "digitally signed software while your computer starts."
    ),
    N_(
        "AnduinOS has comprehensive Secure Boot support. Secure Boot is not "
        "currently enabled on this computer, and we recommend enabling it "
        "for additional protection."
    ),
    N_(
        "To enable it, open the UEFI firmware settings and look under Boot, "
        "Security, or Secure Boot. Select Microsoft & 3rd-party CA or turn "
        "Secure Boot on. Firmware wording varies by manufacturer."
    ),
)
_UEFI_PAGE_TITLE = N_("Switch to UEFI boot mode")
_UEFI_PAGE_SUBTITLE = N_(
    "This computer started in Legacy BIOS (CSM) mode."
)
_UEFI_REBOOT_LABEL = N_("Restart Computer")
_UEFI_REBOOT_ERROR_TITLE = N_("Could not restart computer")
_UEFI_REBOOT_ERROR = N_(
    "The computer could not be restarted automatically."
)
_UEFI_BODY_MESSAGES = (
    N_(
        "This computer is currently booted in Legacy BIOS (CSM) compatibility "
        "mode. If your motherboard supports it, we strongly recommend "
        "switching to modern UEFI mode before installing AnduinOS."
    ),
    N_(
        "UEFI provides more reliable boot and multi-OS management, faster "
        "startup, full Secure Boot support, and stronger system security "
        "protection."
    ),
    N_(
        "Click Restart Computer below, then press your firmware setup key "
        "during startup (commonly F2, Del, or F12) to open firmware settings. "
        "Disable CSM or Legacy Boot, switch to UEFI mode, and start from "
        "this installation media again. If your hardware does not support "
        "UEFI, you can skip this step and continue installing."
    ),
)
_POWER_SAFE_MESSAGE = N_(
    "Battery power is sufficient or reliable power is connected. "
    "You can continue with the installation."
)
_POWER_SAFE_TITLE = N_("Power ready")
_POWER_SAFE_SUBTITLE = N_("Power conditions are safe for installation.")
_POWER_WARNING_SUBTITLE = N_(
    "Connect reliable external power and charge above 25%, or charge above "
    "45% while unplugged."
)

_UNCONDITIONAL_PAGE_ROUTE = (
    "welcome",
    "keyboard",
    "software",
    "disk",
    "storage-strategy",
    "user",
    "advanced-options",
    "timezone",
    "summary",
    "progress",
)


class _WizardProgressController:
    """Keep the planned page route and left step sidebar synchronized."""

    def __init__(self, shared):
        self.shared = shared

    def refresh(self):
        route = _planned_page_route(self.shared)
        self.shared["_planned_page_route"] = route
        refresh_sidebar = self.shared.get("_refresh_wizard_sidebar")
        if callable(refresh_sidebar):
            refresh_sidebar()


def _wizard_progress_controller(shared):
    controller = shared.get("_wizard_progress_controller")
    if not isinstance(controller, _WizardProgressController):
        controller = _WizardProgressController(shared)
        shared["_wizard_progress_controller"] = controller
    return controller


def _ensure_initial_page_route(shared):
    """Freeze hardware/connectivity conditionals before drawing page dots."""

    if shared.get("_page_route_initialized"):
        return
    power = probe_power_supply()
    shared[_POWER_PROBE_RESULT_KEY] = power
    shared.setdefault("_platform_probe_result", None)
    shared["_network_page_planned"] = should_show_network_page(shared)
    shared["_page_route_initialized"] = True


def _planned_page_route(shared):
    _ensure_initial_page_route(shared)
    route = ["welcome"]
    power = shared.get(_POWER_PROBE_RESULT_KEY)
    if bool(shared.get("development_mode")) or (
        isinstance(power, PowerProbeResult) and power.requires_warning
    ):
        route.append("low-battery")
    platform = shared.get("_platform_probe_result")
    if platform is None and not bool(shared.get("development_mode")):
        route.append("firmware-check")
    if uefi_recommendation_needed(shared, platform):
        route.append("uefi-recommendation")
    elif secure_boot_recommendation_needed(shared, platform):
        route.append("secure-boot-recommendation")
    route.append("keyboard")
    if bool(shared.get("_network_page_planned")):
        route.append("network")
    route.append("software")
    if not bool(shared.get("pro_bypass_payment")):
        route.append("edition")
    route.extend(_UNCONDITIONAL_PAGE_ROUTE[3:5])
    storage_strategy = shared.get("storage_strategy")
    if storage_strategy == StorageStrategy.ALONGSIDE_WINDOWS.value:
        route.extend(("alongside-windows", "disk-layout"))
    elif storage_strategy == StorageStrategy.ADVANCED.value:
        route.extend(("advanced-storage", "disk-layout"))
    elif storage_strategy in {
        StorageStrategy.ERASE_BTRFS.value,
        StorageStrategy.ERASE_EXT4.value,
    }:
        route.append("disk-layout")
    route.extend(_UNCONDITIONAL_PAGE_ROUTE[5:])
    if shared.get("lang") == "zh_CN":
        route.insert(route.index("summary"), "china-sources")
    return tuple(route)


def low_battery_warning_needed(shared, result: PowerProbeResult) -> bool:
    """Return whether this session still needs the safety/demo page."""

    return (
        result.requires_warning or bool(shared.get("development_mode"))
    ) and not bool(shared.get(_LOW_BATTERY_OVERRIDE_KEY))


def confirm_low_battery_override(shared, confirmed: bool) -> bool:
    """Remember an override only after an explicit confirmation."""

    if not confirmed:
        return False
    shared[_LOW_BATTERY_OVERRIDE_KEY] = True
    return True


def recheck_power_requirement(shared, power_probe=None):
    """Refresh the session snapshot and report whether warning is still needed."""

    result = (power_probe or probe_power_supply)()
    shared[_POWER_PROBE_RESULT_KEY] = result
    return result, low_battery_warning_needed(shared, result)


def _start_power_auto_refresh(page, refresh):
    """Refresh on UPower changes and every minute while the page is visible."""

    state = {"timer": 0, "proxies": []}

    def _refresh_timer():
        refresh()
        return True

    def _upower_proxy(bus, path, interface):
        return Gio.DBusProxy.new_sync(
            bus,
            Gio.DBusProxyFlags.NONE,
            None,
            "org.freedesktop.UPower",
            path,
            interface,
            None,
        )

    def _start(_page):
        if state["timer"] or state["proxies"]:
            return
        state["timer"] = GLib.timeout_add_seconds(60, _refresh_timer)
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            root = _upower_proxy(
                bus,
                "/org/freedesktop/UPower",
                "org.freedesktop.UPower",
            )
            result = root.call_sync(
                "EnumerateDevices",
                None,
                Gio.DBusCallFlags.NONE,
                5000,
                None,
            )
            paths = list(result.unpack()[0]) if result is not None else []
            display_path = "/org/freedesktop/UPower/devices/DisplayDevice"
            if display_path not in paths:
                paths.append(display_path)
            proxies = [root]
            proxies.extend(
                _upower_proxy(bus, path, "org.freedesktop.UPower.Device")
                for path in paths
            )
            for proxy in proxies:
                handler = proxy.connect(
                    "g-properties-changed",
                    lambda *_args: refresh(),
                )
                state["proxies"].append((proxy, handler))
        except GLib.Error:
            # The minute timer remains a reliable fallback without UPower.
            state["proxies"].clear()

    def _stop(_page):
        timer = state["timer"]
        state["timer"] = 0
        if timer:
            GLib.source_remove(timer)
        for proxy, handler in state["proxies"]:
            proxy.disconnect(handler)
        state["proxies"].clear()

    page.connect("map", _start)
    page.connect("unmap", _stop)


def _build_keyboard_first_page(shared, nav_view):
    """Keyboard confirmation must precede every password-entry page."""
    _ensure_initial_page_route(shared)
    return build_keyboard_page(shared, nav_view)


def uefi_recommendation_needed(shared, platform=None) -> bool:
    """Recommend switching to UEFI when booted in Legacy BIOS (CSM) mode."""

    if platform is None:
        _ensure_initial_page_route(shared)
        platform = shared.get("_platform_probe_result")
    return platform is not None and platform.firmware is Firmware.BIOS


def secure_boot_recommendation_needed(shared, platform=None) -> bool:
    """Recommend enabling only when UEFI Secure Boot is known to be disabled."""

    if platform is None:
        _ensure_initial_page_route(shared)
        platform = shared.get("_platform_probe_result")
    if platform is not None and platform.firmware is Firmware.BIOS:
        return False
    if bool(shared.get("development_mode")):
        return True
    return platform is not None and platform.secure_boot is SecureBoot.DISABLED


def _build_secure_boot_or_keyboard_page(shared, nav_view, *, platform=None):
    if (platform is None and shared.get("_platform_probe_result") is None
            and not shared.get("development_mode")):
        return build_firmware_check_page(shared, nav_view)
    if uefi_recommendation_needed(shared, platform):
        return build_uefi_recommendation_page(shared, nav_view)
    if secure_boot_recommendation_needed(shared, platform):
        return build_secure_boot_page(shared, nav_view)
    return _build_keyboard_first_page(shared, nav_view)


def build_firmware_check_page(shared, nav_view):
    """Recover firmware access off-thread before optional recommendations."""
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Checking firmware", lang))
    page.set_tag("firmware-check")
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    hero = _page_header("Checking firmware", "Checking Secure Boot support…",
                        "secure-boot", lang)
    content.append(hero)
    body = card(spacing=16)
    body.set_valign(Gtk.Align.START)
    body.set_margin_start(32)
    body.set_margin_end(32)
    body.set_margin_top(28)
    body.set_margin_bottom(20)
    status_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    spinner = Gtk.Spinner(spinning=True)
    status_row.append(spinner)
    status = Gtk.Label(label=_("Checking Secure Boot support…", lang),
                       wrap=True, xalign=0, hexpand=True)
    status.add_css_class("heading")
    status_row.append(status)
    body.append(status_row)
    details = Gtk.Label(wrap=True, selectable=True, xalign=0)
    body.append(details)
    request = LatestBackgroundRequest(GLib.idle_add)

    def advance():
        platform = shared.get("_platform_probe_result")
        if platform is None:
            # Unknown is allowed for configuration, never for execution.
            next_page = _build_keyboard_first_page(shared, nav_view)
        else:
            next_page = _build_secure_boot_or_keyboard_page(
                shared, nav_view, platform=platform)
        nav_view.push(next_page)

    navigation = _nav_box(lang, on_back=lambda: nav_view.pop(),
                          on_next=advance, next_label="Continue",
                          next_sensitive=False, stage=0, shared=shared,
                          page_tag="firmware-check")

    def complete(platform, error):
        spinner.stop()
        spinner.set_visible(False)
        retry.set_sensitive(True)
        shared["_platform_probe_result"] = platform
        shared["_platform_probe_error"] = str(error) if error else ""
        if error:
            status.set_label(_("Unable to determine Secure Boot support", lang))
            details.set_label(_(
                "You can continue configuring the installation. Firmware detection "
                "must succeed before any changes are made to your disks.", lang
            ) + "\n\n" + str(error))
        else:
            status.set_label(_("Firmware check complete", lang))
            details.set_label(_(
                "{architecture} / {firmware} / Secure Boot: {secure_boot}", lang
            ).format(
                architecture=platform.architecture.value,
                firmware=platform.firmware.value,
                secure_boot=platform.secure_boot.value,
            ))
        hero._title_label.set_label(status.get_label())
        hero._subtitle_label.set_visible(False)
        retry.set_visible(bool(error))
        navigation.next_button.set_sensitive(True)
        if not error and nav_view.get_visible_page() is page:
            # Detection is transient: neither Continue nor Back should stop here.
            next_page = _build_secure_boot_or_keyboard_page(
                shared, nav_view, platform=platform)
            stack = nav_view.get_navigation_stack()
            nav_view.replace([
                stack.get_item(index) for index in range(stack.get_n_items() - 1)
            ] + [next_page])
            _wizard_progress_controller(shared).refresh()

    def start():
        spinner.set_visible(True)
        spinner.start()
        status.set_label(_("Checking Secure Boot support…", lang))
        hero._title_label.set_label(_("Checking firmware", lang))
        hero._subtitle_label.set_visible(True)
        details.set_label("")
        retry.set_visible(False)
        retry.set_sensitive(False)
        navigation.next_button.set_sensitive(False)
        request.start(lambda: probe_platform(recover=True), complete)

    retry = _nav_btn("Retry", lang, start)
    retry.set_visible(False)
    body.append(retry)
    content.append(clamp_content(body, maximum_size=720))
    content.append(navigation)
    _set_page_content(page, content, scroll_body=True)
    page.connect("shown", lambda *_args: start())
    page.connect("hidden", lambda *_args: request.invalidate())
    return page


def build_post_welcome_page(
    shared, nav_view, *, result: PowerProbeResult | None = None
):
    """Apply power safety before preserving the existing network routing."""

    if result is None:
        _ensure_initial_page_route(shared)
        result = shared.get(_POWER_PROBE_RESULT_KEY)
        if not isinstance(result, PowerProbeResult):
            result, warning_needed = recheck_power_requirement(shared)
        else:
            warning_needed = low_battery_warning_needed(shared, result)
    else:
        shared[_POWER_PROBE_RESULT_KEY] = result
        warning_needed = low_battery_warning_needed(shared, result)
    if warning_needed:
        return build_low_battery_page(shared, nav_view, result)
    return _build_secure_boot_or_keyboard_page(shared, nav_view)


def _recommended_input_methods(shared):
    """Return the selected locale's ordered input-method recommendations."""

    language = language_for_locale(str(shared.get("locale") or ""))
    if language is None:
        return ()
    return tuple(
        method
        for method_id in language.recommended_input_methods
        if (method := input_method(method_id)) is not None
    )


def _input_method_install_label(method, lang):
    """Describe the user capability before the implementation product."""

    return _(
        "Install {language} input method: {name}", lang
    ).format(
        language=method.language_name,
        name=method.display_name,
    )


def normalize_input_method_choices(
    method_ids: tuple[str, ...],
    selected: object,
) -> tuple[str, ...]:
    """Keep valid selections once, in maintained recommendation order."""

    if not isinstance(selected, (tuple, list, set, frozenset)):
        return ()
    return tuple(method_id for method_id in method_ids if method_id in selected)


def effective_network_input_methods(
    preferred: tuple[str, ...],
    online: bool,
) -> tuple[str, ...]:
    """Apply connectivity without forgetting selected IME preferences."""

    return preferred if online else ()


def _offline_callout(lang, body_text=None):
    """Build the shared non-fatal offline warning used by optional downloads."""

    callout = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=12,
        margin_bottom=4,
    )
    callout.add_css_class("installer-warning-card")
    icon = Gtk.Image.new_from_icon_name("network-offline-symbolic")
    icon.set_pixel_size(24)
    icon.add_css_class("warning")
    callout.append(icon)
    text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    heading = Gtk.Label(
        label=_("Connect to the Internet", lang),
        halign=Gtk.Align.START,
        xalign=0,
        wrap=True,
    )
    heading.add_css_class("heading")
    body = Gtk.Label(
        label=body_text or _(
            "Requires an Internet connection. The base installation "
            "remains available when offline.", lang
        ),
        halign=Gtk.Align.START,
        xalign=0,
        wrap=True,
    )
    body.add_css_class("dim-label")
    text.append(heading)
    text.append(body)
    callout.append(text)
    return callout


def _list_item_row():
    """Return a neutral ListView child; Adw.ActionRow requires Gtk.ListBox."""

    row = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=2,
        margin_top=8,
        margin_bottom=8,
        margin_start=0,
        margin_end=0,
    )
    row.add_css_class("installer-list-row")
    title = Gtk.Label(
        halign=Gtk.Align.START,
        xalign=0,
        ellipsize=Pango.EllipsizeMode.END,
        margin_start=12,
        margin_end=12,
    )
    title.add_css_class("heading")
    subtitle = Gtk.Label(
        halign=Gtk.Align.START,
        xalign=0,
        ellipsize=Pango.EllipsizeMode.END,
        margin_start=12,
        margin_end=12,
    )
    subtitle.add_css_class("dim-label")
    row.append(title)
    row.append(subtitle)
    return row


def _bind_list_item_row(row, title, subtitle=""):
    title_label = row.get_first_child()
    subtitle_label = row.get_last_child()
    title_label.set_label(title)
    subtitle_label.set_label(subtitle)
    subtitle_label.set_visible(bool(subtitle))


# ── page 1: Welcome / Language selection ─────────────────────────────────

def build_welcome_page(shared, nav_view):
    """Unified welcome and language selection page inside the 6-stage shell."""
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("AnduinOS Installer", lang))
    page.set_tag("welcome")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    header = _page_header(
        "Welcome to AnduinOS",
        "Choose your language to begin installation",
        "welcome",
        lang,
    )
    content.append(header)

    list_store = Gio.ListStore(item_type=LanguageItem)
    lang_items = []  # keep parallel list for index-based lookup
    for l in LANGUAGES:
        item = LanguageItem(l)
        list_store.append(item)
        lang_items.append(l)

    factory = Gtk.SignalListItemFactory()
    def _on_setup(_f, item):
        item.set_child(_list_item_row())

    def _on_bind(_f, item):
        row = item.get_child()
        lang_item = item.get_item()
        _bind_list_item_row(row, lang_item.native, lang_item.english)

    factory.connect("setup", _on_setup)
    factory.connect("bind", _on_bind)

    lang_list = Gtk.ListView(model=Gtk.SingleSelection(model=list_store),
                             factory=factory)
    lang_list.add_css_class("installer-list-view")
    lang_list.set_vexpand(True)

    lang_scroll = _scrolled_window(
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vexpand=True,
    )
    lang_scroll.set_child(lang_list)
    lang_frame = Gtk.Frame()
    lang_frame.set_child(lang_scroll)
    lang_frame.add_css_class("installer-list-card")
    lang_frame.set_vexpand(True)
    lang_frame.set_margin_start(48)
    lang_frame.set_margin_end(48)
    lang_frame.set_margin_top(12)
    lang_frame.set_margin_bottom(12)

    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
    body.append(clamp_content(lang_frame, 760))
    content.append(body)

    # ── handlers ──
    sel = lang_list.get_model()
    navigation_widgets = {}

    def _update_welcome(lang_code: str):
        header._title_label.set_label(_("Welcome to AnduinOS", lang_code))
        header._subtitle_label.set_label(
            _("Choose your language to begin installation", lang_code)
        )
        page.set_title(_("AnduinOS Installer", lang_code))
        if navigation_widgets:
            navigation_widgets["back"].set_label(_("Back", lang_code))
            navigation_widgets["next"].set_label(_("Next", lang_code))

    def _on_lang_selected():
        pos = sel.get_selected()
        if pos != Gtk.INVALID_LIST_POSITION:
            l = lang_items[pos]
            shared["lang"] = l.code
            shared["locale"] = l.locale
            if l.code != "zh_CN":
                shared["download_from_china"] = False
            if not shared.get("_keyboard_user_selected"):
                shared["keyboard"] = l.keyboard
                shared["keyboard_variant"] = ""
            shared["timezone"] = default_timezone(l.code)
            shared["input_methods"] = l.default_input_methods
            shared["_preferred_input_methods"] = l.default_input_methods
            Gtk.Widget.set_default_direction(
                Gtk.TextDirection.RTL
                if l.code in RTL_LANGUAGES
                else Gtk.TextDirection.LTR
            )
            _update_welcome(l.code)
            set_window_language = shared.get("_set_window_language")
            if callable(set_window_language):
                set_window_language(l.code)

    sel.connect("selection-changed", lambda _s, _p, _n: _on_lang_selected())

    def on_next():
        try:
            nav_view.push(build_post_welcome_page(shared, nav_view))
        except Exception as e:
            import traceback
            traceback.print_exc()
            selected_lang = str(shared.get("lang", DEFAULT_LANGUAGE))
            dlg = Adw.MessageDialog(
                transient_for=nav_view.get_root(),
                heading=_("Navigation error", selected_lang),
                body=str(e),
            )
            dlg.add_response("ok", _("OK", selected_lang))
            dlg.present()

    navigation = _nav_box(
        lang,
        on_back=lambda: None,
        on_next=on_next,
        stage=0,
        show_back=False,
        shared=shared,
        page_tag="welcome",
    )
    navigation_widgets["back"] = navigation.back_button
    navigation_widgets["next"] = navigation.next_button
    content.append(navigation)

    # Select the language detected from the Live session. The shared state is
    # initialized before this page is built, so regional defaults stay atomic.
    initial_language = str(shared.get("lang", DEFAULT_LANGUAGE))
    for i, l in enumerate(lang_items):
        if l.code == initial_language:
            lang_list.get_model().select_item(i, True)
            break
    _update_welcome(initial_language)

    page.set_child(content)
    return page


# ── conditional page: low-battery safety ────────────────────────────────

def build_low_battery_page(shared, nav_view, result: PowerProbeResult):
    """Require charging or a deliberate, session-only risk override."""

    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Low battery", lang))
    page.set_tag("low-battery")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    hero = _page_header(
        "Low battery",
        "Charge to at least 80% before starting the installation.",
        "battery-caution-symbolic",
        lang,
    )
    content.append(hero)

    body = card(spacing=14)
    body.set_valign(Gtk.Align.START)
    body.set_margin_top(20)
    body.set_margin_bottom(20)
    body.set_margin_start(32)
    body.set_margin_end(32)

    warning = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=14,
    )
    warning.add_css_class("installer-warning-card")
    warning_icon = Gtk.Image.new_from_icon_name("battery-caution-symbolic")
    warning_icon.set_pixel_size(36)
    warning_icon.add_css_class("warning")
    warning.append(warning_icon)

    status_copy = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=5,
        hexpand=True,
    )
    status_heading = Gtk.Label(
        label=_("Battery power is too low for a safe installation.", lang),
        halign=Gtk.Align.START,
        xalign=0,
        wrap=True,
    )
    status_heading.add_css_class("heading")
    capacity_label = Gtk.Label(
        halign=Gtk.Align.START,
        xalign=0,
        wrap=True,
    )
    power_label = Gtk.Label(
        halign=Gtk.Align.START,
        xalign=0,
        wrap=True,
    )
    capacity_label.add_css_class("dim-label")
    power_label.add_css_class("dim-label")
    status_copy.append(status_heading)
    status_copy.append(capacity_label)
    status_copy.append(power_label)
    warning.append(status_copy)
    body.append(warning)

    recheck_button = Gtk.Button(label=_("Recheck", lang))
    recheck_button.set_halign(Gtk.Align.START)
    body.append(recheck_button)

    risk_confirmation = Gtk.CheckButton(
        label=_(
            "I understand the risks and insist on installing with low battery.",
            lang,
        )
    )
    body.append(risk_confirmation)
    content.append(clamp_content(body, maximum_size=720))

    navigation = None
    current_result = {"value": result}

    def _render_status(current: PowerProbeResult):
        current_result["value"] = current
        safe = not current.requires_warning
        page.set_title(_(_POWER_SAFE_TITLE if safe else "Low battery", lang))
        hero._title_label.set_label(
            _(_POWER_SAFE_TITLE if safe else "Low battery", lang)
        )
        hero._subtitle_label.set_label(
            _(_POWER_SAFE_SUBTITLE if safe else _POWER_WARNING_SUBTITLE, lang)
        )
        old_hero_icon = hero._icon_box.get_first_child()
        if old_hero_icon is not None:
            hero._icon_box.remove(old_hero_icon)
        hero._icon_box.append(
            icon_picture(
                "object-select-symbolic" if safe else "battery-caution-symbolic",
                28,
            )
        )
        status_heading.set_label(
            _(_POWER_SAFE_MESSAGE, lang)
            if safe
            else _("Battery power is too low for a safe installation.", lang)
        )
        warning_icon.set_from_icon_name(
            "object-select-symbolic" if safe else "battery-caution-symbolic"
        )
        if safe:
            warning_icon.remove_css_class("warning")
            warning_icon.add_css_class("success")
        else:
            warning_icon.remove_css_class("success")
            warning_icon.add_css_class("warning")
        capacity_label.set_visible(current.capacity_percent is not None)
        if current.capacity_percent is not None:
            capacity_label.set_label(
                _("Current battery level: {percent}%", lang).format(
                    percent=current.capacity_percent
                )
            )
        power_label.set_label(
            _(
                "External power is connected."
                if current.external_power
                else "External power is not connected.",
                lang,
            )
        )
        risk_confirmation.set_visible(not safe)
        risk_confirmation.set_active(False)
        if navigation is not None:
            navigation.next_button.set_label(
                _("Next" if safe else "Continue Anyway", lang)
            )
            navigation.next_button.set_sensitive(safe)

    def _continue_after_power_check():
        nav_view.push(
            _build_secure_boot_or_keyboard_page(shared, nav_view)
        )

    def _on_recheck():
        current, _warning_needed = recheck_power_requirement(shared)
        _render_status(current)

    def _on_continue():
        if not current_result["value"].requires_warning:
            _continue_after_power_check()
            return
        if confirm_low_battery_override(shared, risk_confirmation.get_active()):
            _continue_after_power_check()

    recheck_button.connect("clicked", lambda _button: _on_recheck())
    navigation = _nav_box(
        lang,
        on_back=lambda: nav_view.pop(),
        on_next=_on_continue,
        next_label="Continue Anyway",
        next_sensitive=False,
        stage=0,
        shared=shared,
        page_tag="low-battery",
    )
    risk_confirmation.connect(
        "toggled",
        lambda button: navigation.next_button.set_sensitive(
            button.get_active()
        ),
    )
    content.append(navigation)
    _render_status(result)
    _start_power_auto_refresh(page, _on_recheck)
    _set_page_content(page, content, scroll_body=True)
    return page


# ── conditional page: Secure Boot recommendation ────────────────────────

def reboot_to_firmware_settings(run=subprocess.run) -> tuple[bool, str]:
    """Ask systemd to reboot directly into the UEFI firmware interface."""

    try:
        result = run(
            ["systemctl", "reboot", "--firmware-setup"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, str(error)
    if result.returncode == 0:
        return True, ""
    return False, (result.stderr or result.stdout).strip() or (
        _SECURE_BOOT_FIRMWARE_ERROR
    )


def reboot_computer(run=subprocess.run) -> tuple[bool, str]:
    """Ask systemd to restart the computer (used in Legacy BIOS/CSM mode)."""

    try:
        result = run(
            ["systemctl", "reboot"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return False, str(error)
    if result.returncode == 0:
        return True, ""
    return False, (result.stderr or result.stdout).strip() or _UEFI_REBOOT_ERROR


def _build_firmware_recommendation_page(
    shared,
    nav_view,
    *,
    page_tag: str,
    title: str,
    subtitle: str,
    body_messages: tuple[str, ...],
    reboot_label: str,
    reboot_error_title: str,
    reboot_fn,
):
    """Build a shared firmware-mode recommendation page before installation."""

    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_(title, lang))
    page.set_tag(page_tag)
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    content.append(_page_header(title, subtitle, "secure-boot", lang))

    body = card(spacing=16)
    body.set_valign(Gtk.Align.START)
    body.set_margin_top(20)
    body.set_margin_bottom(20)
    body.set_margin_start(32)
    body.set_margin_end(32)

    for message in body_messages:
        label = Gtk.Label(
            label=_(message, lang),
            halign=Gtk.Align.START,
            xalign=0,
            wrap=True,
        )
        label.add_css_class("dim-label")
        body.append(label)

    def _continue():
        nav_view.push(_build_keyboard_first_page(shared, nav_view))

    def _show_reboot_error(message):
        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_(reboot_error_title, lang),
            body=_(message, lang),
        )
        dialog.add_response("ok", _("OK", lang))
        dialog.present()

    def _restart():
        succeeded, error = reboot_fn()
        if not succeeded:
            _show_reboot_error(error)

    page_actions = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=12,
        halign=Gtk.Align.START,
        margin_top=6,
    )
    restart_button = _nav_btn(
        reboot_label,
        lang,
        _restart,
        css_classes=["suggested-action"],
    )
    page_actions.append(restart_button)
    body.append(page_actions)
    content.append(clamp_content(body, maximum_size=720))

    navigation = _nav_box(
        lang,
        on_back=lambda: nav_view.pop(),
        on_next=_continue,
        next_label=_SECURE_BOOT_SKIP_LABEL,
        stage=0,
        shared=shared,
        page_tag=page_tag,
    )
    navigation.next_button.remove_css_class("suggested-action")
    content.append(navigation)
    _set_page_content(page, content, scroll_body=True)
    return page


def build_uefi_recommendation_page(shared, nav_view):
    """Recommend switching from Legacy BIOS (CSM) to UEFI before configuring."""

    return _build_firmware_recommendation_page(
        shared,
        nav_view,
        page_tag="uefi-recommendation",
        title=_UEFI_PAGE_TITLE,
        subtitle=_UEFI_PAGE_SUBTITLE,
        body_messages=_UEFI_BODY_MESSAGES,
        reboot_label=_UEFI_REBOOT_LABEL,
        reboot_error_title=_UEFI_REBOOT_ERROR_TITLE,
        reboot_fn=lambda: reboot_computer(),
    )


def build_secure_boot_page(shared, nav_view):
    """Recommend enabling Secure Boot before network configuration."""

    return _build_firmware_recommendation_page(
        shared,
        nav_view,
        page_tag="secure-boot-recommendation",
        title=_SECURE_BOOT_PAGE_TITLE,
        subtitle=_SECURE_BOOT_PAGE_SUBTITLE,
        body_messages=_SECURE_BOOT_BODY_MESSAGES,
        reboot_label=_SECURE_BOOT_REBOOT_LABEL,
        reboot_error_title=_SECURE_BOOT_REBOOT_ERROR_TITLE,
        reboot_fn=lambda: reboot_to_firmware_settings(),
    )


# ── page 2: Network recommendation ───────────────────────────────────────

def build_network_page(shared, nav_view):
    """Connect to Wi-Fi entirely inside the installer."""

    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Connect to the Internet", lang))
    page.set_tag("network")
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    content.append(
        _page_header(
            "Connect to the Internet",
            "Requires an Internet connection. The base installation remains available when offline.",
            "network",
            lang,
        )
    )

    body = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=18,
        homogeneous=True,
        margin_start=32,
        margin_end=32,
        margin_top=12,
        margin_bottom=8,
        vexpand=True,
    )
    explanation = card(spacing=14)
    explanation.set_vexpand(True)
    explanation_title = Gtk.Label(
        label=_("Updates and Drivers", lang),
        halign=Gtk.Align.START,
        xalign=0,
        wrap=True,
    )
    explanation_title.add_css_class("title-3")
    explanation.append(explanation_title)
    explanation_text = Gtk.Label(
        label=_(
            "Requires an Internet connection. The base installation "
            "remains available when offline.",
            lang,
        ),
        halign=Gtk.Align.START,
        xalign=0,
        wrap=True,
    )
    explanation_text.add_css_class("dim-label")
    explanation.append(explanation_text)
    online_features = [
        _("Download and install system updates during installation", lang),
        _("Install hardware drivers", lang),
        _("Install extended multimedia format support", lang),
    ]
    if _recommended_input_methods(shared):
        online_features.append(_("Install input method", lang))
    for text in online_features:
        feature = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        feature.append(Gtk.Image.new_from_icon_name("object-select-symbolic"))
        feature.append(
            Gtk.Label(label=text, halign=Gtk.Align.START, xalign=0, wrap=True)
        )
        explanation.append(feature)

    status_box = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=10,
        halign=Gtk.Align.FILL,
        valign=Gtk.Align.END,
        vexpand=True,
    )
    status_icon = Gtk.Image(pixel_size=22)
    status_label = Gtk.Label(wrap=True, xalign=0, hexpand=True)
    cancel_operation = Gtk.Button(label=_("Cancel", lang), visible=False)
    status_box.append(status_icon)
    status_box.append(status_label)
    status_box.append(cancel_operation)
    explanation.append(status_box)
    body.append(explanation)

    networks_card = card(spacing=10)
    networks_card.set_vexpand(True)
    networks_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    networks_title = Gtk.Label(
        label=_("Available Wi-Fi Networks", lang),
        halign=Gtk.Align.START,
        xalign=0,
        hexpand=True,
        wrap=True,
    )
    networks_title.add_css_class("title-3")
    hidden_button = Gtk.Button(
        icon_name="list-add-symbolic",
        tooltip_text=_("Connect to a hidden network", lang),
        width_request=40,
        height_request=40,
        halign=Gtk.Align.CENTER,
        valign=Gtk.Align.CENTER,
    )
    hidden_button.add_css_class("circular")
    radio_spinner = Gtk.Spinner(
        spinning=True,
        visible=True,
        valign=Gtk.Align.CENTER,
    )
    radio_switch = Gtk.Switch(
        valign=Gtk.Align.CENTER,
        sensitive=False,
        visible=False,
    )
    refresh_button = Gtk.Button(
        icon_name="view-refresh-symbolic",
        width_request=40,
        height_request=40,
        halign=Gtk.Align.CENTER,
        valign=Gtk.Align.CENTER,
    )
    refresh_button.add_css_class("circular")
    refresh_button.set_tooltip_text(_("Refresh Wi-Fi networks", lang))
    networks_header.append(networks_title)
    networks_header.append(hidden_button)
    networks_header.append(radio_spinner)
    networks_header.append(radio_switch)
    networks_header.append(refresh_button)
    networks_card.append(networks_header)

    wifi_group = Adw.PreferencesGroup()
    network_rows = []
    wifi_scroll = _scrolled_window(
        vexpand=True,
        min_content_height=220,
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
    )
    wifi_scroll.set_child(wifi_group)
    networks_card.append(wifi_scroll)
    body.append(networks_card)
    content.append(clamp_content(body, 980))

    monitor = Gio.NetworkMonitor.get_default()
    scan_requests = LatestBackgroundRequest(GLib.idle_add)
    operation = {"cancel": None, "message": ""}
    radio_known = {"value": False}
    profiles_by_ssid: dict[str, tuple[WifiProfile, ...]] = {}
    radio_handler = None

    def _is_online():
        return internet_connection_ready(monitor)

    def _set_controls_sensitive(sensitive: bool):
        refresh_button.set_sensitive(sensitive)
        hidden_button.set_sensitive(sensitive and radio_switch.get_active())
        radio_switch.set_sensitive(sensitive and radio_known["value"])
        for row in network_rows:
            row.set_sensitive(sensitive)

    def _render_connectivity():
        online = _is_online()
        shared["network_preflight_online"] = online
        if operation["cancel"] is not None:
            status_box.remove_css_class("installer-warning-card")
            status_icon.remove_css_class("warning")
            status_icon.set_from_icon_name("network-wireless-acquiring-symbolic")
            status_label.set_label(str(operation["message"]))
            return
        if online:
            status_box.remove_css_class("installer-warning-card")
            status_icon.remove_css_class("warning")
        else:
            status_box.add_css_class("installer-warning-card")
            status_icon.add_css_class("warning")
        try:
            connectivity = monitor.get_connectivity()
        except Exception:
            connectivity = Gio.NetworkConnectivity.NONE
        if online:
            icon_name = "network-transmit-receive-symbolic"
            message = _("Internet connection is ready.", lang)
        elif connectivity == Gio.NetworkConnectivity.PORTAL:
            icon_name = "network-wireless-hotspot-symbolic"
            message = _(
                "Wi-Fi is connected, but the network requires sign-in through a captive portal.",
                lang,
            )
        elif connectivity in (
            Gio.NetworkConnectivity.LOCAL,
            Gio.NetworkConnectivity.LIMITED,
        ):
            icon_name = "network-no-route-symbolic"
            message = _(
                "The local network is connected, but Internet access is unavailable.",
                lang,
            )
        else:
            icon_name = "network-offline-symbolic"
            message = _(
                "Requires an Internet connection. The base installation "
                "remains available when offline.",
                lang,
            )
        status_icon.set_from_icon_name(icon_name)
        status_label.set_label(message)

    def _show_error(heading: str, error: Exception):
        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=heading,
            body=str(error),
        )
        dialog.add_response("ok", _("OK", lang))
        dialog.present()

    def _profile_for(network: WifiNetwork):
        candidates = profiles_by_ssid.get(network.ssid, ())
        return next((item for item in candidates if item.active), None) or (
            candidates[0] if candidates else None
        )

    def _security_name(security: WifiSecurity):
        return {
            WifiSecurity.OPEN: _("Open network", lang),
            WifiSecurity.OWE: _("Enhanced Open (OWE)", lang),
            WifiSecurity.WEP: _("WEP (legacy)", lang),
            WifiSecurity.PERSONAL: _("Personal Wi-Fi", lang),
            WifiSecurity.ENTERPRISE: _("Enterprise Wi-Fi", lang),
        }[security]

    def _clear_network_rows():
        for row in network_rows:
            wifi_group.remove(row)
        network_rows.clear()

    def _show_disconnect_dialog(network: WifiNetwork):
        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_("Disconnect from {network}?", lang).format(
                network=network.ssid
            ),
            body=_(
                "The installer will keep the saved network profile so it can be used again.",
                lang,
            ),
        )
        dialog.add_response("cancel", _("Cancel", lang))
        dialog.add_response("disconnect", _("Disconnect", lang))
        dialog.set_response_appearance(
            "disconnect", Adw.ResponseAppearance.DESTRUCTIVE
        )
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def responded(_dialog, response):
            if response == "disconnect":
                _start_operation(
                    _("Disconnecting from {network}…", lang).format(
                        network=network.ssid
                    ),
                    lambda _cancel: disconnect_wifi(network.device),
                )

        dialog.connect("response", responded)
        dialog.present()

    def _request_for_network(network: WifiNetwork, **values):
        return WifiConnectionRequest(
            ssid=network.ssid,
            security=network.security_kind,
            device=network.device,
            bssid=network.bssid,
            security_label=network.security,
            hidden=not bool(network.bssid),
            **values,
        )

    def _start_connection(
        network: WifiNetwork,
        request: WifiConnectionRequest,
        *,
        wps=False,
    ):
        profile = None if wps else _profile_for(network)
        message = (
            _(
                "Waiting for WPS on {network}. Press the WPS button on the router…",
                lang,
            ).format(network=network.ssid)
            if wps
            else _("Connecting to {network}…", lang).format(network=network.ssid)
        )
        _start_operation(
            message,
            lambda cancel: connect_wifi(
                request,
                wps=wps,
                profile_uuid=profile.uuid if profile else None,
                cancel_event=cancel,
            ),
        )

    def _show_personal_dialog(network: WifiNetwork):
        password = Adw.PasswordEntryRow(title=_("Password", lang))
        form = Adw.PreferencesGroup()
        form.add(password)
        profile = _profile_for(network)
        body = _security_name(network.security_kind)
        if profile:
            body += "\n" + _(
                "A saved profile exists. Entering a password updates it securely.",
                lang,
            )
        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_("Connect to {network}", lang).format(network=network.ssid),
            body=body,
            extra_child=form,
        )
        dialog.add_response("cancel", _("Cancel", lang))
        dialog.add_response("connect", _("Connect", lang))
        if network.security_kind is WifiSecurity.PERSONAL:
            dialog.add_response("wps", _("Use WPS", lang))
        dialog.set_default_response("connect")
        dialog.set_close_response("cancel")

        def responded(_dialog, response):
            if response == "wps":
                _start_connection(
                    network,
                    _request_for_network(network),
                    wps=True,
                )
            elif response == "connect":
                _start_connection(
                    network,
                    _request_for_network(network, password=password.get_text()),
                )

        dialog.connect("response", responded)
        dialog.present()

    def _show_enterprise_dialog(network: WifiNetwork):
        profile = _profile_for(network)
        eap_methods = (
            WifiEapMethod.PEAP,
            WifiEapMethod.TTLS,
            WifiEapMethod.TLS,
            WifiEapMethod.PWD,
        )
        form = Adw.PreferencesGroup()
        eap = Adw.ComboRow(
            title=_("EAP method", lang),
            model=Gtk.StringList.new(["PEAP", "TTLS", "TLS", "PWD"]),
        )
        if profile and profile.eap_method:
            for index, method in enumerate(eap_methods):
                if method.value == profile.eap_method:
                    eap.set_selected(index)
                    break
        identity = Adw.EntryRow(title=_("Identity", lang))
        anonymous = Adw.EntryRow(title=_("Anonymous identity (optional)", lang))
        password = Adw.PasswordEntryRow(title=_("Password", lang))
        phase2 = Adw.ComboRow(
            title=_("Inner authentication", lang),
            model=Gtk.StringList.new(["MSCHAPv2", "PAP", "MSCHAP", "CHAP"]),
        )
        ca_cert = Adw.EntryRow(title=_("CA certificate path (optional)", lang))
        domain = Adw.EntryRow(title=_("Domain suffix match (optional)", lang))
        client_cert = Adw.EntryRow(title=_("Client certificate path", lang))
        private_key = Adw.EntryRow(title=_("Private key path", lang))
        private_key_password = Adw.PasswordEntryRow(
            title=_("Private key password (optional)", lang)
        )

        def add_file_picker(entry):
            button = Gtk.Button(
                icon_name="document-open-symbolic",
                valign=Gtk.Align.CENTER,
                has_frame=False,
            )

            def choose_file(_button):
                chooser = Gtk.FileDialog(title=entry.get_title(), modal=True)

                def selected(dialog, result):
                    try:
                        selected_file = dialog.open_finish(result)
                    except GLib.Error:
                        return
                    path = selected_file.get_path()
                    if path:
                        entry.set_text(path)

                chooser.open(nav_view.get_root(), None, selected)

            button.connect("clicked", choose_file)
            entry.add_suffix(button)

        for file_entry in (ca_cert, client_cert, private_key):
            add_file_picker(file_entry)
        for row in (
            eap,
            identity,
            anonymous,
            password,
            phase2,
            ca_cert,
            domain,
            client_cert,
            private_key,
            private_key_password,
        ):
            form.add(row)

        def update_method(*_args):
            method = eap_methods[eap.get_selected()]
            tunneled = method in (WifiEapMethod.PEAP, WifiEapMethod.TTLS)
            tls = method is WifiEapMethod.TLS
            anonymous.set_visible(tunneled)
            password.set_visible(not tls)
            phase2.set_visible(tunneled)
            client_cert.set_visible(tls)
            private_key.set_visible(tls)
            private_key_password.set_visible(tls)

        eap.connect("notify::selected", update_method)
        update_method()
        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_("Connect to {network}", lang).format(network=network.ssid),
            body=_(
                "Enter the credentials supplied by your organization. Certificate validation is strongly recommended.",
                lang,
            ),
            extra_child=form,
        )
        dialog.add_response("cancel", _("Cancel", lang))
        dialog.add_response("connect", _("Connect", lang))
        dialog.set_default_response("connect")
        dialog.set_close_response("cancel")

        def responded(_dialog, response):
            if response != "connect":
                return
            method = eap_methods[eap.get_selected()]
            inner_methods = ("mschapv2", "pap", "mschap", "chap")
            _start_connection(
                network,
                _request_for_network(
                    network,
                    identity=identity.get_text(),
                    anonymous_identity=anonymous.get_text(),
                    password=password.get_text(),
                    eap_method=method,
                    phase2_auth=inner_methods[phase2.get_selected()],
                    ca_certificate=ca_cert.get_text(),
                    domain_suffix_match=domain.get_text(),
                    client_certificate=client_cert.get_text(),
                    private_key=private_key.get_text(),
                    private_key_password=private_key_password.get_text(),
                ),
            )

        dialog.connect("response", responded)
        dialog.present()

    def _activate_network(network: WifiNetwork):
        if operation["cancel"] is not None:
            return
        if network.active:
            _show_disconnect_dialog(network)
        elif network.security_kind in (WifiSecurity.OPEN, WifiSecurity.OWE):
            _start_connection(network, _request_for_network(network))
        elif network.security_kind is WifiSecurity.ENTERPRISE:
            _show_enterprise_dialog(network)
        else:
            _show_personal_dialog(network)

    def _replace_network_rows(found: tuple[WifiNetwork, ...]):
        _clear_network_rows()
        if not found and radio_switch.get_active():
            row = Adw.ActionRow(title=_("No Wi-Fi networks found.", lang))
            wifi_group.add(row)
            network_rows.append(row)
        for network in found:
            profile = _profile_for(network)
            detail_parts = [f"{network.signal}%"]
            if network.security != "--":
                detail_parts.append(network.security)
            if network.active:
                detail_parts.insert(0, _("Connected", lang))
            elif profile:
                detail_parts.append(_("Saved", lang))
            if network.wps_pbc:
                detail_parts.append("WPS")
            row = Adw.ActionRow(
                title=network.ssid,
                subtitle=" · ".join(detail_parts),
                activatable=True,
            )
            row.add_prefix(
                Gtk.Image.new_from_icon_name(
                    "network-wireless-signal-excellent-symbolic"
                    if network.signal >= 70
                    else "network-wireless-signal-good-symbolic"
                    if network.signal >= 40
                    else "network-wireless-signal-weak-symbolic"
                )
            )
            if network.active:
                row.add_suffix(Gtk.Image.new_from_icon_name("object-select-symbolic"))
            elif network.security_kind not in (WifiSecurity.OPEN, WifiSecurity.OWE):
                row.add_suffix(Gtk.Image.new_from_icon_name("system-lock-screen-symbolic"))
            row.connect(
                "activated",
                lambda _row, selected=network: _activate_network(selected),
            )
            wifi_group.add(row)
            network_rows.append(row)

    def _show_radio_state(enabled: bool):
        radio_known["value"] = True
        radio_spinner.stop()
        radio_spinner.set_visible(False)
        radio_switch.set_visible(True)
        radio_switch.set_sensitive(operation["cancel"] is None)
        if radio_handler is not None:
            radio_switch.handler_block(radio_handler)
        radio_switch.set_active(enabled)
        radio_switch.set_state(enabled)
        if radio_handler is not None:
            radio_switch.handler_unblock(radio_handler)

    def _show_radio_pending():
        radio_known["value"] = False
        radio_switch.set_sensitive(False)
        radio_switch.set_visible(False)
        radio_spinner.set_visible(True)
        radio_spinner.start()

    def _apply_scan(result, error):
        if operation["cancel"] is not None:
            return
        if error is not None:
            _clear_network_rows()
            row = Adw.ActionRow(
                title=_("Unavailable: {error}", lang).format(error=error)
            )
            wifi_group.add(row)
            network_rows.append(row)
            _set_controls_sensitive(True)
            return
        enabled, found, profiles = result
        profiles_by_ssid.clear()
        for profile in profiles:
            profiles_by_ssid.setdefault(profile.ssid, []).append(profile)
        for ssid, items in tuple(profiles_by_ssid.items()):
            profiles_by_ssid[ssid] = tuple(items)
        _show_radio_state(enabled)
        _replace_network_rows(found)
        _set_controls_sensitive(True)

    def _scan_wifi(*, force=True):
        if operation["cancel"] is not None or not page.get_mapped():
            return
        refresh_button.set_sensitive(False)
        try:
            # This is a fast libnm property read (normally ~10 ms).  Apply it
            # before starting the slower AP scan so "not read yet" can never
            # masquerade as "Wi-Fi off" in the visible switch.
            enabled = wifi_radio_enabled()
            _show_radio_state(enabled)
        except Exception as error:
            radio_spinner.stop()
            radio_spinner.set_visible(False)
            radio_switch.set_visible(False)
            _apply_scan(None, error)
            return

        def work():
            found = scan_wifi_networks(rescan=force) if enabled else ()
            return enabled, found, saved_wifi_profiles()

        scan_requests.start(work, _apply_scan)

    def _finish_operation(error):
        operation["cancel"] = None
        operation["message"] = ""
        cancel_operation.set_visible(False)
        _set_controls_sensitive(True)
        if error is not None and not isinstance(error, WifiCancelled):
            _show_error(_("Could not change the Wi-Fi connection", lang), error)
        _render_connectivity()
        _scan_wifi(force=True)

    def _start_operation(message, work):
        if operation["cancel"] is not None:
            return
        scan_requests.invalidate()
        cancel = threading.Event()
        operation["cancel"] = cancel
        operation["message"] = message
        cancel_operation.set_visible(True)
        cancel_operation.set_sensitive(True)
        _set_controls_sensitive(False)
        _render_connectivity()

        def worker():
            error = None
            try:
                work(cancel)
            except Exception as exception:
                error = exception
            GLib.idle_add(_finish_operation, error)

        threading.Thread(target=worker, daemon=True).start()

    def _cancel_current_operation(_button):
        cancel = operation["cancel"]
        if cancel is not None:
            cancel.set()
            cancel_operation.set_sensitive(False)
            operation["message"] = _("Cancelling Wi-Fi operation…", lang)
            _render_connectivity()

    def _show_hidden_network_dialog(_button):
        ssid = Adw.EntryRow(title=_("Network name (SSID)", lang))
        security = Adw.ComboRow(
            title=_("Security", lang),
            model=Gtk.StringList.new(
                [
                    _("Open network", lang),
                    _("Enhanced Open (OWE)", lang),
                    f"{_('Personal Wi-Fi', lang)} (WPA/WPA2 PSK)",
                    f"{_('Personal Wi-Fi', lang)} (WPA3 SAE)",
                    _("WEP (legacy)", lang),
                    f"{_('Enterprise Wi-Fi', lang)} (WPA/WPA2 802.1X)",
                ]
            ),
        )
        form = Adw.PreferencesGroup()
        form.add(ssid)
        form.add(security)
        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_("Connect to a hidden network", lang),
            body=_(
                "Enter the exact network name and choose its security type.",
                lang,
            ),
            extra_child=form,
        )
        dialog.add_response("cancel", _("Cancel", lang))
        dialog.add_response("continue", _("Continue", lang))
        dialog.set_default_response("continue")
        dialog.set_close_response("cancel")

        def responded(_dialog, response):
            if response != "continue" or not ssid.get_text():
                return
            kinds = (
                WifiSecurity.OPEN,
                WifiSecurity.OWE,
                WifiSecurity.PERSONAL,
                WifiSecurity.PERSONAL,
                WifiSecurity.WEP,
                WifiSecurity.ENTERPRISE,
            )
            kind = kinds[security.get_selected()]
            security_labels = (
                "--",
                "OWE",
                "WPA WPA2",
                "WPA3",
                "WEP",
                "WPA2 Enterprise",
            )
            hidden = WifiNetwork(
                ssid=ssid.get_text(),
                signal=0,
                security=security_labels[security.get_selected()],
                security_kind=kind,
            )
            _activate_network(hidden)

        dialog.connect("response", responded)
        dialog.present()

    def _on_radio_state_set(_switch, enabled: bool):
        _start_operation(
            _("Turning Wi-Fi on…", lang)
            if enabled
            else _("Turning Wi-Fi off…", lang),
            lambda _cancel: set_wifi_radio(enabled),
        )
        return True

    def _periodic_refresh():
        if page.get_mapped() and operation["cancel"] is None:
            _render_connectivity()
            _scan_wifi(force=False)
        return True

    def _page_mapped(_page):
        scan_requests.activate()
        _show_radio_pending()
        _render_connectivity()
        _scan_wifi(force=True)

    def _page_unmapped(_page):
        scan_requests.invalidate()

    radio_handler = radio_switch.connect("state-set", _on_radio_state_set)
    refresh_button.connect("clicked", lambda _button: _scan_wifi(force=True))
    hidden_button.connect("clicked", _show_hidden_network_dialog)
    cancel_operation.connect("clicked", _cancel_current_operation)
    monitor_handler = monitor.connect(
        "network-changed",
        lambda _monitor, _available: (
            _render_connectivity(),
            _scan_wifi(force=False),
        ),
    )
    periodic_source = GLib.timeout_add_seconds(5, _periodic_refresh)
    page.connect("map", _page_mapped)
    page.connect("unmap", _page_unmapped)

    def _cleanup_network_page(*_args):
        scan_requests.invalidate()
        cancel = operation["cancel"]
        if cancel is not None:
            cancel.set()
        if periodic_source:
            GLib.source_remove(periodic_source)
        monitor.disconnect(monitor_handler)

    page.connect("destroy", _cleanup_network_page)

    def on_next():
        shared["network_preflight_skipped"] = not _is_online()
        nav_view.push(build_software_page(shared, nav_view))

    content.append(
        _nav_box(
            lang,
            on_back=lambda: nav_view.pop(),
            on_next=on_next,
            next_label="Continue Installation",
            stage=0,
            shared=shared,
            page_tag="network",
        )
    )
    _set_page_content(page, content)
    _render_connectivity()
    return page


# ── page 3: Keyboard layout ──────────────────────────────────────────────

def build_keyboard_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    keyboard = str(shared.get("keyboard", "us"))
    keyboard_variant = str(shared.get("keyboard_variant", ""))
    layouts = keyboard_layouts()
    page = Adw.NavigationPage(title=_("Keyboard Layout", lang))
    page.set_tag("keyboard")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    content.append(
        _page_header(
            "Keyboard Layout",
            "Confirm your keyboard layout",
            "keyboard",
            lang,
        )
    )

    fallback_layout_idx = next(
        (index for index, layout in enumerate(layouts) if layout.id == "us"),
        0,
    )
    layout_idx = next(
        (index for index, layout in enumerate(layouts) if layout.id == keyboard),
        fallback_layout_idx,
    )
    selected_layout = layouts[layout_idx]
    variant_idx = next(
        (
            index
            for index, variant in enumerate(selected_layout.variants, start=1)
            if variant.id == keyboard_variant
        ),
        0,
    )
    keyboard_variant = (
        selected_layout.variants[variant_idx - 1].id if variant_idx else ""
    )
    shared["keyboard"] = selected_layout.id
    shared["keyboard_variant"] = keyboard_variant

    # Interface-language policy only supplies the initial recommendation.
    # xkb-data remains the authority for every selectable physical layout.
    layout_store = Gtk.StringList()
    for layout in layouts:
        layout_store.append(
            translate_xkb_description(layout.description, str(lang))
        )
    layout_dropdown = Gtk.DropDown(model=layout_store)
    layout_dropdown.set_expression(
        Gtk.PropertyExpression.new(Gtk.StringObject, None, "string")
    )
    layout_dropdown.set_enable_search(True)
    layout_dropdown.set_selected(layout_idx)

    variant_dropdown = Gtk.DropDown()
    variant_dropdown.set_expression(
        Gtk.PropertyExpression.new(Gtk.StringObject, None, "string")
    )
    variant_dropdown.set_enable_search(True)
    active_variants = ()

    def _set_variant_model(layout, selected_variant=""):
        nonlocal active_variants
        active_variants = (None, *layout.variants)
        store = Gtk.StringList()
        # The base layout is the default variant. Reusing its XKB-owned
        # description avoids inventing an untranslated installer label.
        store.append(
            translate_xkb_description(layout.description, str(lang))
        )
        selected = 0
        for index, variant in enumerate(layout.variants, start=1):
            store.append(
                translate_xkb_description(variant.description, str(lang))
            )
            if variant.id == selected_variant:
                selected = index
        variant_dropdown.set_model(store)
        variant_dropdown.set_selected(selected)
        variant_dropdown.set_sensitive(bool(layout.variants))

    _set_variant_model(selected_layout, keyboard_variant)

    keyboard_chooser = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=12,
    )
    keyboard_chooser.set_homogeneous(True)
    keyboard_chooser.set_hexpand(True)
    layout_field = _labeled(_("Keyboard Layout", lang), layout_dropdown)
    layout_field.set_hexpand(True)
    variant_field = _labeled(_("Layout Variant", lang), variant_dropdown)
    variant_field.set_hexpand(True)
    keyboard_chooser.append(layout_field)
    keyboard_chooser.append(variant_field)

    test_entry = Gtk.Entry(
        placeholder_text=_("Test your keyboard here…", lang)
    )
    test_entry.set_icon_from_icon_name(
        Gtk.EntryIconPosition.SECONDARY,
        "edit-clear-symbolic",
    )
    preview_status = Gtk.Label(
        halign=Gtk.Align.START,
        xalign=0,
    )
    preview_status.add_css_class("dim-label")
    preview_status.set_wrap(True)
    retry = Gtk.Button(label=_("Retry", lang), halign=Gtk.Align.START)
    retry.set_visible(False)
    applying = {"timer": 0, "ready": False}
    navigation = None

    def _render_preview_status(layout, variant):
        description = (
            variant.description if variant is not None else layout.description
        )
        preview_status.set_text(
            f"{translate_xkb_description(description, str(lang))} · "
            f"{xkb_choice_id(layout.id, variant.id if variant else '')}"
        )

    def _stop_verification(*_args):
        if applying["timer"]:
            GLib.source_remove(applying["timer"])
            applying["timer"] = 0

    def _set_ready(ready):
        applying["ready"] = ready
        test_entry.set_sensitive(ready)
        if navigation is not None:
            navigation.next_button.set_sensitive(ready)

    def _apply_selection(*_args):
        _stop_verification()
        _set_ready(False)
        retry.set_visible(False)
        preview_status.set_text(_("Applying keyboard layout…", lang))
        layout = layouts[layout_dropdown.get_selected()]
        variant = active_variants[variant_dropdown.get_selected()]
        variant_id = variant.id if variant is not None else ""

        def failed():
            preview_status.set_text(_(
                "The keyboard layout could not be applied. Try again.", lang
            ))
            retry.set_visible(True)

        try:
            signature = apply_keyboard_layout(layout.id, variant_id)
        except (KeyboardSessionError, KeyboardPreviewError, GLib.Error) as error:
            print(f"Could not apply keyboard {layout.id}+{variant_id}: {error}", file=sys.stderr)
            failed()
            return
        attempts = 0

        def verify():
            nonlocal attempts
            attempts += 1
            if keyboard_layout_is_active(test_entry.get_display(), signature):
                applying["timer"] = 0
                _set_ready(True)
                _render_preview_status(layout, variant)
                return False
            if attempts >= 50:
                applying["timer"] = 0
                failed()
                return False
            return True

        applying["timer"] = GLib.timeout_add(100, verify)

    changing_variant_model = False

    def _on_layout_changed(dropdown, _pspec):
        nonlocal changing_variant_model
        index = dropdown.get_selected()
        if not 0 <= index < len(layouts):
            return
        layout = layouts[index]
        shared["keyboard"] = layout.id
        shared["keyboard_variant"] = ""
        shared["_keyboard_user_selected"] = True
        changing_variant_model = True
        _set_variant_model(layout)
        changing_variant_model = False
        _apply_selection()

    def _on_variant_changed(dropdown, _pspec):
        if changing_variant_model:
            return
        layout_index = layout_dropdown.get_selected()
        variant_index = dropdown.get_selected()
        if (
            not 0 <= layout_index < len(layouts)
            or not 0 <= variant_index < len(active_variants)
        ):
            return
        layout = layouts[layout_index]
        variant = active_variants[variant_index]
        variant_id = variant.id if variant is not None else ""
        shared["keyboard"] = layout.id
        shared["keyboard_variant"] = variant_id
        shared["_keyboard_user_selected"] = True
        _apply_selection()

    layout_dropdown.connect("notify::selected", _on_layout_changed)
    variant_dropdown.connect("notify::selected", _on_variant_changed)

    # Normal GTK input is deliberate: this must exercise the same compositor
    # layout and input path as the Wi-Fi and account password entries.
    test_entry.connect(
        "icon-release",
        lambda entry, position: (
            entry.set_text("")
            if position == Gtk.EntryIconPosition.SECONDARY
            else None
        ),
    )

    form = card(spacing=16)
    form.set_margin_start(48)
    form.set_margin_end(48)
    form.set_margin_top(48)
    form.set_margin_bottom(12)
    form.append(keyboard_chooser)
    form.append(_labeled(_("Test your keyboard here…", lang), test_entry))
    form.append(preview_status)
    form.append(retry)

    form_area = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        vexpand=True,
    )
    form_area.append(clamp_content(form, 720))
    content.append(form_area)

    def on_next():
        if not applying["ready"]:
            return
        shared["_keyboard_user_selected"] = True
        if bool(shared.get("_network_page_planned")):
            nav_view.push(build_network_page(shared, nav_view))
        else:
            nav_view.push(build_software_page(shared, nav_view))

    navigation = _nav_box(
        lang, on_back=lambda: nav_view.pop(), on_next=on_next, stage=0,
        next_sensitive=False, shared=shared, page_tag="keyboard"
    )
    content.append(navigation)
    _set_page_content(page, content, scroll_body=True)
    _set_ready(False)
    page.connect("shown", _apply_selection)
    page.connect("hidden", _stop_verification)
    retry.connect("clicked", _apply_selection)
    return page


def _append_input_method_choices(form, shared, lang):
    """Input-method downloads belong after the physical keyboard and network."""

    recommended_methods = _recommended_input_methods(shared)
    if recommended_methods:
        form.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        method_ids = tuple(method.id for method in recommended_methods)
        input_method_choices = []
        for method in recommended_methods:
            choice = Gtk.CheckButton(
                label=_input_method_install_label(method, lang)
            )
            input_method_choices.append((method.id, choice))
            form.append(choice)
        input_method_detail = Gtk.Label(
            label=_(
                "Installing an input method requires an Internet connection.",
                lang,
            ),
            halign=Gtk.Align.START,
            xalign=0,
            wrap=True,
        )
        input_method_detail.add_css_class("dim-label")
        offline_callout = _offline_callout(
            lang,
            _(
                "No Internet connection. Input methods cannot be installed. "
                "You can install them later when connected.",
                lang,
            ),
        )
        form.append(input_method_detail)
        form.append(offline_callout)

        preference_key = "_preferred_input_methods"
        preferred = normalize_input_method_choices(
            method_ids,
            shared.get(
                preference_key,
                shared.get("input_methods", method_ids[:1]),
            ),
        )
        shared[preference_key] = preferred
        rendering = {"active": False}
        monitor = Gio.NetworkMonitor.get_default()

        def _save_input_methods():
            if rendering["active"]:
                return
            selected = tuple(
                method_id
                for method_id, choice in input_method_choices
                if choice.get_active()
            )
            shared[preference_key] = selected
            shared["input_methods"] = selected

        def _render_input_methods():
            online = internet_connection_ready(monitor)
            shared["network_preflight_online"] = online
            selected = effective_network_input_methods(
                normalize_input_method_choices(
                    method_ids, shared.get(preference_key)
                ),
                online,
            )
            rendering["active"] = True
            for method_id, choice in input_method_choices:
                choice.set_active(method_id in selected)
                choice.set_sensitive(online)
            rendering["active"] = False
            input_method_detail.set_visible(online)
            offline_callout.set_visible(not online)
            shared["input_methods"] = selected

        for _method_id, choice in input_method_choices:
            choice.connect(
                "toggled", lambda _button: _save_input_methods()
            )
        handler = monitor.connect(
            "network-changed",
            lambda _monitor, _available: _render_input_methods(),
        )
        form.connect("destroy", lambda *_args: monitor.disconnect(handler))
        _render_input_methods()
    else:
        shared["input_methods"] = ()
        shared["_preferred_input_methods"] = ()

# ── page 3: Updates and drivers ─────────────────────────────────────────

def build_software_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Updates and Drivers", lang))
    page.set_tag("software")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    hero = _page_header(
        "Updates and Drivers",
        "Choose optional software to install",
        "updates",
        lang,
    )
    content.append(hero)

    options = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=18,
        margin_start=48,
        margin_end=48,
        margin_top=32,
    )
    options.add_css_class("installer-card")

    offline_callout = _offline_callout(lang)
    options.append(offline_callout)

    updates = Gtk.CheckButton(label=_("Download and install system updates during installation", lang))
    updates_detail = Gtk.Label(
        label=_("Requires an Internet connection. The base installation remains available when offline.", lang),
        halign=Gtk.Align.START,
        wrap=True,
        margin_start=28,
    )
    updates_detail.add_css_class("dim-label")
    options.append(updates)
    options.append(updates_detail)

    drivers = Gtk.CheckButton(label=_("Install third-party drivers for this device", lang))
    drivers_detail = Gtk.Label(
        label=(
            _(
                "Requires an Internet connection. The base installation "
                "remains available when offline.",
                lang,
            )
            + "\n"
            + _(
                "Some drivers are proprietary or otherwise non-free software.",
                lang,
            )
        ),
        halign=Gtk.Align.START,
        wrap=True,
        margin_start=28,
    )
    drivers_detail.add_css_class("dim-label")
    options.append(drivers)
    options.append(drivers_detail)

    multimedia = Gtk.CheckButton(
        label=_("Install extended multimedia format support", lang)
    )
    multimedia_detail = Gtk.Label(
        label=_(
            "Adds wider GStreamer compatibility and support for additional "
            "legacy and specialist media formats. Some components may be "
            "subject to patent or redistribution terms.",
            lang,
        ),
        halign=Gtk.Align.START,
        wrap=True,
        margin_start=28,
    )
    multimedia_detail.add_css_class("dim-label")
    options.append(multimedia)
    options.append(multimedia_detail)
    _append_input_method_choices(options, shared, lang)
    scroll = _scrolled_window(
        vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER
    )
    scroll.set_child(options)
    content.append(scroll)

    update_preference_key = "_preferred_install_updates"
    driver_preference_key = "_preferred_install_third_party_drivers"
    multimedia_preference_key = "_preferred_install_multimedia_codecs"
    shared.setdefault(
        update_preference_key, bool(shared.get("install_updates", True))
    )
    shared.setdefault(
        driver_preference_key,
        bool(shared.get("install_third_party_drivers", False)),
    )
    shared.setdefault(
        multimedia_preference_key,
        bool(shared.get("install_multimedia_codecs", False)),
    )
    rendering = {"active": False}
    monitor = Gio.NetworkMonitor.get_default()

    def _save():
        if rendering["active"]:
            return
        if updates.get_sensitive():
            shared[update_preference_key] = updates.get_active()
        if drivers.get_sensitive():
            shared[driver_preference_key] = drivers.get_active()
        if multimedia.get_sensitive():
            shared[multimedia_preference_key] = multimedia.get_active()
        shared["install_updates"] = updates.get_active()
        shared["install_third_party_drivers"] = drivers.get_active()
        shared["install_multimedia_codecs"] = multimedia.get_active()

    def _render_connectivity():
        online = internet_connection_ready(monitor)
        shared["network_preflight_online"] = online
        rendering["active"] = True
        updates.set_active(
            effective_network_choice(
                bool(shared.get(update_preference_key, True)), online
            )
        )
        drivers.set_active(
            effective_network_choice(
                bool(shared.get(driver_preference_key, False)), online
            )
        )
        multimedia.set_active(
            effective_network_choice(
                bool(shared.get(multimedia_preference_key, False)), online
            )
        )
        updates.set_sensitive(online)
        drivers.set_sensitive(online)
        multimedia.set_sensitive(online)
        rendering["active"] = False
        offline_callout.set_visible(not online)
        shared["install_updates"] = updates.get_active()
        shared["install_third_party_drivers"] = drivers.get_active()
        shared["install_multimedia_codecs"] = multimedia.get_active()

    updates.connect("toggled", lambda _button: _save())
    drivers.connect("toggled", lambda _button: _save())
    multimedia.connect("toggled", lambda _button: _save())
    monitor.connect(
        "network-changed",
        lambda _monitor, _available: _render_connectivity(),
    )
    _render_connectivity()

    def on_next():
        _save()
        if shared.get("pro_bypass_payment"):
            nav_view.push(build_disk_page(shared, nav_view))
        else:
            nav_view.push(build_edition_page(shared, nav_view))

    def on_back():
        _save()
        nav_view.pop()

    content.append(
        _nav_box(
            lang, on_back=on_back, on_next=on_next, stage=0,
            shared=shared, page_tag="software"
        )
    )
    _set_page_content(page, content)
    return page


def build_edition_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Choose Your Edition", lang))
    page.set_tag("edition")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    hero = _page_header(
        "Choose Your Edition",
        "Select the edition of AnduinOS to install on this computer",
        "edition-box",
        lang,
    )
    content.append(hero)

    body = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=16,
        margin_start=48,
        margin_end=48,
        margin_top=12,
        margin_bottom=16,
    )

    nav_holder = {"nav": None}

    def _sync_edition_chrome():
        nav = nav_holder["nav"]
        if nav is not None:
            nav.next_button.set_sensitive(can_continue())

    activation_widget, can_continue = build_activation_widget(
        shared,
        lang,
        on_state_changed=_sync_edition_chrome,
    )
    body.append(activation_widget)

    scroll = _scrolled_window(
        vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER
    )
    scroll.set_child(clamp_content(body, 760))
    content.append(scroll)

    def on_next():
        if not can_continue():
            return
        nav_view.push(build_disk_page(shared, nav_view))

    def on_back():
        nav_view.pop()

    nav = _nav_box(
        lang,
        on_back=on_back,
        on_next=on_next,
        next_sensitive=can_continue(),
        stage=1,
        shared=shared,
        page_tag="edition",
    )
    nav_holder["nav"] = nav
    content.append(nav)
    _set_page_content(page, content)
    page.activation_widget = activation_widget
    _sync_edition_chrome()
    return page


# ── page 4: Target disk only ─────────────────────────────────────────────

def _disk_card_button(
    choice: StorageDiskChoice, lang: str
) -> Gtk.ToggleButton:
    """Render one physical disk and its current on-disk layout."""

    disk = choice.disk
    identity = disk.identity
    available = choice.selectable
    button = Gtk.ToggleButton(sensitive=available)
    button.add_css_class("disk-card-button")

    body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    body.add_css_class("disk-card")
    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
    header.append(fixed_icon("one-single-disk", 58))

    identity_box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=3,
        hexpand=True,
        valign=Gtk.Align.CENTER,
    )
    model = Gtk.Label(
        label=identity.model or _("Storage Device", lang),
        halign=Gtk.Align.START,
        xalign=0,
        ellipsize=Pango.EllipsizeMode.END,
    )
    model.add_css_class("disk-card-title")
    table = (
        disk.partition_table.upper()
        if disk.partition_table
        else _("No partition table", lang)
    )
    device = Gtk.Label(
        label=f"{identity.path}  ·  {table}",
        halign=Gtk.Align.START,
        xalign=0,
    )
    device.add_css_class("dim-label")
    identity_box.append(model)
    identity_box.append(device)
    header.append(identity_box)

    capacity = Gtk.Label(label=_human_size(identity.expected_size_bytes))
    capacity.add_css_class("storage-badge")
    capacity.set_valign(Gtk.Align.CENTER)
    header.append(capacity)
    selected = Gtk.Image.new_from_icon_name("object-select-symbolic")
    selected.add_css_class("disk-card-check")
    selected.set_valign(Gtk.Align.CENTER)
    header.append(selected)
    body.append(header)

    layout_title = Gtk.Label(
        label=_("Current disk layout", lang),
        halign=Gtk.Align.START,
        xalign=0,
    )
    layout_title.add_css_class("heading")
    body.append(layout_title)

    layout = Gtk.FlowBox(
        selection_mode=Gtk.SelectionMode.NONE,
        row_spacing=4,
        column_spacing=12,
        max_children_per_line=5,
        min_children_per_line=1,
        homogeneous=False,
    )
    layout.set_halign(Gtk.Align.FILL)

    bar_entries: list[tuple[int, PartitionSegment, str]] = []
    for partition in disk.partitions:
        filesystem = partition.filesystem_type.upper() or _(
            "Unknown filesystem", lang
        )
        label = partition.filesystem_label.strip()
        parts = [
            partition.identity.path,
            filesystem,
        ]
        if label:
            parts.append(label)
        parts.append(_human_size(partition.identity.size_bytes))
        kind = classify_partition_kind(
            partition.filesystem_type,
            partition.flags,
            partition.identity.size_bytes,
        )
        bar_entries.append((
            partition.identity.start_bytes,
            PartitionSegment(partition.identity.size_bytes, kind, label),
            " · ".join(parts),
        ))
    if not disk.geometry_probe_error:
        for extent in disk.free_extents:
            if extent.size_bytes >= _LAYOUT_FREE_SPACE_MINIMUM_BYTES:
                bar_entries.append((
                    extent.start_bytes,
                    PartitionSegment(extent.size_bytes, "free"),
                    _("Unallocated · {size}", lang).format(
                        size=_human_size(extent.size_bytes)
                    ),
                ))
    bar_entries.sort(key=lambda item: item[0])

    segments = tuple(entry[1] for entry in bar_entries)
    if not segments and not disk.geometry_probe_error and identity.expected_size_bytes > 0:
        segments = (PartitionSegment(identity.expected_size_bytes, "free"),)
    body.append(PartitionBar(segments, identity.expected_size_bytes))

    if bar_entries:
        for _start, segment, description in bar_entries:
            item_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=6,
                valign=Gtk.Align.CENTER,
            )
            dot = Gtk.Box(valign=Gtk.Align.CENTER)
            dot.add_css_class("partition-legend-dot")
            dot.add_css_class(f"partition-dot-{segment.kind}")
            lbl = Gtk.Label(label=description, xalign=0)
            lbl.add_css_class("partition-legend-item")
            item_box.append(dot)
            item_box.append(lbl)
            layout.insert(item_box, -1)
    else:
        empty_layout = (
            N_("Partition details unavailable")
            if disk.geometry_probe_error
            else N_("Empty disk — no partitions")
        )
        empty_lbl = Gtk.Label(label=_(empty_layout, lang), xalign=0)
        empty_lbl.add_css_class("partition-legend-item")
        layout.insert(empty_lbl, -1)
    body.append(layout)

    notices = []
    if disk.external:
        notices.append(_("External drive", lang))
    if disk.read_only:
        notices.append(_("Read-only", lang))
    if choice.coexistence.windows_detected:
        notices.append(_("Windows detected", lang))
    if choice.coexistence.bitlocker_detected:
        notices.append(_("BitLocker detected", lang))
    if choice.is_live_media:
        notices.append(_("Live USB — excluded", lang))
    elif not choice.erase_available and not disk.read_only:
        notices.append(_("Too small", lang))
    if notices:
        notice = Gtk.Label(
            label="  ·  ".join(notices),
            halign=Gtk.Align.START,
            xalign=0,
            wrap=True,
        )
        notice.add_css_class("disk-card-notice")
        body.append(notice)

    button.set_child(body)
    return button


def build_disk_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Select Installation Disk", lang))
    page.set_tag("disk")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    content.append(
        _page_header(
            "Select Installation Disk",
            "Choose one target disk. Storage settings come next.",
            "select-installation-disk",
            lang,
        )
    )

    disk_choices: list[StorageDiskChoice | None] = []
    disk_buttons: list[Gtk.ToggleButton] = []
    disk_list = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=12,
        vexpand=True,
    )
    disk_list.add_css_class("disk-card-list")
    disk_scroll = _scrolled_window(
        inset=True,
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vexpand=True,
    )
    disk_scroll.set_child(disk_list)
    disk_scroll.add_css_class("disk-card-scroll")
    content.append(disk_scroll)

    status = Gtk.Label(
        halign=Gtk.Align.CENTER,
        wrap=True,
        margin_start=48,
        margin_end=48,
    )
    status.add_css_class("dim-label")
    status.add_css_class("installer-warning-card")
    status.set_visible(False)
    content.append(status)

    loading = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=8,
        margin_start=48,
        margin_end=48,
    )
    loading_label = Gtk.Label(
        label=_("Loading storage devices…", lang),
        halign=Gtk.Align.CENTER,
    )
    loading_progress = Gtk.ProgressBar()
    loading_progress.add_css_class("installer-progress")
    loading.append(loading_label)
    loading.append(loading_progress)
    loading.set_visible(False)
    content.append(loading)

    disk_actions = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=12,
        halign=Gtk.Align.CENTER,
    )
    content.append(disk_actions)
    rescan = Gtk.Button(label=_("Rescan Storage", lang))
    disk_actions.append(rescan)

    show_external = Gtk.Button(label=_("Show External Drives", lang))
    show_external.set_visible(not shared.get("show_external_disks", False))
    disk_actions.append(show_external)

    def _confirm_external(confirmed, details=""):
        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_("External drive", lang),
            body=details + _(
                "Disconnecting an external drive can cause installation failure or data loss. "
                "Booting on another computer may require additional setup. "
                "For portable use, consider AnduinOS ToGo.", lang
            ),
        )
        dialog.add_response("cancel", _("Cancel", lang))
        dialog.add_response("continue", _("Continue", lang))
        warning_icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        warning_icon.set_pixel_size(48)
        warning_icon.add_css_class("warning")
        dialog.set_extra_child(warning_icon)
        dialog.set_response_appearance("continue", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _dialog, response:
                       confirmed() if response == "continue" and page.get_mapped() else None)
        dialog.present()

    def _show_external():
        shared["show_external_disks"] = True
        show_external.set_visible(False)
        _rescan()

    show_external.connect("clicked", lambda _button: _confirm_external(_show_external))

    next_button = None
    requests = LatestBackgroundRequest(GLib.idle_add)
    pulse = ProgressPulse(
        loading_progress, GLib.timeout_add, GLib.source_remove
    )

    def _set_next(enabled: bool):
        if next_button is not None:
            next_button.set_sensitive(enabled)

    def _selected_choice() -> StorageDiskChoice | None:
        return next(
            (
                choice
                for choice, button in zip(disk_choices, disk_buttons)
                if choice is not None and button.get_active()
            ),
            None,
        )

    def _on_disk_selected():
        choice = _selected_choice()
        if choice is None or not choice.selectable:
            _set_next(False)
            return
        bind_storage_target(shared, choice)
        status.set_visible(False)
        _set_next(True)

    def _clear_disk_list():
        nonlocal disk_choices, disk_buttons
        child = disk_list.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            disk_list.remove(child)
            child = following
        disk_choices = []
        disk_buttons = []

    def _finish_loading():
        pulse.stop()
        loading.set_visible(False)
        rescan.set_sensitive(True)

    def _apply_workflow(
        workflow: StorageWorkflow | None,
        error: Exception | None,
        previous_id: str,
        previous_size: int,
    ):
        nonlocal disk_choices, disk_buttons
        _finish_loading()
        if error is not None:
            status.set_label(
                _(
                    "Storage devices could not be loaded: {error}", lang
                ).format(error=error)
            )
            status.set_visible(True)
            return

        assert workflow is not None
        shared["_platform_probe_result"] = workflow.platform
        first_button = None
        for choice in workflow.disks:
            # Preserve the old default list, including USB SSDs reporting RM=0.
            if choice.disk.removable and not shared.get("show_external_disks", False):
                continue
            button = _disk_card_button(choice, lang)
            if first_button is None:
                first_button = button
            else:
                button.set_group(first_button)
            button.connect("toggled", lambda _button: _on_disk_selected())
            disk_list.append(button)
            disk_buttons.append(button)
            disk_choices.append(choice)

        if not disk_choices:
            clear_storage_target(shared)
            empty = Gtk.Label(
                label=_("No suitable disks found.", lang),
                margin_top=28,
                margin_bottom=28,
            )
            empty.add_css_class("dim-label")
            disk_list.append(empty)
            disk_choices.append(None)
            return

        selected_index = next(
            (
                index
                for index, choice in enumerate(disk_choices)
                if previous_id
                and choice is not None
                and choice.disk.identity.stable_id == previous_id
                and choice.disk.identity.expected_size_bytes
                == previous_size
            ),
            None,
        )
        if selected_index is None:
            clear_storage_target(shared)
        else:
            disk_buttons[selected_index].set_active(True)

    def _populate_disks(*, restore_selection: bool):
        previous_id = (
            str(shared.get("disk_stable_id") or "")
            if restore_selection
            else ""
        )
        previous_size = (
            int(shared.get("disk_size_bytes") or 0)
            if restore_selection
            else 0
        )
        _clear_disk_list()
        status.set_visible(False)
        _set_next(False)
        rescan.set_sensitive(False)
        loading.set_visible(True)
        pulse.start()
        requests.start(
            lambda: _probe_storage_workflow(
                development_mode=bool(shared.get("development_mode"))
            ),
            lambda workflow, error: _apply_workflow(
                workflow,
                error,
                previous_id,
                previous_size,
            ),
        )

    def _rescan():
        _populate_disks(restore_selection=True)

    shared["_rescan_disk_page"] = _rescan
    rescan.connect("clicked", lambda _button: _rescan())

    def on_next():
        choice = _selected_choice()
        if choice is None or not choice.selectable:
            return

        def proceed():
            if _selected_choice() is choice:
                nav_view.push(build_storage_strategy_page(shared, nav_view))

        if choice.disk.external:
            identity = choice.disk.identity
            details = (
                f"{identity.model}\n{_human_size(identity.expected_size_bytes)}\n"
                f"{identity.path}\n{identity.serial or identity.stable_id}\n\n"
            )
            _confirm_external(proceed, details)
        else:
            proceed()

    nav = _nav_box(
        lang,
        on_back=lambda: nav_view.pop(),
        on_next=on_next,
        next_sensitive=False,
        stage=1,
        shared=shared,
        page_tag="disk",
    )
    next_button = nav.next_button
    content.append(nav)
    _set_page_content(page, content)

    def _page_unmapped(_widget):
        requests.invalidate()
        pulse.stop()
        loading.set_visible(False)
        rescan.set_sensitive(True)

    def _page_mapped(_widget):
        requests.activate()
        _populate_disks(restore_selection=True)

    page.connect("map", _page_mapped)
    page.connect("unmap", _page_unmapped)
    return page


# ── automatic disk layout helpers ───────────────────────────────────────

def _uses_external_drive_mode(shared):
    return (
        shared.get("storage_mode", InstallMode.ERASE_DISK.value)
        == InstallMode.ERASE_DISK.value
        and bool(shared.get("disk_external"))
    )


def _validated_swap_size(shared, swap_sizing):
    if swap_sizing is None:
        return None
    requested_swap = shared.get("swap_size_mib")
    if not isinstance(requested_swap, int):
        requested_swap = swap_sizing.swap_size_mib
    try:
        validate_disk_swap_selection(requested_swap, swap_sizing)
    except ValueError:
        requested_swap = swap_sizing.swap_size_mib
    shared["swap_size_mib"] = requested_swap
    return requested_swap


def _swap_assessment(swap_sizing, swap_size_mib, lang):
    if swap_size_mib == swap_sizing.swap_size_mib:
        return (
            "object-select-symbolic",
            "installer-success-card",
            _("Best performance — AnduinOS recommended Swap size.", lang),
            None,
        )
    if swap_size_mib == 0:
        message = _(
            "Disk Swap will not be created. ZRAM remains enabled, "
            "but sustained memory pressure can terminate applications "
            "and hibernation is unavailable. This is strongly discouraged.",
            lang,
        )
        return (
            "dialog-error-symbolic",
            "installer-danger-card",
            message,
            message,
        )
    if swap_size_mib < swap_sizing.runtime_target_mib:
        message = _(
            "This is below AnduinOS's runtime safety target. ZRAM still "
            "works, but heavy browser or application workloads can run out "
            "of backing memory sooner; hibernation is also unavailable.",
            lang,
        )
    elif swap_size_mib < swap_sizing.hibernation_target_mib:
        message = _(
            "This size protects ordinary memory pressure, but is smaller "
            "than the hibernation target. Hibernation may fail or be "
            "unavailable.",
            lang,
        )
    else:
        message = _(
            "This exceeds the AnduinOS recommendation. It consumes more "
            "disk space and normally does not improve runtime performance.",
            lang,
        )
    return (
        "dialog-warning-symbolic",
        "installer-warning-card",
        message,
        message,
    )


def _swap_control(swap_sizing, selected_swap_size_mib, lang, on_changed,
                  *, standalone=False):
    swap_choices = tuple(
        sorted(
            {
                *disk_swap_choices_mib(swap_sizing),
                selected_swap_size_mib,
            }
        )
    )
    recommended_index = swap_choices.index(swap_sizing.swap_size_mib)
    selected_index = swap_choices.index(selected_swap_size_mib)

    control = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=10,
        margin_start=0 if standalone else 12,
        margin_end=0 if standalone else 12,
        margin_top=4 if standalone else 14,
        margin_bottom=12,
    )
    control.add_css_class(
        "installer-card" if standalone else "swap-control-card"
    )
    header = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=12,
    )
    title = Gtk.Label(
        label=_("Swap", lang),
        xalign=0,
        hexpand=True,
    )
    title.add_css_class("heading")
    size_label = Gtk.Label(xalign=1)
    size_label.add_css_class("swap-size")
    header.append(title)
    header.append(size_label)
    control.append(header)

    adjustment = Gtk.Adjustment(
        value=selected_index,
        lower=0,
        upper=len(swap_choices) - 1,
        step_increment=1,
        page_increment=1,
        page_size=0,
    )
    scale = Gtk.Scale(
        orientation=Gtk.Orientation.HORIZONTAL,
        adjustment=adjustment,
        draw_value=False,
        digits=0,
        hexpand=True,
    )
    scale.set_round_digits(0)
    scale.set_sensitive(len(swap_choices) > 1)
    scale.add_mark(
        recommended_index,
        Gtk.PositionType.BOTTOM,
        "✓",
    )
    control.append(scale)

    scale_ends = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    scale_ends.append(
        Gtk.Label(label=_("0 GiB · ZRAM only", lang), xalign=0, hexpand=True)
    )
    scale_ends.append(
        Gtk.Label(
            label=_("{size} GiB · Max", lang).format(
                size=swap_sizing.maximum_custom_mib // 1024
            ),
            xalign=1,
        )
    )
    control.append(scale_ends)

    status = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=10,
    )
    status_icon = Gtk.Image()
    status_label = Gtk.Label(xalign=0, wrap=True, hexpand=True)
    status.append(status_icon)
    status.append(status_label)
    control.append(status)

    zram_status = Gtk.Label(
        label=_(
            "ZRAM always remains enabled: 50% of RAM · LZ4 · "
            "priority 100. Disk Swap uses priority 10.",
            lang,
        ),
        xalign=0,
        wrap=True,
    )
    zram_status.add_css_class("dim-label")
    control.append(zram_status)

    def _set_choice(swap_size_mib):
        size_label.set_label(f"{swap_size_mib // 1024} GiB")
        icon_name, css_class, status_text, _warning_text = (
            _swap_assessment(swap_sizing, swap_size_mib, lang)
        )
        status_icon.set_from_icon_name(icon_name)
        status_label.set_label(status_text)
        for old_class in (
            "installer-success-card",
            "installer-warning-card",
            "installer-danger-card",
        ):
            status.remove_css_class(old_class)
        status.add_css_class(css_class)
        on_changed(swap_size_mib)

    def _scale_changed(changed_scale):
        index = int(round(changed_scale.get_value()))
        changed_scale.set_value(index)
        _set_choice(swap_choices[index])

    scale.connect("value-changed", _scale_changed)
    _set_choice(selected_swap_size_mib)
    return control


# ── page 5: Storage strategy ─────────────────────────────────────────────

def build_storage_strategy_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Choose Installation Method", lang))
    page.set_tag("storage-strategy")
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    disk_subtitle = " · ".join(
        str(value)
        for value in (
            shared.get("disk_model", "?"),
            shared.get("disk_size", "?"),
            shared.get("disk", "?"),
        )
        if value
    )
    content.append(
        _page_header(
            "How should AnduinOS use this disk?",
            disk_subtitle,
            "how-should-use",
            lang,
        )
    )

    options = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=10,
        margin_start=48,
        margin_end=48,
        margin_top=12,
        margin_bottom=12,
    )
    options.add_css_class("strategy-options")
    strategy_buttons: dict[StorageStrategy, Gtk.ToggleButton] = {}
    first_button = None

    def _add_strategy(
        strategy,
        title,
        subtitle,
        icon,
        *,
        enabled=True,
    ):
        nonlocal first_button
        button = Gtk.ToggleButton(sensitive=enabled)
        button.add_css_class("strategy-card")
        if first_button is None:
            first_button = button
        else:
            button.set_group(first_button)

        row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=14,
        )
        row.append(fixed_icon(icon, 42))
        copy = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=4,
            hexpand=True,
            halign=Gtk.Align.FILL,
            valign=Gtk.Align.CENTER,
        )
        title_label = Gtk.Label(
            label=title,
            halign=Gtk.Align.FILL,
            hexpand=True,
            xalign=0,
        )
        title_label.add_css_class("strategy-card-title")
        subtitle_label = Gtk.Label(
            label=subtitle,
            halign=Gtk.Align.FILL,
            hexpand=True,
            xalign=0,
            wrap=True,
            natural_wrap_mode=Gtk.NaturalWrapMode.NONE,
        )
        subtitle_label.add_css_class("dim-label")
        copy.append(title_label)
        copy.append(subtitle_label)
        row.append(copy)
        selected = Gtk.Image.new_from_icon_name("object-select-symbolic")
        selected.add_css_class("strategy-check")
        selected.set_valign(Gtk.Align.CENTER)
        row.append(selected)
        button.set_child(row)
        options.append(button)
        strategy_buttons[strategy] = button

    erase_available = bool(shared.get("disk_erase_available"))
    erase_warning = _(
        "Erase every partition and all data on the selected disk.", lang
    )
    _add_strategy(
        StorageStrategy.ERASE_BTRFS,
        _("Btrfs — recommended", lang),
        erase_warning
        + " "
        + _(
            "Enables shared-space subvolumes, snapshots and Disk Snapshots Manager.",
            lang,
        ),
        "btrfs",
        enabled=erase_available,
    )
    _add_strategy(
        StorageStrategy.ERASE_EXT4,
        _("ext4 — classic", lang),
        erase_warning
        + " "
        + _("Uses a traditional single root filesystem.", lang),
        "ext4",
        enabled=erase_available,
    )
    if bool(shared.get("disk_windows_detected")):
        _add_strategy(
            StorageStrategy.ALONGSIDE_WINDOWS,
            _("Install alongside Windows", lang),
            _(
                "Keep Windows and your files. Use free space or safely shrink "
                "your Windows partition for AnduinOS.",
                lang,
            ),
            "coexistence",
        )
    _add_strategy(
        StorageStrategy.ADVANCED,
        _("Advanced", lang),
        _(
            "Keep Windows or other partitions, reuse or create an ESP, and "
            "customize the Root partition size.",
            lang,
        ),
        "flashing-disk",
    )
    warning_box = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=10,
        halign=Gtk.Align.FILL,
        margin_top=6,
    )
    warning_box.add_css_class("strategy-warning")
    warning_icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
    warning_icon.set_pixel_size(18)
    warning_icon.set_valign(Gtk.Align.CENTER)
    warning_icon.add_css_class("warning")
    warning = Gtk.Label(wrap=True, xalign=0, hexpand=True)
    warning.add_css_class("warning")
    warning_box.append(warning_icon)
    warning_box.append(warning)
    options.append(warning_box)

    options_area = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
    options_area.append(clamp_content(options, 760))
    content.append(options_area)
    next_button = None

    def _set_next(enabled):
        if next_button is not None:
            next_button.set_sensitive(enabled)

    def _selected_strategy() -> StorageStrategy | None:
        return next(
            (
                strategy for strategy, button in strategy_buttons.items()
                if button.get_active()
            ),
            None,
        )

    def _set_warning(message, _icon=None):
        warning.set_label(message)

    def _show_strategy(strategy):
        apply_storage_strategy(shared, strategy)
        _wizard_progress_controller(shared).refresh()
        if strategy is StorageStrategy.ALONGSIDE_WINDOWS:
            _set_warning(
                _(
                    "AnduinOS will check your Windows partition before planning "
                    "any change. Your Windows files stay preserved, and nothing "
                    "is written until installation begins.",
                    lang,
                ),
                "coexistence",
            )
        elif strategy is StorageStrategy.ADVANCED:
            _set_warning(
                _(
                    "Manual changes are destructive. Existing partition "
                    "starts are never moved. Plain NTFS/ext4 can be shrunk only "
                    "after strict safety checks; encrypted, mounted or "
                    "unclean volumes are never resized.",
                    lang,
                ),
                "flashing-disk",
            )
        else:
            _set_warning(
                _(
                    "ALL DATA on {disk} will be permanently erased.", lang
                ).format(disk=shared.get("disk", "?")),
                "flashing-disk",
            )
        _set_next(True)

    for strategy, button in strategy_buttons.items():
        button.connect(
            "toggled",
            lambda toggled, selected=strategy: (
                _show_strategy(selected) if toggled.get_active() else None
            ),
        )

    existing = str(shared.get("storage_strategy") or "")
    restored = next(
        (item for item in StorageStrategy if item.value == existing),
        None,
    )
    if restored in {
        StorageStrategy.ERASE_BTRFS,
        StorageStrategy.ERASE_EXT4,
    } and not erase_available:
        restored = None
        clear_guided_storage_selection(shared)
        shared["storage_strategy"] = ""
    if restored is not None and restored in strategy_buttons:
        strategy_buttons[restored].set_active(True)
    elif (
        erase_available
        and not bool(shared.get("disk_has_existing_partitions"))
    ):
        strategy_buttons[StorageStrategy.ERASE_BTRFS].set_active(True)
    elif not erase_available:
        _set_warning(_("Too small", lang), "advanced")
    else:
        _set_warning(
            _(
                "Existing partitions were detected. The first two choices "
                "delete them; Advanced is the preservation path.",
                lang,
            ),
            "advanced",
        )

    def on_next():
        strategy = _selected_strategy()
        if strategy is None:
            return
        if strategy is StorageStrategy.ALONGSIDE_WINDOWS:
            nav_view.push(build_alongside_windows_page(shared, nav_view))
        elif strategy is StorageStrategy.ADVANCED:
            nav_view.push(build_advanced_storage_page(shared, nav_view))
        else:
            if not erase_available:
                return
            _confirm_storage_capacity(
                page, nav_view, lang, int(shared.get("disk_size_bytes") or 0),
                lambda: nav_view.push(build_disk_layout_page(shared, nav_view)),
            )

    nav = _nav_box(
        lang,
        on_back=lambda: nav_view.pop(),
        on_next=on_next,
        next_sensitive=_selected_strategy() is not None,
        stage=1,
        shared=shared,
        page_tag="storage-strategy",
    )
    next_button = nav.next_button
    content.append(nav)
    _set_page_content(page, content, scroll_body=True)
    return page


# ── automatic disk layout ───────────────────────────────────────────────

def storage_capacity_warning(size_bytes):
    """Classify the applicable disk/root capacity; callers choose the scope."""
    if size_bytes < HARD_MINIMUM_ROOT_MIB * MIB:
        return "blocked"
    if size_bytes < MINIMUM_DISK_BYTES:
        return "error"
    if size_bytes < RECOMMENDED_DISK_BYTES:
        return "warning"
    return None


def _confirm_storage_capacity(page, nav_view, lang, size_bytes, confirmed):
    severity = storage_capacity_warning(size_bytes)
    if severity is None:
        confirmed()
        return
    if severity == "blocked":
        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_("Too small", lang),
            body=_(
                "At least 6 GiB is required to install AnduinOS.",
                lang,
            ),
        )
        icon = Gtk.Image.new_from_icon_name("dialog-error-symbolic")
        icon.set_pixel_size(48)
        icon.add_css_class("error")
        dialog.set_extra_child(icon)
        dialog.add_response("cancel", _("Cancel", lang))
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.present()
        return
    dialog = Adw.MessageDialog(
        transient_for=nav_view.get_root(),
        heading=_("25 GiB minimum; 50 GiB recommended.", lang),
        body=_("Below the minimum. Installation or updates may fail. Continue?", lang)
        if severity == "error" else
        _("Below the recommended capacity. Space may run out quickly. Continue?", lang),
    )
    icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
    icon.set_pixel_size(48)
    icon.add_css_class(severity)
    dialog.set_extra_child(icon)
    dialog.add_response("cancel", _("Cancel", lang))
    dialog.add_response("continue", _("Continue", lang))
    if severity == "error":
        dialog.set_response_appearance("continue", Adw.ResponseAppearance.DESTRUCTIVE)
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")
    dialog.connect("response", lambda _dialog, response:
                   confirmed() if response == "continue" and page.get_mapped() else None)
    dialog.present()

BTRFS_COMPRESSION_CHOICES = (
    (BtrfsCompression.NONE, N_("No compression"), N_("Store files without compression.")),
    (BtrfsCompression.FAST, N_("Fast compression"), N_("Prioritize speed and reduce CPU usage.")),
    (BtrfsCompression.BALANCED, N_("Balanced (default)"), N_("Balance compression speed and disk space usage.")),
    (BtrfsCompression.SPACE, N_("Save space"), N_("Compress more to save space, using more CPU when writing.")),
)


def _btrfs_compression_control(shared, lang):
    group = Adw.PreferencesGroup()
    presets = [item[0] for item in BTRFS_COMPRESSION_CHOICES]
    selected = BtrfsCompression(shared.get("btrfs_compression", "balanced"))
    row = Adw.ComboRow(
        title=_("Btrfs file compression", lang),
        model=Gtk.StringList.new([_(item[1], lang) for item in BTRFS_COMPRESSION_CHOICES]),
        selected=presets.index(selected),
    )

    def changed(*_args):
        preset, _title, description = BTRFS_COMPRESSION_CHOICES[row.get_selected()]
        shared["btrfs_compression"] = preset.value
        row.set_subtitle(_(description, lang))

    row.connect("notify::selected", changed)
    changed()
    group.add(row)
    return group


_DISK_ENCRYPTION_ERRORS = (
    N_("The disk passwords do not match"),
    N_("Disk password must contain 8 to 128 printable ASCII characters"),
    N_("Save the emergency recovery key before continuing"),
)


def _manual_root_request(shared):
    preview = shared.get("manual_storage_preview_model")
    selection = (
        preview.selection
        if isinstance(preview, ManualStoragePreview)
        else shared.get("manual_storage_selection_model")
    )
    if not isinstance(selection, ManualStorageSelection):
        return None
    return next(
        (
            item
            for item in selection.new_partitions
            if item.role is ManualPartitionRole.ROOT
        ),
        None,
    )


def _disk_layout_swap_sizing(shared, *, encrypted=False, include_recovery=False):
    storage_mode = str(shared.get("storage_mode", "erase-disk"))
    filesystem = Filesystem(str(shared.get("filesystem", "btrfs")))
    memory_bytes = probe_physical_memory_bytes()
    if storage_mode == InstallMode.MANUAL.value:
        root = _manual_root_request(shared)
        if root is None:
            raise ValueError("Manual Root partition is missing")
        overhead = (RECOVERY_SIZE_MIB if include_recovery else 0) + (
            LUKS2_OVERHEAD_MIB if encrypted else 0
        )
        return calculate_manual_swap_sizing(
            memory_bytes,
            root.size_mib * MIB,
            layout_overhead_mib=overhead,
        )
    return calculate_swap_sizing(
        memory_bytes,
        int(shared.get("disk_size_bytes") or 0),
        layout_overhead_mib=erase_disk_overhead_mib(
            filesystem,
            encrypted=encrypted,
            include_recovery=include_recovery,
        ),
    )


def _disk_encryption_platform(shared):
    # Both the test bypass and future activation grant the same capability.
    if not shared.get("has_pro_entitlement"):
        return None
    if shared.get("storage_mode", "erase-disk") not in {"erase-disk", "manual"}:
        return None
    if shared.get("filesystem", "btrfs") not in {"btrfs", "ext4"}:
        return None
    platform = shared.get("_platform_probe_result")
    if platform is None:
        try:
            platform = probe_platform()
        except (RuntimeError, ValueError):
            return None
    return platform


def _disk_encryption_available(shared):
    platform = _disk_encryption_platform(shared)
    return platform is not None and platform.firmware is Firmware.UEFI


def _disk_encryption_unavailable_for_bios(shared):
    platform = _disk_encryption_platform(shared)
    return platform is not None and platform.firmware is Firmware.BIOS


def _disk_encryption_bios_unavailable_group(lang):
    group = Adw.PreferencesGroup(title=_("Disk encryption", lang))
    row = Adw.ActionRow(
        title=_("Disk encryption requires UEFI boot", lang),
        subtitle=_(
            "This computer was started in Legacy BIOS (CSM) mode. "
            "To enable disk encryption, switch your firmware to UEFI mode "
            "and boot the installer again.",
            lang,
        ),
        activatable=False,
    )
    icon = Gtk.Image.new_from_icon_name("dialog-information-symbolic")
    icon.add_css_class("warning")
    row.add_prefix(icon)
    group.add(row)
    return group


def _disk_encryption_control(shared, lang, changed):
    group = Adw.PreferencesGroup(title=_("Disk encryption", lang))
    help_text = (
        _("Leave blank to keep the disk unencrypted. Use 8–128 printable ASCII characters.", lang)
        + "\n"
        + _("You can type your disk password with your selected keyboard layout at startup.", lang)
    )
    group.set_description(help_text)
    password = Adw.PasswordEntryRow(title=_("Disk password (optional)", lang))
    confirmation = Adw.PasswordEntryRow(title=_("Confirm disk password", lang))
    password.set_text(str(shared.get("disk_password") or ""))
    confirmation.set_text(str(shared.get("disk_password_confirmation") or ""))
    group.add(password)
    group.add(confirmation)

    recovery = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                       margin_start=12, margin_end=12, margin_top=12)
    instruction = Gtk.Label(label=_(
        "The emergency recovery key is generated by the system. Like your disk "
        "password, it unlocks the disk. Use your password normally; use the "
        "key in an emergency. Save it on another device.", lang), wrap=True, xalign=0)
    key_label = Gtk.Label(selectable=True, wrap=True, xalign=0,
                          wrap_mode=Pango.WrapMode.CHAR)
    key_label.add_css_class("monospace")
    saved = Gtk.CheckButton(label=_("I saved the emergency recovery key outside this computer.", lang))
    saved.set_active(bool(shared.get("disk_recovery_key_saved")))
    recovery.append(instruction)
    recovery.append(key_label)
    recovery.append(saved)
    group.add(recovery)
    swap = Adw.SwitchRow(title=_("Encrypt disk swap", lang),
                         subtitle=_("Uses a new random key at each startup. Hibernation is unavailable.", lang))
    swap.set_active(shared.get("swap_encryption", "auto") != "plain")
    group.add(swap)
    warning = Gtk.Label(label=_("Disk swap will store data without encryption.", lang),
                        wrap=True, xalign=0, margin_start=12, margin_end=12)
    warning.add_css_class("warning")
    group.add(warning)
    error_label = Gtk.Label(wrap=True, xalign=0, margin_start=12, margin_end=12)
    error_label.add_css_class("error")
    group.add(error_label)
    clearing = False

    def validate():
        try:
            credentials = prepare_encryption_credentials(shared)
            if credentials is not None:
                credentials.clear()
                if "swap_size_mib" in shared:
                    include_re = (
                        bool(shared.get("has_pro_entitlement"))
                        and bool(shared.get("include_recovery", True))
                    )
                    try:
                        sizing = _disk_layout_swap_sizing(
                            shared,
                            encrypted=True,
                            include_recovery=include_re,
                        )
                        validate_disk_swap_selection(shared["swap_size_mib"], sizing)
                    except ValueError:
                        error_label.set_label(_("Reduce disk swap to leave room for encryption.", lang))
                        error_label.set_visible(True)
                        return False
        except UnmappablePassphraseError as error:
            error_label.set_label(
                _("These characters cannot be used with your keyboard layout at startup: %s", lang)
                % " ".join(error.unmappable_chars)
            )
            error_label.set_visible(True)
            return False
        except (ValueError, RuntimeError) as error:
            message = str(error)
            error_label.set_label(_(message, lang) if message in _DISK_ENCRYPTION_ERRORS
                                  else _("Review disk encryption settings.", lang))
            error_label.set_visible(True)
            return False
        error_label.set_visible(False)
        return True

    def refresh_swap():
        active = bool(shared.get("disk_password") or shared.get("disk_password_confirmation"))
        has_swap = shared.get("swap_size_mib", 1) != 0
        swap.set_visible(active)
        swap.set_sensitive(has_swap)
        warning.set_visible(active and has_swap and not swap.get_active())

    def modified(*_args):
        if clearing:
            return
        shared["disk_password"] = password.get_text()
        shared["disk_password_confirmation"] = confirmation.get_text()
        active = bool(password.get_text() or confirmation.get_text())
        confirmation.set_visible(active)
        recovery.set_visible(active)
        if active and not shared.get("disk_recovery_key"):
            shared["disk_recovery_key"] = generate_recovery_key()
            saved.set_active(False)
        elif not active:
            shared["disk_recovery_key"] = ""
            saved.set_active(False)
        key_label.set_label(str(shared.get("disk_recovery_key") or ""))
        shared["disk_recovery_key_saved"] = active and saved.get_active()
        shared["swap_encryption"] = "auto" if not active or swap.get_active() else "plain"
        refresh_swap()
        validate()
        changed()

    def clear_entries():
        nonlocal clearing
        clearing = True
        try:
            password.set_text("")
            confirmation.set_text("")
            key_label.set_label("")
            saved.set_active(False)
            swap.set_active(True)
        finally:
            clearing = False

    password.connect("changed", modified)
    confirmation.connect("changed", modified)
    saved.connect("toggled", modified)
    swap.connect("notify::active", modified)
    shared["_clear_disk_password_ui"] = clear_entries
    modified()
    return group, validate, refresh_swap


def _confirm_unencrypted_installation(page, nav_view, lang, confirmed):
    dialog = Adw.MessageDialog(
        transient_for=nav_view.get_root(),
        heading=_("Disk encryption", lang),
        body=_(
            "Anyone with physical access to this computer will be able to access "
            "your data. Set a disk password to protect your data.", lang),
    )
    dialog.add_response("cancel", _("Cancel", lang))
    dialog.add_response("continue", _("Continue", lang))
    dialog.set_response_appearance("continue", Adw.ResponseAppearance.DESTRUCTIVE)
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")
    dialog.connect("response", lambda _dialog, response:
                   confirmed() if response == "continue" and page.get_mapped() else None)
    dialog.present()


def build_disk_layout_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(
        title=_("Configure storage and swap", lang)
    )
    page.set_tag("disk-layout")
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    filesystem = str(shared.get("filesystem", "btrfs"))
    manual_mode = shared.get("storage_mode") == InstallMode.MANUAL.value
    alongside_windows_mode = (
        manual_mode
        and shared.get("storage_strategy")
        == StorageStrategy.ALONGSIDE_WINDOWS.value
    )
    manual_root = _manual_root_request(shared) if manual_mode else None
    size_summary = (
        _human_size(manual_root.size_mib * MIB)
        if manual_root is not None
        else str(shared.get("disk_size", "?"))
    )
    layout_subtitle = " · ".join(
        value
        for value in (
            filesystem.upper() if filesystem == "ext4" else filesystem.title(),
            size_summary,
            str(shared.get("disk", "?")),
        )
        if value
    )
    content.append(
        _page_header(
            "Configure storage and swap",
            layout_subtitle,
            "disk",
            lang,
        )
    )

    settings = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=14,
        margin_start=48,
        margin_end=48,
        margin_top=12,
        margin_bottom=16,
        vexpand=True,
        valign=Gtk.Align.START,
    )
    if filesystem == "btrfs":
        settings.append(_btrfs_compression_control(shared, lang))

    has_pro = bool(shared.get("has_pro_entitlement"))
    if has_pro:
        shared["include_recovery"] = bool(shared.get("include_recovery", True))
    else:
        shared["include_recovery"] = False

    next_button = None
    error_message = ""
    validate_encryption = lambda: True
    refresh_encrypted_swap = lambda: None
    swap_container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

    def settings_changed():
        if next_button is not None:
            next_button.set_sensitive(not error_message and validate_encryption())

    def _rebuild_swap_control():
        nonlocal error_message
        child = swap_container.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            swap_container.remove(child)
            child = following
        error_message = ""
        try:
            swap_sizing = _disk_layout_swap_sizing(
                shared,
                encrypted=False,
                include_recovery=bool(shared.get("include_recovery")),
            )
            selected_swap_size_mib = _validated_swap_size(shared, swap_sizing)

            def _swap_changed(swap_size_mib):
                shared["swap_size_mib"] = swap_size_mib
                refresh_encrypted_swap()
                settings_changed()

            swap_container.append(
                _swap_control(
                    swap_sizing,
                    selected_swap_size_mib,
                    lang,
                    _swap_changed,
                    standalone=True,
                )
            )
        except (RuntimeError, ValueError) as error:
            error_message = str(error)
            failure = Gtk.Label(
                label=error_message,
                xalign=0,
                wrap=True,
            )
            failure.add_css_class("installer-danger-card")
            swap_container.append(failure)
        refresh_encrypted_swap()
        settings_changed()

    if has_pro:
        if _disk_encryption_available(shared):
            encryption_group, validate_encryption, refresh_encrypted_swap = _disk_encryption_control(
                shared, lang, settings_changed
            )
            settings.append(encryption_group)
        elif _disk_encryption_unavailable_for_bios(shared):
            settings.append(_disk_encryption_bios_unavailable_group(lang))

        recovery_group = Adw.PreferencesGroup(
            title=_("Emergency recovery environment", lang)
        )
        recovery_check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
        recovery_check.set_active(bool(shared.get("include_recovery", True)))
        recovery_check.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_("Create emergency recovery environment (RE)", lang)],
        )
        recovery_row = Adw.ActionRow(
            title=_("Create emergency recovery environment (RE)", lang),
            subtitle=(
                _(
                    "Reserves 256 MiB to inspect, roll back snapshots, or repair the system even when it cannot start.",
                    lang,
                )
                if filesystem == "btrfs"
                else _(
                    "Reserves 256 MiB for emergency diagnostics when the system cannot start (ext4 does not support snapshot rollback).",
                    lang,
                )
            ),
        )
        recovery_row.add_prefix(recovery_check)
        recovery_row.set_activatable_widget(recovery_check)
        recovery_group.add(recovery_row)

        def _recovery_toggled(button):
            shared["include_recovery"] = button.get_active()
            _rebuild_swap_control()

        recovery_check.connect("toggled", _recovery_toggled)
        settings.append(recovery_group)

    settings.append(swap_container)
    _rebuild_swap_control()

    scroll = _scrolled_window(
        hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True,
    )
    scroll.set_child(clamp_content(settings, 760))
    content.append(scroll)

    def next_page():
        if error_message or not validate_encryption():
            return

        def confirmed():
            nav_view.push(build_user_page(shared, nav_view))

        # Warn where the user can choose encryption. Unsupported layouts keep
        # their existing navigation rather than suggesting an unavailable option.
        if _disk_encryption_available(shared) and not shared.get("disk_password"):
            _confirm_unencrypted_installation(page, nav_view, lang, confirmed)
        else:
            confirmed()

    nav = _nav_box(
        lang,
        on_back=lambda: nav_view.pop(),
        on_next=next_page,
        next_sensitive=not bool(error_message) and validate_encryption(),
        shared=shared,
        page_tag="disk-layout",
    )
    next_button = nav.next_button
    refresh_encrypted_swap()
    content.append(nav)
    _set_page_content(page, content)
    return page


# ── page 6: Guided coexistence storage ──────────────────────────────────

def build_guided_storage_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Install Alongside", lang))
    page.set_tag("guided-storage")
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    content.append(
        _page_header(
            "Install Alongside Automatically",
            "Use only existing unallocated space on the selected disk.",
            "advanced",
            lang,
        )
    )

    target = Gtk.Label(
        label=_("Target: {disk} ({size} — {model})", lang).format(
            disk=shared.get("disk", "?"),
            size=shared.get("disk_size", "?"),
            model=shared.get("disk_model", "?"),
        ),
        halign=Gtk.Align.CENTER,
        wrap=True,
    )
    target.add_css_class("dim-label")
    target.add_css_class("installer-callout")
    content.append(target)

    risk = Gtk.Label(
        wrap=True,
        halign=Gtk.Align.FILL,
        xalign=0,
        hexpand=True,
    )
    risk.add_css_class("warning")
    if shared.get("disk_windows_detected"):
        risk_text = _(
            "Before continuing: finish Windows updates, disable Fast Startup "
            "and hibernation, and back up the BitLocker recovery key. EFI, "
            "Secure Boot, TPM measurements and boot order can change.",
            lang,
        )
    else:
        risk_text = _(
            "This advanced path preserves existing partitions but changes "
            "the selected disk's partition table and the machine's EFI boot "
            "state.",
            lang,
        )
    risk.set_label(risk_text)
    risk_card = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=14,
        margin_start=48,
        margin_end=48,
    )
    risk_card.add_css_class("installer-warning-card")
    risk_card.append(icon_picture("secure-boot", 42))
    risk_card.append(risk)
    content.append(risk_card)

    controls = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=8,
        margin_start=64,
        margin_end=64,
        margin_top=8,
        vexpand=True,
    )
    controls.add_css_class("installer-card")
    filesystem_row = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=12,
        halign=Gtk.Align.START,
    )
    filesystem_row.append(Gtk.Label(label=_("Filesystem", lang)))
    filesystem = Gtk.DropDown(
        model=Gtk.StringList.new(
            [_('Btrfs (recommended)', lang), _("ext4 (classic)", lang)]
        )
    )
    filesystem.set_selected(
        1 if shared.get("filesystem") == Filesystem.EXT4.value else 0
    )
    filesystem_row.append(filesystem)
    controls.append(filesystem_row)
    controls.append(
        Gtk.Label(
            label=_("Unallocated space", lang),
            halign=Gtk.Align.START,
        )
    )
    extent_dropdown = Gtk.DropDown()
    controls.append(extent_dropdown)
    controls.append(
        Gtk.Label(
            label=_("EFI System Partition", lang),
            halign=Gtk.Align.START,
        )
    )
    esp_dropdown = Gtk.DropDown()
    esp_selector = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    esp_dropdown.set_hexpand(True)
    esp_selector.append(esp_dropdown)
    esp_selector.append(_esp_help_button(lang))
    controls.append(esp_selector)
    guidance = Gtk.Label(
        halign=Gtk.Align.START,
        wrap=True,
        selectable=True,
    )
    guidance.add_css_class("dim-label")
    guidance.add_css_class("installer-callout")
    controls.append(guidance)
    loading = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=8,
    )
    loading_label = Gtk.Label(
        label=_("Loading storage devices…", lang),
        halign=Gtk.Align.START,
    )
    loading_progress = Gtk.ProgressBar(hexpand=True)
    loading_progress.add_css_class("installer-progress")
    loading.append(loading_label)
    loading.append(loading_progress)
    loading.set_visible(False)
    controls.append(loading)
    rescan = Gtk.Button(label=_("Rescan and Reselect Disk", lang))
    rescan.set_halign(Gtk.Align.START)
    controls.append(rescan)
    controls_scroll = _scrolled_window(
        inset=True,
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vexpand=True,
    )
    controls_scroll.set_child(clamp_content(controls, 820))
    content.append(controls_scroll)

    workflow: StorageWorkflow | None = None
    selected_choice: StorageDiskChoice | None = None
    free_candidates = []
    esp_options = []
    updating_controls = False
    next_button = None
    requests = LatestBackgroundRequest(GLib.idle_add)
    pulse = ProgressPulse(
        loading_progress, GLib.timeout_add, GLib.source_remove
    )

    def _set_next(enabled):
        if next_button is not None:
            next_button.set_sensitive(enabled)

    def _selected_extent():
        position = extent_dropdown.get_selected()
        if 0 <= position < len(free_candidates):
            return free_candidates[position]
        return None

    def _configure_esp_options():
        nonlocal esp_options, updating_controls
        candidate = _selected_extent()
        if selected_choice is None or candidate is None:
            esp_options = []
            esp_dropdown.set_model(Gtk.StringList.new([]))
            return
        options = list(selected_choice.coexistence.esp_candidates)
        if not candidate.requires_reused_esp:
            options.append(None)
        esp_options = options
        labels = [
            (
                _(
                    "Create a new 1 GiB AnduinOS EFI System Partition",
                    lang,
                )
                if option is None
                else _("Reuse {path} ({size})", lang).format(
                    path=option.identity.path,
                    size=_human_size(option.identity.size_bytes),
                )
            )
            for option in options
        ]
        updating_controls = True
        esp_dropdown.set_model(Gtk.StringList.new(labels))
        preferred = str(shared.get("guided_esp_partuuid") or "")
        selected_index = next(
            (
                index
                for index, option in enumerate(options)
                if (
                    option.identity.partuuid if option is not None else ""
                )
                == preferred
            ),
            0,
        )
        esp_dropdown.set_selected(selected_index)
        updating_controls = False

    def _guided_selection() -> GuidedStorageSelection | None:
        candidate = _selected_extent()
        esp_position = esp_dropdown.get_selected()
        if (
            selected_choice is None
            or candidate is None
            or not (0 <= esp_position < len(esp_options))
        ):
            return None
        esp = esp_options[esp_position]
        return GuidedStorageSelection(
            disk_stable_id=selected_choice.disk.identity.stable_id,
            disk_size_bytes=(
                selected_choice.disk.identity.expected_size_bytes
            ),
            free_extent_id=candidate.extent.extent_id,
            reused_esp_partuuid=(
                esp.identity.partuuid if esp is not None else ""
            ),
            filesystem=Filesystem(str(shared.get("filesystem", "btrfs"))),
        )

    def _set_storage_controls(enabled):
        filesystem.set_sensitive(enabled)
        extent_dropdown.set_sensitive(enabled)
        esp_dropdown.set_sensitive(enabled)

    def _finish_loading():
        pulse.stop()
        loading.set_visible(False)

    def _apply_workflow(result, error):
        nonlocal workflow, selected_choice, free_candidates, updating_controls
        _finish_loading()
        if error is not None:
            workflow = None
            selected_choice = None
            guidance.set_label(
                _(
                    "Storage devices could not be loaded: {error}", lang
                ).format(error=error)
            )
            return
        workflow = result
        assert workflow is not None
        shared["_platform_probe_result"] = workflow.platform
        try:
            candidate = workflow.disk(
                str(shared.get("disk_stable_id") or "")
            )
        except KeyError as lookup_error:
            workflow = None
            selected_choice = None
            guidance.set_label(
                _(
                    "The selected disk changed or disappeared. Return to the "
                    "disk page and select it again. {error}",
                    lang,
                ).format(error=lookup_error)
            )
            return
        if (
            candidate.disk.identity.expected_size_bytes
            != int(shared.get("disk_size_bytes") or 0)
        ):
            selected_choice = None
            guidance.set_label(
                _(
                    "The selected disk size changed. Return and select it "
                    "again.",
                    lang,
                )
            )
            return
        if bind_storage_target(shared, candidate):
            selected_choice = None
            guidance.set_label(
                _(
                    "The selected disk topology changed. Review the disk and "
                    "installation method again.",
                    lang,
                )
            )
            return
        selected_choice = candidate
        _set_storage_controls(True)
        target.set_label(
            _("Target: {disk} ({size} — {model})", lang).format(
                disk=candidate.disk.identity.path,
                size=_human_size(
                    candidate.disk.identity.expected_size_bytes
                ),
                model=candidate.disk.identity.model,
            )
        )
        decision = candidate.coexistence
        guidance.set_label(
            "\n\n".join(
                _coexistence_notice_text(
                    item,
                    lang,
                    decision.windows_detected,
                )
                for item in decision.notices
                if item.code
                is not CoexistenceNoticeCode.DISPOSABLE_PARTITION_OPTION
            )
        )
        if not candidate.guided_available:
            free_candidates = []
            extent_dropdown.set_model(Gtk.StringList.new([]))
            esp_dropdown.set_model(Gtk.StringList.new([]))
            return
        free_candidates = list(decision.free_space_candidates)
        names = [
            _("{size} unallocated at {offset}", lang).format(
                size=_human_size(item.extent.size_bytes),
                offset=_human_size(item.extent.start_bytes),
            )
            for item in free_candidates
        ]
        updating_controls = True
        extent_dropdown.set_model(Gtk.StringList.new(names))
        extent_dropdown.set_selected(0)
        updating_controls = False
        _configure_esp_options()
        _set_next(_guided_selection() is not None)

    def _load_workflow():
        nonlocal workflow, selected_choice, free_candidates, esp_options
        clear_guided_storage_selection(shared)
        workflow = None
        selected_choice = None
        free_candidates = []
        esp_options = []
        extent_dropdown.set_model(Gtk.StringList.new([]))
        esp_dropdown.set_model(Gtk.StringList.new([]))
        guidance.set_label("")
        _set_next(False)
        _set_storage_controls(False)
        loading.set_visible(True)
        pulse.start()
        requests.start(
            lambda: _probe_storage_workflow(
                development_mode=bool(shared.get("development_mode"))
            ),
            _apply_workflow,
        )

    def _filesystem_changed():
        shared["filesystem"] = (
            Filesystem.EXT4.value
            if filesystem.get_selected() == 1
            else Filesystem.BTRFS.value
        )
        shared["guided_storage_preview_model"] = None

    filesystem.connect(
        "notify::selected",
        lambda _widget, _pspec: _filesystem_changed(),
    )

    def _extent_changed():
        if updating_controls:
            return
        _configure_esp_options()
        _set_next(_guided_selection() is not None)

    extent_dropdown.connect(
        "notify::selected", lambda _widget, _pspec: _extent_changed()
    )
    esp_dropdown.connect(
        "notify::selected",
        lambda _widget, _pspec: (
            None
            if updating_controls
            else _set_next(_guided_selection() is not None)
        ),
    )
    esp_dropdown.connect("notify::selected", lambda *_args: shared.pop("esp_replacement", None))

    def _rescan_and_reselect():
        clear_storage_target(shared)
        disk_rescan = shared.get("_rescan_disk_page")
        if callable(disk_rescan):
            disk_rescan()
        nav_view.pop_to_tag("disk")

    rescan.connect("clicked", lambda _button: _rescan_and_reselect())

    def on_next():
        if workflow is None:
            return
        selected = _guided_selection()
        if selected is None:
            return
        try:
            preview = build_guided_storage_preview(workflow, selected)
        except ValueError as error:
            guidance.set_label(str(error))
            _set_next(False)
            return
        def finish(authorization=None, error=None):
            _finish_loading()
            _set_storage_controls(True)
            _set_next(True)
            if _guided_selection() != selected:
                return
            if error is not None:
                guidance.set_label(str(error))
                return
            def advance():
                if _guided_selection() != selected:
                    return
                shared["esp_replacement"] = authorization
                shared["guided_extent_id"] = selected.free_extent_id
                shared["guided_esp_partuuid"] = selected.reused_esp_partuuid
                shared["guided_storage_preview_model"] = preview
                shared["_guided_storage_workflow_model"] = workflow
                nav_view.push(build_user_page(shared, nav_view))

            def back():
                shared.pop("esp_replacement", None)
                if _guided_selection() == selected and None in esp_options:
                    esp_dropdown.set_selected(esp_options.index(None))

            if authorization is not None and shared.get("esp_replacement") != authorization:
                _esp_conflict_dialog(nav_view, lang, preview.reused_esp.identity.path, advance, back)
            else:
                advance()

        if preview.reused_esp is None:
            finish()
        else:
            _set_next(False)
            _set_storage_controls(False)
            loading_label.set_label(_("Checking EFI System Partition…", lang))
            loading.set_visible(True)
            pulse.start()
            requests.start(
                lambda: probe_esp_replacement(preview.reused_esp,
                    development_mode=bool(shared.get("development_mode"))),
                finish,
            )

    nav = _nav_box(
        lang,
        on_back=lambda: nav_view.pop(),
        on_next=on_next,
        next_sensitive=False,
        stage=1,
        shared=shared,
        page_tag="guided-storage",
    )
    next_button = nav.next_button
    _filesystem_changed()
    content.append(nav)
    _set_page_content(page, content)

    def _page_mapped(_widget):
        requests.activate()
        _load_workflow()

    def _page_unmapped(_widget):
        requests.invalidate()
        pulse.stop()
        loading.set_visible(False)

    page.connect("map", _page_mapped)
    page.connect("unmap", _page_unmapped)
    return page


# ── page 6: Manual GPT storage ──────────────────────────────────────────

MANUAL_PARTITION_ROLES = (
    ManualPartitionRole.EFI_SYSTEM,
    ManualPartitionRole.ROOT,
)


def _manual_role_choices(lang):
    return [_manual_role_title(role, lang) for role in MANUAL_PARTITION_ROLES]


def _manual_role_title(role, lang):
    return {
        ManualPartitionRole.EFI_SYSTEM: _("ESP", lang),
        ManualPartitionRole.ROOT: _("Root", lang),
        ManualPartitionRole.SWAP: _("Swap", lang),
        ManualPartitionRole.RECOVERY: _("Recovery environment (RE)", lang),
    }[role]


def _manual_segment_title(segment, lang, *, compact=False):
    title = {
        ManualDiskSegmentKind.NEW_ESP: _manual_role_title(
            ManualPartitionRole.EFI_SYSTEM, lang
        ),
        ManualDiskSegmentKind.NEW_ROOT: _manual_role_title(
            ManualPartitionRole.ROOT, lang
        ),
        ManualDiskSegmentKind.NEW_SWAP: _manual_role_title(
            ManualPartitionRole.SWAP, lang
        ),
        ManualDiskSegmentKind.NEW_RECOVERY: _manual_role_title(
            ManualPartitionRole.RECOVERY, lang
        ),
        ManualDiskSegmentKind.FREE: _("Unallocated", lang),
    }.get(segment.kind, segment.title)
    if compact and segment.kind in {
        ManualDiskSegmentKind.PRESERVED,
        ManualDiskSegmentKind.DELETED,
    }:
        number = re.search(r"(?:p)?(\d+)$", title)
        if number:
            return f"P{number.group(1)}"
    return title


def _manual_segment_spans(segments):
    """Fit every disk segment into one bounded, non-scrolling track."""

    total_columns = max(100, len(segments) * 6)
    minimum = min(6, total_columns // max(1, len(segments)))
    weighted_sizes = [max(1, item.size_mib) ** 0.65 for item in segments]
    remaining = total_columns - minimum * len(segments)
    total_weight = sum(weighted_sizes) or 1
    exact = [remaining * item / total_weight for item in weighted_sizes]
    spans = [minimum + int(item) for item in exact]
    missing = total_columns - sum(spans)
    order = sorted(
        range(len(segments)),
        key=lambda index: exact[index] - int(exact[index]),
        reverse=True,
    )
    for index in order[:missing]:
        spans[index] += 1
    return total_columns, tuple(spans)


def _manual_segment_annotation(segment, reused_esp_partuuid, lang):
    selected_esp_id = (
        f"preserved:{reused_esp_partuuid}"
        if reused_esp_partuuid
        else "new:efi-system"
    )
    if segment.segment_id == selected_esp_id:
        return (
            f"AnduinOS {_manual_role_title(ManualPartitionRole.EFI_SYSTEM, lang)}",
            "esp",
        )
    if segment.kind is ManualDiskSegmentKind.NEW_SWAP:
        return (
            " ".join(
                (
                    _("New", lang),
                    "AnduinOS",
                    _manual_role_title(ManualPartitionRole.SWAP, lang),
                )
            ),
            "swap",
        )
    if segment.kind is ManualDiskSegmentKind.NEW_RECOVERY:
        return (_manual_role_title(ManualPartitionRole.RECOVERY, lang), "recovery")
    if segment.kind is ManualDiskSegmentKind.NEW_ROOT:
        return (
            " ".join(
                (
                    _("New", lang),
                    "AnduinOS",
                    _manual_role_title(ManualPartitionRole.ROOT, lang),
                )
            ),
            "root",
        )
    return None


def _manual_disk_map_track(
    segments,
    lang,
    *,
    reused_esp_partuuid=None,
):
    track = Gtk.Grid(column_homogeneous=True, column_spacing=3, hexpand=True)
    track.add_css_class("partition-map-track")
    total_columns, spans = _manual_segment_spans(segments)
    column = 0
    for segment, span in zip(segments, spans, strict=True):
        compact = span / total_columns < 0.12
        block = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=2,
            height_request=58,
            hexpand=True,
            valign=Gtk.Align.FILL,
        )
        block.add_css_class("partition-map-segment")
        block.add_css_class(f"partition-map-{segment.kind.value}")
        if compact:
            block.add_css_class("partition-map-segment-compact")
        title = Gtk.Label(
            label=_manual_segment_title(segment, lang, compact=compact),
            ellipsize=Pango.EllipsizeMode.END,
            xalign=0,
        )
        title.add_css_class("partition-map-title")
        size = Gtk.Label(
            label=_human_size(segment.size_mib * MIB),
            ellipsize=Pango.EllipsizeMode.END,
            xalign=0,
        )
        size.add_css_class("partition-map-size")
        block.append(title)
        block.append(size)
        block.set_tooltip_text(
            _("{name} · {size} · {start}–{end} MiB", lang).format(
                name=_manual_segment_title(segment, lang),
                size=_human_size(segment.size_mib * MIB),
                start=segment.start_mib,
                end=segment.end_mib,
            )
        )
        track.attach(block, column, 0, span, 1)
        column += span

    if reused_esp_partuuid is None:
        return track
    annotations = tuple(
        _manual_segment_annotation(segment, reused_esp_partuuid, lang)
        for segment in segments
    )
    if not any(annotations):
        return track

    annotation_track = Gtk.Grid(
        column_homogeneous=True,
        column_spacing=3,
        hexpand=True,
    )
    annotation_track.add_css_class("partition-map-annotations")
    column = 0
    for annotation, span in zip(annotations, spans, strict=True):
        if annotation is None:
            marker = Gtk.Box(hexpand=True)
        else:
            text, role_class = annotation
            marker = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL,
                spacing=0,
                hexpand=True,
                halign=Gtk.Align.FILL,
                valign=Gtk.Align.END,
            )
            marker.add_css_class("partition-map-annotation")
            marker.add_css_class(
                f"partition-map-annotation-{role_class}"
            )
            label = Gtk.Label(
                label=text,
                wrap=True,
                wrap_mode=Pango.WrapMode.WORD_CHAR,
                justify=Gtk.Justification.CENTER,
                xalign=0.5,
            )
            label.add_css_class("partition-map-annotation-label")
            arrow = Gtk.Label(label="↓")
            arrow.add_css_class("partition-map-annotation-arrow")
            marker.append(label)
            marker.append(arrow)
            marker.set_tooltip_text(text)
        annotation_track.attach(marker, column, 0, span, 1)
        column += span

    annotated_track = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=1,
    )
    annotated_track.append(annotation_track)
    annotated_track.append(track)
    return annotated_track


def _manual_planned_partition_bar(disk, draft, lang):
    """Build a live proportional PartitionBar + compact legend from planned manual layout."""

    disk_map = build_manual_disk_map(disk, draft)
    by_partuuid = {item.identity.partuuid: item for item in disk.partitions}
    bar_segments: list[PartitionSegment] = []
    legend_entries: list[tuple[str, str, int]] = []
    annotations: list[tuple[int, str, str]] = []
    kind_map = {
        ManualDiskSegmentKind.NEW_ESP: "efi",
        ManualDiskSegmentKind.NEW_ROOT: "anduin_root",
        ManualDiskSegmentKind.NEW_SWAP: "swap",
        ManualDiskSegmentKind.NEW_RECOVERY: "other",
        ManualDiskSegmentKind.FREE: "free",
    }
    for seg in disk_map.planned:
        size_bytes = max(0, seg.size_mib) * MIB
        if size_bytes <= 0:
            continue
        if seg.kind in kind_map:
            bar_kind = kind_map[seg.kind]
        else:
            partuuid = seg.segment_id.split(":", 1)[1] if ":" in seg.segment_id else ""
            existing = by_partuuid.get(partuuid)
            bar_kind = (
                classify_partition_kind(
                    existing.filesystem_type,
                    existing.flags,
                    size_bytes,
                )
                if existing is not None
                else "other"
            )
        label = _manual_segment_title(seg, lang, compact=True)
        seg_index = len(bar_segments)
        bar_segments.append(PartitionSegment(size_bytes, bar_kind, label))
        legend_entries.append((bar_kind, label, size_bytes))
        callout = _manual_segment_annotation(seg, draft.reused_esp_partuuid, lang)
        if callout is not None:
            annotations.append((seg_index, callout[0], bar_kind))

    total_bytes = max(
        disk.identity.expected_size_bytes,
        sum(s.size_bytes for s in bar_segments),
    )
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    box.append(
        PartitionBar(
            tuple(bar_segments),
            total_bytes,
            annotations=tuple(annotations),
        )
    )

    if legend_entries:
        legend = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=12,
            halign=Gtk.Align.START,
        )
        legend.add_css_class("manual-live-legend")
        shown = legend_entries[:5]
        for bar_kind, label, size_bytes in shown:
            item = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=5,
                valign=Gtk.Align.CENTER,
            )
            dot = Gtk.Box(valign=Gtk.Align.CENTER)
            dot.add_css_class("partition-legend-dot")
            dot.add_css_class(f"partition-dot-{bar_kind}")
            caption = Gtk.Label(
                label=f"{label} · {_human_size(size_bytes)}",
                ellipsize=Pango.EllipsizeMode.END,
                max_width_chars=24,
            )
            caption.add_css_class("partition-legend-item")
            caption.add_css_class("numeric")
            item.append(dot)
            item.append(caption)
            legend.append(item)
        extra = len(legend_entries) - len(shown)
        if extra > 0:
            more = Gtk.Label(label=f"+{extra}")
            more.add_css_class("partition-legend-item")
            legend.append(more)
        box.append(legend)
    return box


def _manual_disk_map_panel(disk, draft, lang):
    disk_map = build_manual_disk_map(disk, draft)
    panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    panel.add_css_class("partition-map-panel")
    for title, segments, reused_esp_partuuid in (
        (_("Current disk", lang), disk_map.current, None),
        (
            _("Planned result", lang),
            disk_map.planned,
            draft.reused_esp_partuuid,
        ),
    ):
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("partition-map-heading")
        panel.append(heading)
        panel.append(
            _manual_disk_map_track(
                segments,
                lang,
                reused_esp_partuuid=reused_esp_partuuid,
            )
        )
    return panel


_INTEGER_SPIN_MODIFIER_MASK = (
    Gdk.ModifierType.CONTROL_MASK
    | Gdk.ModifierType.ALT_MASK
    | Gdk.ModifierType.SUPER_MASK
    | Gdk.ModifierType.META_MASK
)
_INTEGER_SPIN_UPDATE_KEYS = (
    Gdk.KEY_Return,
    Gdk.KEY_KP_Enter,
    Gdk.KEY_ISO_Enter,
    Gdk.KEY_Up,
    Gdk.KEY_Down,
    Gdk.KEY_Page_Up,
    Gdk.KEY_Page_Down,
    Gdk.KEY_KP_Up,
    Gdk.KEY_KP_Down,
    Gdk.KEY_KP_Page_Up,
    Gdk.KEY_KP_Page_Down,
)


def _restore_integer_spin_if_invalid(spin):
    text = spin.get_text().strip()
    if text and text.isascii() and text.isdigit():
        return
    adjustment = spin.get_adjustment()
    lower = int(round(adjustment.get_lower()))
    upper = int(round(adjustment.get_upper()))
    last_valid = getattr(spin, "_last_valid_integer", spin.get_value_as_int())
    restored = min(max(int(last_valid), lower), upper)
    spin.set_text(str(restored))
    spin.set_value(restored)


def _configure_integer_spin_button(spin):
    """Guard an integer MiB SpinButton against blank/non-digit clamp-to-min."""
    spin.set_numeric(True)
    spin.set_width_chars(8)
    spin._last_valid_integer = spin.get_value_as_int()

    def remember_valid(_widget):
        spin._last_valid_integer = spin.get_value_as_int()

    def filter_key(_controller, keyval, _keycode, state):
        if state & _INTEGER_SPIN_MODIFIER_MASK:
            return False
        if keyval in _INTEGER_SPIN_UPDATE_KEYS:
            _restore_integer_spin_if_invalid(spin)
            return False
        codepoint = Gdk.keyval_to_unicode(keyval)
        if codepoint >= 0x20 and codepoint != 0x7F:
            character = chr(codepoint)
            if not ("0" <= character <= "9"):
                return True
        return False

    key_controller = Gtk.EventControllerKey()
    key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    key_controller.connect("key-pressed", filter_key)
    spin.add_controller(key_controller)

    focus_controller = Gtk.EventControllerFocus()
    focus_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    focus_controller.connect(
        "leave", lambda _controller: _restore_integer_spin_if_invalid(spin)
    )
    spin.add_controller(focus_controller)

    spin.connect("value-changed", remember_valid)
    return spin


def _read_integer_spin_value(spin):
    _restore_integer_spin_if_invalid(spin)
    spin.update()
    return spin.get_value_as_int()


def _resize_block_message(inspection, language=None):
    active_lang = (
        language
        if language is not None
        else globals().get("lang", globals().get("DEFAULT_LANGUAGE", "en_US"))
    )
    if inspection.filesystem == "ext4":
        return inspection.message
    reason = inspection.block_reason
    if reason is NtfsResizeBlockReason.CHECK_REQUIRED:
        return _(
            "This NTFS volume requires a disk check. In Windows, back up "
            "important files and run 'chkdsk X: /f' as administrator "
            "(replace X with this volume's drive letter). If prompted, "
            "schedule the check, then restart into Windows. Let the check "
            "finish and fully shut down Windows before trying again.",
            active_lang,
        )
    if reason is NtfsResizeBlockReason.BITLOCKER:
        return _(
            "BitLocker was detected. Return to Windows, open Manage "
            "BitLocker, choose Turn off BitLocker, and wait until "
            "decryption reaches 100%. Suspending protection is not "
            "enough. Back up the recovery key, fully shut Windows down, "
            "then start the installer again.",
            active_lang,
        )
    if reason is NtfsResizeBlockReason.HIBERNATED:
        return _(
            "Windows is hibernated or Fast Startup is active. In an "
            "Administrator Terminal run 'powercfg /h off', disable Fast "
            "Startup, then run 'shutdown /s /t 0'. Start the installer "
            "again only after Windows has fully shut down.",
            active_lang,
        )
    if reason in {
        NtfsResizeBlockReason.UNCLEAN,
        NtfsResizeBlockReason.INCONSISTENT,
        NtfsResizeBlockReason.CHECK_FAILED,
    }:
        return _(
            "Windows did not leave this NTFS volume clean. Return to "
            "Windows, run 'chkdsk X: /f' as administrator (replace X with "
            "this volume's drive letter), allow every requested reboot "
            "to finish, then fully shut Windows down before trying again.",
            active_lang,
        )
    if reason is NtfsResizeBlockReason.MFT_RELOCATION_UNSAFE:
        return _(
            "This target would require moving critical NTFS MFT metadata "
            "through a currently unsafe upstream code path. Choose a "
            "larger Windows size or shrink the volume from Windows.",
            active_lang,
        )
    if reason in {
        NtfsResizeBlockReason.MOUNTED,
        NtfsResizeBlockReason.IN_USE,
    }:
        return _(
            "This NTFS volume is mounted or in use. Unmount it and rescan "
            "storage before continuing.",
            active_lang,
        )
    return inspection.message


def build_alongside_windows_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Install Alongside Windows", lang))
    page.set_tag("alongside-windows")
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    content.append(
        _page_header(
            "Install Alongside Windows",
            "Keep Windows intact and choose how much space to give AnduinOS.",
            "coexistence",
            lang,
        )
    )

    disk_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    disk_card.add_css_class("installer-callout")
    disk_header_row = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=12,
        valign=Gtk.Align.CENTER,
    )
    disk_icon = Gtk.Image.new_from_icon_name("drive-harddisk-symbolic")
    disk_icon.set_pixel_size(22)
    disk_header_row.append(disk_icon)
    target = Gtk.Label(
        label=_("Target: {disk} ({size} — {model})", lang).format(
            disk=shared.get("disk", "?"),
            size=shared.get("disk_size", "?"),
            model=shared.get("disk_model", "?"),
        ),
        xalign=0,
        wrap=True,
        hexpand=True,
    )
    target.add_css_class("partition-editor-title")
    disk_header_row.append(target)
    disk_card.append(disk_header_row)
    live_bar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    live_bar_box.add_css_class("manual-live-partition-bar")
    disk_card.append(live_bar_box)
    disk_card_wrap = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        margin_start=48,
        margin_end=48,
    )
    disk_card_wrap.append(clamp_content(disk_card, 980))
    content.append(disk_card_wrap)

    body = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=12,
        margin_top=4,
        margin_bottom=12,
    )
    body.add_css_class("installer-card")

    loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    loading_label = Gtk.Label(
        label=_("Loading storage devices…", lang), xalign=0, wrap=True
    )
    loading.append(loading_label)
    loading_progress = Gtk.ProgressBar(hexpand=True)
    loading_progress.add_css_class("installer-progress")
    loading.append(loading_progress)
    body.append(loading)

    status = Gtk.Label(xalign=0, wrap=True, selectable=True)
    status.add_css_class("installer-callout")
    status.set_visible(False)
    body.append(status)

    slider_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    slider_box.set_visible(False)
    slider_heading = Gtk.Label(
        label=_("Choose how much space to allocate to AnduinOS", lang),
        xalign=0,
        wrap=True,
    )
    slider_heading.add_css_class("heading")
    slider_box.append(slider_heading)

    split_scale = Gtk.Scale.new_with_range(
        Gtk.Orientation.HORIZONTAL, 1, 2, 1
    )
    split_scale.set_draw_value(False)
    split_scale.set_hexpand(True)
    slider_box.append(split_scale)

    split_readout = Gtk.Label(xalign=0, wrap=True)
    split_readout.add_css_class("partition-editor-title")
    split_readout.add_css_class("numeric")
    slider_box.append(split_readout)

    resize_warning = Gtk.Label(
        label=_(
            "This operation moves NTFS data and changes the GPT partition "
            "boundary. A power loss, failing drive, firmware fault or "
            "filesystem bug can cause permanent data loss. Back up all "
            "important Windows files before continuing.",
            lang,
        ),
        xalign=0,
        wrap=True,
    )
    resize_warning.add_css_class("installer-warning-card")
    slider_box.append(resize_warning)

    acknowledge = Gtk.CheckButton(
        label=_(
            "I have backed up my data and understand that shrinking an "
            "existing Windows partition can cause permanent data loss.",
            lang,
        )
    )
    slider_box.append(acknowledge)
    body.append(slider_box)

    advanced_row = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        halign=Gtk.Align.END,
        margin_top=4,
    )
    advanced_button = Gtk.Button(
        label=_("Open Advanced Partitioning", lang)
    )
    advanced_row.append(advanced_button)
    body.append(advanced_row)

    body_wrap = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        margin_start=48,
        margin_end=48,
    )
    body_wrap.append(clamp_content(body, 980))
    scroll = _scrolled_window(
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vexpand=True,
    )
    scroll.set_overlay_scrolling(True)
    scroll.set_child(body_wrap)
    content.append(scroll)

    workflow = None
    disk = None
    draft = None
    shrink_target = None
    requires_shrink_ack = False
    updating_scale = False
    next_button = None
    requests = LatestBackgroundRequest(GLib.idle_add)
    resize_requests = LatestBackgroundRequest(GLib.idle_add)
    pulse = ProgressPulse(
        loading_progress, GLib.timeout_add, GLib.source_remove
    )

    def _clear_box(box):
        child = box.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            box.remove(child)
            child = following

    def _set_next(enabled):
        if next_button is not None:
            next_button.set_sensitive(enabled)

    def _show_status(message, css_class):
        status.set_label(message)
        status.remove_css_class("installer-warning-card")
        status.remove_css_class("installer-danger-card")
        status.remove_css_class("installer-success-card")
        status.add_css_class(css_class)
        status.set_visible(True)

    def _update_preview_from_draft(candidate_draft):
        nonlocal draft
        draft = candidate_draft
        shared["manual_storage_selection_model"] = draft
        shared["manual_storage_preview_model"] = None
        shared["filesystem"] = draft.filesystem.value
        _clear_box(live_bar_box)
        live_bar_box.append(_manual_planned_partition_bar(disk, draft, lang))
        try:
            preview = build_manual_storage_preview(workflow, draft)
        except ValueError as error:
            _show_status(str(error), "installer-warning-card")
            _set_next(False)
            return False
        shared["manual_storage_preview_model"] = preview
        _set_next((not requires_shrink_ack) or acknowledge.get_active())
        return True

    def _apply_split_mib(target_windows_mib):
        if disk is None or shrink_target is None or workflow is None:
            return
        current_mib = shrink_target.identity.size_bytes // MIB
        reclaimed_mib = max(0, current_mib - target_windows_mib)
        split_readout.set_label(
            _("Windows: {windows} · AnduinOS: {anduin}", lang).format(
                windows=_human_size(target_windows_mib * MIB),
                anduin=_human_size(reclaimed_mib * MIB),
            )
        )
        try:
            planned = build_alongside_windows_selection(
                disk,
                filesystem=Filesystem.BTRFS,
                shrink_partition=shrink_target,
                target_windows_mib=target_windows_mib,
            )
        except ValueError as error:
            _show_status(str(error), "installer-warning-card")
            _set_next(False)
            return
        status.set_visible(False)
        _update_preview_from_draft(planned)

    def _on_scale_changed(_widget):
        if updating_scale:
            return
        _apply_split_mib(int(round(split_scale.get_value())))

    def _on_ack_toggled(_button):
        has_preview = isinstance(
            shared.get("manual_storage_preview_model"), ManualStoragePreview
        )
        _set_next(
            has_preview
            and ((not requires_shrink_ack) or acknowledge.get_active())
        )

    def _open_advanced():
        apply_storage_strategy(shared, StorageStrategy.ADVANCED)
        _wizard_progress_controller(shared).refresh()
        nav_view.push(build_advanced_storage_page(shared, nav_view))

    def _apply_resize_inspection(partition, inspection, error):
        nonlocal shrink_target, requires_shrink_ack, updating_scale
        pulse.stop()
        loading.set_visible(False)
        if error is not None:
            _show_status(str(error), "installer-danger-card")
            _set_next(False)
            return
        if not inspection.safe:
            _show_status(
                _resize_block_message(inspection, lang),
                "installer-danger-card",
            )
            _set_next(False)
            return
        reusable_esp = find_reusable_esp(disk)
        needed_mib = HARD_MINIMUM_ROOT_MIB + (
            0 if reusable_esp is not None else 1024
        )
        current_mib = partition.identity.size_bytes // MIB
        min_windows_mib = (inspection.minimum_size_bytes + MIB - 1) // MIB
        max_windows_mib = min(
            inspection.maximum_size_bytes // MIB,
            current_mib - needed_mib,
        )
        if max_windows_mib < min_windows_mib:
            _show_status(
                _(
                    "Not enough free space is available inside {partition} to "
                    "install AnduinOS safely. Free up space in Windows or use "
                    "Advanced Partitioning.",
                    lang,
                ).format(partition=partition.identity.path),
                "installer-warning-card",
            )
            _set_next(False)
            return

        shrink_target = partition
        requires_shrink_ack = True
        reclaimable_max = current_mib - min_windows_mib
        default_anduin_mib = max(needed_mib, min(reclaimable_max // 2, reclaimable_max))
        initial_windows_mib = max(
            min_windows_mib,
            min(max_windows_mib, current_mib - default_anduin_mib),
        )
        updating_scale = True
        try:
            split_scale.set_range(
                min_windows_mib, max(min_windows_mib + 1, max_windows_mib)
            )
            split_scale.set_sensitive(max_windows_mib > min_windows_mib)
            split_scale.set_value(initial_windows_mib)
            acknowledge.set_active(False)
        finally:
            updating_scale = False
        slider_box.set_visible(True)
        _apply_split_mib(initial_windows_mib)

    def _apply_workflow(result, error):
        nonlocal workflow, disk, requires_shrink_ack, shrink_target
        if error is not None:
            pulse.stop()
            loading.set_visible(False)
            _show_status(
                _("Storage devices could not be loaded: {error}", lang).format(
                    error=error
                ),
                "installer-danger-card",
            )
            return
        workflow = result
        shared["_platform_probe_result"] = workflow.platform
        try:
            choice = workflow.disk(str(shared.get("disk_stable_id") or ""))
        except KeyError:
            pulse.stop()
            loading.set_visible(False)
            _show_status(
                _("The selected disk changed or disappeared.", lang),
                "installer-danger-card",
            )
            return
        if bind_storage_target(shared, choice):
            pulse.stop()
            loading.set_visible(False)
            _show_status(
                _("The selected disk topology changed. Select it again.", lang),
                "installer-warning-card",
            )
            return
        disk = choice.disk
        if (
            workflow.platform.firmware is not Firmware.UEFI
            or disk.partition_table != "gpt"
        ):
            pulse.stop()
            loading.set_visible(False)
            _show_status(
                _(
                    "AnduinOS requires a UEFI system with a GPT disk to "
                    "install alongside Windows.",
                    lang,
                ),
                "installer-warning-card",
            )
            return

        # Path 1: Existing unallocated space — zero-touch Windows!
        try:
            free_selection = build_alongside_windows_selection(
                disk, filesystem=Filesystem.BTRFS
            )
        except ValueError:
            free_selection = None

        if free_selection is not None:
            pulse.stop()
            loading.set_visible(False)
            shrink_target = None
            requires_shrink_ack = False
            slider_box.set_visible(False)
            if _update_preview_from_draft(free_selection):
                _show_status(
                    _(
                        "Unallocated space is ready. Your Windows partitions "
                        "will not be touched.",
                        lang,
                    ),
                    "installer-success-card",
                )
            return

        # Path 2: No sufficient free space — inspect shrinkable Windows NTFS.
        if any(item.is_bitlocker_partition for item in disk.partitions):
            pulse.stop()
            loading.set_visible(False)
            _show_status(
                _(
                    "BitLocker was detected. Return to Windows, open Manage "
                    "BitLocker, choose Turn off BitLocker, and wait until "
                    "decryption reaches 100%. Suspending protection is not "
                    "enough. Back up the recovery key, fully shut Windows "
                    "down, then start the installer again.",
                    lang,
                ),
                "installer-danger-card",
            )
            return

        reusable_esp = find_reusable_esp(disk)
        needed_mib = HARD_MINIMUM_ROOT_MIB + (
            0 if reusable_esp is not None else 1024
        )
        candidate = select_alongside_windows_shrink_candidate(
            disk, minimum_anduin_mib=needed_mib
        )
        if candidate is None:
            pulse.stop()
            loading.set_visible(False)
            _show_status(
                _(
                    "No shrinkable Windows NTFS partition was found. Shrink a "
                    "partition in Windows Disk Management or use Advanced "
                    "Partitioning.",
                    lang,
                ),
                "installer-warning-card",
            )
            return

        loading_label.set_label(
            _("Checking whether {partition} can be resized safely…", lang).format(
                partition=candidate.identity.path
            )
        )
        resize_requests.start(
            lambda: probe_partition_resize(
                candidate.identity.path,
                filesystem="ntfs",
                development_mode=bool(shared.get("development_mode")),
                current_size_bytes=candidate.identity.size_bytes,
            ),
            lambda inspection, err: _apply_resize_inspection(
                candidate, inspection, err
            ),
        )

    def _load_workflow():
        status.set_visible(False)
        slider_box.set_visible(False)
        loading_label.set_label(_("Loading storage devices…", lang))
        loading.set_visible(True)
        pulse.start()
        _set_next(False)
        requests.start(
            lambda: _probe_storage_workflow(
                development_mode=bool(shared.get("development_mode"))
            ),
            _apply_workflow,
        )

    def on_next():
        if not isinstance(
            shared.get("manual_storage_preview_model"),
            ManualStoragePreview,
        ):
            return
        preview = shared["manual_storage_preview_model"]
        root = next(
            item
            for item in preview.selection.new_partitions
            if item.role is ManualPartitionRole.ROOT
        )

        def proceed():
            if shared.get("manual_storage_preview_model") is not preview:
                return

            def finish(authorization=None, error=None):
                pulse.stop()
                loading.set_visible(False)
                if shared.get("manual_storage_preview_model") is not preview:
                    return
                _set_next(True)
                if error is not None:
                    _show_status(str(error), "installer-danger-card")
                    return

                def advance():
                    if shared.get("manual_storage_preview_model") is not preview:
                        return
                    shared["esp_replacement"] = authorization
                    shared["_manual_storage_workflow_model"] = workflow
                    nav_view.push(build_disk_layout_page(shared, nav_view))

                def back():
                    if shared.get("manual_storage_preview_model") is not preview:
                        return
                    _open_advanced()

                if (
                    authorization is not None
                    and shared.get("esp_replacement") != authorization
                ):
                    _esp_conflict_dialog(
                        nav_view, lang, esp.identity.path, advance, back
                    )
                else:
                    advance()

            esp = next(
                (
                    item
                    for item in disk.partitions
                    if item.identity.partuuid
                    == preview.selection.reused_esp_partuuid
                ),
                None,
            )
            if esp is None:
                finish()
            else:
                _set_next(False)
                loading_label.set_label(
                    _("Checking EFI System Partition…", lang)
                )
                loading.set_visible(True)
                pulse.start()
                requests.start(
                    lambda: probe_esp_replacement(
                        esp,
                        development_mode=bool(
                            shared.get("development_mode")
                        ),
                    ),
                    finish,
                )

        _confirm_storage_capacity(
            page, nav_view, lang, root.size_mib * MIB, proceed
        )

    split_scale.connect("value-changed", _on_scale_changed)
    acknowledge.connect("toggled", _on_ack_toggled)
    advanced_button.connect("clicked", lambda _button: _open_advanced())

    nav = _nav_box(
        lang,
        on_back=lambda: nav_view.pop(),
        on_next=on_next,
        next_sensitive=False,
        stage=1,
        shared=shared,
        page_tag="alongside-windows",
    )
    next_button = nav.next_button
    content.append(nav)
    _set_page_content(page, content)

    def _page_mapped(_widget):
        requests.activate()
        resize_requests.activate()
        _load_workflow()

    def _page_unmapped(_widget):
        requests.invalidate()
        resize_requests.invalidate()
        pulse.stop()
        loading.set_visible(False)

    page.connect("map", _page_mapped)
    page.connect("unmap", _page_unmapped)
    return page


def build_advanced_storage_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Advanced Storage", lang))
    page.set_tag("advanced-storage")
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    content.append(
        _page_header(
            "Advanced: Manual Partitioning",
            "Customize partitions below. Nothing is written until installation begins.",
            "advanced",
            lang,
        )
    )

    disk_notice = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=8,
    )
    disk_notice.add_css_class("installer-callout")
    disk_header_row = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=12,
        valign=Gtk.Align.CENTER,
    )
    disk_icon = Gtk.Image.new_from_icon_name("drive-harddisk-symbolic")
    disk_icon.set_pixel_size(22)
    disk_header_row.append(disk_icon)
    disk_copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
    target = Gtk.Label(
        label=_("Target: {disk} ({size} — {model})", lang).format(
            disk=shared.get("disk", "?"),
            size=shared.get("disk_size", "?"),
            model=shared.get("disk_model", "?"),
        ),
        xalign=0,
        wrap=True,
    )
    target.add_css_class("partition-editor-title")
    disk_copy.append(target)
    if shared.get("disk_windows_detected"):
        windows_notice = Gtk.Label(
            label=_(
                "Windows was detected. Its partitions remain preserved "
                "unless you explicitly mark them for deletion.",
                lang,
            ),
            xalign=0,
            wrap=True,
            hexpand=True,
        )
        windows_notice.add_css_class("dim-label")
        disk_copy.append(windows_notice)
    disk_header_row.append(disk_copy)
    disk_notice.append(disk_header_row)
    live_bar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    live_bar_box.add_css_class("manual-live-partition-bar")
    disk_notice.append(live_bar_box)
    disk_notice_wrap = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        margin_start=48,
        margin_end=48,
    )
    disk_notice_wrap.append(clamp_content(disk_notice, 980))
    content.append(disk_notice_wrap)

    editor = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=12,
        margin_top=4,
        margin_bottom=12,
    )
    editor.add_css_class("installer-card")

    table_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    table_label = Gtk.Label(
        label=_("Loading storage devices…", lang),
        xalign=0,
        hexpand=True,
        wrap=True,
    )
    table_label.add_css_class("heading")
    table_button = Gtk.Button(
        label=_("Initialize New GPT", lang),
        sensitive=False,
    )
    table_button.add_css_class("destructive-action")
    table_row.append(table_label)
    table_row.append(table_button)
    editor.append(table_row)

    selected_filesystem = next(
        (
            item
            for item in _MANUAL_ROOT_FILESYSTEMS
            if item.value == shared.get("filesystem")
        ),
        Filesystem.BTRFS,
    )

    editor.append(Gtk.Separator())
    editor.append(
        Gtk.Label(
            label=_("Existing partitions", lang),
            xalign=0,
            css_classes=["heading"],
        )
    )
    existing_box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=6,
    )
    editor.append(existing_box)

    esp_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    esp_copy = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=2,
        hexpand=True,
    )
    esp_title = Gtk.Label(label=_("EFI System Partition", lang), xalign=0)
    esp_title.add_css_class("partition-editor-title")
    esp_help = Gtk.Label(
        label=_(
            "Reuse a healthy existing ESP without formatting it, or create "
            "a new one in available space.",
            lang,
        ),
        xalign=0,
        wrap=True,
    )
    esp_help.add_css_class("dim-label")
    esp_copy.append(esp_title)
    esp_copy.append(esp_help)
    esp_row.append(esp_copy)
    esp_dropdown = Gtk.DropDown(sensitive=False)
    esp_row.append(esp_dropdown)
    esp_row.append(_esp_help_button(lang))
    editor.append(esp_row)

    editor.append(Gtk.Separator())
    editor.append(
        Gtk.Label(
            label=_("New partitions", lang),
            xalign=0,
            css_classes=["heading"],
        )
    )
    planned_box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=6,
    )
    editor.append(planned_box)

    creator_heading = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=2,
        margin_top=6,
    )
    creator_title = Gtk.Label(label=_("Add a partition", lang), xalign=0)
    creator_title.add_css_class("heading")
    creator_help = Gtk.Label(
        label=_(
            "Choose a role, available space, and size.",
            lang,
        ),
        xalign=0,
        wrap=True,
    )
    creator_help.add_css_class("dim-label")
    creator_heading.append(creator_title)
    creator_heading.append(creator_help)
    editor.append(creator_heading)

    create_grid = Gtk.Grid(column_spacing=8, row_spacing=6)
    create_grid.add_css_class("partition-creator")
    create_grid.attach(Gtk.Label(label=_("Role", lang), xalign=0), 0, 0, 1, 1)
    create_grid.attach(
        Gtk.Label(label=_("Available space", lang), xalign=0), 1, 0, 3, 1
    )
    available_roles = MANUAL_PARTITION_ROLES
    role_dropdown = Gtk.DropDown(
        model=Gtk.StringList.new(_manual_role_choices(lang)),
        sensitive=False,
    )
    role_dropdown.update_property(
        [Gtk.AccessibleProperty.LABEL], [_('Role', lang)]
    )
    role_dropdown.set_selected(1)
    extent_dropdown = Gtk.DropDown(hexpand=True, sensitive=False)
    size_scale = Gtk.Scale.new_with_range(
        Gtk.Orientation.HORIZONTAL, 1, 2, 1
    )
    size_scale.set_draw_value(False)
    size_scale.set_hexpand(True)
    size_scale.set_sensitive(False)
    size_input = _configure_integer_spin_button(
        Gtk.SpinButton.new_with_range(1, 1, 1)
    )
    size_input.update_property(
        [Gtk.AccessibleProperty.LABEL], [_('Size (MiB)', lang)]
    )
    size_input.set_sensitive(False)
    size_human_label = Gtk.Label(xalign=0)
    size_human_label.add_css_class("dim-label")
    size_human_label.add_css_class("numeric")
    size_input_row = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=8,
        hexpand=True,
    )
    size_input_row.append(size_input)
    size_input_row.append(Gtk.Label(label=_("MiB", lang)))
    size_input_row.append(size_human_label)
    fill_button = Gtk.Button(
        label=_("Use All", lang),
        sensitive=False,
    )
    add_button = Gtk.Button(
        label=_("Add Partition", lang),
        sensitive=False,
    )
    add_button.add_css_class("suggested-action")
    create_grid.attach(role_dropdown, 0, 1, 1, 1)
    create_grid.attach(extent_dropdown, 1, 1, 3, 1)
    create_grid.attach(
        Gtk.Label(label=_("Size (MiB)", lang), xalign=0), 0, 2, 4, 1
    )
    create_grid.attach(size_scale, 0, 3, 4, 1)
    create_grid.attach(size_input_row, 0, 4, 2, 1)
    create_grid.attach(fill_button, 2, 4, 1, 1)
    create_grid.attach(add_button, 3, 4, 1, 1)

    start_input = _configure_integer_spin_button(
        Gtk.SpinButton.new_with_range(1, 1, 1)
    )
    start_input.update_property(
        [Gtk.AccessibleProperty.LABEL], [_('Start (MiB)', lang)]
    )
    start_input.set_sensitive(False)
    start_row = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=8,
        margin_top=4,
    )
    start_row.append(Gtk.Label(label=_("Start (MiB)", lang), xalign=0))
    start_row.append(start_input)
    start_expander = Gtk.Expander(
        label=_("Exact start position (advanced)", lang)
    )
    start_expander.set_child(start_row)
    create_grid.attach(start_expander, 0, 5, 4, 1)
    editor.append(create_grid)

    status = Gtk.Label(xalign=0, wrap=True, selectable=True)
    status.add_css_class("installer-callout")
    editor.append(status)

    loading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    loading.append(
        Gtk.Label(label=_("Loading storage devices…", lang), xalign=0)
    )
    loading_progress = Gtk.ProgressBar(hexpand=True)
    loading_progress.add_css_class("installer-progress")
    loading.append(loading_progress)
    editor.append(loading)

    editor_wrap = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        margin_start=48,
        margin_end=48,
    )
    editor_wrap.append(clamp_content(editor, 980))
    editing_scroll = _scrolled_window(
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vexpand=True,
    )
    editing_scroll.set_overlay_scrolling(True)
    editing_scroll.set_child(editor_wrap)
    content.append(editing_scroll)

    workflow = None
    disk = None
    draft = None
    extents = []
    esp_options = []
    updating = False
    geometry_updating = False
    next_button = None
    refresh_source_id = None
    retired_widgets = []
    requests = LatestBackgroundRequest(GLib.idle_add)
    resize_requests = LatestBackgroundRequest(GLib.idle_add)
    pulse = ProgressPulse(
        loading_progress, GLib.timeout_add, GLib.source_remove
    )

    def _clear_box(box):
        # GTK may finish pointer-release bookkeeping after a clicked row has
        # been unparented. Keep the previous rendered generation alive until
        # the next refresh so GTK never observes a finalized event target.
        child = box.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            box.remove(child)
            retired_widgets.append(child)
            child = following

    def _set_next(enabled):
        if next_button is not None:
            next_button.set_sensitive(enabled)

    def _role():
        return available_roles[role_dropdown.get_selected()]

    def _replace_draft(**changes):
        nonlocal draft
        shared.pop("esp_replacement", None)
        resize_requests.invalidate()
        draft = replace(draft, **changes)
        shared["manual_storage_selection_model"] = draft
        shared["manual_storage_preview_model"] = None

    def _queue_refresh():
        """Refresh after the current GTK signal has finished dispatching."""

        nonlocal refresh_source_id
        if refresh_source_id is not None:
            return

        def run_refresh():
            nonlocal refresh_source_id
            refresh_source_id = None
            _refresh()
            return GLib.SOURCE_REMOVE

        # Pointer-release handling and DropDown popovers may retain the
        # activated widget through the next frame. Rebuilding its row from an
        # idle callback is therefore still too early on GTK/Wayland. Let the
        # interaction and its close animation settle before replacing rows or
        # models; repeated edits are coalesced into this one refresh.
        refresh_source_id = GLib.timeout_add(250, run_refresh)

    def _partition_row(
        primary,
        secondary,
        action_label,
        callback,
        *,
        action_enabled=True,
        status_text="",
        status_class="preserve",
        will_delete=False,
        icon_name="drive-harddisk-symbolic",
        secondary_action_label="",
        secondary_callback=None,
        inline_widget=None,
    ):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.add_css_class("partition-editor-row")
        if will_delete:
            row.add_css_class("partition-editor-row-delete")
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(24)
        icon.set_valign(Gtk.Align.CENTER)
        row.append(icon)
        copy = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=2,
            hexpand=True,
        )
        title = Gtk.Label(label=primary, xalign=0, selectable=True)
        title.add_css_class("partition-editor-title")
        copy.append(title)
        detail = Gtk.Label(label=secondary, xalign=0, wrap=True)
        detail.add_css_class("dim-label")
        copy.append(detail)
        row.append(copy)
        if status_text:
            badge = Gtk.Label(label=status_text)
            badge.add_css_class("partition-status")
            badge.add_css_class(f"partition-status-{status_class}")
            badge.set_valign(Gtk.Align.CENTER)
            row.append(badge)
        if inline_widget is not None:
            row.append(inline_widget)
        if secondary_action_label and secondary_callback is not None:
            secondary_button = Gtk.Button(label=secondary_action_label)
            secondary_button.connect(
                "clicked", lambda _button: secondary_callback()
            )
            row.append(secondary_button)
        button = Gtk.Button(label=action_label)
        button.set_sensitive(action_enabled)
        if will_delete and action_enabled:
            button.add_css_class("destructive-action")
        button.connect("clicked", lambda _button: callback())
        row.append(button)
        return row

    def _minimum_partition_size(role):
        return {
            ManualPartitionRole.EFI_SYSTEM: 512,
            ManualPartitionRole.ROOT: HARD_MINIMUM_ROOT_MIB,
            ManualPartitionRole.SWAP: 1,
            ManualPartitionRole.RECOVERY: RECOVERY_SIZE_MIB,
        }[role]

    def _recommended_partition_size(role, maximum):
        if role is ManualPartitionRole.EFI_SYSTEM:
            return min(maximum, 1024)
        return maximum

    def _update_creator_size_preview(size_mib):
        size_human_label.set_label(
            f"≈ {_human_size(max(0, size_mib) * MIB)}"
            if size_mib > 0
            else ""
        )

    def _refresh_geometry(*, reset_start=False, reset_size=False):
        nonlocal geometry_updating
        if geometry_updating:
            return
        position = extent_dropdown.get_selected()
        if not (0 <= position < len(extents)):
            start_input.set_sensitive(False)
            size_scale.set_sensitive(False)
            size_input.set_sensitive(False)
            size_human_label.set_label("")
            fill_button.set_sensitive(False)
            add_button.set_sensitive(False)
            return
        extent = extents[position]
        role = _role()
        minimum = _minimum_partition_size(role)
        geometry_updating = True
        try:
            latest_start = max(
                extent.start_mib,
                extent.end_mib - minimum,
            )
            start_input.set_range(extent.start_mib, latest_start)
            start = start_input.get_value_as_int()
            if (
                reset_start
                or start < extent.start_mib
                or start > latest_start
            ):
                start = extent.start_mib
                start_input.set_value(start)
            maximum = extent.end_mib - start
            upper = max(minimum, maximum)
            size_input.set_range(minimum, upper)
            size_scale.set_range(minimum, max(minimum + 1, upper))
            size = size_input.get_value_as_int()
            if reset_size or size < minimum or size > maximum:
                size = _recommended_partition_size(role, maximum)
                size_input.set_value(size)
            size_scale.set_value(size)
            _update_creator_size_preview(size)
            role_available = not any(
                item.role is role for item in draft.new_partitions
            )
            valid = maximum >= minimum and role_available
            start_input.set_sensitive(maximum >= minimum)
            size_scale.set_sensitive(maximum > minimum)
            size_input.set_sensitive(maximum >= minimum)
            fill_button.set_sensitive(maximum >= minimum)
            add_button.set_sensitive(valid)
        finally:
            geometry_updating = False

    def _creator_scale_changed(_widget):
        nonlocal geometry_updating
        if geometry_updating:
            return
        geometry_updating = True
        try:
            value = int(round(size_scale.get_value()))
            size_input.set_value(value)
            _update_creator_size_preview(value)
        finally:
            geometry_updating = False

    def _creator_size_changed(_widget):
        nonlocal geometry_updating
        if geometry_updating:
            return
        geometry_updating = True
        try:
            value = size_input.get_value_as_int()
            size_scale.set_value(value)
            _update_creator_size_preview(value)
        finally:
            geometry_updating = False

    def _fill_available_space():
        position = extent_dropdown.get_selected()
        if not (0 <= position < len(extents)):
            return
        maximum = extents[position].end_mib - start_input.get_value_as_int()
        size_input.set_value(maximum)

    def _edit_partition(selected):
        remaining = tuple(
            item
            for item in draft.new_partitions
            if item is not selected
        )
        without_selected = replace(draft, new_partitions=remaining)
        available = manual_available_extents(disk, without_selected)
        container = next(
            (
                item
                for item in available
                if selected.start_mib >= item.start_mib
                and selected.end_mib <= item.end_mib
            ),
            None,
        )
        if container is None:
            status.set_label(
                _("That partition can no longer be edited safely.", lang)
            )
            return

        minimum = _minimum_partition_size(selected.role)
        initial_max = max(minimum, container.end_mib - selected.start_mib)
        form = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            margin_top=8,
            margin_bottom=8,
        )
        form.append(Gtk.Label(label=_("Size (MiB)", lang), xalign=0))
        edit_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL,
            minimum,
            max(minimum + 1, initial_max),
            1,
        )
        edit_scale.set_draw_value(False)
        edit_scale.set_value(selected.size_mib)
        edit_scale.set_sensitive(initial_max > minimum)
        form.append(edit_scale)

        edit_size_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
        )
        edit_size = _configure_integer_spin_button(
            Gtk.SpinButton.new_with_range(
                minimum,
                initial_max,
                1,
            )
        )
        edit_size.set_value(selected.size_mib)
        edit_size_human = Gtk.Label(
            label=f"≈ {_human_size(selected.size_mib * MIB)}",
            xalign=0,
            hexpand=True,
        )
        edit_size_human.add_css_class("dim-label")
        edit_size_human.add_css_class("numeric")
        edit_size_row.append(edit_size)
        edit_size_row.append(Gtk.Label(label=_("MiB", lang)))
        edit_size_row.append(edit_size_human)
        form.append(edit_size_row)

        use_all = Gtk.Button(label=_("Use All Available Space", lang))
        form.append(use_all)

        edit_start = _configure_integer_spin_button(
            Gtk.SpinButton.new_with_range(
                container.start_mib,
                container.end_mib - minimum,
                1,
            )
        )
        edit_start.set_value(selected.start_mib)
        edit_start_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
            margin_top=4,
        )
        edit_start_row.append(
            Gtk.Label(label=_("Start (MiB)", lang), xalign=0)
        )
        edit_start_row.append(edit_start)
        edit_start_expander = Gtk.Expander(
            label=_("Exact start position (advanced)", lang)
        )
        edit_start_expander.set_child(edit_start_row)
        edit_start_expander.set_expanded(
            selected.start_mib != container.start_mib
        )
        form.append(edit_start_expander)

        changing = {"active": False}

        def update_edit_limit(*_args):
            if changing["active"]:
                return
            changing["active"] = True
            try:
                maximum = max(
                    minimum,
                    container.end_mib - edit_start.get_value_as_int(),
                )
                edit_size.set_range(minimum, maximum)
                edit_scale.set_range(minimum, max(minimum + 1, maximum))
                edit_scale.set_sensitive(maximum > minimum)
                value = min(edit_size.get_value_as_int(), maximum)
                edit_size.set_value(value)
                edit_scale.set_value(value)
                edit_size_human.set_label(f"≈ {_human_size(value * MIB)}")
            finally:
                changing["active"] = False

        def edit_scale_changed(_widget):
            if changing["active"]:
                return
            changing["active"] = True
            try:
                value = int(round(edit_scale.get_value()))
                edit_size.set_value(value)
                edit_size_human.set_label(f"≈ {_human_size(value * MIB)}")
            finally:
                changing["active"] = False

        def edit_spin_changed(_widget):
            if changing["active"]:
                return
            changing["active"] = True
            try:
                value = edit_size.get_value_as_int()
                edit_scale.set_value(value)
                edit_size_human.set_label(f"≈ {_human_size(value * MIB)}")
            finally:
                changing["active"] = False

        edit_start.connect("value-changed", update_edit_limit)
        edit_scale.connect("value-changed", edit_scale_changed)
        edit_size.connect("value-changed", edit_spin_changed)
        use_all.connect(
            "clicked",
            lambda _button: edit_size.set_value(
                container.end_mib - edit_start.get_value_as_int()
            ),
        )

        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_("Edit {role} partition", lang).format(
                role=_manual_role_title(selected.role, lang)
            ),
            body=_(
                "Choose an exact position and size inside the available "
                "range. Other planned partitions are not moved.",
                lang,
            ),
            extra_child=form,
        )
        dialog.add_response("cancel", _("Cancel", lang))
        dialog.add_response("apply", _("Apply Changes", lang))
        dialog.set_default_response("apply")

        def apply_edit(_dialog, response):
            if response != "apply":
                return
            start_mib = _read_integer_spin_value(edit_start)
            edited = ManualPartitionRequest(
                selected.role,
                start_mib,
                start_mib + _read_integer_spin_value(edit_size),
            )
            _replace_draft(
                new_partitions=tuple(
                    sorted(
                        (*remaining, edited),
                        key=lambda item: item.start_mib,
                    )
                )
            )
            _queue_refresh()

        dialog.connect("response", apply_edit)
        dialog.present()

    def _show_resize_blocked(heading, body, *, repair_steps=None):
        failure = Gtk.Label(
            label=body,
            xalign=0,
            wrap=True,
            selectable=True,
        )
        failure.add_css_class("installer-danger-card")
        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=heading,
            extra_child=failure,
        )
        dialog.add_response("close", _("Close", lang))
        dialog.set_default_response("close")
        dialog.set_close_response("close")
        if repair_steps is not None:
            dialog.add_response("repair-steps", _("View Repair Steps", lang))

            def show_steps(_dialog, response):
                if response != "repair-steps":
                    return
                steps = Adw.MessageDialog(
                    transient_for=nav_view.get_root(),
                    heading=_("Repair Steps", lang),
                    extra_child=Gtk.Label(
                        label=repair_steps, xalign=0, wrap=True, selectable=True,
                    ),
                )
                steps.add_response("close", _("Close", lang))
                steps.set_default_response("close")
                steps.set_close_response("close")
                steps.present()

            dialog.connect("response", show_steps)
        dialog.present()

    def _show_resize_inspection_blocked(inspection):
        message = _resize_block_message(inspection, lang)
        repair_steps = None
        if inspection.block_reason is NtfsResizeBlockReason.CHECK_REQUIRED:
            repair_steps = message
            message = _(
                "This NTFS volume requires a disk check in Windows before "
                "it can be resized safely.",
                lang,
            )
        _show_resize_blocked(
            _("This partition cannot be resized safely", lang),
            message,
            repair_steps=repair_steps,
        )

    def _show_resize_dialog(partition, inspection):
        minimum_mib = inspection.minimum_size_bytes // MIB
        maximum_mib = inspection.maximum_size_bytes // MIB
        current_mib = partition.identity.size_bytes // MIB
        existing = resize_for_partuuid(draft, partition.identity.partuuid)
        initial_mib = (
            existing.target_size_mib
            if existing is not None
            else max(minimum_mib, min(maximum_mib, current_mib // 2))
        )

        form = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
            margin_top=8,
            margin_bottom=8,
        )
        warning = Gtk.Label(
            label=_(
                "Shrinking ext4 can cause permanent data loss. Back up important files. "
                "The minimum size is an estimate; filesystem checks run before and after resizing."
                if inspection.filesystem == "ext4" else
                "This operation moves NTFS data and changes the GPT partition "
                "boundary. A power loss, failing drive, firmware fault or "
                "filesystem bug can cause permanent data loss. Back up all "
                "important Windows files before continuing.",
                lang,
            ),
            xalign=0,
            wrap=True,
        )
        warning.add_css_class("installer-warning-card")
        form.append(warning)

        size_heading = Gtk.Label(
            label=_("Size (MiB)" if inspection.filesystem == "ext4" else "New Windows partition size", lang),
            xalign=0,
        )
        size_heading.add_css_class("heading")
        form.append(size_heading)
        scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL,
            minimum_mib,
            maximum_mib,
            256,
        )
        scale.set_draw_value(False)
        scale.set_value(initial_mib)
        form.append(scale)
        size_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        size_spin = _configure_integer_spin_button(
            Gtk.SpinButton.new_with_range(
                minimum_mib,
                maximum_mib,
                1,
            )
        )
        size_spin.update_property([Gtk.AccessibleProperty.LABEL], [_("Size (MiB)", lang)])
        size_spin.set_value(initial_mib)
        size_row.append(size_spin)
        size_row.append(Gtk.Label(label=_("MiB", lang)))
        range_label = Gtk.Label(
            label=_("Allowed: {minimum}–{maximum}", lang).format(
                minimum=_human_size(inspection.minimum_size_bytes),
                maximum=_human_size(inspection.maximum_size_bytes),
            ),
            xalign=0,
            hexpand=True,
        )
        range_label.add_css_class("dim-label")
        size_row.append(range_label)
        form.append(size_row)
        result_label = Gtk.Label(xalign=0, wrap=True)
        result_label.add_css_class("partition-editor-title")
        form.append(result_label)

        synchronized = {"active": False}

        def update_result(value_mib):
            reclaimed = max(0, current_mib - value_mib)
            if inspection.filesystem == "ext4":
                result_label.set_label(
                    _("Planned size: {size}", lang).format(size=_human_size(value_mib * MIB))
                    + " · " + _("Unallocated · {size}", lang).format(size=_human_size(reclaimed * MIB)))
                return
            result_label.set_label(
                _(
                    "Windows: {windows} · New unallocated space: {free}",
                    lang,
                ).format(
                    windows=_human_size(value_mib * MIB),
                    free=_human_size(reclaimed * MIB),
                )
            )

        def scale_changed(_widget):
            if synchronized["active"]:
                return
            synchronized["active"] = True
            value = int(round(scale.get_value()))
            size_spin.set_value(value)
            update_result(value)
            synchronized["active"] = False

        def spin_changed(_widget):
            if synchronized["active"]:
                return
            synchronized["active"] = True
            value = size_spin.get_value_as_int()
            scale.set_value(value)
            update_result(value)
            synchronized["active"] = False

        scale.connect("value-changed", scale_changed)
        size_spin.connect("value-changed", spin_changed)
        update_result(initial_mib)

        acknowledge = Gtk.CheckButton(
            label=_(
                "I have backed up my data." if inspection.filesystem == "ext4" else
                "I have backed up my data and understand that shrinking an "
                "existing Windows partition can cause permanent data loss.",
                lang,
            )
        )
        form.append(acknowledge)

        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_("Change the size of {partition}?", lang).format(
                partition=partition.identity.path
            ),
            body=_(
                "The partition start will not move. Only its end will move "
                "left, creating unallocated space immediately after it.",
                lang,
            ),
            extra_child=form,
        )
        dialog.add_response("cancel", _("Cancel", lang))
        if existing is not None:
            dialog.add_response("remove", _("Undo Planned Resize", lang))
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.add_response("apply", _("Plan Resize", lang))
        dialog.set_response_appearance(
            "apply", Adw.ResponseAppearance.DESTRUCTIVE
        )
        dialog.set_response_enabled("apply", False)
        acknowledge.connect(
            "toggled",
            lambda button: dialog.set_response_enabled(
                "apply", button.get_active()
            ),
        )

        def response(_dialog, response_id):
            remaining = tuple(
                item
                for item in draft.resized_partitions
                if item.partuuid != partition.identity.partuuid
            )
            if response_id == "remove":
                _replace_draft(resized_partitions=remaining)
                _queue_refresh()
                return
            if response_id != "apply":
                return
            planned = ManualPartitionResizeRequest(
                partuuid=partition.identity.partuuid,
                original_size_bytes=partition.identity.size_bytes,
                target_size_mib=_read_integer_spin_value(size_spin),
            )
            by_partuuid = {
                item.partuuid: item for item in (*remaining, planned)
            }
            _replace_draft(
                resized_partitions=tuple(
                    by_partuuid[item.identity.partuuid]
                    for item in disk.partitions
                    if item.identity.partuuid in by_partuuid
                )
            )
            _queue_refresh()

        dialog.connect("response", response)
        dialog.present()

    def _begin_partition_resize(partition):
        if any(item.is_bitlocker_partition for item in disk.partitions):
            _show_resize_blocked(
                _("Turn off BitLocker before shrinking", lang),
                _(
                    "BitLocker was detected. Return to Windows, open Manage "
                    "BitLocker, choose Turn off BitLocker, and wait until "
                    "decryption reaches 100%. Suspending protection is not "
                    "enough. Back up the recovery key, fully shut Windows "
                    "down, then start the installer again.",
                    lang,
                ),
            )
            return
        status.set_label(
            _("Checking whether {partition} can be resized safely…", lang).format(
                partition=partition.identity.path
            )
        )
        status.remove_css_class("installer-success-card")
        status.add_css_class("installer-warning-card")
        _set_next(False)

        def completed(inspection, error):
            if error is not None:
                _show_resize_blocked(
                    _("NTFS safety check failed" if partition.filesystem_type.casefold() == "ntfs"
                      else "This partition cannot be resized safely", lang),
                    str(error),
                )
                _queue_refresh()
                return
            if not inspection.safe:
                _show_resize_inspection_blocked(inspection)
                _queue_refresh()
                return
            _show_resize_dialog(partition, inspection)
            _queue_refresh()

        resize_requests.start(
            lambda: probe_partition_resize(
                partition.identity.path,
                filesystem=partition.filesystem_type.casefold(),
                development_mode=bool(shared.get("development_mode")),
                current_size_bytes=partition.identity.size_bytes,
            ),
            completed,
        )

    def _refresh():
        nonlocal extents, esp_options, updating
        if draft is None or disk is None:
            return
        retired_widgets.clear()
        updating = True
        table_button.set_sensitive(True)
        shared["filesystem"] = draft.filesystem.value
        table_label.set_label(
            _("New empty GPT — every existing partition will be deleted", lang)
            if draft.reinitialize_gpt
            else _("Keep current GPT — only marked partitions are deleted", lang)
        )
        table_button.set_label(
            _("Keep Current GPT", lang)
            if draft.reinitialize_gpt
            else _("Initialize New GPT", lang)
        )
        _clear_box(live_bar_box)
        live_bar_box.append(_manual_planned_partition_bar(disk, draft, lang))

        _clear_box(existing_box)
        deleted = set(draft.deleted_partuuids)
        for partition in disk.partitions:
            partuuid = partition.identity.partuuid
            will_delete = draft.reinitialize_gpt or partuuid in deleted
            planned_resize = resize_for_partuuid(draft, partuuid)
            filesystem_name = partition.filesystem_type or _("unknown", lang)
            status_text = _("WILL DELETE", lang) if will_delete else _("Preserve", lang)

            def toggle_partition(selected=partuuid):
                marked = set(draft.deleted_partuuids)
                if selected in marked:
                    marked.remove(selected)
                else:
                    marked.add(selected)
                reused = draft.reused_esp_partuuid
                if selected in marked and reused == selected:
                    reused = ""
                _replace_draft(
                    deleted_partuuids=tuple(
                        item.identity.partuuid
                        for item in disk.partitions
                        if item.identity.partuuid in marked
                    ),
                    reused_esp_partuuid=reused,
                    resized_partitions=tuple(
                        item
                        for item in draft.resized_partitions
                        if item.partuuid != selected
                    ),
                )
                _queue_refresh()

            existing_box.append(
                _partition_row(
                    f"{partition.identity.path} · {_human_size(partition.identity.size_bytes)}",
                    " · ".join(
                        item
                        for item in (
                            filesystem_name,
                            partition.filesystem_label,
                            (
                                _("Planned size: {size}", lang).format(
                                    size=_human_size(
                                        planned_resize.target_size_mib * MIB
                                    )
                                )
                                if planned_resize is not None
                                else ""
                            ),
                            _("EFI System Partition", lang)
                            if partition.is_efi_system_partition
                            else "",
                            _("Btrfs shrinking is not supported.", lang)
                            if (
                                partition.filesystem_type.casefold() == "btrfs"
                                and not draft.reinitialize_gpt
                                and not will_delete
                            )
                            else "",
                        )
                        if item
                    ),
                    (
                        _("Deleted by new GPT", lang)
                        if draft.reinitialize_gpt
                        else _("Undo", lang)
                        if will_delete
                        else _("Delete", lang)
                    ),
                    toggle_partition,
                    action_enabled=not draft.reinitialize_gpt,
                    status_text=(
                        _("RESIZE", lang)
                        if planned_resize is not None and not will_delete
                        else status_text
                    ),
                    status_class=(
                        "resize"
                        if planned_resize is not None and not will_delete
                        else "delete"
                        if will_delete
                        else "preserve"
                    ),
                    will_delete=will_delete,
                    icon_name=(
                        "computer-symbolic"
                        if partition.is_windows_partition
                        else "drive-harddisk-symbolic"
                    ),
                    secondary_action_label=(
                        _("Change Size", lang)
                        if (
                            partition.filesystem_type.casefold() in {"ntfs", "ext4"}
                            and not draft.reinitialize_gpt
                            and not will_delete
                        )
                        else ""
                    ),
                    secondary_callback=(
                        lambda selected=partition: _begin_partition_resize(selected)
                    ),
                )
            )
        if not disk.partitions:
            empty = Gtk.Label(
                label=_("This disk has no existing partitions.", lang),
                xalign=0,
            )
            empty.add_css_class("partition-empty-state")
            existing_box.append(empty)

        preserved_esps = [
            item
            for item in disk.partitions
            if not draft.reinitialize_gpt
            and item.identity.partuuid not in deleted
            and item.is_efi_filesystem_candidate
            and item.filesystem_uuid
        ]
        esp_options = [None, *preserved_esps]
        esp_dropdown.set_model(
            Gtk.StringList.new(
                [_("Create a new ESP partition", lang)]
                + [
                    _("Reuse {path} ({size})", lang).format(
                        path=item.identity.path,
                        size=_human_size(item.identity.size_bytes),
                    )
                    for item in preserved_esps
                ]
            )
        )
        selected_esp = next(
            (
                index
                for index, item in enumerate(esp_options)
                if item is not None
                and item.identity.partuuid == draft.reused_esp_partuuid
            ),
            0,
        )
        esp_dropdown.set_selected(selected_esp)

        _clear_box(planned_box)
        for request in draft.new_partitions:
            def remove_partition(selected=request):
                _replace_draft(
                    new_partitions=tuple(
                        item
                        for item in draft.new_partitions
                        if item is not selected
                    )
                )
                _queue_refresh()

            root_filesystem = None
            if request.role is ManualPartitionRole.ROOT:
                root_filesystem = Gtk.DropDown(
                    model=Gtk.StringList.new(
                        [
                            _("Btrfs (recommended)", lang),
                            _("ext4 (classic)", lang),
                        ]
                    )
                )
                root_filesystem.set_selected(
                    _MANUAL_ROOT_FILESYSTEMS.index(draft.filesystem)
                )
                root_filesystem.set_tooltip_text(_("Filesystem", lang))
                root_filesystem.connect(
                    "notify::selected",
                    lambda dropdown, _pspec: _filesystem_changed(dropdown),
                )

            planned_box.append(
                _partition_row(
                    _manual_role_title(request.role, lang),
                    _("{size} · {start}–{end} MiB", lang).format(
                        size=_human_size(request.size_mib * MIB),
                        start=request.start_mib,
                        end=request.end_mib,
                    ),
                    _("Remove", lang),
                    remove_partition,
                    status_text=_("New", lang),
                    status_class="new",
                    icon_name="list-add-symbolic",
                    secondary_action_label=_("Edit", lang),
                    secondary_callback=(
                        lambda selected=request: _edit_partition(selected)
                    ),
                    inline_widget=root_filesystem,
                )
            )
        if not draft.new_partitions:
            empty = Gtk.Label(
                label=_(
                    "No new partitions yet. Add an ESP if needed and one Root partition.",
                    lang,
                ),
                xalign=0,
                wrap=True,
            )
            empty.add_css_class("partition-empty-state")
            planned_box.append(empty)

        extents = list(manual_available_extents(disk, draft))
        extent_dropdown.set_model(
            Gtk.StringList.new(
                [
                    _("{size} at {start} MiB", lang).format(
                        size=_human_size(item.size_mib * MIB),
                        start=item.start_mib,
                    )
                    for item in extents
                ]
            )
        )
        if extents:
            extent_dropdown.set_selected(0)
        planned_roles = {item.role for item in draft.new_partitions}
        if (
            not draft.reused_esp_partuuid
            and ManualPartitionRole.EFI_SYSTEM not in planned_roles
        ):
            role_dropdown.set_selected(0)
        elif ManualPartitionRole.ROOT not in planned_roles:
            role_dropdown.set_selected(1)
        updating = False
        esp_dropdown.set_sensitive(True)
        role_dropdown.set_sensitive(True)
        extent_dropdown.set_sensitive(bool(extents))
        size_input.set_sensitive(bool(extents))
        _refresh_geometry(reset_start=True, reset_size=True)

        try:
            preview = build_manual_storage_preview(workflow, draft)
        except ValueError as error:
            planned_roles = {item.role for item in draft.new_partitions}
            missing = []
            if not draft.reused_esp_partuuid and (
                ManualPartitionRole.EFI_SYSTEM not in planned_roles
            ):
                missing.append(_("an ESP of at least 512 MiB", lang))
            if ManualPartitionRole.ROOT not in planned_roles:
                missing.append(_("Root", lang))
            status.set_label(
                _("Complete the plan: {requirements}.", lang).format(
                    requirements=", ".join(missing)
                )
                if missing
                else str(error)
            )
            status.remove_css_class("installer-success-card")
            status.add_css_class("installer-warning-card")
            _set_next(False)
        else:
            shared["manual_storage_preview_model"] = preview
            status.set_label(
                _(
                    "Layout is valid. Only the listed changes will be "
                    "applied when installation begins.",
                    lang,
                )
            )
            status.remove_css_class("installer-warning-card")
            status.add_css_class("installer-success-card")
            _set_next(True)

    def _esp_changed():
        if updating or draft is None:
            return
        position = esp_dropdown.get_selected()
        if not (0 <= position < len(esp_options)):
            return
        selected = esp_options[position]
        reused = selected.identity.partuuid if selected is not None else ""
        requests_without_esp = tuple(
            item
            for item in draft.new_partitions
            if item.role is not ManualPartitionRole.EFI_SYSTEM
        )
        _replace_draft(
            reused_esp_partuuid=reused,
            new_partitions=(
                requests_without_esp if reused else draft.new_partitions
            ),
        )
        _queue_refresh()

    def _add_partition():
        if draft is None:
            return
        position = extent_dropdown.get_selected()
        if not (0 <= position < len(extents)):
            return
        extent = extents[position]
        role = _role()
        if any(item.role is role for item in draft.new_partitions):
            status.set_label(_("That partition role already exists.", lang))
            return
        start_mib = _read_integer_spin_value(start_input)
        size_mib = _read_integer_spin_value(size_input)
        request = ManualPartitionRequest(
            role,
            start_mib,
            start_mib + size_mib,
        )
        new_partitions = tuple(
            sorted(
                (*draft.new_partitions, request),
                key=lambda item: item.start_mib,
            )
        )
        _replace_draft(
            reused_esp_partuuid=(
                ""
                if role is ManualPartitionRole.EFI_SYSTEM
                else draft.reused_esp_partuuid
            ),
            new_partitions=new_partitions,
        )
        _queue_refresh()

    def _toggle_table():
        if draft is None:
            return
        if draft.reinitialize_gpt:
            _replace_draft(
                reinitialize_gpt=False,
                deleted_partuuids=(),
                reused_esp_partuuid="",
                new_partitions=(),
                resized_partitions=(),
            )
            _queue_refresh()
            return
        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_("Initialize a new GPT?", lang),
            body=_(
                "Every existing partition and all data on this disk will be "
                "deleted. You must then create a new ESP and Root partition.",
                lang,
            ),
        )
        dialog.add_response("cancel", _("Cancel", lang))
        dialog.add_response("confirm", _("Initialize GPT", lang))
        dialog.set_response_appearance(
            "confirm", Adw.ResponseAppearance.DESTRUCTIVE
        )

        def confirmed(_dialog, response):
            if response != "confirm":
                return
            _replace_draft(
                reinitialize_gpt=True,
                deleted_partuuids=(),
                reused_esp_partuuid="",
                new_partitions=(),
                resized_partitions=(),
            )
            _queue_refresh()

        dialog.connect("response", confirmed)
        dialog.present()

    def _apply_workflow(result, error):
        nonlocal workflow, disk, draft
        pulse.stop()
        loading.set_visible(False)
        if error is not None:
            status.set_label(
                _("Storage devices could not be loaded: {error}", lang).format(
                    error=error
                )
            )
            return
        workflow = result
        shared["_platform_probe_result"] = workflow.platform
        try:
            choice = workflow.disk(str(shared.get("disk_stable_id") or ""))
        except KeyError:
            status.set_label(
                _("The selected disk changed or disappeared.", lang)
            )
            return
        if bind_storage_target(shared, choice):
            status.set_label(
                _("The selected disk topology changed. Select it again.", lang)
            )
            return
        disk = choice.disk
        stored = shared.get("manual_storage_selection_model")
        if (
            isinstance(stored, ManualStorageSelection)
            and stored.disk_stable_id == disk.identity.stable_id
            and stored.disk_topology_digest == disk.topology_digest
        ):
            draft = stored
        else:
            reusable_esp = next(
                (
                    item
                    for item in disk.partitions
                    if item.is_efi_filesystem_candidate
                    and item.filesystem_uuid
                ),
                None,
            )
            draft = ManualStorageSelection(
                disk_stable_id=disk.identity.stable_id,
                disk_size_bytes=disk.identity.expected_size_bytes,
                disk_topology_digest=disk.topology_digest,
                reinitialize_gpt=False,
                deleted_partuuids=(),
                reused_esp_partuuid=(
                    reusable_esp.identity.partuuid if reusable_esp else ""
                ),
                filesystem=selected_filesystem,
                new_partitions=(),
            )
            shared["manual_storage_selection_model"] = draft
        _queue_refresh()

    def _load_workflow():
        table_label.set_label(_("Loading storage devices…", lang))
        table_button.set_sensitive(False)
        esp_dropdown.set_sensitive(False)
        role_dropdown.set_sensitive(False)
        extent_dropdown.set_sensitive(False)
        start_input.set_sensitive(False)
        size_scale.set_sensitive(False)
        size_input.set_sensitive(False)
        fill_button.set_sensitive(False)
        add_button.set_sensitive(False)
        loading.set_visible(True)
        pulse.start()
        _set_next(False)
        requests.start(
            lambda: _probe_storage_workflow(
                development_mode=bool(shared.get("development_mode"))
            ),
            _apply_workflow,
        )

    table_button.connect("clicked", lambda _button: _toggle_table())
    add_button.connect("clicked", lambda _button: _add_partition())
    esp_dropdown.connect(
        "notify::selected", lambda _widget, _pspec: _esp_changed()
    )
    extent_dropdown.connect(
        "notify::selected",
        lambda _widget, _pspec: _refresh_geometry(
            reset_start=True,
            reset_size=True,
        ),
    )
    role_dropdown.connect(
        "notify::selected",
        lambda _widget, _pspec: _refresh_geometry(reset_size=True),
    )
    start_input.connect(
        "value-changed",
        lambda _widget: _refresh_geometry(),
    )
    size_scale.connect("value-changed", _creator_scale_changed)
    size_input.connect("value-changed", _creator_size_changed)
    fill_button.connect(
        "clicked", lambda _button: _fill_available_space()
    )

    def _filesystem_changed(dropdown):
        if draft is None:
            return
        position = dropdown.get_selected()
        if not (0 <= position < len(_MANUAL_ROOT_FILESYSTEMS)):
            return
        selected = _MANUAL_ROOT_FILESYSTEMS[position]
        _replace_draft(filesystem=selected)
        _queue_refresh()

    def on_next():
        if not isinstance(
            shared.get("manual_storage_preview_model"),
            ManualStoragePreview,
        ):
            return
        preview = shared["manual_storage_preview_model"]
        root = next(item for item in preview.selection.new_partitions
                    if item.role is ManualPartitionRole.ROOT)

        def proceed():
            if shared.get("manual_storage_preview_model") is not preview:
                return

            def finish(authorization=None, error=None):
                pulse.stop()
                loading.set_visible(False)
                if shared.get("manual_storage_preview_model") is not preview:
                    return
                _set_next(True)
                if error is not None:
                    status.set_label(str(error))
                    return
                def advance():
                    if shared.get("manual_storage_preview_model") is not preview:
                        return
                    shared["esp_replacement"] = authorization
                    shared["_manual_storage_workflow_model"] = workflow
                    nav_view.push(build_disk_layout_page(shared, nav_view))

                def back():
                    if shared.get("manual_storage_preview_model") is not preview:
                        return
                    _replace_draft(reused_esp_partuuid="")
                    _queue_refresh()

                if authorization is not None and shared.get("esp_replacement") != authorization:
                    _esp_conflict_dialog(nav_view, lang, esp.identity.path, advance, back)
                else:
                    advance()

            esp = next((item for item in disk.partitions
                        if item.identity.partuuid == preview.selection.reused_esp_partuuid), None)
            if esp is None:
                finish()
            else:
                _set_next(False)
                status.set_label(_("Checking EFI System Partition…", lang))
                loading.set_visible(True)
                pulse.start()
                requests.start(
                    lambda: probe_esp_replacement(esp,
                        development_mode=bool(shared.get("development_mode"))),
                    finish,
                )

        _confirm_storage_capacity(page, nav_view, lang, root.size_mib * MIB, proceed)

    nav = _nav_box(
        lang,
        on_back=lambda: nav_view.pop(),
        on_next=on_next,
        next_sensitive=False,
        stage=1,
        shared=shared,
        page_tag="advanced-storage",
    )
    next_button = nav.next_button
    content.append(nav)
    _set_page_content(page, content)

    def _page_mapped(_widget):
        requests.activate()
        resize_requests.activate()
        _load_workflow()

    def _page_unmapped(_widget):
        nonlocal refresh_source_id
        requests.invalidate()
        resize_requests.invalidate()
        pulse.stop()
        loading.set_visible(False)
        if refresh_source_id is not None:
            GLib.source_remove(refresh_source_id)
            refresh_source_id = None
        retired_widgets.clear()

    page.connect("map", _page_mapped)
    page.connect("unmap", _page_unmapped)
    return page


def _human_size(size_bytes: int) -> str:
    size = float(size_bytes)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size_bytes} B"


# ── page 7: User account ─────────────────────────────────────────────────

def build_user_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("User Account", lang))
    page.set_tag("user")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    content.append(
        _page_header(
            "User Account",
            "Create your user account",
            "account",
            lang,
        )
    )

    # Validation state
    valid = {"name": True, "pass": True, "host": True}
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,
                  spacing=8, margin_start=48, margin_end=48,
                  margin_top=12, vexpand=True)
    box.add_css_class("installer-card")

    # Full name
    full_entry = Gtk.Entry(
        placeholder_text=_("Full Name", lang), max_length=128
    )
    box.append(_labeled(_("Full Name", lang), full_entry))

    # Username
    user_entry = Gtk.Entry(
        placeholder_text=_("Username", lang), max_length=16
    )
    name_warn = Gtk.Label(visible=False)
    name_warn.add_css_class("warning")
    box.append(_labeled(_("Username", lang), user_entry))
    box.append(name_warn)

    # Password
    pass_entry = Gtk.Entry(placeholder_text=_("Password", lang),
                           visibility=False)
    pass_entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
    confirm_entry = Gtk.Entry(
        placeholder_text=_("Confirm Password", lang),
        visibility=False,
    )
    confirm_entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
    pass_warn = Gtk.Label(visible=False)
    pass_warn.add_css_class("warning")

    box.append(_labeled(_("Password", lang), pass_entry))
    box.append(_labeled(_("Confirm Password", lang), confirm_entry))
    box.append(pass_warn)

    # Hostname.  Keep one device classification and random suffix for the
    # entire installer run so navigating between pages cannot rename it.
    hostname_device_type = shared.get("_hostname_device_type")
    if hostname_device_type not in {"laptop", "desktop"}:
        hostname_device_type = detect_device_type()
        shared["_hostname_device_type"] = hostname_device_type
    hostname_random_suffix = shared.get("_hostname_random_suffix")
    if not isinstance(hostname_random_suffix, str):
        hostname_random_suffix = generate_random_suffix()
        shared["_hostname_random_suffix"] = hostname_random_suffix
    initial_hostname = str(
        shared.get("hostname")
        or suggest_hostname("", hostname_device_type, hostname_random_suffix)
    )
    host_entry = Gtk.Entry(
        placeholder_text=_("Computer Name", lang),
        text=initial_hostname,
    )
    host_warn = Gtk.Label(visible=False)
    host_warn.add_css_class("warning")
    host_canonical = Gtk.Label(visible=False, halign=Gtk.Align.START)
    host_canonical.add_css_class("dim-label")
    box.append(_labeled(_("Computer Name", lang), host_entry))
    box.append(host_warn)
    box.append(host_canonical)

    # Auto-transliterate full name → username until the user edits it.
    # Likewise, follow the username with a friendly hostname until the user
    # explicitly edits the hostname field.
    username_state = {"user_edited": False, "setting_suggestion": False}
    hostname_state = {
        "user_edited": bool(shared.get("_hostname_user_edited", False)),
        "setting_suggestion": False,
    }

    def _on_username_changed(entry):
        if not hostname_state["user_edited"]:
            hostname_state["setting_suggestion"] = True
            try:
                host_entry.set_text(
                    suggest_hostname(
                        entry.get_text(),
                        hostname_device_type,
                        hostname_random_suffix,
                    )
                )
            finally:
                hostname_state["setting_suggestion"] = False
        if not username_state["setting_suggestion"]:
            username_state["user_edited"] = True

    def _on_hostname_changed(_entry):
        if not hostname_state["setting_suggestion"]:
            hostname_state["user_edited"] = True
            shared["_hostname_user_edited"] = True

    def _on_full_changed(entry):
        full = entry.get_text()
        shared["full_name"] = full
        if not username_state["user_edited"]:
            username_state["setting_suggestion"] = True
            try:
                user_entry.set_text(suggest_username(full))
            finally:
                username_state["setting_suggestion"] = False

    user_entry.connect("changed", _on_username_changed)
    full_entry.connect("changed", _on_full_changed)
    host_entry.connect("changed", _on_hostname_changed)

    def _validate():
        uname = user_entry.get_text()
        pword = pass_entry.get_text()
        confirmation = confirm_entry.get_text()
        host = host_entry.get_text()

        if uname and not is_valid_username(uname):
            name_warn.set_label(_("Username must start with a lowercase ASCII letter and contain only lowercase ASCII letters or digits (maximum 16 characters).", lang))
            name_warn.set_visible(True)
            valid["name"] = False
        else:
            name_warn.set_visible(False)
            valid["name"] = bool(uname)

        if not pword or not confirmation:
            pass_warn.set_label(_("A password is required.", lang))
            pass_warn.set_visible(True)
            valid["pass"] = False
        elif pword != confirmation:
            pass_warn.set_label(_("The two passwords do not match.", lang))
            pass_warn.set_visible(True)
            valid["pass"] = False
        elif pword and len(pword) < 6:
            pass_warn.set_label(_("Password must be at least 6 characters.", lang))
            pass_warn.set_visible(True)
            valid["pass"] = False
        else:
            pass_warn.set_visible(False)
            valid["pass"] = len(pword) >= 6

        try:
            canonical_hostname = normalize_hostname(host)
        except HostnameError:
            host_warn.set_label(_("Computer name contains invalid characters.", lang))
            host_warn.set_visible(bool(host))
            host_canonical.set_visible(False)
            valid["host"] = False
        else:
            host_warn.set_visible(False)
            host_canonical.set_label(
                f"{_('Computer Name', lang)}: {canonical_hostname}"
            )
            host_canonical.set_visible(canonical_hostname != host)
            valid["host"] = True

        all_valid = valid["name"] and valid["pass"] and valid["host"]
        nxt_btn.set_sensitive(all_valid)

    user_entry.connect("changed", lambda _e: _validate())
    pass_entry.connect("changed", lambda _e: _validate())
    confirm_entry.connect("changed", lambda _e: _validate())

    def _clear_password_ui():
        pass_entry.set_text("")
        confirm_entry.set_text("")

    shared["_clear_password_ui"] = _clear_password_ui
    host_entry.connect("changed", lambda _e: _validate())

    account_scroll = _scrolled_window(
        inset=True,
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vexpand=True,
    )
    account_scroll.set_child(clamp_content(box, 760))
    content.append(account_scroll)

    def _save_account_state():
        canonical_hostname = normalize_hostname(host_entry.get_text())
        if canonical_hostname != host_entry.get_text():
            host_entry.set_text(canonical_hostname)
        shared["username"] = user_entry.get_text()
        shared["password"] = pass_entry.get_text()
        shared["password_confirmation"] = confirm_entry.get_text()
        shared["hostname"] = canonical_hostname

    def _continue_to_advanced_options():
        _save_account_state()
        nav_view.push(build_advanced_options_page(shared, nav_view))

    def on_next():
        _continue_to_advanced_options()

    def on_back():
        nav_view.pop()

    nav = _nav_box(
        lang,
        on_back=on_back,
        on_next=on_next,
        next_sensitive=False,
        stage=2,
        shared=shared,
        page_tag="user",
    )
    nxt_btn = nav.next_button
    content.append(nav)
    _set_page_content(page, content)
    return page


def _labeled(label_text, widget):
    """Wrap widget in a simple label-above-widget layout."""
    g = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    lbl = Gtk.Label(label=label_text, halign=Gtk.Align.START)
    lbl.add_css_class("heading")
    g.append(lbl)
    g.append(widget)
    return g


# ── page 8: Advanced options ─────────────────────────────────────────────

def build_advanced_options_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Advanced Options", lang))
    page.set_tag("advanced-options")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    content.append(
        _page_header(
            "Advanced Options",
            "Choose optional access and sign-in policies",
            "advanced",
            lang,
        )
    )

    box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=18,
        margin_start=48,
        margin_end=48,
        margin_top=20,
        margin_bottom=12,
        vexpand=True,
    )

    local_group = Adw.PreferencesGroup(
        title=_("Local Access", lang),
        description=_(
            "Choose how the local administrator account signs in and "
            "authorizes system changes.",
            lang,
        ),
    )
    remote_group = Adw.PreferencesGroup(
        title=_("Remote Access", lang),
        description=_(
            "Choose whether this computer accepts remote Secure Shell "
            "connections.",
            lang,
        ),
    )

    choices = []

    def _choice_row(group, title, subtitle, icon_name, state_key):
        row = Adw.SwitchRow(
            title=_(title, lang),
            subtitle=_(subtitle, lang),
        )
        icon = fixed_icon(icon_name, 40)
        row.add_prefix(icon)
        row.set_active(bool(shared.get(state_key, False)))
        group.add(row)
        choices.append((row, state_key))

    _choice_row(
        local_group,
        N_("Run sudo commands without a password"),
        N_("Administrative commands will no longer ask for your password."),
        "sudo-no-pass",
        "sudo_without_password",
    )
    _choice_row(
        local_group,
        N_("Log in to the desktop without a password"),
        N_(
            "Open this account's desktop automatically when the computer "
            "starts."
        ),
        "login-directly",
        "automatic_login",
    )
    _choice_row(
        remote_group,
        N_("Allow SSH login with the account password"),
        N_(
            "Start Secure Shell and accept this account password over the "
            "network."
        ),
        "allow-ssh",
        "ssh_password_login",
    )
    box.append(local_group)
    box.append(remote_group)

    warning = Gtk.Label(
        label=_("This will reduce the security of the installed system.", lang),
        visible=False,
        halign=Gtk.Align.START,
        wrap=True,
        xalign=0,
        margin_start=4,
    )
    warning.add_css_class("caption")
    warning.add_css_class("warning")
    box.append(warning)

    def _update_security_warning():
        warning.set_visible(any(row.get_active() for row, _key in choices))

    def _on_choice_toggled(row, _pspec, state_key):
        shared[state_key] = row.get_active()
        _update_security_warning()

    for row, key in choices:
        row.connect("notify::active", _on_choice_toggled, key)
    _update_security_warning()

    options_scroll = _scrolled_window(
        inset=True,
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vexpand=True,
    )
    options_scroll.set_child(clamp_content(box, 760))
    content.append(options_scroll)

    def on_next():
        nav_view.push(build_timezone_page(shared, nav_view))

    def on_back():
        nav_view.pop()

    content.append(
        _nav_box(
            lang,
            on_back=on_back,
            on_next=on_next,
            stage=2,
            shared=shared,
            page_tag="advanced-options",
        )
    )
    _set_page_content(page, content)
    return page


# ── page 9: Timezone ─────────────────────────────────────────────────────

def build_timezone_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Select Timezone", lang))
    page.set_tag("timezone")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    content.append(
        _page_header(
            "Select Timezone",
            "Choose your location to set the system clock",
            "timezone",
            lang,
        )
    )

    # Load timezone list
    zones = _load_timezones()

    list_store = Gtk.StringList.new(zones)

    # Search entry
    search = Gtk.SearchEntry(placeholder_text=_("Search timezones…", lang),
                             margin_start=48, margin_end=48)

    # Filter model
    filter_model = Gtk.FilterListModel(model=list_store)
    def _filter(item):
        query = search.get_text().lower()
        if not query:
            return True
        tz = item.get_string()
        return query in tz.lower()

    timezone_filter = Gtk.CustomFilter.new(_filter)
    filter_model.set_filter(timezone_filter)

    factory = Gtk.SignalListItemFactory()
    def _tz_setup(_f, item):
        item.set_child(_list_item_row())
    def _tz_bind(_f, item):
        row = item.get_child()
        _bind_list_item_row(row, item.get_item().get_string())
    factory.connect("setup", _tz_setup)
    factory.connect("bind", _tz_bind)

    tz_list = Gtk.ListView(model=Gtk.SingleSelection(model=filter_model),
                           factory=factory, vexpand=True)
    tz_list.add_css_class("installer-list-view")
    tz_scroll = _scrolled_window(
        inset=True,
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vexpand=True,
    )
    tz_scroll.set_child(tz_list)
    tz_scroll.add_css_class("installer-list-card")
    # Clip selected rows and the scrollbar to the card's CSS rounded corners.
    # ScrolledWindow defaults to visible overflow, unlike the welcome Frame.
    tz_scroll.set_overflow(Gtk.Overflow.HIDDEN)

    search.connect("search-changed", lambda _s: timezone_filter.changed(
        Gtk.FilterChange.DIFFERENT))

    sel = tz_list.get_model()
    # Filtering must not silently replace the user's timezone with the first
    # search result.
    sel.set_autoselect(False)
    selected_label = Gtk.Label(
        halign=Gtk.Align.START,
        margin_start=48,
        margin_end=48,
    )
    selected_label.add_css_class("heading")
    selected_label.add_css_class("installer-callout")

    def _on_tz_selected():
        pos = sel.get_selected()
        if pos != Gtk.INVALID_LIST_POSITION:
            timezone = filter_model.get_item(pos).get_string()
            shared["timezone"] = timezone
            selected_label.set_label(
                f"{_('Selected timezone', lang)}: {timezone}"
            )

    sel.connect("selection-changed", lambda _s, _p, _n: _on_tz_selected())

    # Select and reveal the maintained language default. Gtk.ListView is
    # virtualized, so selecting an off-screen row alone does not make it
    # visible.
    current_tz = str(shared.get("timezone") or "America/New_York")
    try:
        selected_position = zones.index(current_tz)
    except ValueError:
        selected_position = zones.index("America/New_York")
    sel.select_item(selected_position, True)
    _on_tz_selected()
    GLib.idle_add(
        lambda: (
            tz_list.scroll_to(
                selected_position,
                Gtk.ListScrollFlags.SELECT | Gtk.ListScrollFlags.FOCUS,
                None,
            ),
            False,
        )[1]
    )

    content.append(search)
    content.append(selected_label)
    content.append(tz_scroll)

    def on_next():
        if lang == "zh_CN":
            nav_view.push(build_china_sources_page(shared, nav_view))
        else:
            shared["download_from_china"] = False
            nav_view.push(build_summary_page(shared, nav_view))

    def on_back():
        nav_view.pop()

    content.append(
        _nav_box(
            lang, on_back=on_back, on_next=on_next, stage=2,
            shared=shared, page_tag="timezone"
        )
    )
    _set_page_content(page, content)
    return page


def _load_timezones():
    """Read timezone list from the system."""
    # UTC is not listed in zone.tab because it is not tied to a country.
    # Keep it as a prominent explicit choice for servers and other systems
    # that should not use a regional timezone.
    zones = ["UTC"]
    try:
        with open("/usr/share/zoneinfo/zone.tab", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) >= 3:
                    zones.append(parts[2])  # e.g., "Asia/Shanghai"
    except FileNotFoundError:
        zones = ["UTC", "America/New_York", "America/Chicago",
                 "America/Denver", "America/Los_Angeles",
                 "Europe/London", "Europe/Berlin", "Europe/Paris",
                 "Asia/Shanghai", "Asia/Tokyo", "Asia/Seoul",
                 "Australia/Sydney"]
    return ["UTC", *sorted(set(zones) - {"UTC"})]


# ── page 10: Summary ─────────────────────────────────────────────────────

def build_china_sources_page(shared, nav_view):
    """Record a software-source preference; all I/O belongs to the executor."""
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Are you in mainland China?", lang))
    page.set_tag("china-sources")
    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    content.append(_page_header(
        "Are you in mainland China?",
        "Choose where to obtain software during installation and future updates",
        "location", lang,
    ))
    choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
                      margin_start=48, margin_end=48,
                      margin_top=16, margin_bottom=16)
    first_button = None
    for enabled, icon, message in (
        (False, "globe", N_("Continue with global AnduinOS operated by AIURSOFT LIMITED, obtaining software from the global service network. (not compliant in mainland China)")),
        (True, "china-flag", N_("Use mainland China AnduinOS operated by Suzhou Aiursoft Technology Co., Ltd., obtaining software from software servers in China.")),
    ):
        button = Gtk.ToggleButton()
        if first_button is None:
            first_button = button
        else:
            button.set_group(first_button)
        button.set_active(enabled == bool(shared.get("download_from_china", False)))
        button.add_css_class("china-source-choice")
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=20,
                      margin_start=20, margin_end=20,
                      margin_top=20, margin_bottom=20)
        icon_slot = Gtk.Overlay(width_request=64, height_request=64,
                                hexpand=False, vexpand=False,
                                halign=Gtk.Align.START, valign=Gtk.Align.CENTER)
        icon_slot.set_child(Gtk.Box(width_request=64, height_request=64))
        picture = icon_picture(icon, 64)
        picture.set_size_request(-1, -1)
        picture.set_halign(Gtk.Align.FILL)
        picture.set_valign(Gtk.Align.FILL)
        icon_slot.add_overlay(picture)
        # Keep the rectangular flag's aspect ratio out of column measurement.
        icon_slot.set_measure_overlay(picture, False)
        row.append(icon_slot)
        label = Gtk.Label(label=_(message, lang), wrap=True, xalign=0,
                          hexpand=True, max_width_chars=46)
        label.add_css_class("heading")
        row.append(label)
        button.set_child(row)
        button.set_tooltip_text(_(message, lang))
        def choose(source_button, selected=enabled):
            if source_button.get_active():
                shared["download_from_china"] = selected
        button.connect("toggled", choose)
        choices.append(button)
    notice = Gtk.Label(label=_(
        "This option changes how software is obtained. The mainland China version may not provide access to some software.", lang),
        wrap=True, xalign=0)
    notice.add_css_class("dim-label")
    notice.add_css_class("caption")
    choices.append(notice)
    scroll = _scrolled_window(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
    scroll.set_child(clamp_content(choices, 760))
    content.append(scroll)
    navigation = _nav_box(
        lang, on_back=lambda: nav_view.pop(),
        on_next=lambda: nav_view.push(build_summary_page(shared, nav_view)), stage=2,
        shared=shared, page_tag="china-sources",
    )
    content.append(navigation)
    _set_page_content(page, content)
    return page


def build_summary_page(shared, nav_view):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Ready to Install", lang))
    page.set_tag("summary")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    content.append(
        _page_header(
            "Ready to Install",
            "Please review your choices before proceeding",
            "review",
            lang,
        )
    )
    development_mode = bool(shared.get("development_mode"))
    guided_mode = (
        shared.get("storage_mode")
        == InstallMode.GUIDED_COEXISTENCE.value
    )
    manual_mode = shared.get("storage_mode") == InstallMode.MANUAL.value
    alongside_windows_mode = (
        manual_mode
        and shared.get("storage_strategy")
        == StorageStrategy.ALONGSIDE_WINDOWS.value
    )
    guided_preview = shared.get("guided_storage_preview_model")
    manual_preview = shared.get("manual_storage_preview_model")
    if development_mode:
        development_banner = Gtk.Label(
            label=_(
                "DEVELOPMENT MODE — the plan will be validated and simulated. "
                "No privileged executor or disk command can run.",
                lang,
            ),
            margin_start=48,
            margin_end=48,
            margin_top=12,
            wrap=True,
        )
        development_banner.add_css_class("warning")
        development_banner.add_css_class("installer-warning-card")
        content.append(development_banner)

    # Build summary text
    lang_name = "English"
    for l in LANGUAGES:
        if l.code == shared.get("lang"):
            lang_name = f"{l.english_name} ({l.native_name})"
            break

    secure_boot_enabled = False
    platform = None
    try:
        # Storage scanning already acquired this snapshot off-thread. The
        # executor independently rechecks it as root immediately before work.
        platform = shared.get("_platform_probe_result")
        if platform is None:
            raise ProbeError(shared.get("_platform_probe_error") or
                             "Firmware detection has not completed")
        secure_boot_enabled = platform.secure_boot is SecureBoot.ENABLED
        platform_text = _(
            "{architecture} / {firmware} / Secure Boot: {secure_boot}",
            lang,
        ).format(
            architecture=platform.architecture.value,
            firmware=platform.firmware.value,
            secure_boot=platform.secure_boot.value,
        )
        platform_error = ""
    except ProbeError as error:
        platform_text = _("Unavailable: {error}", lang).format(error=error)
        platform_error = str(error)

    escape = lambda value: html.escape(str(value))
    filesystem = str(shared.get("filesystem", "btrfs"))
    storage_detail = (
        ", ".join(
            f"{item.name}→{item.mount_point}" for item in BTRFS_SUBVOLUMES
        )
        if filesystem == "btrfs"
        else (
            _("single ext4 root filesystem", lang)
            if filesystem == "ext4"
            else f"single {filesystem.upper()} root filesystem"
        )
    )
    include_recovery = bool(shared.get("has_pro_entitlement")) and bool(
        shared.get("include_recovery", False if manual_mode else True)
    )
    disk_encrypted = bool(
        shared.get("disk_password") or shared.get("disk_password_confirmation")
    )
    swap_sizing = None
    try:
        swap_sizing = (
            guided_preview.swap_sizing
            if guided_mode and isinstance(guided_preview, GuidedStoragePreview)
            else _disk_layout_swap_sizing(
                shared,
                encrypted=disk_encrypted,
                include_recovery=include_recovery,
            )
        )
    except (RuntimeError, ValueError):
        pass
    if (
        swap_sizing is not None
        and guided_mode
        and isinstance(guided_preview, GuidedStoragePreview)
    ):
        shared["swap_size_mib"] = guided_preview.swap_size_mib
    selected_swap_size_mib = _validated_swap_size(shared, swap_sizing)
    keyboard_id = xkb_choice_id(
        str(shared.get("keyboard", "us")),
        str(shared.get("keyboard_variant", "")),
    )
    recommended_methods = _recommended_input_methods(shared)

    def _guided_storage_lines(preview):
        confirmation = build_guided_storage_confirmation(preview)
        preserved_paths = ", ".join(confirmation.preserved_paths)
        created_partitions = ", ".join(
            _("{name}: {start}–{end} MiB", lang).format(
                name=item.name,
                start=item.start_mib,
                end=item.end_mib,
            )
            for item in confirmation.new_partitions
        )
        formatted_paths = ", ".join(
            _("{path} as {filesystem}", lang).format(
                path=item.display_path,
                filesystem=item.filesystem,
            )
            for item in confirmation.formats
        )
        if confirmation.reused_esp_path:
            esp_policy = _(
                "Reuse {path}; never format it; verify FAT health, "
                "identity and 64 MiB free before writing.",
                lang,
            ).format(path=confirmation.reused_esp_path)
        else:
            esp_policy = _(
                "Create and format a dedicated AnduinOS EFI System "
                "Partition inside the selected space.",
                lang,
            )
        return [
            f"<b>{_('Storage mode', lang)}:</b> "
            + _("Install alongside", lang),
            f"<b>{_('Selected unallocated space', lang)}:</b> "
            + _("{size} at {offset}", lang).format(
                size=_human_size(preview.extent.size_bytes),
                offset=_human_size(preview.extent.start_bytes),
            ),
            f"<b>{_('Preserved partitions', lang)}:</b> "
            + _("{count}: {paths}", lang).format(
                count=len(confirmation.preserved_paths),
                paths=escape(preserved_paths),
            ),
            f"<b>{_('New partitions', lang)}:</b> "
            + escape(created_partitions),
            f"<b>{_('Formats', lang)}:</b> "
            + escape(formatted_paths),
            f"<b>{_('EFI policy', lang)}:</b> " + escape(esp_policy),
            f"<b>{_('Boot policy', lang)}:</b> "
            + _(
                "Write only EFI/AnduinOS, do not overwrite EFI/BOOT, "
                "and require a verified AnduinOS NVRAM entry.",
                lang,
            ),
        ]

    def _manual_storage_lines(preview):
        confirmation = build_manual_storage_confirmation(preview)
        preserved = ", ".join(confirmation.preserved_paths) or _("none", lang)
        deleted = ", ".join(confirmation.deleted_paths) or _("none", lang)
        resized = ", ".join(
            _("{path}: {before} → {after} (free {reclaimed})", lang).format(
                path=item.display_path,
                before=_human_size(item.original_size_bytes),
                after=_human_size(item.target_size_bytes),
                reclaimed=_human_size(item.reclaimed_bytes),
            )
            for item in confirmation.resized_partitions
        ) or _("none", lang)
        created = ", ".join(
            _("{name}: {size} MiB ({start}–{end})", lang).format(
                name=item.name,
                size=item.end_mib - item.start_mib,
                start=item.start_mib,
                end=item.end_mib,
            )
            for item in confirmation.new_partitions
        )
        formats = ", ".join(
            _("{path} as {filesystem}", lang).format(
                path=item.display_path,
                filesystem=item.filesystem,
            )
            for item in confirmation.formats
        )
        table_policy = (
            _("Initialize a new empty GPT", lang)
            if confirmation.reinitializes_gpt
            else _("Keep the current GPT", lang)
        )
        esp_policy = (
            _(
                "Reuse {path}; inspect it and never format it.",
                lang,
            ).format(path=confirmation.reused_esp_path)
            if confirmation.reused_esp_path
            else _("Create and format a new EFI System Partition.", lang)
        )
        return [
            f"<b>{_('Storage mode', lang)}:</b> "
            + (
                _("Install alongside Windows", lang)
                if alongside_windows_mode
                else _("Advanced manual GPT", lang)
            ),
            f"<b>{_('Partition table', lang)}:</b> {escape(table_policy)}",
            f"<b>{_('Preserved partitions', lang)}:</b> {escape(preserved)}",
            f"<b>{_('Deleted partitions', lang)}:</b> {escape(deleted)}",
            f"<b>{_('Resized partitions', lang)}:</b> {escape(resized)}",
            f"<b>{_('New partitions', lang)}:</b> {escape(created)}",
            f"<b>{_('Formats', lang)}:</b> {escape(formats)}",
            f"<b>{_('EFI policy', lang)}:</b> {escape(esp_policy)}",
            f"<b>{_('Boot policy', lang)}:</b> "
            + _(
                "Write only EFI/AnduinOS, preserve EFI/BOOT, and create a "
                "verified AnduinOS NVRAM entry.",
                lang,
            ),
        ]

    def _erase_storage_lines(swap_size_mib):
        layout = build_erase_disk_layout_spec(
            architecture=platform.architecture,
            filesystem=Filesystem(filesystem),
            esp_size_mib=1024,
            swap_size_mib=swap_size_mib,
            include_recovery=include_recovery,
        )
        disk_size_mib = int(shared.get("disk_size_bytes") or 0) // MIB
        partition_rows = []
        for item in layout.partitions:
            size_mib = (
                item.size_mib
                if item.size_mib is not None
                else max(0, disk_size_mib - item.start_mib)
            )
            size_text = _human_size(size_mib * MIB)
            if item.end_mib is None:
                size_text = f"≈ {size_text}"
            details = [
                f"#{item.number}",
                item.name,
                size_text,
                "crypto_LUKS" if item.mount_point == "/" and shared.get("disk_password")
                else item.filesystem or "—",
            ]
            if item.mount_point:
                details.append(f"→ {item.mount_point}")
            elif item.flags:
                details.append(",".join(item.flags))
            partition_rows.append(" · ".join(details))
        return [
            f"<b>{_('Storage mode', lang)}:</b> "
            + _(
                "Erase every partition and all data on the selected disk.",
                lang,
            ),
            f"<b>{_('New partitions', lang)}:</b>\n"
            + escape("\n".join(partition_rows)),
        ]

    storage_lines = []
    if guided_mode:
        if not isinstance(guided_preview, GuidedStoragePreview):
            platform_error = platform_error or _(
                "Guided storage selection is missing. Rescan and select the "
                "target again.",
                lang,
            )
        else:
            storage_lines = _guided_storage_lines(guided_preview)
    elif manual_mode:
        if not isinstance(manual_preview, ManualStoragePreview):
            platform_error = platform_error or _(
                "Manual storage selection is missing. Return and review it.",
                lang,
            )
        else:
            effective_manual_preview = manual_preview
            has_explicit_aux = any(
                item.role in {ManualPartitionRole.SWAP, ManualPartitionRole.RECOVERY}
                for item in manual_preview.selection.new_partitions
            )
            if not has_explicit_aux and (
                (selected_swap_size_mib or 0) > 0
                or include_recovery
                or disk_encrypted
            ):
                try:
                    workflow = shared.get("_manual_storage_workflow_model")
                    if not isinstance(workflow, StorageWorkflow) and platform is not None:
                        workflow = build_storage_workflow(
                            StorageInventory((manual_preview.disk,), manual_preview.graph.inventory_digest),
                            platform,
                            physical_memory_probe=probe_physical_memory_bytes,
                        )
                    if isinstance(workflow, StorageWorkflow):
                        carved_selection = apply_manual_storage_options(
                            replace(manual_preview.selection, filesystem=Filesystem(filesystem)),
                            swap_size_mib=int(selected_swap_size_mib or 0),
                            include_recovery=include_recovery,
                            encrypted=disk_encrypted,
                        )
                        effective_manual_preview = build_manual_storage_preview(
                            workflow,
                            carved_selection,
                            encryption=(
                                EncryptionMode.LUKS2
                                if disk_encrypted
                                else EncryptionMode.NONE
                            ),
                            swap_encryption=SwapEncryption(
                                str(shared.get("swap_encryption", "auto"))
                            ),
                        )
                except (RuntimeError, ValueError):
                    pass
            storage_lines = _manual_storage_lines(effective_manual_preview)
    elif (
        platform is not None
        and selected_swap_size_mib is not None
    ):
        storage_lines = _erase_storage_lines(selected_swap_size_mib)
    authorization = shared.get("esp_replacement")
    pro_mode = str(shared.get("pro_activation_mode") or "")
    def _summary_row(title_text: str, value_text: str, *, subtitle_text: str = "") -> Adw.ActionRow:
        clean_value = str(value_text).strip()
        accessible_summary = f"{title_text}: {clean_value}"
        # Keep short values crisp on a single right-aligned line; place long descriptions in subtitle.
        if not subtitle_text and len(clean_value) > 28:
            row = Adw.ActionRow(title=escape(title_text), subtitle=escape(clean_value))
            row.set_activatable(False)
            row.add_css_class("property")
            # Clear Adw.ActionRow's default title-only LABELLED_BY so assistive
            # tech announces both key and value together.
            row.reset_relation(Gtk.AccessibleRelation.LABELLED_BY)
            row.update_property([Gtk.AccessibleProperty.LABEL], [accessible_summary])
            return row
        row = Adw.ActionRow(title=escape(title_text), subtitle=escape(subtitle_text))
        row.set_activatable(False)
        value_lbl = Gtk.Label(
            label=clean_value,
            xalign=1,
            wrap=False,
            valign=Gtk.Align.CENTER,
        )
        value_lbl.add_css_class("summary-value-label")
        row.add_suffix(value_lbl)
        row.reset_relation(Gtk.AccessibleRelation.LABELLED_BY)
        row.update_property([Gtk.AccessibleProperty.LABEL], [accessible_summary])
        return row

    summary_box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=16,
        margin_start=48,
        margin_end=48,
        margin_top=8,
        margin_bottom=12,
    )

    # ── Group 1: System & Software ───────────────────────────────────────
    system_group = Adw.PreferencesGroup(title=escape(_("System & Software", lang)))
    system_group.add(_summary_row(_("Language", lang), lang_name))
    system_group.add(_summary_row(_("Keyboard", lang), str(keyboard_id)))
    if recommended_methods:
        selected_methods = tuple(
            method
            for method_id in shared.get("input_methods", ())
            if (method := input_method(method_id)) is not None
        )
        method_val = (
            ", ".join(method.display_name for method in selected_methods)
            if selected_methods
            else _("do not install", lang)
        )
        system_group.add(_summary_row(_("Install input method", lang), method_val))
    if pro_mode == "online":
        system_group.add(
            _summary_row(
                _("AnduinOS edition", lang),
                _("AnduinOS 2 Pro (verified — activates during installation)", lang),
            )
        )
    elif pro_mode == "offline":
        system_group.add(
            _summary_row(
                _("AnduinOS edition", lang),
                _("AnduinOS 2 Pro (offline — activate online after installation)", lang),
            )
        )
    system_group.add(
        _summary_row(
            _("System updates", lang),
            _("download and install", lang)
            if shared.get("install_updates", True)
            else _("do not install", lang),
        )
    )
    system_group.add(
        _summary_row(
            _("Third-party drivers", lang),
            _("detect and install (may include non-free software)", lang)
            if shared.get("install_third_party_drivers", False)
            else _("do not install", lang),
        )
    )
    system_group.add(
        _summary_row(
            _("Extended multimedia formats", lang),
            _("download and install", lang)
            if shared.get("install_multimedia_codecs", False)
            else _("do not install", lang),
        )
    )
    if lang == "zh_CN":
        system_group.add(
            _summary_row(
                _("Software sources", lang),
                _("Mainland China — packages.aiursoft.cn and USTC Flathub", lang)
                if shared.get("download_from_china", False)
                else _("Keep existing software sources", lang),
            )
        )
    summary_box.append(system_group)

    # ── Group 2: Storage & Partitioning ──────────────────────────────────
    storage_group = Adw.PreferencesGroup(title=escape(_("Storage & Partitioning", lang)))
    disk_path_val = str(shared.get("disk", "?"))
    disk_size_val = str(shared.get("disk_size", "?"))
    disk_model_val = str(shared.get("disk_model", "")).strip()
    storage_group.add(
        _summary_row(
            _("Target Disk", lang),
            f"{disk_path_val} · {disk_size_val}",
            subtitle_text=disk_model_val if disk_model_val and disk_model_val != "?" else "",
        )
    )
    mode_val = (
        _("Install alongside", lang)
        if guided_mode
        else _("Install alongside Windows", lang)
        if alongside_windows_mode
        else _("Advanced manual GPT", lang)
        if manual_mode
        else _("Erase every partition and all data on the selected disk.", lang)
    )
    storage_group.add(_summary_row(_("Storage mode", lang), mode_val))
    fs_display = filesystem.upper() if filesystem == "ext4" else filesystem.title()
    if filesystem == "btrfs":
        selected_compression = BtrfsCompression(shared.get("btrfs_compression", "balanced"))
        compression_title = next(
            title for preset, title, _description in BTRFS_COMPRESSION_CHOICES
            if preset is selected_compression
        )
        storage_group.add(
            _summary_row(
                _("Filesystem", lang),
                fs_display,
                subtitle_text=f"{_('Btrfs file compression', lang)}: {_(compression_title, lang)}",
            )
        )
    else:
        storage_group.add(_summary_row(_("Filesystem", lang), fs_display))
    if selected_swap_size_mib is not None:
        swap_text = (
            _("0 GiB · ZRAM only", lang)
            if selected_swap_size_mib == 0
            else f"{selected_swap_size_mib // 1024} GiB"
        )
        storage_group.add(_summary_row(_("Swap", lang), swap_text))
    if shared.get("has_pro_entitlement") and not guided_mode:
        storage_group.add(
            _summary_row(
                _("Emergency recovery environment", lang),
                _("enabled", lang) if include_recovery else _("disabled", lang),
            )
        )
    if disk_encrypted:
        enc_notes = [_("Emergency recovery key saved", lang)]
        if selected_swap_size_mib:
            enc_notes.append(
                _("Disk swap is unencrypted", lang)
                if shared.get("swap_encryption") == "plain"
                else _("Disk swap is encrypted; hibernation is unavailable", lang)
            )
        storage_group.add(
            _summary_row(
                _("Disk encryption", lang),
                "LUKS2",
                subtitle_text=" · ".join(enc_notes),
            )
        )

    # Collapsible technical & partition details (keeps first screen calm & readable)
    tech_expander = Adw.ExpanderRow(
        title=escape(_("Technical & partition details", lang)),
        subtitle=escape(platform_text),
    )
    tech_body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    tech_body.add_css_class("summary-tech-body")
    tech_label = Gtk.Label(
        wrap=True,
        wrap_mode=Pango.WrapMode.WORD_CHAR,
        xalign=0,
        selectable=True,
    )
    tech_label.add_css_class("summary-tech-line")

    def _build_tech_markup(current_storage_lines: list[str]) -> str:
        tech_lines = [
            f"<b>{_('Platform', lang)}:</b> {escape(platform_text)}",
            f"<b>{_('Secure Boot enrollment', lang)}:</b> "
            + (
                _(
                    "create a machine-local MOK; enroll after reboot with "
                    "password 123456",
                    lang,
                )
                if secure_boot_enabled
                else _("not required", lang)
            ),
            f"<b>{_('Stable disk identity', lang)}:</b> {escape(shared.get('disk_stable_id', '?'))}",
            f"<b>{_('Subvolumes', lang)}:</b> {escape(storage_detail)}",
            *current_storage_lines,
        ]
        if authorization is not None and (guided_mode or manual_mode):
            preview = guided_preview if guided_mode else manual_preview
            esp = None
            if isinstance(preview, (GuidedStoragePreview, ManualStoragePreview)):
                esp = next(
                    (p for p in preview.disk.partitions if p.identity.partuuid == authorization.partuuid),
                    None,
                )
            if esp is not None:
                tech_lines.append(
                    escape(
                        _(
                            "Will replace EFI/AnduinOS on {path}. Old boot files will be backed up; "
                            "the previous AnduinOS boot entry may no longer start the old system.",
                            lang,
                        ).format(path=esp.identity.path)
                    )
                )
        return "\n\n".join(tech_lines)

    tech_label.set_markup(_build_tech_markup(storage_lines))
    tech_body.append(tech_label)
    tech_expander.add_row(tech_body)
    storage_group.add(tech_expander)
    summary_box.append(storage_group)

    # ── Group 3: Account & Region ────────────────────────────────────────
    account_group = Adw.PreferencesGroup(title=escape(_("Account & Region", lang)))
    account_group.add(
        _summary_row(
            _("User", lang),
            f"{shared.get('full_name', '?')} ({shared.get('username', '?')})",
        )
    )
    account_group.add(
        _summary_row(_("Computer Name", lang), str(shared.get("hostname", "?")))
    )
    account_group.add(
        _summary_row(_("Timezone", lang), str(shared.get("timezone", "?")))
    )
    account_group.add(
        _summary_row(
            _("Account security", lang),
            (
                _("automatic desktop login (password required to unlock)", lang)
                if shared.get("automatic_login", False)
                else _("password required for login", lang)
            )
            + (
                _("; sudo does not require a password", lang)
                if shared.get("sudo_without_password", False)
                else _("; sudo requires the account password", lang)
            ),
        )
    )
    account_group.add(
        _summary_row(
            _("Automatic desktop login", lang),
            _("enabled", lang) if shared.get("automatic_login", False) else _("disabled", lang),
        )
    )
    account_group.add(
        _summary_row(
            _("SSH password login", lang),
            _("enabled", lang) if shared.get("ssh_password_login", False) else _("disabled", lang),
        )
    )
    summary_box.append(account_group)

    swap_warning_for_install = None
    if swap_sizing is not None and selected_swap_size_mib is not None:
        swap_warning_for_install = _swap_assessment(
            swap_sizing,
            selected_swap_size_mib,
            lang,
        )[3]

        # Guided storage is retained for compatibility with unfinished flows.
        # Automatic erase modes configure Swap on the disk-layout page instead.
        if guided_mode:
            def _guided_swap_changed(swap_size_mib):
                nonlocal guided_preview
                nonlocal storage_lines
                nonlocal swap_warning_for_install
                shared["swap_size_mib"] = swap_size_mib
                swap_warning_for_install = _swap_assessment(
                    swap_sizing,
                    swap_size_mib,
                    lang,
                )[3]
                workflow = shared.get("_guided_storage_workflow_model")
                if isinstance(workflow, StorageWorkflow) and isinstance(
                    guided_preview, GuidedStoragePreview
                ):
                    guided_preview = build_guided_storage_preview(
                        workflow,
                        guided_preview.selection,
                        swap_size_mib=swap_size_mib,
                    )
                    shared["guided_storage_preview_model"] = guided_preview
                    storage_lines = _guided_storage_lines(guided_preview)
                    tech_label.set_markup(_build_tech_markup(storage_lines))

            summary_box.append(
                _swap_control(
                    swap_sizing,
                    selected_swap_size_mib,
                    lang,
                    _guided_swap_changed,
                    standalone=True,
                )
            )
    summary_scroll = _scrolled_window(
        inset=True,
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vexpand=True,
    )
    summary_scroll.set_child(clamp_content(summary_box, 760))
    content.append(summary_scroll)

    if _uses_external_drive_mode(shared):
        portable_boot = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=14,
            margin_start=48,
            margin_end=48,
            margin_top=12,
        )
        portable_boot.add_css_class("installer-success-card")
        portable_boot.append(icon_picture("flashing-disk", 42))
        portable_boot.append(
            Gtk.Label(
                label=_(
                    "External drive mode — AnduinOS will add a portable "
                    "UEFI boot path so this drive can boot on another UEFI "
                    "computer without an existing AnduinOS firmware boot "
                    "entry.",
                    lang,
                ),
                wrap=True,
                xalign=0,
                hexpand=True,
            )
        )
        content.append(portable_boot)

    # Warning
    warning_text = (
        _(
            "⚠ Only the selected unallocated space will be partitioned and "
            "formatted. Existing partitions are preserved and will not be "
            "resized, but EFI/AnduinOS files and the AnduinOS firmware boot "
            "entry may change.",
            lang,
        )
        if guided_mode
        else _(
            "⚠ Any selected Windows resize will shrink that partition while "
            "preserving your Windows files, and new AnduinOS partitions will "
            "be formatted. Back up important data first; these partitioning "
            "operations cannot be undone.",
            lang,
        )
        if alongside_windows_mode
        else _(
            "⚠ Listed NTFS/ext4 resizes will move filesystem data and partition "
            "boundaries. Listed partitions will be deleted and every listed "
            "new partition will be formatted. Back up important data first; "
            "these partitioning operations cannot be undone.",
            lang,
        )
        if manual_mode
        else _(
            "⚠ This will erase ALL data on the selected disk. "
            "This action cannot be undone.",
            lang,
        )
    )
    warn = Gtk.Label(label=warning_text, wrap=True)
    warn.add_css_class("warning")
    warn.add_css_class(
        "installer-warning-card"
        if guided_mode or manual_mode
        else "installer-danger-card"
    )
    warn.set_halign(Gtk.Align.CENTER)
    warn.set_margin_top(24)
    content.append(warn)

    recheck = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=8,
        margin_start=48,
        margin_end=48,
        margin_top=12,
    )
    recheck_label = Gtk.Label(
        label=_("Rechecking target disk…", lang),
        halign=Gtk.Align.CENTER,
    )
    recheck_progress = Gtk.ProgressBar()
    recheck_progress.add_css_class("installer-progress")
    recheck.append(recheck_label)
    recheck.append(recheck_progress)
    recheck.set_visible(False)
    content.append(recheck)

    install_button = None
    recheck_requests = LatestBackgroundRequest(GLib.idle_add)
    recheck_pulse = ProgressPulse(
        recheck_progress, GLib.timeout_add, GLib.source_remove
    )

    def _finish_recheck():
        recheck_pulse.stop()
        recheck.set_visible(False)

    def _show_plan_failure(error, *, probe_failed=False):
        _finish_recheck()
        assert install_button is not None
        install_button.set_sensitive(True)
        failure = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_("Cannot create installation plan", lang),
            body=(
                _(
                    "Storage devices could not be loaded: {error}", lang
                ).format(error=error)
                if probe_failed
                else str(error)
            ),
        )
        failure.add_response("ok", _("OK", lang))
        failure.present()

    def _apply_recheck(result, error):
        if error is not None:
            _show_plan_failure(error, probe_failed=True)
            return
        inventory, current_platform = result
        try:
            plan = create_install_plan(
                shared,
                inventory=inventory,
                platform=current_platform,
                clear_passwords=False,
            )
        except Exception as plan_error:
            _show_plan_failure(plan_error)
            return
        _finish_recheck()
        _show_install_confirmation(plan)

    def _start_recheck():
        if not development_mode:
            from installer_core.preflight import (
                PreflightError, require_rescue_center_closed,
            )
            try:
                require_rescue_center_closed()
            except PreflightError:
                assert install_button is not None
                install_button.set_sensitive(True)
                failure = Adw.MessageDialog(
                    transient_for=nav_view.get_root(),
                    heading=_("Close Rescue Center before installing", lang),
                    body=_("Please close Rescue Center normally, including its emergency terminal, "
                           "and wait for disk cleanup before installing.", lang),
                )
                failure.add_response("ok", _("OK", lang))
                failure.present()
                return
        recheck.set_visible(True)
        recheck_pulse.start()

        def _probe_target():
            return _probe_install_target(
                development_mode=development_mode
            )

        recheck_requests.start(_probe_target, _apply_recheck)

    def _show_install_confirmation(plan):
        assert install_button is not None
        disk = plan.storage.disk.path
        stable_id = plan.storage.disk.stable_id
        has_resizes = bool(plan.storage.graph and plan.storage.graph.partition_resizes)
        if development_mode:
            confirmation_heading = N_("Validate this installation plan?")
            confirmation_action = N_("Validate Plan (No Installation)")
        elif guided_mode:
            confirmation_heading = N_("Install in the selected free space?")
            confirmation_action = N_("Install Alongside")
        elif alongside_windows_mode:
            confirmation_heading = N_("Install alongside Windows?")
            confirmation_action = N_("Install Alongside Windows")
        elif manual_mode:
            confirmation_heading = N_("Apply this manual disk layout?")
            confirmation_action = N_("Apply Layout and Install")
        else:
            confirmation_heading = N_("Erase the entire selected disk?")
            confirmation_action = N_("Erase Disk and Install")
        dialog = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_(confirmation_heading, lang),
            body=(
                (
                    _(
                        "Development mode will simulate installation to "
                        "{disk}. No disk data will be changed.\n\n",
                        lang,
                    ).format(disk=disk)
                    if development_mode
                    else _(
                        "AnduinOS will use only the selected unallocated "
                        "space on {disk}. Existing partitions will be "
                        "preserved.\n\n",
                        lang,
                    ).format(disk=disk)
                    if guided_mode
                    else (
                        _(
                            "AnduinOS will shrink the selected Windows "
                            "partition on {disk} and install into the "
                            "reclaimed space. Your Windows files will be "
                            "preserved.\n\n",
                            lang,
                        ).format(disk=disk)
                        if has_resizes
                        else _(
                            "AnduinOS will install into unallocated space "
                            "on {disk}. Your Windows partitions and files "
                            "will be preserved.\n\n",
                            lang,
                        ).format(disk=disk)
                    )
                    if alongside_windows_mode
                    else _(
                        "AnduinOS will apply only the reviewed manual changes "
                        "to {disk}.\n\n",
                        lang,
                    ).format(disk=disk)
                    if manual_mode
                    else _(
                        "All partitions and data on {disk} will be "
                        "destroyed.\n\n",
                        lang,
                    ).format(disk=disk)
                )
                + _("Stable identity: {stable_id}\n\n", lang).format(
                    stable_id=stable_id
                )
                + f"{_('Computer Name', lang)}: "
                + f"{plan.identity.hostname}\n\n"
                + (
                    _("The privileged executor is disabled.", lang)
                    if development_mode
                    else _(
                        "Existing partitions will be preserved. New AnduinOS "
                        "partitions will be created only in the selected "
                        "unallocated extent; EFI vendor files and the AnduinOS "
                        "firmware boot entry may be updated.",
                        lang,
                    )
                    if guided_mode
                    else _(
                        "Existing Windows files will be preserved. New AnduinOS "
                        "partitions will be created only in the allocated "
                        "space; EFI/BOOT is not overwritten.",
                        lang,
                    )
                    if alongside_windows_mode
                    else _(
                        "Only the explicitly listed partitions will be "
                        "resized, deleted, or formatted. Uninvolved partitions "
                        "remain unchanged; EFI/BOOT is not overwritten.",
                        lang,
                    )
                    if manual_mode
                    else _(
                        "The selected Erase Disk mode does not preserve "
                        "other operating systems.",
                        lang,
                    )
                )
            ),
        )
        dialog.add_response("cancel", _("Back", lang))
        dialog.add_response("confirm", _(confirmation_action, lang))
        if not development_mode:
            dialog.set_response_appearance(
                "confirm", Adw.ResponseAppearance.DESTRUCTIVE
            )
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def _confirmed(_dialog, response):
            if response != "confirm":
                install_button.set_sensitive(True)
                return
            credentials = prepare_encryption_credentials(shared)
            clear_plaintext_passwords(shared)
            shared["installation_running"] = True
            nav_view.push(build_progress_page(plan, shared, nav_view, encryption_credentials=credentials))

        dialog.connect("response", _confirmed)
        dialog.present()

    def on_install():
        if platform_error or shared.get("installation_running"):
            return
        assert install_button is not None
        install_button.set_sensitive(False)
        if swap_warning_for_install is None:
            _start_recheck()
            return
        warning = Adw.MessageDialog(
            transient_for=nav_view.get_root(),
            heading=_("Review your custom Swap size", lang),
            body=(
                f"{swap_warning_for_install}\n\n"
                + _("ZRAM will remain enabled regardless of this choice.", lang)
            ),
        )
        warning.add_response("back", _("Back", lang))
        warning.add_response("continue", _("Continue", lang))
        warning.set_response_appearance(
            "continue", Adw.ResponseAppearance.SUGGESTED
        )
        warning.set_default_response("back")
        warning.set_close_response("back")

        def _warning_response(_dialog, response):
            if response == "continue":
                _start_recheck()
            else:
                install_button.set_sensitive(True)

        warning.connect("response", _warning_response)
        warning.present()

    def on_back():
        nav_view.pop()

    nav = _nav_box(
        lang,
        on_back=on_back,
        on_next=on_install,
        next_label=(
            _("Install Alongside", lang)
            if guided_mode
            else _("Install Alongside Windows", lang)
            if alongside_windows_mode
            else _("Apply Layout and Install", lang)
            if manual_mode
            else _("Install", lang)
        ),
        next_destructive=not development_mode,
        stage=3,
        shared=shared,
        page_tag="summary",
    )
    install_button = nav.next_button
    install_button.set_sensitive(not bool(platform_error))
    content.append(nav)
    _set_page_content(page, content)

    def _page_unmapped(_widget):
        recheck_requests.invalidate()
        recheck_pulse.stop()
        recheck.set_visible(False)

    page.connect("map", lambda _widget: recheck_requests.activate())
    page.connect("unmap", _page_unmapped)
    return page


# ── page 10: Progress / Installation ─────────────────────────────────────

def incomplete_feature_steps(outcomes):
    """Report missing features, not a transient probe that later recovered."""
    features = {
        "install-language-packs", "install-input-method",
        "install-multimedia-codecs", "install-intel-media", "install-pro-packages",
        "refresh-package-indexes",
        "upgrade-system", "ensure-snapshots-manager",
        "create-factory-snapshot", "deploy-recovery-environment",
        "install-third-party-drivers",
    }
    return tuple(
        step for step, status in outcomes.items()
        if step in features and status in ("warning", "failed")
    )


def ordered_progress_steps(plan: InstallPlan, step_titles, *, execution_policy=None):
    """Return localized progress rows in canonical executor order."""

    if execution_policy is not None:
        pipeline = describe_installation_pipeline(plan, execution_policy=execution_policy)
    else:
        pipeline = describe_installation_pipeline(plan)
    missing_titles = tuple(
        step_id for step_id, _weight in pipeline if step_id not in step_titles
    )
    if missing_titles:
        raise RuntimeError(
            "Missing progress titles for canonical pipeline steps: "
            + ", ".join(missing_titles)
        )
    return tuple(
        (step_id, step_titles[step_id]) for step_id, _weight in pipeline
    )


def build_progress_page(plan: InstallPlan, shared, nav_view, *, encryption_credentials=None):
    lang = shared.get("lang", DEFAULT_LANGUAGE)
    page = Adw.NavigationPage(title=_("Installing AnduinOS", lang))
    page.set_tag("progress")

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    output_toggle = Gtk.ToggleButton(
        label=_("Output", lang), valign=Gtk.Align.CENTER,
    )

    selected_methods = tuple(
        method
        for method_id in plan.regional.input_methods
        if (method := input_method(method_id)) is not None
    )
    input_method_title = _("Install input method", lang)
    if selected_methods:
        input_method_title += " · " + ", ".join(
            method.display_name for method in selected_methods
        )
    step_titles = {
        "detect-boot-environment": _(
            "Detect firmware and Secure Boot", lang
        ),
        "detect-network-connectivity": _(
            "Detect Internet connectivity", lang
        ),
        "recheck-network-connectivity": _(
            "Detect Internet connectivity", lang
        ),
        "verify-target-disk": _("Verify target disk isolation", lang),
        "check-installation-media": _("Check installation media", lang),
        "prepare-storage": _("Prepare installation disk", lang),
        "mount-target": _("Mount target filesystems", lang),
        "copy-system": _("Copy AnduinOS system", lang),
        "migrate-wifi-connection": _(
            "Preserve connected Wi-Fi network", lang
        ),
        "configure-storage": _("Configure storage and swap", lang),
        "enter-chroot": _("Prepare target environment", lang),
        "remove-live-packages": _("Remove live-session components", lang),
        "configure-keyboard-layout": _(
            "Configure physical keyboard layout", lang
        ),
        "install-input-method": input_method_title,
        "install-multimedia-codecs": _(
            "Install extended multimedia format support", lang
        ),
        "install-intel-media": _("Install Intel video acceleration", lang),
        "configure-system": _(
            "Configure account, region, timezone, and machine identity", lang
        ),
        "configure-gamemode": _("Configure Game Mode", lang),
        "activate-pro-license": _(
            "Activate AnduinOS online", lang
        ),
        "install-pro-packages": _(
            "Install AnduinOS Pro packages", lang
        ),
        "select-fastest-apt-mirror": _(
            "Select fastest package mirror", lang
        ),
        "switch-china-sources": _("Switch to mainland China software sources", lang),
        "prepare-secure-boot": _("Prepare Secure Boot", lang),
        "install-language-packs": _(
            "Ensure required language packs are installed", lang
        ),
        "refresh-package-indexes": _("Refresh package indexes", lang),
        "upgrade-system": _("Install system updates", lang),
        "ensure-snapshots-manager": _(
            "Ensure Disk Snapshots Manager is available", lang
        ),
        "create-factory-snapshot": _(
            "Create initial system recovery point", lang
        ),
        "install-third-party-drivers": _("Install hardware drivers", lang),
        "provision-remote-access": _("Configure Secure Shell", lang),
        "verify-dkms-signatures": _(
            "Verify kernel module signatures", lang
        ),
        "prepare-display-compatibility": _(
            "Prepare display compatibility mode", lang
        ),
        "install-bootloader": _("Install bootloader", lang),
        "create-fallback-boot-chain": _("Create fallback boot chain", lang),
        "deploy-recovery-environment": _("Deploy recovery environment", lang),
        "enroll-secure-boot": _("Schedule MOK enrollment", lang),
        "check-other-disk-systems": _(
            "Check for Windows installations", lang
        ),
        "check-linux-systems": _("Check for other Linux installations", lang),
        "leave-chroot": _("Finalize target environment", lang),
        "unmount-target": _("Unmount installed system", lang),
    }
    step_rows = {}
    step_list = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=3,
        margin_top=12,
        margin_bottom=12,
        margin_start=12,
        margin_end=12,
    )
    from installer_core.validation import ExecutionPolicy
    _exec_policy = (
        ExecutionPolicy.PRO
        if shared.get("has_pro_entitlement")
        else ExecutionPolicy.RELEASE
    )
    for step_id, title in ordered_progress_steps(
        plan, step_titles, execution_policy=_exec_policy
    ):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        light = Gtk.Label(label="○", width_chars=2)
        light.add_css_class("step-light")
        light.add_css_class("step-pending")
        label = Gtk.Label(label=title, halign=Gtk.Align.START, hexpand=True)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        row.set_tooltip_text(title)
        row.append(light)
        row.append(label)
        step_list.append(row)
        step_rows[step_id] = (row, light, label)

    left_title = Gtk.Label(
        label=_("Installation Steps", lang),
        halign=Gtk.Align.START,
        margin_top=12,
        margin_start=12,
    )
    left_title.add_css_class("heading")
    left_scroll = _scrolled_window(
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vexpand=True,
        min_content_width=285,
    )
    left_scroll.set_child(step_list)
    left_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    left_box.append(left_title)
    left_box.append(left_scroll)
    left_frame = Gtk.Frame()
    left_frame.set_child(left_box)
    left_frame.add_css_class("progress-card")

    # Log view
    log_buf = Gtk.TextBuffer()
    log_view = Gtk.TextView(buffer=log_buf, editable=False, monospace=True,
                            left_margin=12, right_margin=12,
                            top_margin=12, bottom_margin=12,
                            hexpand=True, vexpand=True)
    log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    log_scroll = _scrolled_window(
        hscrollbar_policy=Gtk.PolicyType.NEVER,
        vexpand=True,
    )
    log_scroll.set_child(log_view)
    log_scroll.add_css_class("installer-log-scroll")
    output_notice = Gtk.Label(
        visible=False,
        wrap=True,
        xalign=0,
        margin_start=12,
        margin_end=12,
        margin_top=8,
        margin_bottom=8,
    )
    output_notice.add_css_class("error")
    copy_log_button = Gtk.Button(label=_("Copy Log", lang))
    copy_log_button.connect(
        "clicked", lambda _button: _copy_log(log_buf, content)
    )
    save_log_button = Gtk.Button(label=_("Save Log", lang))
    save_log_button.connect(
        "clicked", lambda button: _save_log(log_buf, button, lang)
    )
    output_actions = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=8,
        halign=Gtk.Align.END,
        margin_end=12,
        margin_top=8,
    )
    output_actions.append(copy_log_button)
    output_actions.append(save_log_button)
    output_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    output_box.append(output_actions)
    output_box.append(output_notice)
    output_box.append(log_scroll)

    _plan_encrypted = (
        getattr(getattr(plan, "storage", None), "encryption", None)
        is EncryptionMode.LUKS2
    )
    _plan_recovery = bool(
        plan.recovery_enabled()
        if hasattr(plan, "recovery_enabled")
        else False
    )
    slides = load_slides(
        lang,
        include_pro=bool(shared.get("has_pro_entitlement")),
        include_encryption=_plan_encrypted,
        include_recovery=_plan_recovery,
    )
    slide_stack = Gtk.Stack(
        transition_type=Gtk.StackTransitionType.CROSSFADE,
        transition_duration=500,
        vexpand=True,
    )
    for slide in slides:
        slide_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        slide_box.add_css_class("legacy-slide")
        wide = slide.key in {"welcome", "support"}
        if wide:
            slide_box.add_css_class("legacy-slide-wide")
        title = Gtk.Label(
            label=slide.title,
            wrap=True,
            xalign=0,
        )
        title.add_css_class("legacy-slide-title")
        stage = Gtk.Overlay(vexpand=True)
        background = Gtk.Picture.new_for_filename(str(
            slide.image if wide else slideshow_root() / "background.png"))
        background.set_content_fit(Gtk.ContentFit.COVER)
        background.set_can_shrink(True)
        stage.set_child(background)
        overlay_content = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=0,
            vexpand=True,
        )
        overlay_content.add_css_class("slide-overlay-scrim")
        overlay_content.append(title)
        columns = Gtk.Box(
            spacing=24,
            margin_start=44,
            margin_end=44,
            margin_top=12,
            margin_bottom=32,
            vexpand=True,
        )
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for paragraph in slide.paragraphs_markup:
            body = Gtk.Label(label=paragraph, use_markup=True, wrap=True, xalign=0,
                             wrap_mode=Pango.WrapMode.WORD_CHAR)
            body.add_css_class("legacy-slide-paragraph")
            text.append(body)
        text_scroll = _scrolled_window(hscrollbar_policy=Gtk.PolicyType.NEVER)
        text_scroll.set_size_request(380 if wide else 270, -1)
        text_scroll.set_child(text)
        columns.append(text_scroll)
        picture = Gtk.Picture.new_for_filename(str(slide.image))
        picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        picture.set_can_shrink(True)
        picture.set_hexpand(True)
        picture.set_valign(Gtk.Align.START)
        picture.add_css_class("legacy-slide-picture")
        if not wide:
            columns.append(picture)
        else:
            columns.append(Gtk.Box(hexpand=True))
        overlay_content.append(columns)
        stage.add_overlay(overlay_content)
        stage.set_measure_overlay(overlay_content, False)
        slide_box.append(stage)
        slide_stack.add_named(slide_box, slide.key)

    slide_position = {"value": 0}

    def _show_slide(position):
        position %= len(slides)
        slide_position["value"] = position
        slide_stack.set_visible_child_name(slides[position].key)

    slide_timer = {"id": None}

    def _schedule_slide_timer(seconds):
        if slide_timer["id"]:
            GLib.source_remove(slide_timer["id"])
        slide_timer["id"] = GLib.timeout_add_seconds(seconds, _advance_slide)

    def _manual_show_slide(position):
        _show_slide(position)
        # Give the reader extra breathing room after manually flipping a slide.
        _schedule_slide_timer(20)

    previous = Gtk.Button.new_from_icon_name("go-previous-symbolic")
    previous.set_tooltip_text(_("Previous slide", lang))
    previous.connect(
        "clicked",
        lambda _button: _manual_show_slide(slide_position["value"] - 1),
    )
    following = Gtk.Button.new_from_icon_name("go-next-symbolic")
    following.set_tooltip_text(_("Next slide", lang))
    following.connect(
        "clicked",
        lambda _button: _manual_show_slide(slide_position["value"] + 1),
    )
    slideshow_box = Gtk.Overlay(vexpand=True)
    slideshow_box.set_child(slide_stack)
    for button, alignment in ((previous, Gtk.Align.START), (following, Gtk.Align.END)):
        button.set_halign(alignment)
        button.set_valign(Gtk.Align.CENTER)
        button.add_css_class("legacy-slide-arrow")
        slideshow_box.add_overlay(button)
    _show_slide(0)

    def _advance_slide():
        slide_timer["id"] = None
        if not output_toggle.get_active():
            _show_slide(slide_position["value"] + 1)
        _schedule_slide_timer(9)
        return False

    _schedule_slide_timer(9)

    result_box = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=14,
        valign=Gtk.Align.CENTER,
        halign=Gtk.Align.CENTER,
        vexpand=True,
        margin_start=32,
        margin_end=32,
        margin_top=16,
        margin_bottom=16,
    )
    result_box.add_css_class("installer-card")
    result_box.add_css_class("complete-result-card")

    result_hero = Gtk.Overlay(halign=Gtk.Align.CENTER)
    result_hero.add_css_class("complete-hero")
    result_logo = fixed_icon("anduinos-logo", 60)
    result_hero.set_child(result_logo)
    result_badge = Gtk.Box(
        halign=Gtk.Align.END,
        valign=Gtk.Align.END,
    )
    result_badge.add_css_class("complete-status-badge")
    result_icon = Gtk.Image.new_from_icon_name("object-select-symbolic")
    result_icon.set_pixel_size(14)
    result_badge.append(result_icon)
    result_hero.add_overlay(result_badge)

    result_label = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER)
    result_label.add_css_class("title-1")
    result_sub = Gtk.Label(
        wrap=True,
        justify=Gtk.Justification.CENTER,
        max_width_chars=64,
    )
    result_sub.add_css_class("dim-label")

    result_meta = Gtk.Box(
        orientation=Gtk.Orientation.HORIZONTAL,
        spacing=8,
        halign=Gtk.Align.CENTER,
        visible=False,
    )
    result_meta.add_css_class("complete-meta-strip")

    def _add_meta_pill(icon_name: str, text: str) -> None:
        pill = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=6,
            valign=Gtk.Align.CENTER,
        )
        pill.add_css_class("complete-meta-pill")
        ic = Gtk.Image.new_from_icon_name(icon_name)
        ic.set_pixel_size(14)
        lbl = Gtk.Label(label=text)
        lbl.add_css_class("numeric")
        pill.append(ic)
        pill.append(lbl)
        result_meta.append(pill)

    disk_summary = str(shared.get("disk") or "").strip()
    if not disk_summary:
        plan_target = getattr(getattr(plan, "storage", None), "target_disk", None)
        if plan_target:
            disk_summary = str(plan_target)
    fs_raw = str(shared.get("filesystem") or "").strip()
    if not fs_raw:
        plan_fs = getattr(getattr(plan, "storage", None), "filesystem", None)
        if plan_fs is not None:
            fs_raw = getattr(plan_fs, "value", str(plan_fs))
    if disk_summary or fs_raw:
        fs_nice = (
            fs_raw.upper()
            if fs_raw.lower() == "ext4"
            else fs_raw.title()
            if fs_raw
            else ""
        )
        disk_text = " · ".join(p for p in (disk_summary, fs_nice) if p)
        _add_meta_pill("drive-harddisk-symbolic", disk_text)

    is_encrypted = bool(shared.get("disk_password")) or (
        getattr(getattr(plan, "storage", None), "encryption", None)
        is EncryptionMode.LUKS2
    )
    if is_encrypted:
        _add_meta_pill("changes-prevent-symbolic", "LUKS2")

    firmware_obj = getattr(getattr(plan, "platform", None), "firmware", None)
    if firmware_obj is not None:
        fw_text = getattr(firmware_obj, "value", str(firmware_obj)).upper()
        if plan.platform.secure_boot is SecureBoot.ENABLED:
            fw_text = f"{fw_text} · MOK"
        _add_meta_pill("security-high-symbolic", fw_text)

    result_meta.set_visible(result_meta.get_first_child() is not None)

    secure_boot_notice = Gtk.Label(
        label=_("After restart, MOKManager will open. Choose Enroll MOK → Continue → Yes, then enter password 123456.", lang),
        visible=False,
        wrap=True,
        justify=Gtk.Justification.CENTER,
        max_width_chars=64,
    )
    secure_boot_notice.add_css_class("warning")
    enrollment_tutorial = EnrollmentTutorial(secure_boot_notice.get_label(), scrollable=True)
    enrollment_tutorial.set_visible(False)
    enrollment_frame = Adw.Clamp(maximum_size=560, tightening_threshold=420)
    enrollment_frame.set_child(enrollment_tutorial)
    enrollment_frame.set_visible(False)
    reboot_label = (
        N_("Restart and Enroll Secure Boot Key")
        if plan.platform.secure_boot is SecureBoot.ENABLED
        else N_("Reboot Now")
    )
    reboot_btn = _nav_btn(
        reboot_label,
        lang,
        lambda: _do_reboot(),
        css_classes=["suggested-action", "pill"],
    )
    reboot_btn.set_child(Gtk.Label(
        label=_(reboot_label, lang),
        wrap=True,
        wrap_mode=Pango.WrapMode.WORD_CHAR,
        justify=Gtk.Justification.CENTER,
    ))
    reboot_btn.set_halign(Gtk.Align.CENTER)
    reboot_btn.set_margin_top(6)
    reboot_btn.set_visible(False)
    result_box.append(result_hero)
    result_box.append(result_label)
    result_box.append(result_sub)
    result_box.append(result_meta)
    result_box.append(secure_boot_notice)
    result_box.append(enrollment_frame)
    result_box.append(reboot_btn)
    result_clamp = Adw.Clamp(maximum_size=640, tightening_threshold=480)
    result_clamp.set_child(result_box)
    result_scroll = _scrolled_window(
        vexpand=True,
        hscrollbar_policy=Gtk.PolicyType.NEVER,
    )
    result_scroll.set_child(result_clamp)

    mode_stack = Gtk.Stack(
        transition_type=Gtk.StackTransitionType.CROSSFADE,
        transition_duration=250,
        vexpand=True,
    )
    presentation_stack = Gtk.Stack(vexpand=True)
    presentation_stack.add_named(slideshow_box, "slides")
    presentation_stack.add_named(result_scroll, "result")
    presentation_stack.set_visible_child_name("slides")
    mode_stack.add_named(presentation_stack, "discover")
    output_frame = Gtk.Frame()
    output_frame.set_child(output_box)
    output_frame.add_css_class("progress-card")

    workspace = Gtk.Paned(
        orientation=Gtk.Orientation.HORIZONTAL,
        position=330,
        wide_handle=True,
        vexpand=True,
        margin_start=12,
        margin_end=12,
        margin_top=6,
    )
    workspace.set_start_child(left_frame)
    workspace.set_end_child(output_frame)
    workspace.set_resize_start_child(False)
    workspace.set_shrink_start_child(False)
    mode_stack.add_named(workspace, "output")
    mode_stack.set_visible_child_name("discover")
    output_toggle.connect("toggled", lambda button: mode_stack.set_visible_child_name(
        "output" if button.get_active() else "discover"))
    content.append(mode_stack)

    progress_status = Gtk.Label(
        label=_("Preparing installation…", lang),
        xalign=0,
        hexpand=True,
        wrap=True,
        wrap_mode=Pango.WrapMode.WORD_CHAR,
    )
    progress_status.set_tooltip_text(_("Please do not turn off your computer", lang))
    status_row = Gtk.Box(
        spacing=16, margin_start=48, margin_end=48, margin_top=8,
    )
    status_row.append(progress_status)
    status_row.append(output_toggle)
    progress = Gtk.ProgressBar(
        margin_start=48,
        margin_end=48,
        margin_top=6,
        margin_bottom=12,
    )
    progress.set_show_text(True)
    progress.add_css_class("installer-progress")
    content.append(status_row)
    content.append(progress)
    china_warning = Gtk.Label(label=_(
        "Some Chinese software sources could not be configured. "
        "Installation will continue with the available sources.", lang),
        wrap=True, xalign=0, margin_start=48, margin_end=48, visible=False)
    china_warning.add_css_class("caption")
    china_warning.add_css_class("warning")
    content.append(china_warning)

    # Log callback (thread-safe via GLib.idle_add)
    def log(msg: str):
        def _append():
            end = log_buf.get_end_iter()
            log_buf.insert(end, msg + "\n")
            # Auto-scroll
            mark = log_buf.get_insert()
            log_view.scroll_to_mark(mark, 0.0, False, 0, 0)
            return False
        GLib.idle_add(_append)

    def on_done(success: bool, error: str = ""):
        def _done():
            shared["installation_running"] = False
            timer_id = slide_timer.pop("id", 0)
            if timer_id:
                GLib.source_remove(timer_id)
            if success:
                progress.set_fraction(1.0)
                progress.set_text("100%")
                progress_status.set_label(_("Installation complete", lang))
                result_icon.set_from_icon_name("object-select-symbolic")
                result_badge.remove_css_class("complete-status-badge-warning")
                if shared.get("development_mode"):
                    result_label.set_label(
                        _("Development simulation completed", lang)
                    )
                    detail = _(
                        "The installation plan is valid. No disk, filesystem, "
                        "bootloader, Secure Boot state, or installed system "
                        "was changed.",
                        lang,
                    )
                    if plan.platform.secure_boot is SecureBoot.ENABLED:
                        detail += _(
                            "\n\nA real installation will create a machine-local "
                            "MOK. After reboot, choose Enroll MOK → Continue → "
                            "Yes in MOKManager and enter password 123456.",
                            lang,
                        )
                    result_sub.set_label(detail)
                else:
                    result_label.set_label(_("Installation Complete", lang))
                    result_sub.set_label(_("Remove the installation media and restart your computer", lang))
                incomplete = incomplete_feature_steps(step_outcomes)
                if incomplete and not shared.get("development_mode"):
                    heading = _(
                        "System installed, but some features could not be completed",
                        lang,
                    )
                    progress_status.set_label(heading)
                    result_label.set_label(heading)
                    result_icon.set_from_icon_name("dialog-warning-symbolic")
                    result_badge.add_css_class("complete-status-badge-warning")
                    result_sub.set_label(
                        "\n".join("• " + step_titles[step] for step in incomplete)
                        + "\n\n" + result_sub.get_label()
                    )
                secure_boot_notice.set_visible(
                    plan.platform.secure_boot is SecureBoot.ENABLED
                    and not shared.get("development_mode")
                )
                enrollment_tutorial.set_visible(secure_boot_notice.get_visible())
                enrollment_frame.set_visible(secure_boot_notice.get_visible())
                if secure_boot_notice.get_visible():
                    result_box.set_valign(Gtk.Align.START)
                    result_box.set_spacing(8)
                    result_box.add_css_class("complete-result-card-compact")
                    result_logo.set_pixel_size(40)
                reboot_btn.set_visible(True)
                reboot_btn.set_sensitive(not shared.get("development_mode"))
                if shared.get("development_mode"):
                    reboot_btn.set_tooltip_text(
                        _(
                            "Restart is disabled in development protection "
                            "mode",
                            lang,
                        )
                    )
                presentation_stack.set_visible_child_name("result")
                output_toggle.set_active(False)
            else:
                progress_status.set_label(_("Installation failed", lang))
                from installer_core.preflight import RESCUE_RUNNING_MESSAGE
                display_error = (
                    _("Please close Rescue Center normally, including its emergency terminal, "
                      "and wait for disk cleanup before installing.", lang)
                    if RESCUE_RUNNING_MESSAGE in error else error
                )
                output_notice.set_label(
                    f"{_('Installation Failed', lang)}\n{display_error}"
                )
                output_notice.set_visible(True)
                output_toggle.set_label(_("Output • Error", lang))
                output_toggle.set_active(True)
                log(f"ERROR: {error}")
            return False
        GLib.idle_add(_done)

    def update_progress(step: str, done: int, total: int):
        def _update():
            fraction = 0.0 if total <= 0 else min(1.0, done / total)
            progress.set_fraction(fraction)
            progress.set_text(f"{fraction * 100:.0f}%")
            if step == "complete":
                progress_status.set_label(_("Installation complete", lang))
            else:
                progress_status.set_label(
                    step_titles.get(step, step.replace("-", " ").title())
                )
            return False
        GLib.idle_add(_update)

    status_symbols = {
        "pending": "○",
        "running": "●",
        "succeeded": "✓",
        "warning": "!",
        "failed": "×",
        "skipped": "–",
    }
    warning_count = {"value": 0}
    step_outcomes = {}

    def update_step_status(step: str, status: str, message: str):
        def _update():
            step_outcomes[step] = status
            if step == "switch-china-sources" and status == "warning":
                china_warning.set_visible(True)
            widgets = step_rows.get(step)
            if widgets is None:
                return False
            row, light, label = widgets
            for name in status_symbols:
                light.remove_css_class(f"step-{name}")
            light.add_css_class(
                f"step-{status}" if status in status_symbols else "step-pending"
            )
            light.set_label(status_symbols.get(status, "○"))
            if status == "running":
                label.add_css_class("step-active")
                progress_status.set_label(step_titles.get(step, step))
            else:
                label.remove_css_class("step-active")
            row.set_tooltip_text(message or step_titles.get(step, step))
            if status == "warning":
                warning_count["value"] += 1
                output_toggle.set_label(
                    _("Output • {count} warning(s)", lang).format(
                        count=warning_count["value"]
                    )
                )
            elif status == "failed":
                output_toggle.set_label(_("Output • Error", lang))
                output_notice.set_label(
                    message
                    or _("{step} failed", lang).format(
                        step=step_titles.get(step, step)
                    )
                )
                output_notice.set_visible(True)
                output_toggle.set_active(True)
            return False
        GLib.idle_add(_update)

    def execute():
        client = (
            DevelopmentExecutorClient()
            if shared.get("development_mode")
            else ExecutorClient(destructive_test=bool(shared.get("_encryption_preview")),
                                has_pro_entitlement=bool(shared.get("has_pro_entitlement")))
        )
        run_kwargs = {"encryption_credentials": encryption_credentials}
        if shared.get("pro_activation_code") is not None:
            run_kwargs["pro_activation_code"] = shared["pro_activation_code"]
        elif shared.get("pro_signed_license") is not None:
            run_kwargs["signed_license"] = shared["pro_signed_license"]
        success, error = client.run(
            plan, log, update_progress, update_step_status,
            **run_kwargs,
        )
        on_done(success, error)

    # Run the privileged helper in a background thread.
    thread = threading.Thread(target=execute, daemon=True)
    thread.start()

    _set_page_content(page, content)
    return page


def _do_reboot():
    """Reboot the system."""
    try:
        import subprocess
        subprocess.run(["reboot"], timeout=5)
    except Exception:
        pass


def _save_log(log_buf, widget, lang):
    """Save a snapshot through the desktop chooser without pausing installation."""
    parent = widget.get_root()
    chooser = Gtk.FileDialog(
        title=_("Save Log", lang), modal=True,
        initial_name="anduinos-install.log",
    )

    def notify(heading, body):
        dialog = Adw.MessageDialog(
            transient_for=parent, heading=heading, body=body,
        )
        dialog.add_response("ok", _("OK", lang))
        dialog.present()

    def written(file, result):
        try:
            file.replace_contents_finish(result)
        except GLib.Error as error:
            notify(_("Save Log", lang), error.message)
        else:
            notify(_("Saved", lang), file.get_parse_name())

    def selected(dialog, result):
        try:
            file = dialog.save_finish(result)
        except GLib.Error as error:
            if not any(error.matches(Gtk.DialogError.quark(), code) for code in (
                Gtk.DialogError.DISMISSED, Gtk.DialogError.CANCELLED,
            )):
                notify(_("Save Log", lang), error.message)
            return
        if file is None:
            return
        # Read on the GTK thread only after the user confirms the destination.
        # Later log events continue in the UI while this immutable snapshot saves.
        text = log_buf.get_text(
            log_buf.get_start_iter(), log_buf.get_end_iter(), False,
        )
        # GBytes owns the data until the asynchronous write completes.
        file.replace_contents_bytes_async(
            GLib.Bytes.new(text.encode("utf-8")), None, False,
            Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION,
            None, written,
        )

    chooser.save(parent, None, selected)


def _copy_log(log_buf, widget):
    """Copy the complete installer output to the desktop clipboard."""
    text = log_buf.get_text(
        log_buf.get_start_iter(), log_buf.get_end_iter(), False
    )
    widget.get_clipboard().set(text)


# ── page 11: Done (standalone, for future use) ───────────────────────────

# ── build all pages (called from main.py) ─────────────────────────────────

def build_all_pages(shared: dict, nav_view: Adw.NavigationView):
    """Return a list of all pages. The first page is the entry point."""
    return [
        build_welcome_page(shared, nav_view),
        # Other pages are pushed on demand — we only pre-build the first one.
    ]
