"""Entry point for the unprivileged AnduinOS GTK4 installer (beta).

Polkit delegates exact read-only storage geometry to a narrow helper. The UI
passes one validated plan to a separate root executor only when installation
begins.
"""

import sys
import os

# Allow absolute imports from the install directory whether run directly
# or as a module.
_install_dir = os.path.dirname(os.path.abspath(__file__))
if _install_dir not in sys.path:
    sys.path.insert(0, _install_dir)

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Gtk, Adw, Gio, GLib

from i18n import _, N_
from languages import default_timezone, detect_system_language
from pages import build_all_pages
from frontend import disposable_encryption_preview
from installer_core.hostnames import (
    detect_device_type,
    generate_random_suffix,
    suggest_hostname,
)
from ui import (
    WIZARD_STAGES,
    WizardStepSidebar,
    bind_window_theme,
    load_visual_style,
    sidebar_visible_for_page,
    stage_index_for_page,
)
from app_menu import InstallerMenu


APP_ID = "com.anduinos.InstallerBeta"
ICON_NAME = "anduinos-installer-beta"


def build_installer_shell(
    win: Adw.Window,
    shared_state: dict[str, object],
    title_message: str,
) -> tuple[Adw.NavigationView, Adw.OverlaySplitView, WizardStepSidebar]:
    """Assemble the velvet window chrome, 6-stage step sidebar, and nav view."""

    lang = str(shared_state.get("lang", "en_US"))
    title = _(title_message, lang)
    bind_window_theme(win)
    load_visual_style(win.get_display())

    # Permit source-tree previews to use the same icon as installed builds.
    Gtk.IconTheme.get_for_display(win.get_display()).add_search_path(
        os.path.join(_install_dir, "..", "assets")
    )

    nav = Adw.NavigationView(animate_transitions=True)
    split = Adw.OverlaySplitView(
        max_sidebar_width=272,
        min_sidebar_width=236,
        sidebar_width_fraction=0.25,
    )

    toolbar = Adw.ToolbarView()
    header = Adw.HeaderBar()
    sidebar_toggle = Gtk.ToggleButton(
        icon_name="sidebar-show-symbolic",
        tooltip_text=_("Toggle steps sidebar", lang),
        visible=False,
    )
    header.pack_start(sidebar_toggle)
    win_title = Adw.WindowTitle(title=title)
    header.set_title_widget(win_title)
    menu = InstallerMenu(win, shared_state)
    header.pack_end(menu)
    toolbar.add_top_bar(header)
    toolbar.set_content(nav)

    shell_state = {"narrow": False, "syncing_toggle": False}

    def _on_sidebar_navigate():
        if shell_state["narrow"]:
            split.set_show_sidebar(False)

    sidebar = WizardStepSidebar(shared_state, nav, on_navigate=_on_sidebar_navigate)
    split.set_sidebar(sidebar)
    split.set_content(toolbar)
    win.set_content(split)

    def _sync_sidebar(*_args):
        visible_page = nav.get_visible_page()
        tag = visible_page.get_tag() if visible_page is not None else ""
        stage_idx = stage_index_for_page(tag)
        if stage_idx is None:
            stage_idx = 0
        for idx in range(len(WIZARD_STAGES)):
            cls = f"installer-stage-{idx}"
            if idx == stage_idx:
                win.add_css_class(cls)
            else:
                win.remove_css_class(cls)

        show_steps = sidebar_visible_for_page(tag)
        narrow = shell_state["narrow"]

        if not show_steps:
            split.set_collapsed(True)
            split.set_show_sidebar(False)
            sidebar_toggle.set_visible(False)
            win_title.set_visible(True)
        elif narrow:
            split.set_collapsed(True)
            sidebar_toggle.set_visible(True)
            win_title.set_visible(True)
            sidebar.refresh(tag)
        else:
            split.set_collapsed(False)
            split.set_show_sidebar(True)
            sidebar_toggle.set_visible(False)
            win_title.set_visible(False)
            sidebar.refresh(tag)

        shell_state["syncing_toggle"] = True
        sidebar_toggle.set_active(bool(split.get_show_sidebar()))
        shell_state["syncing_toggle"] = False

    def _on_toggle_clicked(button):
        if shell_state["syncing_toggle"]:
            return
        split.set_show_sidebar(button.get_active())

    def _on_split_show_changed(*_args):
        shell_state["syncing_toggle"] = True
        sidebar_toggle.set_active(bool(split.get_show_sidebar()))
        shell_state["syncing_toggle"] = False

    sidebar_toggle.connect("toggled", _on_toggle_clicked)
    split.connect("notify::show-sidebar", _on_split_show_changed)
    nav.connect("notify::visible-page", _sync_sidebar)
    nav.connect("pushed", _sync_sidebar)
    nav.connect("popped", _sync_sidebar)
    nav.connect("replaced", _sync_sidebar)

    bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 820sp"))

    def _on_narrow_apply(_bp):
        shell_state["narrow"] = True
        if split.get_show_sidebar():
            split.set_show_sidebar(False)
        _sync_sidebar()

    def _on_narrow_unapply(_bp):
        shell_state["narrow"] = False
        _sync_sidebar()

    bp.connect("apply", _on_narrow_apply)
    bp.connect("unapply", _on_narrow_unapply)
    win.add_breakpoint(bp)

    def _set_window_language(language: str):
        localized_title = _(title_message, language)
        win.set_title(localized_title)
        win_title.set_title(localized_title)
        sidebar_toggle.set_tooltip_text(_("Toggle steps sidebar", language))
        menu.refresh_language(language)
        sidebar.refresh()

    shared_state["_set_window_language"] = _set_window_language
    shared_state["_refresh_wizard_sidebar"] = _sync_sidebar
    win._sidebar_toggle = sidebar_toggle
    win._wizard_sidebar = sidebar
    win._split_view = split
    return nav, split, sidebar


class InstallerApplication(Adw.Application):
    """GTK4 application for the AnduinOS installer."""

    def __init__(
        self,
        development_mode: bool = False,
        bypass_payment: bool = False,
    ):
        # A Live session may already have opened the ordinary installer. Use a
        # separate application identity for the explicit test session, so GTK
        # does not forward its launch to the existing non-Pro process.
        application_id = f"{APP_ID}.ProTest" if bypass_payment else APP_ID
        super().__init__(application_id=application_id)
        detected_language = detect_system_language()
        hostname_device_type = detect_device_type()
        hostname_random_suffix = generate_random_suffix()
        # Shared state — every page reads/writes this dict.
        self.shared_state: dict[str, object] = {
            "lang": detected_language.code,
            "keyboard": detected_language.keyboard,
            "keyboard_variant": "",
            "disk": "",
            "disk_size": "",
            "disk_size_bytes": 0,
            "disk_model": "",
            "disk_stable_id": "",
            "disk_topology_digest": "",
            "disk_external": False,
            "disk_windows_detected": False,
            "disk_bitlocker_detected": False,
            "disk_has_existing_partitions": False,
            "disk_erase_available": False,
            "storage_strategy": "",
            "storage_mode": "erase-disk",
            "guided_extent_id": "",
            "guided_esp_partuuid": "",
            "guided_storage_preview_model": None,
            "filesystem": "btrfs",
            "btrfs_compression": "balanced",
            "disk_password": "",
            "disk_password_confirmation": "",
            "disk_recovery_key": "",
            "disk_recovery_key_saved": False,
            "swap_encryption": "auto",
            "username": "",
            "full_name": "",
            "password": "",
            "password_confirmation": "",
            "sudo_without_password": False,
            "automatic_login": False,
            "ssh_password_login": False,
            "hostname": suggest_hostname(
                "", hostname_device_type, hostname_random_suffix
            ),
            "_hostname_device_type": hostname_device_type,
            "_hostname_random_suffix": hostname_random_suffix,
            "_hostname_user_edited": False,
            "timezone": default_timezone(detected_language.code),
            "locale": detected_language.locale,
            "installation_running": False,
            "development_mode": development_mode,
            # Session capability: granted either by --bypass-payment or by the
            # Pro activation page (online or offline).
            "has_pro_entitlement": bypass_payment,
            "pro_bypass_payment": bypass_payment,
            "pro_activation_mode": "bypass" if bypass_payment else "community",
            "pro_activation_code": None,
            "pro_signed_license": None,
            "pro_license_suffix": "",
            "_encryption_preview": disposable_encryption_preview(),
            "install_updates": True,
            "install_third_party_drivers": False,
            "install_multimedia_codecs": False,
            "download_from_china": False,
            "input_methods": detected_language.default_input_methods,
            "_preferred_install_updates": True,
            "_preferred_install_third_party_drivers": False,
            "_preferred_install_multimedia_codecs": False,
            "_preferred_input_methods": detected_language.default_input_methods,
        }

    def do_startup(self):
        Adw.Application.do_startup(self)
        Gtk.Window.set_default_icon_name(ICON_NAME)

    def do_activate(self):
        """Build the main window once, then present it on later activations."""
        active_window = self.get_active_window()
        if active_window is not None:
            active_window.present()
            return

        try:
            lang = str(self.shared_state["lang"])
            title_message = (
                N_("AnduinOS Installer (Development)")
                if self.shared_state["development_mode"]
                else N_("AnduinOS Installer")
            )
            title = _(title_message, lang)
            win = Adw.ApplicationWindow(application=self,
                                        title=title,
                                        default_width=1060,
                                        default_height=700,
                                        width_request=720,
                                        height_request=520)
            self._nav, self._split_view, self._sidebar = build_installer_shell(
                win, self.shared_state, title_message
            )

            def _protect_install(_window):
                if not self.shared_state.get("installation_running"):
                    return False
                dialog = Adw.MessageDialog(
                    transient_for=win,
                    heading=_("Installation in progress", lang),
                    body=_(
                        "The installer cannot be closed while it is modifying "
                        "the target disk.",
                        lang,
                    ),
                )
                dialog.add_response(
                    "ok", _("Continue Installation", lang)
                )
                dialog.present()
                return True

            win.connect("close-request", _protect_install)

            pages = build_all_pages(self.shared_state, self._nav)
            self._nav.push(pages[0])

            win.present()
        except Exception:
            import traceback
            traceback.print_exc()
            raise


def _bypass_payment_notice(language: str) -> str:
    return _(
        "Friend, using this option lets you skip payment and use AnduinOS's "
        "paid features directly, and doing so is completely legal. AnduinOS "
        "itself respects the GPL license. If you are going through hard times "
        "or urgently need these features, you are welcome to do this. "
        "However, it leaves our team without return for our development work. "
        "So if things go better for you in the future, please come back and "
        "purchase a Pro license (https://www.anduinos.com/pro). We truly "
        "thank you for choosing our system.",
        language,
    )


def _emit_bypass_payment_notice(stream=None, language: str | None = None) -> None:
    target = sys.stderr if stream is None else stream
    notice = _bypass_payment_notice(language or detect_system_language().code)
    use_color = (
        hasattr(target, "isatty")
        and target.isatty()
        and os.environ.get("NO_COLOR") is None
        and os.environ.get("TERM") != "dumb"
    )
    if use_color:
        target.write(f"\033[1;31m{notice}\033[0m\n")
    else:
        target.write(f"{notice}\n")
    target.flush()


def main():
    """Application entry point called by the shell launcher."""
    development_mode = (
        "--development" in sys.argv
        or os.environ.get("ANDUINOS_INSTALLER_DEVELOPMENT") == "1"
    )
    bypass_payment = "--bypass-payment" in sys.argv
    if bypass_payment:
        _emit_bypass_payment_notice()
    argv = [argument for argument in sys.argv
            if argument not in ("--development", "--bypass-payment")]
    app = InstallerApplication(development_mode, bypass_payment)
    return app.run(argv)


if __name__ == "__main__":
    sys.exit(main())
